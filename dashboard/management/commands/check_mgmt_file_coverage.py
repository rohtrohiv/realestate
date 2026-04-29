"""Verify Mgmt Fee Summary file coverage for the active non-LivCor portfolio.

Three checks against ``Z:\\BI_Reports\\Mgmt Fee\\``:

1. **Coverage** — every active non-LivCor property in the SOT has at least one
   ``.xls`` whose filename starts with the property's OneSite ``pms_id``.
2. **Per-file freshness** — every file in the folder has mtime >= today 06:00
   local (i.e. dropped today by the 9:00am download run, not stale leftovers).
3. **Date-in-first-file** — the first file alphabetically has today's
   ``mm/dd/yyyy`` somewhere in column A on at least one worksheet.

Usage:
    python manage.py check_mgmt_file_coverage              # report only
    python manage.py check_mgmt_file_coverage --alert      # report + email gap
    python manage.py check_mgmt_file_coverage --folder X   # override folder
"""
from __future__ import annotations

import os
from datetime import date, datetime, time as dt_time

from django.core.management.base import BaseCommand
from django.db import connection


DEFAULT_FOLDER = r"Z:\BI_Reports\Mgmt Fee"


class Command(BaseCommand):
    help = "Verify Mgmt Fee Summary file coverage for the active non-LivCor portfolio."

    def add_arguments(self, parser):
        parser.add_argument("--folder", default=DEFAULT_FOLDER)
        parser.add_argument(
            "--alert",
            action="store_true",
            help="Email Theresa if any gap, stale file, or missing date is detected.",
        )

    def handle(self, *args, **opts):
        folder = opts["folder"]
        today = date.today()
        today_06_local_ts = datetime.combine(today, dt_time(6, 0, 0)).timestamp()
        date_str = today.strftime("%m/%d/%Y")

        if not os.path.isdir(folder):
            msg = f"Folder not found: {folder}"
            self.stdout.write(self.style.ERROR(msg))
            if opts["alert"]:
                self._send_alert_simple(today, folder, msg)
            return

        # 1) Active non-LivCor portfolio via the SOT helper.
        from dashboard.property_utils import get_active_properties_for_period

        active_set = get_active_properties_for_period(today, exclude_livcor=True)
        active_codes = list(getattr(active_set, "codes", []) or [])
        active_name_by_code = dict(getattr(active_set, "names", {}) or {})

        # 2) Pull pms_id (OneSite ID) for those codes from the SOT view.
        active = []  # rows we'll check for coverage
        no_pms_id = []  # active rows with no OneSite mapping (skipped from coverage)
        if active_codes:
            with connection.cursor() as cur:
                cur.execute(
                    """
                    SELECT property_code, community_name, pms_id
                    FROM web_ai.vw_property_source_of_truth
                    WHERE property_code = ANY(%s)
                    """,
                    [active_codes],
                )
                rows = cur.fetchall()
            for code, name, pms_id in rows:
                row = {
                    "code": int(code),
                    "name": name or active_name_by_code.get(int(code), ""),
                }
                if pms_id is None:
                    no_pms_id.append(row)
                else:
                    row["pms_id"] = str(pms_id)
                    active.append(row)

        # 3) Inventory the folder.  Filename pattern:
        #    {pms_id}_{community_name}_Management Fee Summary_{report_id}.xls
        files_by_pms: dict[str, list[dict]] = {}
        stale: list[dict] = []
        all_xls = sorted(f for f in os.listdir(folder) if f.lower().endswith(".xls"))
        for fn in all_xls:
            full = os.path.join(folder, fn)
            try:
                mtime = os.path.getmtime(full)
            except OSError:
                continue
            pms = fn.split("_", 1)[0]
            files_by_pms.setdefault(pms, []).append({"name": fn, "mtime": mtime})
            if mtime < today_06_local_ts:
                stale.append({"name": fn, "mtime": mtime})

        # 4) Coverage: every active.pms_id has at least one fresh file.
        missing = []
        for row in active:
            files = files_by_pms.get(row["pms_id"], [])
            fresh = [f for f in files if f["mtime"] >= today_06_local_ts]
            if not fresh:
                missing.append(row)

        # 5) Date-in-first-file: open first alphabetical .xls; scan column A
        #    across all worksheets for today's mm/dd/yyyy.  xlrd reads date
        #    cells as Excel serial floats (ctype 3); coerce via xldate_as_datetime.
        first_file = all_xls[0] if all_xls else None
        date_found = False
        date_check_error: str | None = None
        if first_file:
            try:
                import xlrd

                wb = xlrd.open_workbook(os.path.join(folder, first_file))
                for sh in wb.sheets():
                    for cell in sh.col_slice(0, 0, sh.nrows):
                        if cell.ctype == 1 and date_str in str(cell.value):
                            date_found = True
                            break
                        if cell.ctype == 3:
                            try:
                                dt = xlrd.xldate.xldate_as_datetime(
                                    cell.value, wb.datemode
                                )
                                if dt.strftime("%m/%d/%Y") == date_str:
                                    date_found = True
                                    break
                            except Exception:
                                pass
                    if date_found:
                        break
            except Exception as exc:
                date_check_error = str(exc)

        # 6) Output + optional alert.
        ok = (
            not missing
            and not stale
            and date_found
            and not date_check_error
        )
        if ok:
            self.stdout.write(
                self.style.SUCCESS(
                    f"OK: {len(active)} properties covered "
                    f"({len(no_pms_id)} skipped — no pms_id); "
                    f"all files fresh; date {date_str} found in {first_file}."
                )
            )
            return

        report = self._format_report(
            today=today,
            folder=folder,
            active=active,
            no_pms_id=no_pms_id,
            all_xls=all_xls,
            missing=missing,
            stale=stale,
            first_file=first_file,
            date_str=date_str,
            date_found=date_found,
            date_check_error=date_check_error,
        )
        self.stdout.write(report)

        if opts["alert"]:
            self._send_alert(today, report)

    # ------------------------------------------------------------------ format
    @staticmethod
    def _format_report(
        *,
        today: date,
        folder: str,
        active: list[dict],
        no_pms_id: list[dict],
        all_xls: list[str],
        missing: list[dict],
        stale: list[dict],
        first_file: str | None,
        date_str: str,
        date_found: bool,
        date_check_error: str | None,
    ) -> str:
        lines = [
            f"Mgmt File coverage check — {today.isoformat()}",
            f"Folder: {folder}",
            f"Active properties checked: {len(active)} ({len(no_pms_id)} skipped — no pms_id)",
            f"Files in folder: {len(all_xls)}",
        ]
        if missing:
            lines.append("")
            lines.append(f"MISSING ({len(missing)}):")
            for m in missing:
                lines.append(f"  - {m['name']} (code {m['code']}, pms_id {m['pms_id']})")
        if stale:
            lines.append("")
            lines.append(f"STALE files ({len(stale)}):")
            for s in stale[:20]:
                ts = datetime.fromtimestamp(s["mtime"]).isoformat(timespec="seconds")
                lines.append(f"  - {s['name']} (mtime {ts})")
            if len(stale) > 20:
                lines.append(f"  ... and {len(stale) - 20} more")
        lines.append("")
        if date_check_error:
            lines.append(
                f"Date-in-first-file: file={first_file or '(none)'} "
                f"searching for \"{date_str}\" -> ERROR: {date_check_error}"
            )
        else:
            lines.append(
                f"Date-in-first-file: file={first_file or '(none)'} "
                f"searching for \"{date_str}\" -> "
                f"{'FOUND' if date_found else 'NOT FOUND'}"
            )
        if no_pms_id:
            lines.append("")
            lines.append(f"Properties skipped (no pms_id): {len(no_pms_id)}")
            for n in no_pms_id[:10]:
                lines.append(f"  - {n['name']} (code {n['code']})")
            if len(no_pms_id) > 10:
                lines.append(f"  ... and {len(no_pms_id) - 10} more")
        return "\n".join(lines)

    # ------------------------------------------------------------------- alert
    def _send_alert(self, today: date, report: str) -> None:
        try:
            from dashboard.graph_api import send_mail

            html = (
                '<pre style="font-family:Consolas,monospace;font-size:12px;">'
                + report.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")
                + "</pre>"
            )
            send_mail(
                from_email="theresa.morgan@olympusproperty.com",
                to_emails=["theresa.morgan@olympusproperty.com"],
                subject=f"[Claude alert] Mgmt File coverage gap — {today.isoformat()}",
                body_html=html,
            )
            self.stdout.write(self.style.WARNING("Alert email sent."))
        except Exception as exc:
            self.stdout.write(self.style.ERROR(f"Failed to send alert: {exc}"))

    def _send_alert_simple(self, today: date, folder: str, message: str) -> None:
        try:
            from dashboard.graph_api import send_mail

            send_mail(
                from_email="theresa.morgan@olympusproperty.com",
                to_emails=["theresa.morgan@olympusproperty.com"],
                subject=f"[Claude alert] Mgmt File monitor failed — {today.isoformat()}",
                body_html=f"<p>{message}</p><p>Folder: {folder}</p>",
            )
        except Exception as exc:
            self.stdout.write(self.style.ERROR(f"Failed to send simple alert: {exc}"))
