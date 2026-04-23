"""Transform legacy Yardi asset-list .xls files into the standardized
Asset Search format.

Source:  Z:\\Assets for Yardi\\<onesite_id>_zHistorical-<property>_Asset List_<id>.xls
Output:  Z:\\Assets for Yardi\\Review\\Asset Search_<property>.xls    (--index or --file)
         Z:\\Assets for Yardi\\Output\\Asset Search_<property>.xls    (--batch or --all)

Requires xlrd==1.2.0 (2.0+ dropped .xls support) and xlwt==1.3.0.

Usage:
    python manage.py transform_yardi_assets --list
    python manage.py transform_yardi_assets                         # default: --index 2
    python manage.py transform_yardi_assets --index 3
    python manage.py transform_yardi_assets --file "3816457_..."
    python manage.py transform_yardi_assets --onesite-id 3816457
    python manage.py transform_yardi_assets --batch                 # all except --skip-onesite-id
    python manage.py transform_yardi_assets --skip-onesite-id 3626778 --batch
    python manage.py transform_yardi_assets --all                   # includes skipped
    python manage.py transform_yardi_assets --dry-run --index 2
    python manage.py transform_yardi_assets --overwrite --index 2   # clobber existing output
"""
from __future__ import annotations

import logging
import re
import sys
from collections import defaultdict
from pathlib import Path

import shutil
import tempfile

import openpyxl
import xlrd
import xlwt
from django.core.management.base import BaseCommand, CommandError

from dashboard.models import ManagementFeeCollected

# Yardi property-code lookup source (the "current OnsiteID" column lives here).
RMPI_XLSM = Path(
    r"C:\Users\Administrator\OneDrive - Olympus Property\Reports\PowerBIReportsFile\RevenueManagementPropertyInfo.xlsm"
)
RMPI_SHEET = "RevenueManagementPropertyInfo"
# Column indices in the RMPI sheet (0-based):
RMPI_COL_PROPERTY_NUM = 0   # "Property #"
RMPI_COL_NAME         = 2   # "Name"
RMPI_COL_ONSITE_ID    = 3   # "OnsiteID" — the Yardi/current PMS code we want

log = logging.getLogger(__name__)

SOURCE_DIR = Path(r"Z:\Assets for Yardi")
REVIEW_DIR = SOURCE_DIR / "Review"
OUTPUT_DIR = SOURCE_DIR / "Output"

FILENAME_RE = re.compile(
    r"^(?P<onesite_id>\d+)_zHistorical-(?P<property_name>.+?)_Asset List_\d+\.xls$"
)

# Output header row (exactly the 10 columns from the spec)
OUTPUT_HEADERS = [
    "Asset Code", "Asset Type", "Name", "Make", "Model",
    "Serial Number", "Property Name", "Property Code", "Unit#", "Date Purchase",
]

# Source column indices (0-based)
SRC_CATEGORY_COL  = 1
SRC_ASSET_NUM_COL = 2
SRC_ITEM_COL      = 5
SRC_MAKE_COL      = 8
SRC_MODEL_COL     = 10
SRC_SERIAL_COL    = 11
SRC_LOCATION_COL  = 12
SRC_DATE_COL      = 16

EXPECTED_HEADER_LABELS = {
    SRC_CATEGORY_COL:  "Category - Asset Number",
    SRC_ITEM_COL:      "Item",
    SRC_MAKE_COL:      "Make",
    SRC_MODEL_COL:     "Model",
    SRC_SERIAL_COL:    "Serial number",
    SRC_LOCATION_COL:  "Location",
    SRC_DATE_COL:      "Date purchased",
}

_WIN_INVALID_CHARS = re.compile(r'[<>:"/\\|?*\x00-\x1f]')


def _normalize_header(s: str) -> str:
    t = (s or "").strip().lower()
    t = re.sub(r"\s*-\s*", "-", t)
    t = re.sub(r"\s+", " ", t)
    return t


