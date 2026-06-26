r"""Rebuild the renewal master template from the team's current renewal workbook.

Strips a full multi-tab renewal workbook down to a single clean
'Renewal Worksheet' (headers / legend / decision dropdown preserved, all data
rows and cross-sheet formulas removed), then writes it to the app-bundled
location the Create New flow loads:

    dashboard/data/renewal_template_master.xlsx

Bundling it inside the app (vs the old Z:\ path) is what lets Create New work on
the Linux production server — a Windows Z:\ path doesn't exist there.

Re-run this whenever the team changes their template format:
    ./venv/Scripts/python.exe Scripts/build_renewal_template_master.py \
        --source "Z:\\Theresas_Folder\\Renewal Spread Sheet Template_Morgan'sCopy.xlsx"

Then commit the regenerated dashboard/data/renewal_template_master.xlsx.
"""
from __future__ import annotations

import argparse
import shutil
import sys
import tempfile
from pathlib import Path

import openpyxl
from openpyxl.utils import get_column_letter, column_index_from_string

# Default source = the team's current template (Morgan's reviewed copy).
DEFAULT_SOURCE = Path(r"Z:\Theresas_Folder\Renewal Spread Sheet Template_Morgan'sCopy.xlsx")
# Default dest = bundled inside the app so it loads on any OS / server.
DEFAULT_DEST = Path(__file__).resolve().parent.parent / "dashboard" / "data" / "renewal_template_master.xlsx"

KEEP_SHEET = "Renewal Worksheet"
DATA_ROW_START, DATA_ROW_END = 13, 91
# R-AL on row 12 are the READRR-driven per-charge term headers — always cleared.
TERM_GRID_COLS = ("R", "AL")


def main() -> int:
    ap = argparse.ArgumentParser(description="Rebuild the renewal master template.")
    ap.add_argument("--source", type=Path, default=DEFAULT_SOURCE,
                    help=f"Source workbook to strip (default: {DEFAULT_SOURCE})")
    ap.add_argument("--dest", type=Path, default=DEFAULT_DEST,
                    help=f"Output master template (default: {DEFAULT_DEST})")
    args = ap.parse_args()

    if not args.source.exists():
        print(f"ERROR: source not found: {args.source}")
        return 2

    # Work on an independent binary copy so we never touch the source file.
    tmp = Path(tempfile.gettempdir()) / "_renewal_template_working.xlsx"
    shutil.copy2(args.source, tmp)
    print(f"[1/5] copied source -> {tmp}")

    wb = openpyxl.load_workbook(tmp, data_only=False)
    print(f"[2/5] source sheets: {wb.sheetnames}")
    if KEEP_SHEET not in wb.sheetnames:
        print(f"ERROR: expected sheet {KEEP_SHEET!r} not found")
        return 2

    dropped = [n for n in wb.sheetnames if n != KEEP_SHEET]
    for n in dropped:
        del wb[n]
    print(f"[3/5] dropped sheets: {dropped}")
    ws = wb[KEEP_SHEET]

    # Neutralize any banner/header (rows 1-12) formula that referenced a now-
    # dropped sheet, so the stripped template shows no #REF errors. Detect by
    # the dropped sheet names appearing in the formula text.
    tokens = [n.lower() for n in dropped]
    cleared = []
    for r in range(1, 13):
        for c in range(1, ws.max_column + 1):
            v = ws.cell(row=r, column=c).value
            if isinstance(v, str) and v.startswith("=") and any(t in v.lower() for t in tokens):
                ws.cell(row=r, column=c).value = None
                cleared.append(f"{get_column_letter(c)}{r}")
    # Always clear the R-AL term-grid headers on row 12.
    for c in range(column_index_from_string(TERM_GRID_COLS[0]),
                   column_index_from_string(TERM_GRID_COLS[1]) + 1):
        ws.cell(row=12, column=c).value = None
    print(f"[4/5] cleared {len(cleared)} cross-sheet banner/header formulas + R-AL term grid")

    n = 0
    for r in range(DATA_ROW_START, DATA_ROW_END + 1):
        for c in range(1, ws.max_column + 1):
            if ws.cell(row=r, column=c).value is not None:
                ws.cell(row=r, column=c).value = None
                n += 1
    print(f"[5/5] cleared {n:,} data cells (rows {DATA_ROW_START}-{DATA_ROW_END})")

    args.dest.parent.mkdir(parents=True, exist_ok=True)
    wb.save(args.dest)
    try:
        tmp.unlink()
    except OSError:
        pass
    print(f"\nDONE. Master template written: {args.dest} ({args.dest.stat().st_size:,} bytes)")
    print("Commit the regenerated file so it deploys with the app.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
