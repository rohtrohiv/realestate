r"""
Detect properties that have fallen out of the operational feed and (optionally)
backfill management_end_date for them.

Signal: a property's management end ~= the last month it appears in
analytics.olympus_lease_kpis_trend_monthly (property_number, EndDateOfMonth).
A property is treated as OFF-BOARDED when its most recent feed month is at least
--grace-months behind the latest month present in the feed. The grace window
(default 2) skips the current, still-loading month(s) so active properties are
not mis-flagged at the edge.

For each off-boarded property that IS in the stage table and does NOT already
have a management_end_date, this sets management_end_date = that property's last
feed month (month-end), on the row the SOT view surfaces. It NEVER overwrites an
existing value (manual/specific dates win) and skips Development and
properties not present in the stage table.

It also reports two things for human review (never auto-changed):
  - ANOMALY: a property that already has a management_end_date but has since
    reappeared in the feed AFTER that date (possible re-management).
  - SKIPPED: off-boarded property_numbers that are not in the stage table.

Safe by default (report only). Pass --apply to write.

Usage:
    python manage.py detect_management_end_dates                 # report only
    python manage.py detect_management_end_dates --apply         # fill blanks
    python manage.py detect_management_end_dates --grace-months 3 --apply
"""
from django.core.management.base import BaseCommand
from django.db import connection, transaction

STAGE = "analytics.dim_real_estate_owned_managed_property_stage"
FEED = "analytics.olympus_lease_kpis_trend_monthly"

# A month counts as a valid "frontier" only if its property coverage is at least
# this fraction of the recent peak — guards against partially-loaded recent
# months being mistaken for the current state (which would false-flag off-boards).
COVERAGE_FRAC = 0.85

# When the detection auto-adds dates to the DB, email this person so they can
# mirror them into the portfolio workbook's Management End Date column.
NOTIFY_EMAIL = "morgan.smith@olympusproperty.com"
WORKBOOK_PATH = r"Z:\Olympus Real Estate Data\Olympus Portfolio of Real Estate Owned and Managed.xlsx"
_DM_SANS = "font-family:'DM Sans','Segoe UI',Arial,sans-serif;color:#1C2C4A;line-height:1.5;"


