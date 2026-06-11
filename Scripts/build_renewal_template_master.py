"""One-time setup: strip 'Copy of 07_The Enclave July 2026 Renewals.xlsx'
into a clean master template for the Create New Renewal Spreadsheet flow.

Run once from the project root:
    ./venv/Scripts/python.exe scripts/build_renewal_template_master.py

Steps:
  1. Make a fully-independent binary copy of the source file (so we never
     touch Morgan's working file)
  2. Open the copy with openpyxl
  3. Drop every sheet except 'Renewal Worksheet'
  4. Clear cross-sheet formula cells in the title banner (rows 1-11) and
     header row 12 that referenced the now-dropped sheets
  5. Clear every data row (13-91) so the template is empty
  6. Save as Z:\\BI_Reports\\Scripts\\Renewal Workbooks\\renewal_template_master.xlsx

After this runs:
  - The master template lives on Z:\\, accessible to both the Django app
    and the standalone scheduler script
  - The create endpoint downloads it on each create, fills in the title
    banner (property name, month dates, as-of date) + data rows, and
    uploads to SharePoint at the target path
"""
from __future__ import annotations

import os
import shutil
import sys
from pathlib import Path

import openpyxl
from openpyxl.utils import get_column_letter


SOURCE = Path(r"C:\Users\morga\OneDrive\OlympusAI\Desktop\Copy of 07_The Enclave July 2026 Renewals.xlsx")
WORKING_COPY = Path(r"C:\Users\morga\OneDrive\OlympusAI\Desktop\olympus-django-app\scripts\_template_working_copy.xlsx")
DEST = Path(r"Z:\BI_Reports\Scripts\Renewal Workbooks\renewal_template_master.xlsx")

KEEP_SHEET = "Renewal Worksheet"

# Cross-sheet formula cells in the title banner that pulled from the
# sheets we're dropping (Import Rent Roll, READRR, READROAR). Replace with
# None so the create endpoint can set them with literal values per workbook.
TITLE_BANNER_CLEAR = {
    "N6": "property name (was ='Import Rent Roll'!A1)",
    "K9": "as-of date label (was ='Import Rent Roll'!A4)",
    "I9": "expirations start (will be set per month)",
    "J9": "expirations end (will be set per month)",
    "N11": "(was ='READROAR'!U lookup match)",
}

# Header row 12 cells in cols R-AL that referenced READRR per-charge
# categories. Those vary by property; clear to None so the create
# endpoint can populate (or leave blank).
HEADER_R_TO_AL_CLEAR_RANGE = ("R", "AL")

# Data rows to clear. Template uses rows 13-91 (79 rows = 79 unit slots).
DATA_ROW_START = 13
DATA_ROW_END = 91


def col_range(start: str, end: str) -> list:
    """Inclusive column letter range, e.g. ('R','AL') -> ['R','S',...,'AL']."""
    from openpyxl.utils import column_index_from_string
    s = column_index_from_string(start)
    e = column_index_from_string(end)
    return [get_column_letter(i) for i in range(s, e + 1)]


def main() -> int:
    if not SOURCE.exists():
        print(f"ERROR: source not found: {SOURCE}")
        return 2

    print(f"[1/5] Binary-copy source to working location:")
    print(f"        from: {SOURCE}")
    print(f"        to:   {WORKING_COPY}")
    shutil.copy2(SOURCE, WORKING_COPY)
    print(f"      copy size: {WORKING_COPY.stat().st_size:,} bytes (matches source: {WORKING_COPY.stat().st_size == SOURCE.stat().st_size})")

    print(f"[2/5] Open working copy with openpyxl (preserving formulas)...")
    wb = openpyxl.load_workbook(WORKING_COPY, data_only=False)
    print(f"      sheets present: {wb.sheetnames}")

    if KEEP_SHEET not in wb.sheetnames:
        print(f"ERROR: expected sheet {KEEP_SHEET!r} not found")
        return 2

    print(f"[3/5] Drop every sheet except {KEEP_SHEET!r}...")
    to_drop = [n for n in wb.sheetnames if n != KEEP_SHEET]
    for name in to_drop:
        del wb[name]
        print(f"      dropped: {name}")

    ws = wb[KEEP_SHEET]
    print(f"      remaining sheet: {ws.title} ({ws.max_row} rows x {ws.max_column} cols)")

    print(f"[4/5] Clear cross-sheet formula cells...")
    # Title-banner cells
    for coord, reason in TITLE_BANNER_CLEAR.items():
        before = ws[coord].value
        ws[coord] = None
        print(f"      cleared {coord}: was {str(before)[:50]!r} -> None  ({reason})")
    # Row 12 cols R-AL (per-charge category headers driven by READRR)
    cleared_count = 0
    for col_letter in col_range(*HEADER_R_TO_AL_CLEAR_RANGE):
        cell = ws[f"{col_letter}12"]
        if cell.value is not None:
            cell.value = None
            cleared_count += 1
    print(f"      cleared {cleared_count} formula cells in row 12 cols {HEADER_R_TO_AL_CLEAR_RANGE[0]}-{HEADER_R_TO_AL_CLEAR_RANGE[1]}")

    print(f"[5/5] Clear data rows {DATA_ROW_START}-{DATA_ROW_END}...")
    cleared_data = 0
    for r in range(DATA_ROW_START, DATA_ROW_END + 1):
        for c in range(1, ws.max_column + 1):
            cell = ws.cell(row=r, column=c)
            if cell.value is not None:
                cell.value = None
                cleared_data += 1
    print(f"      cleared {cleared_data:,} non-empty data cells")

    DEST.parent.mkdir(parents=True, exist_ok=True)
    print(f"      saving to {DEST}...")
    wb.save(DEST)
    print(f"      master template size: {DEST.stat().st_size:,} bytes")

    # Clean up the working copy
    try:
        WORKING_COPY.unlink()
        print(f"      removed working copy: {WORKING_COPY.name}")
    except OSError as e:
        print(f"      WARNING: failed to remove working copy: {e}")

    print()
    print("DONE. Master template ready at:")
    print(f"  {DEST}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
