"""Transform Phase 1 Asset Search files into Yardi ETL-ready format.

Source:  Z:\\Assets for Yardi\\Output\\Asset Search_<property>.xls  (Phase 1 output, 10 cols)
Output:  Z:\\Assets for Yardi\\YardiETL\\Asset Search_<property>.xls (Phase 2, 13 cols)

Column mapping (Phase 1 → Phase 2):
  target[ 0] = ''                         # A (cleared — Yardi auto-generates asset code)
  target[ 1] = src[2]   # col C: Name     # B: Name (asset name)
  target[ 2] = src[7]   # col H           # C: PropertyCode
  target[ 3] = src[9]   # col J           # D: PurchaseDate
  target[ 4] = 0.00                       # E: PurchasePrice (numeric 0.00)
  target[ 5] = classify_asset_type(name)  # F: AssetType (derived from Name)
  target[ 6] = src[8]   # col I           # G: Unit
  target[ 7] = ''                         # H: AssetTag (empty cell)
  target[ 8] = src[5]   # col F           # I: SerialNo
  target[ 9] = src[3]   # col D           # J: Make
  target[10] = src[4]   # col E           # K: Model
  target[11] = ''                         # L: Notes (empty cell)
  target[12] = ''                         # M: Description (empty cell)

Requires xlrd==1.2.0 (for .xls read) and xlwt==1.3.0 (for .xls write).

Usage:
    python manage.py transform_yardi_assets_phase2 --list
    python manage.py transform_yardi_assets_phase2 --index 1
    python manage.py transform_yardi_assets_phase2 --file "Asset Search_Cadia Crossing.xls"
    python manage.py transform_yardi_assets_phase2 --batch
    python manage.py transform_yardi_assets_phase2 --dry-run --index 1
    python manage.py transform_yardi_assets_phase2 --overwrite --index 1
    python manage.py transform_yardi_assets_phase2 --skip-invalid-rows --batch
"""
from __future__ import annotations

import logging
import re
import sys
from collections import Counter
from pathlib import Path

import xlrd
import xlwt
from django.core.management.base import BaseCommand, CommandError

log = logging.getLogger(__name__)

SOURCE_DIR_DEFAULT = Path(r"Z:\Assets for Yardi\Output")
OUTPUT_DIR_DEFAULT = Path(r"Z:\Assets for Yardi\YardiETL")

FILENAME_RE = re.compile(r"^Asset Search_(?P<property_name>.+)\.xls$", re.IGNORECASE)

# Phase 1 output headers (input to Phase 2 — must match for safety)
EXPECTED_INPUT_HEADERS = [
    "Asset Code", "Asset Type", "Name", "Make", "Model",
    "Serial Number", "Property Name", "Property Code", "Unit#", "Date Purchase",
]

# Phase 2 output headers (13 cols — target col A header is intentionally blank)
OUTPUT_HEADERS = [
    "", "Name", "PropertyCode", "PurchaseDate", "PurchasePrice",
    "AssetType", "Unit", "AssetTag", "SerialNo", "Make", "Model",
    "Notes", "Description",
]

# Phase 1 source column indices (0-based)
SRC_NAME_COL          = 2   # "Name"
SRC_MAKE_COL          = 3   # "Make"
SRC_MODEL_COL         = 4   # "Model"
SRC_SERIAL_COL        = 5   # "Serial Number"
SRC_PROPERTY_CODE_COL = 7   # "Property Code"
SRC_UNIT_COL          = 8   # "Unit#"
SRC_DATE_COL          = 9   # "Date Purchase"

# Required-field check: columns B–F in the output (indices 1-5) must be non-empty.
REQUIRED_OUTPUT_COLS = [
    (1, "Name"),
    (2, "PropertyCode"),
    (3, "PurchaseDate"),
    (4, "PurchasePrice"),
    (5, "AssetType"),
]

