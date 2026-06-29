r"""
Set (or clear) management_end_date for properties directly in the stage table.

management_end_date marks the date Olympus STOPPED managing a property. It is
distinct from disposition_date (the sale date) and is a DB-maintained column:
it is populated here, NOT from the portfolio Excel, and is deliberately left
out of import_portfolio_excel.py's COLUMN_MAP so nightly re-imports never touch
it. The value is surfaced by web_ai.vw_property_source_of_truth and
web_ai.vw_property_timeline.

The value is written to the property's CURRENT stage row -- the same row the
SOT view surfaces (DISTINCT ON (property_id) ORDER BY insert_at DESC). For the
rare multi-tenure property (sold then re-acquired) this targets the most
recently loaded tenure; pass --all-tenures to write every row for that
property_id instead.

Usage:
    # single property by code
    python manage.py set_management_end_date --property 123 --date 2025-06-30

    # by community name (case-insensitive, must match exactly one property)
    python manage.py set_management_end_date --name "Sterling Heights" --date 2025-06-30

    # clear a previously set value
    python manage.py set_management_end_date --property 123 --clear

    # bulk backfill from a CSV with columns: property_code, management_end_date
    #   (blank management_end_date clears it; header names are flexible -- see below)
    python manage.py set_management_end_date --csv Z:\path\backfill.csv

    # preview everything without writing
    python manage.py set_management_end_date --csv Z:\path\backfill.csv --dry-run
"""
import csv
from datetime import datetime, date

from django.core.management.base import BaseCommand, CommandError
from django.db import connection, transaction

STAGE_TABLE = "analytics.dim_real_estate_owned_managed_property_stage"
SOT_VIEW = "web_ai.vw_property_source_of_truth"

# Accepted CSV header aliases (lower-cased, stripped).
PROP_ALIASES = {"property_code", "property_id", "code", "prop_num", "property"}
DATE_ALIASES = {"management_end_date", "mgmt_end_date", "end_date", "date", "managed_through"}


def _parse_date(val):
    """Parse a date cell. Empty/None -> None (meaning 'clear')."""
    if val is None:
        return None
    if isinstance(val, (datetime, date)):
        return val.date() if isinstance(val, datetime) else val
    s = str(val).strip()
    if not s:
        return None
    for fmt in ("%Y-%m-%d", "%m/%d/%Y", "%m-%d-%Y", "%m/%d/%y"):
        try:
            return datetime.strptime(s, fmt).date()
        except ValueError:
            continue
    raise CommandError(f"Unrecognized date value: {val!r} (use YYYY-MM-DD)")


