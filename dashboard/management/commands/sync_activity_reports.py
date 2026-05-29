"""Daily RealPage Activity Report ingestion.

Scans `Z:\\BI_Reports\\Home Office Groups - BI Reports\\*Activity Report*.csv`,
parses property_id + property_name from each filename, and upserts every
row into web_ai.realpage_activity_report.

Idempotent: dedupes on (source_file, source_row_hash) so re-runs of the
same file are no-ops, and rolling daily files only insert new rows.

Filename convention: `{property_id}_{property_name}_Activity Report.csv`
Example: `3184421_Odyssey Lake_Activity Report.csv` -> id=3184421, name='Odyssey Lake'

Run manually:
    ./venv/Scripts/python.exe manage.py sync_activity_reports
    ./venv/Scripts/python.exe manage.py sync_activity_reports --dry-run
    ./venv/Scripts/python.exe manage.py sync_activity_reports --file "Z:\\path\\to\\one.csv"
"""
from __future__ import annotations

import csv
import datetime as dt
import glob
import hashlib
import logging
import os
import re
from typing import Iterable, Optional

from django.core.management.base import BaseCommand
from django.db import connection, transaction


DEFAULT_SOURCE_DIR = r"Z:\BI_Reports\Home Office Groups - BI Reports"
FILE_GLOB = "*Activity Report*.csv"

# `{property_id}_{property_name}_Activity Report.csv` — property_name may
# contain spaces, punctuation, and even underscores; anchor on the suffix.
FILENAME_RE = re.compile(
    r"^(?P<pid>\d+)_(?P<pname>.+?)_Activity Report\.csv$",
    re.IGNORECASE,
)

# Source CSV columns in declaration order. Used for both header validation
# and the row-hash input (so two visually identical rows with different
# Column1 values are still distinct).
SOURCE_COLUMNS = [
    "Section", "gcardID", "OccStatus", "Unit", "OccupantName", "OccAddress",
    "LetterDescription", "ActivityType", "Priority", "ActivityDate",
    "CreatedBy", "Notes", "SortSection", "Column1",
]

INSERT_SQL = """
INSERT INTO web_ai.realpage_activity_report (
    property_id, property_name, section, gcard_id, occ_status, unit,
    occupant_name, occ_address, letter_description, activity_type, priority,
    activity_date, created_by, notes, sort_section, column1,
    source_file, source_row_hash
) VALUES (
    %s, %s, %s, %s, %s, %s,
    %s, %s, %s, %s, %s,
    %s, %s, %s, %s, %s,
    %s, %s
)
ON CONFLICT (source_file, source_row_hash) DO NOTHING
"""


logger = logging.getLogger(__name__)


def _parse_int(s: Optional[str]) -> Optional[int]:
    if s is None:
        return None
    s = s.strip()
    if not s:
        return None
    try:
        return int(s)
    except (TypeError, ValueError):
        return None


def _parse_date(s: Optional[str]) -> Optional[dt.date]:
    """RealPage exports MM/DD/YYYY. Returns None on blank / unparseable."""
    if not s:
        return None
    s = s.strip()
    if not s:
        return None
    for fmt in ("%m/%d/%Y", "%Y-%m-%d", "%m/%d/%y"):
        try:
            return dt.datetime.strptime(s, fmt).date()
        except ValueError:
            continue
    return None


def _row_hash(property_id: int, row: dict) -> str:
    """Stable sha256 of property_id + all source columns. Unit separator
    (\\x1f) avoids collisions between adjacent-field content."""
    parts = [str(property_id)]
    for col in SOURCE_COLUMNS:
        parts.append((row.get(col) or "").strip())
    blob = "\x1f".join(parts).encode("utf-8", errors="replace")
    return hashlib.sha256(blob).hexdigest()