def sanitize_for_filename(name: str) -> str:
    s = _WIN_INVALID_CHARS.sub("_", (name or "").strip())
    s = re.sub(r"\s+", " ", s).strip(". ")
    return s or "unnamed"


def stringify_cell(value) -> str:
    if value is None or value == "":
        return ""
    if isinstance(value, str):
        return value.strip()
    if isinstance(value, bool):
        return "TRUE" if value else "FALSE"
    if isinstance(value, int):
        return str(value)
    if isinstance(value, float):
        if value.is_integer():
            return str(int(value))
        return f"{value:.10g}"
    return str(value).strip()


class Command(BaseCommand):
    help = "Transform Yardi zHistorical asset-list files into the standardized Asset Search format"

    def add_arguments(self, parser):
        parser.add_argument("--list", action="store_true",
                            help="Print the computed file ordering (index -> filename) and exit")
        parser.add_argument("--index", type=int, default=2,
                            help="1-based index of the single file to process (default 2)")
        parser.add_argument("--file", type=str,
                            help="Exact source filename to process")
        parser.add_argument("--onesite-id", type=str, dest="onesite_id",
                            help="Process the file whose filename prefix matches this OnesiteId")
        parser.add_argument("--batch", action="store_true",
                            help="Process all files except those in --skip-onesite-id")
        parser.add_argument("--all", action="store_true",
                            help="Process every file, ignoring skip-list")
        parser.add_argument("--skip-onesite-id", action="append", default=None,
                            dest="skip_onesite_ids",
                            help="OnesiteId to exclude from --batch (repeatable). "
                                 "Default: 3626778 (Tacara)")
        parser.add_argument("--dry-run", action="store_true")
        parser.add_argument("--overwrite", action="store_true")
        parser.add_argument("--source-dir", type=str, default=None)
        parser.add_argument("--output-dir", type=str, default=None)

    def handle(self, *args, **opts):
        global SOURCE_DIR, REVIEW_DIR, OUTPUT_DIR
        if opts.get("source_dir"):
            SOURCE_DIR = Path(opts["source_dir"])
            REVIEW_DIR = SOURCE_DIR / "Review"
            OUTPUT_DIR = SOURCE_DIR / "Output"
        if opts.get("output_dir"):
            root = Path(opts["output_dir"])
            REVIEW_DIR = root / "Review"
            OUTPUT_DIR = root / "Output"

        if not SOURCE_DIR.is_dir():
            raise CommandError(f"Source dir not found: {SOURCE_DIR}")

        if sys.version_info < (3, 9):
            raise CommandError(
                f"Python >= 3.9 required. Detected {sys.version_info}"
            )

        files = self._sorted_source_files()
        if not files:
            raise CommandError("No .xls files matching pattern found in source dir")

        if opts["list"]:
            for i, f in enumerate(files, start=1):
                self.stdout.write(f"  [{i:3d}] {f.name}")
            return

        lookup = self._build_lookup()
        self.stdout.write(f"Loaded {len(lookup)} onesite_id -> property_code mappings")
        pms_lookup = self._build_pms_lookup()

        skip_ids = opts["skip_onesite_ids"] or ["3626778"]

        if opts["all"]:
            targets = files
            out_dir = OUTPUT_DIR
        elif opts["batch"]:
            skip = set(skip_ids)
            targets = [f for f in files if f.name.split("_", 1)[0] not in skip]
            self.stdout.write(f"Batch: skipping onesite_ids {sorted(skip)} "
                              f"-> {len(targets)} of {len(files)} files")
            out_dir = OUTPUT_DIR
        elif opts["file"]:
            match = [f for f in files if f.name == opts["file"]]
            if not match:
                raise CommandError(f"--file {opts['file']!r} not found")
            targets = match
            out_dir = REVIEW_DIR
        elif opts["onesite_id"]:
            match = [f for f in files if f.name.split("_", 1)[0] == opts["onesite_id"]]
            if not match:
                raise CommandError(f"--onesite-id {opts['onesite_id']!r} not found")
            targets = match
            out_dir = REVIEW_DIR
        else:
            idx = opts["index"]
            if idx < 1 or idx > len(files):
                raise CommandError(f"--index {idx} out of range (1..{len(files)})")
            targets = [files[idx - 1]]
            out_dir = REVIEW_DIR

        # Preflight: duplicate-output-name check across targets
        name_to_source = {}
        for src in targets:
            m = FILENAME_RE.match(src.name)
            if not m:
                continue
            safe = sanitize_for_filename(m["property_name"].strip())
            if safe in name_to_source and name_to_source[safe] != src.name:
                raise CommandError(
                    f"Output filename collision: {name_to_source[safe]!r} and "
                    f"{src.name!r} would both write Asset Search_{safe}.xls"
                )
            name_to_source[safe] = src.name

        if not opts["dry_run"]:
            out_dir.mkdir(parents=True, exist_ok=True)
            sentinel = out_dir / ".write_check"
            try:
                sentinel.write_text("ok", encoding="utf-8")
                sentinel.unlink()
            except OSError as e:
                raise CommandError(f"Output dir not writable: {out_dir} ({e})")

        wrote = 0
        skipped = 0
        for src in targets:
            status = self._process_file(src, lookup, pms_lookup, out_dir,
                                        dry_run=opts["dry_run"],
                                        overwrite=opts["overwrite"])
            if status == "wrote":
                wrote += 1
            else:
                skipped += 1

        self.stdout.write(self.style.SUCCESS(
            f"Done. wrote={wrote} skipped={skipped} of {len(targets)} target(s). Output: {out_dir}"
        ))

    def _sorted_source_files(self) -> list:
        """Only files that match the filename pattern, sorted by onesite_id."""
        out = []
        for f in SOURCE_DIR.iterdir():
            if not (f.is_file() and f.suffix.lower() == ".xls"):
                continue
            if not FILENAME_RE.match(f.name):
                continue
            out.append(f)
        out.sort(key=lambda p: int(p.name.split("_", 1)[0]))
        return out

    def _build_lookup(self) -> dict:
        """{filename_onesite_id (str): (internal_property_code (int), name (str))}.

        Uses ManagementFeeCollected as the bridge from the legacy RealPage
        onesite_id (embedded in source filenames) to Olympus's internal
        property_code. Picks the MOST RECENT row per onesite_id (by
        report_date) so recapped properties resolve to their CURRENT code,
        not an old sold-off one. Blank onesite_ids are ignored.
        """
        out = {}
        for r in ManagementFeeCollected.objects.order_by("report_date").values(
            "onesite_id", "property_code", "property_name"
        ):
            oid = str(r["onesite_id"] or "").strip()
            if not oid:
                continue
            out[oid] = (r["property_code"], r["property_name"])
        return out

    def _build_pms_lookup(self) -> dict:
        """{internal_property_code (int): (yardi_onsite_id (int), name (str))}.

        Reads RevenueManagementPropertyInfo.xlsm to get the current Yardi
        OnsiteID — this is the value we write to output col H. The sheet
        is often open in Excel on the admin workstation, so we copy to
        a temp path before reading to avoid WinError 13.
        """
        if not RMPI_XLSM.is_file():
            raise CommandError(f"RMPI workbook not found: {RMPI_XLSM}")
        # Copy to temp to dodge sharing violations
        tmp = Path(tempfile.gettempdir()) / "rmpi_copy.xlsm"
        try:
            shutil.copy2(str(RMPI_XLSM), str(tmp))
        except OSError as e:
            raise CommandError(f"Failed copying RMPI workbook (is it open?): {e}")

        wb = openpyxl.load_workbook(str(tmp), data_only=True, read_only=True)
        if RMPI_SHEET not in wb.sheetnames:
            raise CommandError(
                f"Sheet {RMPI_SHEET!r} not found in {RMPI_XLSM.name}. "
                f"Sheets: {wb.sheetnames}"
            )
        ws = wb[RMPI_SHEET]
        out = {}
        rows_seen = 0
        for r in ws.iter_rows(min_row=2, values_only=True):
            rows_seen += 1
            prop_num = r[RMPI_COL_PROPERTY_NUM] if len(r) > RMPI_COL_PROPERTY_NUM else None
            pms_id   = r[RMPI_COL_ONSITE_ID]    if len(r) > RMPI_COL_ONSITE_ID else None
            name     = r[RMPI_COL_NAME]         if len(r) > RMPI_COL_NAME else ""
            if prop_num is None or pms_id is None:
                continue
            try:
                out[int(prop_num)] = (int(pms_id), str(name or "").strip())
            except (TypeError, ValueError):
                continue
        self.stdout.write(
            f"Loaded {len(out)} property_code -> OnsiteID mappings from RMPI "
            f"(of {rows_seen} sheet rows)"
        )
        return out

    def _process_file(self, src, lookup, pms_lookup, out_dir, dry_run, overwrite):
        m = FILENAME_RE.match(src.name)
        if not m:
            self.stdout.write(self.style.WARNING(f"SKIP (name mismatch): {src.name}"))
            return "skipped"
        onesite_id = m["onesite_id"]
        property_name_from_file = m["property_name"].strip()

        lookup_hit = lookup.get(onesite_id)
        if not lookup_hit:
            self.stdout.write(self.style.ERROR(
                f"SKIP (onesite_id {onesite_id} not in ManagementFeeCollected — not a current property): {src.name}"
            ))
            return "skipped"
        # Two-step lookup to get the YARDI OnsiteID (current PMS # — what
        # goes in col H):
        #   1. filename's OLD onesite_id -> ManagementFeeCollected -> property_code
        #   2. property_code -> RMPI xlsm -> new OnsiteID (Yardi)
        # The filename's embedded onesite_id is the legacy RealPage ID; Yardi
        # uses different numbers.
        property_code_internal, property_name_from_db = lookup_hit
        if property_name_from_db.strip().lower() != property_name_from_file.strip().lower():
            self.stdout.write(self.style.WARNING(
                f"NAME MISMATCH: filename='{property_name_from_file}' "
                f"vs DB='{property_name_from_db}'"
            ))

        pms_hit = pms_lookup.get(property_code_internal)
        if pms_hit is None:
            self.stdout.write(self.style.ERROR(
                f"SKIP (property_code {property_code_internal} not in RMPI): {src.name}"
            ))
            return "skipped"
        yardi_onsite_id, rmpi_name = pms_hit

        wb = xlrd.open_workbook(str(src))
        sh = wb.sheets()[0]

        if sh.nrows < 9:
            self.stdout.write(self.style.ERROR(
                f"SKIP (sheet has only {sh.nrows} rows): {src.name}"
            ))
            return "skipped"

        # Scan first 20 rows for the header
        header_row_idx = None
        for r in range(min(20, sh.nrows)):
            cand = sh.row_values(r)

            def col_ok(ci, exp):
                actual = str(cand[ci] if ci < len(cand) else "")
                return _normalize_header(actual) == _normalize_header(exp)

            if (col_ok(SRC_ITEM_COL, "Item")
                    and col_ok(SRC_LOCATION_COL, "Location")
                    and col_ok(SRC_DATE_COL, "Date purchased")):
                header_row_idx = r
                break
        if header_row_idx is None:
            self.stdout.write(self.style.ERROR(
                f"SKIP (could not locate header row): {src.name}"
            ))
            return "skipped"

        header_row = sh.row_values(header_row_idx)
        for col, expected in EXPECTED_HEADER_LABELS.items():
            actual = str(header_row[col] if col < len(header_row) else "")
            if _normalize_header(actual) != _normalize_header(expected):
                self.stdout.write(self.style.ERROR(
                    f"SKIP (header col[{col}]={actual!r}, want {expected!r}): {src.name}"
                ))
                return "skipped"

        rows = list(self._extract_rows(sh, property_name_from_file, yardi_onsite_id,
                                       start_row=header_row_idx + 1))

        if dry_run:
            self.stdout.write(f"[dry-run] {src.name}: {len(rows)} data rows")
            return "skipped"

        safe_name = sanitize_for_filename(property_name_from_file)
        out_path = out_dir / f"Asset Search_{safe_name}.xls"

        if out_path.exists() and not overwrite:
            self.stdout.write(self.style.WARNING(
                f"SKIP (output exists, use --overwrite to replace): {out_path.name}"
            ))
            return "skipped"

        self._write_output(rows, out_path)
        self.stdout.write(self.style.SUCCESS(
            f"WROTE {out_path.name} ({len(rows)} rows)"
        ))
        return "wrote"

    def _extract_rows(self, sh, property_name, property_code_pms, start_row):
        """property_code_pms is the OneSite PMS # (a.k.a. onesite_id) that
        gets written to col H of the output. NOT the internal Olympus
        property_code."""
        """Walk source rows from `start_row` down. Skip category-header rows
        (col[1] set, no asset/item). Emit one output row per data row with:

            Asset Code = source col[2] (Asset Number, e.g., '1000', '424')

        Per the spec: the original report's "Appliance" column header (what
        Yardi thinks of as the "category column") is being renamed to
        "Asset Code", and the values in it are the asset numbers. Category
        names (Appliance, Flooring, etc.) are metadata-only and do not
        appear in the output.
        """
        for r in range(start_row, sh.nrows):
            row = sh.row_values(r)

            def cell(i):
                return row[i] if i < len(row) else ""

            cat = stringify_cell(cell(SRC_CATEGORY_COL))
            asset = stringify_cell(cell(SRC_ASSET_NUM_COL))
            item = stringify_cell(cell(SRC_ITEM_COL))

            # Category-header row (e.g., "Appliance", "Flooring"): skip.
            if cat and not asset and not item:
                continue
            # Fully empty row: skip.
            if not asset and not item:
                continue

            yield {
                "asset_code":    asset,
                "asset_type":    "Unit Level Asset Tracking",
                "name":          item,
                "make":          stringify_cell(cell(SRC_MAKE_COL)),
                "model":         stringify_cell(cell(SRC_MODEL_COL)),
                "serial_number": stringify_cell(cell(SRC_SERIAL_COL)),
                "property_name": property_name,
                # Write as string so xlwt produces a text cell (no ".0"
                # coercion via Excel's float storage for numeric cells).
                "property_code": str(property_code_pms),
                "unit_num":      stringify_cell(cell(SRC_LOCATION_COL)),
                "date_purchase": self._format_date(cell(SRC_DATE_COL), sh.book.datemode),
            }

    @staticmethod
    def _format_date(value, datemode):
        if value is None or value == "":
            return ""
        if isinstance(value, (int, float)):
            try:
                y, mo, d, *_ = xlrd.xldate_as_tuple(value, datemode)
                return f"{mo:02d}/{d:02d}/{y:04d}"
            except Exception:
                return stringify_cell(value)
        s = stringify_cell(value)
        m = re.match(r"^(\d{1,2})/(\d{1,2})/(\d{4})$", s)
        if m:
            mo, d, y = int(m[1]), int(m[2]), int(m[3])
            return f"{mo:02d}/{d:02d}/{y:04d}"
        return s

    @staticmethod
    def _write_output(rows, out_path):
        wb = xlwt.Workbook()
        sh = wb.add_sheet("Sheet1")
        for c, h in enumerate(OUTPUT_HEADERS):
            sh.write(0, c, h)
        for i, d in enumerate(rows, start=1):
            sh.write(i, 0, d["asset_code"])
            sh.write(i, 1, d["asset_type"])
            sh.write(i, 2, d["name"])
            sh.write(i, 3, d["make"])
            sh.write(i, 4, d["model"])
            sh.write(i, 5, d["serial_number"])
            sh.write(i, 6, d["property_name"])
            sh.write(i, 7, d["property_code"])
            sh.write(i, 8, d["unit_num"])
            sh.write(i, 9, d["date_purchase"])
        wb.save(str(out_path))