# AssetType classifier taxonomy (case-insensitive keyword match against Name).
# If no keyword hits, fall back to "Unit Level Asset Tracking" (Phase 1's value).
ASSET_TYPE_KEYWORDS = {
    "Appliance": [
        "dishwasher", "refrigerator", "fridge", "microwave",
        "range", "stove", "oven", "cooktop", "hood",
        "washer", "dryer", "laundry", "disposal",
        "ice maker", "freezer",
    ],
    "Heating and Cooling": [
        "hvac", "a/c", "ac unit", "air conditioner", "furnace",
        "heater", "thermostat", "water heater", "condenser",
        "air handler", "heat pump", "mini split",
    ],
    "Plumbing and Bath": [
        "faucet", "toilet", "sink", "shower", "tub", "bathtub",
        "vanity", "plumbing", "water softener",
    ],
    "Flooring": [
        "carpet", "flooring", "vinyl", "laminate", "tile",
        "hardwood", "lvp", "lvt",
    ],
    "Communications": [
        "intercom", "doorbell", "camera", "access control",
        "smart lock",
    ],
    "General": [
        "blind", "blinds", "ceiling fan", "fan", "light fixture",
        "light", "mirror", "shelf", "shelving", "cabinet",
    ],
}

FALLBACK_ASSET_TYPE = "Unit Level Asset Tracking"


def classify_asset_type(name: str) -> str:
    """Return the matched category from ASSET_TYPE_KEYWORDS, else FALLBACK_ASSET_TYPE.
    Case-insensitive substring match. First keyword that hits wins."""
    if not name:
        return FALLBACK_ASSET_TYPE
    n = str(name).lower().strip()
    if not n:
        return FALLBACK_ASSET_TYPE
    for category, keywords in ASSET_TYPE_KEYWORDS.items():
        for kw in keywords:
            if kw in n:
                return category
    return FALLBACK_ASSET_TYPE


def _list_source_files(source_dir: Path) -> list[Path]:
    """Sorted list of Phase 1 output files (Asset Search_*.xls) in source_dir."""
    if not source_dir.is_dir():
        raise CommandError(f"Source directory not found: {source_dir}")
    files = sorted(
        p for p in source_dir.iterdir()
        if p.is_file() and FILENAME_RE.match(p.name)
    )
    if not files:
        raise CommandError(f"No 'Asset Search_*.xls' files found in {source_dir}")
    return files


def _read_phase1_rows(xls_path: Path) -> tuple[list[str], list[list]]:
    """Read a Phase 1 output file. Returns (headers, data_rows)."""
    wb = xlrd.open_workbook(str(xls_path))
    ws = wb.sheet_by_index(0)
    if ws.nrows < 1:
        raise CommandError(f"{xls_path.name}: file is empty")
    headers = [ws.cell_value(0, c) for c in range(ws.ncols)]
    # Defensive sanity check — first 10 headers should match Phase 1 spec.
    expected = EXPECTED_INPUT_HEADERS
    actual = headers[: len(expected)]
    if actual != expected:
        raise CommandError(
            f"{xls_path.name}: unexpected header row.\n"
            f"  expected: {expected}\n"
            f"  got:      {actual}"
        )
    data = []
    for r in range(1, ws.nrows):
        row = [ws.cell_value(r, c) for c in range(ws.ncols)]
        data.append(row)
    return headers, data


def _transform_row(src_row: list) -> tuple[list, str]:
    """Transform one Phase 1 row into a Phase 2 13-col row.
    Returns (target_row, classified_asset_type)."""
    name_val = src_row[SRC_NAME_COL] if SRC_NAME_COL < len(src_row) else ""
    asset_type = classify_asset_type(name_val)
    target = [
        "",                                 # A: cleared
        name_val,                           # B: Name
        src_row[SRC_PROPERTY_CODE_COL] if SRC_PROPERTY_CODE_COL < len(src_row) else "",  # C
        src_row[SRC_DATE_COL]          if SRC_DATE_COL          < len(src_row) else "",  # D
        0.00,                               # E: PurchasePrice (numeric)
        asset_type,                         # F: AssetType
        src_row[SRC_UNIT_COL]          if SRC_UNIT_COL          < len(src_row) else "",  # G
        "",                                 # H: AssetTag
        src_row[SRC_SERIAL_COL]        if SRC_SERIAL_COL        < len(src_row) else "",  # I
        src_row[SRC_MAKE_COL]          if SRC_MAKE_COL          < len(src_row) else "",  # J
        src_row[SRC_MODEL_COL]         if SRC_MODEL_COL         < len(src_row) else "",  # K
        "",                                 # L: Notes
        "",                                 # M: Description
    ]
    return target, asset_type