class Command(BaseCommand):
    help = "Set or clear management_end_date on the property stage table (DB-maintained)."

    def add_arguments(self, parser):
        parser.add_argument("--property", dest="property_code", type=int,
                            help="Property code (property_id).")
        parser.add_argument("--name", dest="community_name",
                            help="Community name (must match exactly one property).")
        parser.add_argument("--date", dest="end_date",
                            help="Management end date (YYYY-MM-DD). Omit with --clear.")
        parser.add_argument("--clear", action="store_true",
                            help="Clear management_end_date (set to NULL).")
        parser.add_argument("--csv", dest="csv_path",
                            help="CSV of property_code,management_end_date for bulk backfill.")
        parser.add_argument("--all-tenures", action="store_true",
                            help="Write to every stage row for the property_id, "
                                 "not just the current/most-recent tenure.")
        parser.add_argument("--dry-run", action="store_true",
                            help="Show what would change without writing.")

    # ── resolution helpers ────────────────────────────────────────────────
    def _resolve_name(self, cur, name):
        cur.execute(
            f"SELECT property_code, community_name FROM {SOT_VIEW} "
            f"WHERE LOWER(community_name) = LOWER(%s)",
            [name.strip()],
        )
        rows = cur.fetchall()
        if not rows:
            raise CommandError(f"No property matches name {name!r}.")
        if len(rows) > 1:
            opts = ", ".join(f"{c} ({n})" for c, n in rows)
            raise CommandError(f"Name {name!r} matches multiple properties: {opts}. "
                               f"Use --property instead.")
        return rows[0][0]

    def _read_csv(self, path):
        out = []
        with open(path, newline="", encoding="utf-8-sig") as fh:
            reader = csv.reader(fh)
            header = next(reader, None)
            if not header:
                raise CommandError(f"CSV {path} is empty.")
            norm = [h.strip().lower() for h in header]
            try:
                p_idx = next(i for i, h in enumerate(norm) if h in PROP_ALIASES)
                d_idx = next(i for i, h in enumerate(norm) if h in DATE_ALIASES)
            except StopIteration:
                raise CommandError(
                    f"CSV header must include a property column ({sorted(PROP_ALIASES)}) "
                    f"and a date column ({sorted(DATE_ALIASES)}). Got: {header}"
                )
            for ln, row in enumerate(reader, start=2):
                if not row or all(not (c or "").strip() for c in row):
                    continue
                try:
                    code = int(str(row[p_idx]).strip())
                except (ValueError, IndexError):
                    raise CommandError(f"{path} line {ln}: bad property code {row!r}")
                d_raw = row[d_idx] if d_idx < len(row) else None
                out.append((code, _parse_date(d_raw)))
        return out

    # ── core write ─────────────────────────────────────────────────────────
    def _apply_one(self, cur, code, end_date, all_tenures, dry_run):
        # Show current state for context.
        cur.execute(
            f"SELECT property_name, acquisition_date, disposition_date, "
            f"management_date, management_end_date, is_current_flag, insert_at "
            f"FROM {STAGE_TABLE} WHERE property_id = %s "
            f"ORDER BY insert_at DESC NULLS LAST",
            [code],
        )
        existing = cur.fetchall()
        if not existing:
            self.stderr.write(self.style.WARNING(f"  [{code}] no stage rows — skipped"))
            return 0

        name = existing[0][0]
        target_desc = "all tenures" if all_tenures else "current tenure"
        new_disp = end_date.isoformat() if end_date else "NULL (cleared)"
        self.stdout.write(f"  [{code}] {name}: management_end_date -> {new_disp} ({target_desc})")

        if dry_run:
            return len(existing) if all_tenures else 1

        if all_tenures:
            cur.execute(
                f"UPDATE {STAGE_TABLE} SET management_end_date = %s WHERE property_id = %s",
                [end_date, code],
            )
        else:
            # Target exactly the row the SOT view surfaces for this property.
            cur.execute(
                f"UPDATE {STAGE_TABLE} SET management_end_date = %s "
                f"WHERE ctid IN ("
                f"  SELECT DISTINCT ON (property_id) ctid FROM {STAGE_TABLE} "
                f"  WHERE property_id = %s "
                f"  ORDER BY property_id, insert_at DESC NULLS LAST)",
                [end_date, code],
            )
        return cur.rowcount

    def handle(self, *args, **opts):
        csv_path = opts["csv_path"]
        code = opts["property_code"]
        name = opts["community_name"]
        clear = opts["clear"]
        all_tenures = opts["all_tenures"]
        dry_run = opts["dry_run"]

        # Confirm the column exists before doing anything.
        with connection.cursor() as cur:
            cur.execute(
                "SELECT 1 FROM information_schema.columns WHERE table_schema='analytics' "
                "AND table_name='dim_real_estate_owned_managed_property_stage' "
                "AND column_name='management_end_date'"
            )
            if not cur.fetchone():
                raise CommandError(
                    "Column management_end_date does not exist yet. Run "
                    "Scripts/add_management_end_date_column.sql first."
                )

            # Build the work list: [(property_code, end_date), ...]
            if csv_path:
                if code or name or clear or opts["end_date"]:
                    raise CommandError("--csv cannot be combined with --property/--name/--date/--clear.")
                work = self._read_csv(csv_path)
            else:
                if not (code or name):
                    raise CommandError("Provide --property, --name, or --csv.")
                if clear and opts["end_date"]:
                    raise CommandError("Use either --date or --clear, not both.")
                if not clear and not opts["end_date"]:
                    raise CommandError("Provide --date YYYY-MM-DD (or --clear).")
                target_date = None if clear else _parse_date(opts["end_date"])
                if name:
                    code = self._resolve_name(cur, name)
                work = [(code, target_date)]

            self.stdout.write(
                f"{'DRY RUN — ' if dry_run else ''}{len(work)} property(ies) to update:"
            )

            total = 0
            if dry_run:
                for c, d in work:
                    total += self._apply_one(cur, c, d, all_tenures, dry_run)
                self.stdout.write(self.style.WARNING(
                    f"\nDry run: {total} row(s) would change. Re-run without --dry-run to apply."
                ))
                return

            with transaction.atomic():
                for c, d in work:
                    total += self._apply_one(cur, c, d, all_tenures, dry_run)

            self.stdout.write(self.style.SUCCESS(f"\nDone. {total} stage row(s) updated."))