class Command(BaseCommand):
    help = "Detect off-boarded properties from the operational feed and backfill management_end_date."

    def add_arguments(self, parser):
        parser.add_argument("--apply", action="store_true",
                            help="Write the new management_end_date values (default: report only).")
        parser.add_argument("--grace-months", type=int, default=2,
                            help="Months behind the feed frontier before a property counts as "
                                 "off-boarded (default 2 — skips the still-loading current month).")
        parser.add_argument("--no-email", action="store_true",
                            help="Do not send the notification email even when new dates are applied.")

    def handle(self, *args, **opts):
        apply = opts["apply"]
        grace = opts["grace_months"]
        cur = connection.cursor()

        # ── Determine the COMPLETE frontier ──────────────────────────────
        # The newest month(s) are often only partially loaded — a property's
        # feed lags by weeks, so a recent month can show ~80 of ~124 properties.
        # Using the latest month with ANY data as the frontier would falsely
        # flag every not-yet-loaded property as off-boarded. So the frontier is
        # the most recent month whose coverage is within COVERAGE_FRAC of the
        # recent peak (i.e. a month that has essentially fully loaded).
        cur.execute(f'''
            SELECT "EndDateOfMonth", count(DISTINCT property_number) AS n
            FROM {FEED} GROUP BY "EndDateOfMonth"
            ORDER BY "EndDateOfMonth" DESC LIMIT 12
        ''')
        counts = cur.fetchall()  # newest first
        if not counts:
            self.stderr.write("Feed is empty — nothing to do.")
            return
        peak = max(n for _, n in counts)
        latest_any = counts[0][0]
        frontier = next((m for m, n in counts if n >= COVERAGE_FRAC * peak), None)
        if frontier is None:
            self.stdout.write(self.style.WARNING(
                "No recent month meets the coverage threshold — feed may be mid-load. "
                "Nothing flagged this run."))
            return
        if frontier != latest_any:
            self.stdout.write(
                f"Latest month with data is {latest_any} but it's only partially "
                f"loaded; using last fully-loaded month as frontier.")
        self.stdout.write(f"Complete frontier: {frontier} (recent peak coverage {peak}/mo)")
        self.stdout.write(f"Off-board cutoff: last feed month <= {frontier} minus {grace} month(s)\n")

        # ── New off-boards to fill (blank management_end_date, in stage, not Development) ──
        cur.execute(f"""
            WITH feed AS (
                SELECT property_number, max("EndDateOfMonth") AS last_month
                FROM {FEED} GROUP BY property_number),
            stg AS (
                SELECT DISTINCT ON (property_id) property_id, property_name, type, management_end_date
                FROM {STAGE} ORDER BY property_id, insert_at DESC NULLS LAST)
            SELECT f.property_number, s.property_name, s.type, f.last_month,
                   s.management_end_date, (s.property_id IS NOT NULL) AS in_stage
            FROM feed f LEFT JOIN stg s ON s.property_id = f.property_number
            WHERE date_trunc('month', f.last_month)
                  <= date_trunc('month', %s::date) - make_interval(months => %s)
            ORDER BY f.last_month
        """, [frontier, grace])
        rows = cur.fetchall()

        to_fill, already, skipped = [], [], []
        for pn, name, typ, last_month, med, in_stage in rows:
            if not in_stage:
                skipped.append((pn, last_month))
            elif med is not None:
                already.append((pn, name, med))
            elif (typ or "") == "Development":
                pass  # developments are not managed properties
            else:
                to_fill.append((pn, name, typ, last_month))

        # ── Anomalies: tagged, but feed data exists AFTER the tagged date ──
        cur.execute(f"""
            WITH stg AS (
                SELECT DISTINCT ON (property_id) property_id, property_name, management_end_date
                FROM {STAGE} WHERE management_end_date IS NOT NULL
                ORDER BY property_id, insert_at DESC NULLS LAST)
            SELECT s.property_id, s.property_name, s.management_end_date, max(f."EndDateOfMonth")
            FROM stg s JOIN {FEED} f ON f.property_number = s.property_id
            GROUP BY s.property_id, s.property_name, s.management_end_date
            HAVING max(f."EndDateOfMonth") > s.management_end_date
        """)
        anomalies = cur.fetchall()

        # ── Report ──
        self.stdout.write(f"Already tagged (off-boarded, left as-is): {len(already)}")
        if skipped:
            self.stdout.write(self.style.WARNING(
                f"SKIPPED (off-boarded but not in stage table — review): "
                f"{', '.join(f'{p}(last {m})' for p, m in skipped)}"))
        if anomalies:
            self.stdout.write(self.style.WARNING("ANOMALY — tagged but reappeared in feed (review, NOT changed):"))
            for pid, name, med, last in anomalies:
                self.stdout.write(self.style.WARNING(f"    [{pid}] {name}: tagged {med} but feed has data thru {last}"))

        if not to_fill:
            self.stdout.write(self.style.SUCCESS("\nNo new off-boarded properties to tag. Up to date."))
            return

        self.stdout.write(f"\n{'WOULD SET' if not apply else 'SETTING'} management_end_date for {len(to_fill)} new property(ies):")
        for pn, name, typ, last_month in to_fill:
            self.stdout.write(f"    [{pn}] {name} ({typ}): -> {last_month}")

        if not apply:
            self.stdout.write(self.style.WARNING("\nReport only. Re-run with --apply to write."))
            return

        with transaction.atomic():
            for pn, name, typ, last_month in to_fill:
                cur.execute(f"""
                    UPDATE {STAGE} SET management_end_date = %s
                    WHERE ctid IN (
                        SELECT DISTINCT ON (property_id) ctid FROM {STAGE}
                        WHERE property_id = %s ORDER BY property_id, insert_at DESC NULLS LAST)
                """, [last_month, pn])
        self.stdout.write(self.style.SUCCESS(f"\nDone. Tagged {len(to_fill)} property(ies)."))

        # Dates are already committed above; email is best-effort and must never
        # undo or block the write, so it runs after and swallows its own errors.
        if not opts["no_email"]:
            self._notify(to_fill)

    def _notify(self, to_fill):
        """Email NOTIFY_EMAIL the newly auto-tagged properties so they can be
        entered into the portfolio workbook's Management End Date column."""
        n = len(to_fill)
        subject = (f"[Claude] {n} new management end date{'' if n == 1 else 's'} "
                   f"auto-detected — add to the portfolio Excel")
        rows_html = "".join(
            f'<tr>'
            f'<td style="padding:6px 12px;border-bottom:1px solid #E5E7EB;">{pn}</td>'
            f'<td style="padding:6px 12px;border-bottom:1px solid #E5E7EB;">{name}</td>'
            f'<td style="padding:6px 12px;border-bottom:1px solid #E5E7EB;">{last_month}</td>'
            f'</tr>'
            for pn, name, typ, last_month in to_fill
        )
        body = (
            f'<div style="{_DM_SANS}">'
            f'<p>The scheduled detection added the following management end '
            f'date{" " if n == 1 else "s "}to the database (each property stopped '
            f'appearing in the operational feed). Please add {"it" if n == 1 else "them"} '
            f'to the <strong>Management End Date</strong> column in the portfolio '
            f'workbook so the spreadsheet stays in sync:</p>'
            f'<p style="font-size:13px;color:#475569;"><code>{WORKBOOK_PATH}</code></p>'
            f'<table style="border-collapse:collapse;font-size:14px;margin:12px 0;">'
            f'<thead><tr style="background:#1C2C4A;color:#FFFFFF;">'
            f'<th style="padding:6px 12px;text-align:left;">Property #</th>'
            f'<th style="padding:6px 12px;text-align:left;">Property</th>'
            f'<th style="padding:6px 12px;text-align:left;">Management End Date</th>'
            f'</tr></thead><tbody>{rows_html}</tbody></table>'
            f'<p style="color:#94A3B8;font-size:12px;">Automated · detect_management_end_dates</p></div>'
        )
        try:
            from dashboard import graph_api
            ok = graph_api.send_mail(NOTIFY_EMAIL, [NOTIFY_EMAIL], subject, body)
        except Exception as e:
            ok = False
            self.stderr.write(self.style.WARNING(f"Notification email raised (dates still applied): {e}"))
        if ok:
            self.stdout.write(self.style.SUCCESS(f"Notification emailed to {NOTIFY_EMAIL}."))
        elif ok is False:
            self.stderr.write(self.style.WARNING(
                f"Could not email {NOTIFY_EMAIL} — dates were still applied; check the log."))