def _validate_target_row(target: list, row_num: int) -> list[str]:
    """Return a list of validation errors for one transformed row. Empty = valid."""
    errs = []
    if len(target) != 13:
        errs.append(f"row {row_num}: col count != 13 ({len(target)})")
        return errs
    # Col A must be empty
    if target[0] != "":
        errs.append(f"row {row_num}: col A not empty ({target[0]!r})")
    # Required fields (B-F) non-empty
    for (idx, label) in REQUIRED_OUTPUT_COLS:
        v = target[idx]
        if v is None or (isinstance(v, str) and v.strip() == ""):
            errs.append(f"row {row_num}: col {label} is blank")
    # PurchasePrice numeric
    if not isinstance(target[4], (int, float)):
        errs.append(f"row {row_num}: PurchasePrice not numeric ({type(target[4]).__name__})")
    return errs


def _write_phase2_xls(target_rows: list[list], out_path: Path) -> None:
    """Write the 13-col Phase 2 output .xls."""
    out_path.parent.mkdir(parents=True, exist_ok=True)
    wb = xlwt.Workbook(encoding="utf-8")
    ws = wb.add_sheet("Sheet1")
    price_style = xlwt.easyxf(num_format_str="0.00")
    # Header row
    for col, h in enumerate(OUTPUT_HEADERS):
        ws.write(0, col, h)
    # Data rows
    for r_idx, row in enumerate(target_rows, start=1):
        for c_idx, val in enumerate(row):
            if c_idx == 4:  # PurchasePrice column — apply numeric format
                ws.write(r_idx, c_idx, val, price_style)
            else:
                ws.write(r_idx, c_idx, val)
    wb.save(str(out_path))


def _process_one_file(
    src_path: Path,
    output_dir: Path,
    dry_run: bool,
    overwrite: bool,
    skip_invalid: bool,
) -> dict:
    """Read one Phase 1 file, transform, validate, write (unless dry-run).
    Returns a summary dict with row counts and errors."""
    out_name = src_path.name  # Asset Search_<property>.xls (same filename)
    out_path = output_dir / out_name

    if out_path.exists() and not overwrite and not dry_run:
        return {
            "file": src_path.name,
            "status": "skipped_exists",
            "rows_in": 0, "rows_out": 0,
            "errors": [],
            "type_counts": {},
        }

    _headers, src_rows = _read_phase1_rows(src_path)
    target_rows = []
    errors = []
    type_counts = Counter()
    for i, sr in enumerate(src_rows, start=2):  # +2 because header is row 1
        target, asset_type = _transform_row(sr)
        row_errs = _validate_target_row(target, i)
        if row_errs:
            errors.extend(row_errs)
            if not skip_invalid:
                # Abort mode: don't add to target, but continue collecting errors
                continue
            else:
                log.warning("skipping invalid row %d in %s: %s", i, src_path.name, row_errs)
                continue
        target_rows.append(target)
        type_counts[asset_type] += 1

    if errors and not skip_invalid:
        return {
            "file": src_path.name,
            "status": "validation_failed",
            "rows_in": len(src_rows), "rows_out": 0,
            "errors": errors,
            "type_counts": dict(type_counts),
        }

    if not dry_run:
        _write_phase2_xls(target_rows, out_path)

    return {
        "file": src_path.name,
        "status": "dry_run" if dry_run else "written",
        "rows_in": len(src_rows),
        "rows_out": len(target_rows),
        "errors": errors,
        "type_counts": dict(type_counts),
        "out_path": str(out_path) if not dry_run else "",
    }