class Command(BaseCommand):
    help = "Load RealPage daily Activity Report CSVs into web_ai.realpage_activity_report"

    def add_arguments(self, parser):
        parser.add_argument(
            "--source-dir", default=DEFAULT_SOURCE_DIR,
            help="Folder to scan for `*Activity Report*.csv` files.",
        )
        parser.add_argument(
            "--file", default=None,
            help="Process a single CSV path (overrides --source-dir scan).",
        )
        parser.add_argument(
            "--dry-run", action="store_true",
            help="Parse files and report counts; do not write to DB.",
        )

    def handle(self, *args, **opts):
        dry = opts["dry_run"]
        single = opts["file"]

        if single:
            files = [single]
        else:
            src = opts["source_dir"]
            if not os.path.isdir(src):
                self.stderr.write(self.style.ERROR(
                    f"Source dir not found: {src}"
                ))
                return
            files = sorted(glob.glob(os.path.join(src, FILE_GLOB)))

        if not files:
            self.stdout.write("No Activity Report files found.")
            return

        self.stdout.write(
            f"Found {len(files)} file(s). dry_run={dry}"
        )

        totals = {"files_ok": 0, "files_failed": 0, "read": 0, "inserted": 0}
        for path in files:
            try:
                read_n, inserted_n = self._process_file(path, dry=dry)
                totals["files_ok"] += 1
                totals["read"] += read_n
                totals["inserted"] += inserted_n
                self.stdout.write(
                    f"  OK  {os.path.basename(path)}: read={read_n} inserted={inserted_n}"
                )
            except Exception as exc:
                totals["files_failed"] += 1
                err_msg = f"{type(exc).__name__}: {exc}"[:500]
                self.stderr.write(self.style.ERROR(
                    f"  FAIL {os.path.basename(path)}: {err_msg}"
                ))
                logger.exception("Activity report load failed: %s", path)
                if not dry:
                    self._record_state(
                        os.path.basename(path),
                        rows_read=0, rows_inserted=0, error=err_msg,
                    )

        self.stdout.write(
            self.style.SUCCESS(
                f"Done. files_ok={totals['files_ok']} "
                f"files_failed={totals['files_failed']} "
                f"rows_read={totals['read']} rows_inserted={totals['inserted']}"
            )
        )

    # ── per-file ─────────────────────────────────────────────────────────────

    def _process_file(self, path: str, *, dry: bool) -> tuple[int, int]:
        fname = os.path.basename(path)
        m = FILENAME_RE.match(fname)
        if not m:
            raise ValueError(
                f"Filename does not match `<id>_<name>_Activity Report.csv`: {fname}"
            )
        property_id = int(m.group("pid"))
        property_name = m.group("pname").strip()

        rows_read = 0
        rows_to_insert: list[tuple] = []

        # utf-8-sig swallows the BOM Windows often writes. csv.DictReader
        # handles embedded newlines and escaped quotes (`""`) natively.
        with open(path, "r", encoding="utf-8-sig", newline="") as fh:
            reader = csv.DictReader(fh)
            missing = [c for c in SOURCE_COLUMNS if c not in (reader.fieldnames or [])]
            if missing:
                raise ValueError(
                    f"Header missing expected columns: {missing}. "
                    f"Got: {reader.fieldnames}"
                )

            for row in reader:
                rows_read += 1
                rows_to_insert.append((
                    property_id,
                    property_name,
                    (row.get("Section") or "").strip(),
                    _parse_int(row.get("gcardID")),
                    (row.get("OccStatus") or "").strip(),
                    (row.get("Unit") or "").strip(),
                    (row.get("OccupantName") or "").strip(),
                    (row.get("OccAddress") or "").strip(),
                    (row.get("LetterDescription") or "").strip(),
                    (row.get("ActivityType") or "").strip(),
                    (row.get("Priority") or "").strip(),
                    _parse_date(row.get("ActivityDate")),
                    (row.get("CreatedBy") or "").strip(),
                    (row.get("Notes") or "").strip(),
                    _parse_int(row.get("SortSection")),
                    _parse_int(row.get("Column1")),
                    fname,
                    _row_hash(property_id, row),
                ))

        if dry:
            return rows_read, 0

        inserted = 0
        with transaction.atomic():
            with connection.cursor() as c:
                # executemany returns total rowcount across statements;
                # ON CONFLICT DO NOTHING means inserted-count == rows that
                # actually landed (existing dupes report 0). We can't trust
                # cursor.rowcount across psycopg drivers, so use RETURNING
                # via a wrapping CTE approach OR iterate and sum.
                # Simpler: executemany + COUNT diff via the unique index.
                before = self._count_for_file(c, fname)
                c.executemany(INSERT_SQL, rows_to_insert)
                after = self._count_for_file(c, fname)
                inserted = after - before

            self._record_state(
                fname,
                rows_read=rows_read,
                rows_inserted=inserted,
                error=None,
            )

        return rows_read, inserted

    @staticmethod
    def _count_for_file(cursor, fname: str) -> int:
        cursor.execute(
            "SELECT COUNT(*) FROM web_ai.realpage_activity_report WHERE source_file = %s",
            [fname],
        )
        return int(cursor.fetchone()[0] or 0)

    @staticmethod
    def _record_state(fname: str, *, rows_read: int, rows_inserted: int,
                       error: Optional[str]) -> None:
        with connection.cursor() as c:
            c.execute(
                """
                INSERT INTO web_ai.realpage_activity_report_sync_state
                  (source_file, last_sync_at, rows_read, rows_inserted, last_error)
                VALUES (%s, NOW(), %s, %s, %s)
                ON CONFLICT (source_file) DO UPDATE SET
                  last_sync_at  = NOW(),
                  rows_read     = web_ai.realpage_activity_report_sync_state.rows_read + EXCLUDED.rows_read,
                  rows_inserted = web_ai.realpage_activity_report_sync_state.rows_inserted + EXCLUDED.rows_inserted,
                  last_error    = EXCLUDED.last_error
                """,
                [fname, rows_read, rows_inserted, error],
            )