class Command(BaseCommand):
    help = "Transform Phase 1 Asset Search .xls files into Yardi ETL 13-col format (Phase 2)."

    def add_arguments(self, parser):
        parser.add_argument("--list", action="store_true",
                            help="Print index → filename and exit.")
        parser.add_argument("--index", type=int, default=None,
                            help="1-based index of file to process. Defaults to 1 if no other target flag given.")
        parser.add_argument("--file", type=str, default=None,
                            help="Exact filename to process (e.g. 'Asset Search_Cadia Crossing.xls').")
        parser.add_argument("--batch", action="store_true",
                            help="Process all files in source directory.")
        parser.add_argument("--dry-run", action="store_true",
                            help="Parse + transform + validate; no files written.")
        parser.add_argument("--overwrite", action="store_true",
                            help="Overwrite existing output files (default: skip with warning).")
        parser.add_argument("--skip-invalid-rows", action="store_true",
                            help="Skip rows that fail validation instead of aborting the file.")
        parser.add_argument("--source-dir", type=str, default=str(SOURCE_DIR_DEFAULT),
                            help=f"Source directory (default: {SOURCE_DIR_DEFAULT}).")
        parser.add_argument("--output-dir", type=str, default=str(OUTPUT_DIR_DEFAULT),
                            help=f"Output directory (default: {OUTPUT_DIR_DEFAULT}).")

    def handle(self, *args, **opts):
        src_dir = Path(opts["source_dir"])
        out_dir = Path(opts["output_dir"])
        dry_run = opts["dry_run"]
        overwrite = opts["overwrite"]
        skip_invalid = opts["skip_invalid_rows"]

        files = _list_source_files(src_dir)

        if opts["list"]:
            self.stdout.write(f"{len(files)} files in {src_dir}:")
            for i, p in enumerate(files, start=1):
                self.stdout.write(f"  {i:3d}  {p.name}")
            return

        # Resolve target set
        targets: list[Path]
        if opts["batch"]:
            targets = files
        elif opts["file"]:
            match = [p for p in files if p.name == opts["file"]]
            if not match:
                raise CommandError(f"File not found: {opts['file']}")
            targets = match
        else:
            idx = opts["index"] if opts["index"] is not None else 1
            if idx < 1 or idx > len(files):
                raise CommandError(f"--index {idx} out of range (1..{len(files)})")
            targets = [files[idx - 1]]

        out_dir.mkdir(parents=True, exist_ok=True)

        total = {"written": 0, "skipped_exists": 0, "validation_failed": 0, "dry_run": 0}
        total_errors = 0
        self.stdout.write(f"{'DRY RUN' if dry_run else 'RUN'}: {len(targets)} file(s), source={src_dir}, output={out_dir}")
        self.stdout.write("")

        for p in targets:
            result = _process_one_file(p, out_dir, dry_run, overwrite, skip_invalid)
            total[result["status"]] = total.get(result["status"], 0) + 1
            total_errors += len(result["errors"])
            # Per-file summary line
            tc = result["type_counts"]
            type_summary = ", ".join(f"{v} {k}" for k, v in sorted(tc.items(), key=lambda x: -x[1]))
            status = result["status"].upper()
            line = (
                f"  [{status:18}] {result['file']}: "
                f"{result['rows_in']} in, {result['rows_out']} out"
            )
            if result["errors"]:
                line += f", {len(result['errors'])} errors"
            if type_summary:
                line += f"  |  {type_summary}"
            self.stdout.write(line)
            # Print up to 5 errors per file for visibility
            for e in result["errors"][:5]:
                self.stdout.write(f"      {e}")
            if len(result["errors"]) > 5:
                self.stdout.write(f"      ... {len(result['errors']) - 5} more errors")

        self.stdout.write("")
        self.stdout.write("=== summary ===")
        for k, v in total.items():
            if v > 0:
                self.stdout.write(f"  {k}: {v}")
        self.stdout.write(f"  total errors: {total_errors}")
        if total_errors > 0 and not skip_invalid and not dry_run:
            # Non-zero exit so batch scripts notice
            sys.exit(1)
