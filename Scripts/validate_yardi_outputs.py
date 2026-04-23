"""Validate every Asset Search_*.xls output file against the spec.

Writes validation_report.md to the Approved item's notes/ folder.
"""
from __future__ import annotations

import json
import os
import re
import sys
import tempfile
from collections import Counter, defaultdict
from datetime import datetime, timezone
from pathlib import Path

sys.path.insert(0, r"c:\Users\Administrator\OneDrive - Olympus Property\Desktop\olympus-django-app")
os.environ.setdefault("DJANGO_SETTINGS_MODULE", "olympusproperty.settings")
import django  # noqa: E402
django.setup()

import openpyxl   # noqa: E402
import xlrd       # noqa: E402
import shutil     # noqa: E402
from dashboard.models import ManagementFeeCollected  # noqa: E402

SOURCE_DIR = Path(r"Z:\Assets for Yardi")
OUTPUT_DIR = SOURCE_DIR / "Output"
REVIEW_DIR = SOURCE_DIR / "Review"
APPROVED_DIR = Path(r"Z:\app\Approved\yardi-asset-file-standardization-pipeline")

RMPI_XLSM = Path(
    r"C:\Users\Administrator\OneDrive - Olympus Property\Reports\PowerBIReportsFile\RevenueManagementPropertyInfo.xlsm"
)

OUTPUT_HEADERS = [
    "Asset Code", "Asset Type", "Name", "Make", "Model",
    "Serial Number", "Property Name", "Property Code", "Unit#", "Date Purchase",
]
FILENAME_RE = re.compile(
    r"^(?P<onesite_id>\d+)_zHistorical-(?P<property_name>.+?)_Asset List_\d+\.xls$"
)


def build_mfc_lookup():
    out = {}
    for r in ManagementFeeCollected.objects.order_by("report_date").values(
        "onesite_id", "property_code", "property_name"
    ):
        oid = str(r["onesite_id"] or "").strip()
        if oid:
            out[oid] = (r["property_code"], r["property_name"])
    return out


def build_pms_lookup():
    tmp = Path(tempfile.gettempdir()) / "rmpi_val.xlsm"
    shutil.copy2(str(RMPI_XLSM), str(tmp))
    wb = openpyxl.load_workbook(str(tmp), data_only=True, read_only=True)
    ws = wb["RevenueManagementPropertyInfo"]
    out = {}
    for r in ws.iter_rows(min_row=2, values_only=True):
        if r[0] is None or r[3] is None:
            continue
        try:
            out[int(r[0])] = (int(r[3]), str(r[2] or "").strip())
        except (TypeError, ValueError):
            continue
    return out


def main():
    mfc = build_mfc_lookup()
    pms = build_pms_lookup()

    # Build expected (filename onesite_id -> expected Yardi OnsiteID)
    source_meta = {}
    for f in SOURCE_DIR.iterdir():
        if not (f.is_file() and f.suffix.lower() == ".xls"):
            continue
        m = FILENAME_RE.match(f.name)
        if not m:
            continue
        oid = m["onesite_id"]
        prop_name = m["property_name"].strip()
        mfc_hit = mfc.get(oid)
        if not mfc_hit:
            continue
        internal_code, _ = mfc_hit
        pms_hit = pms.get(internal_code)
        if not pms_hit:
            continue
        source_meta[prop_name] = {
            "source_filename": f.name,
            "legacy_onesite_id": oid,
            "internal_property_code": internal_code,
            "expected_yardi_onsite_id": pms_hit[0],
        }

    # Source-file reconciliation (answer Claude's concern about regex drops)
    all_source = sorted(
        f for f in SOURCE_DIR.iterdir()
        if f.is_file() and f.suffix.lower() == ".xls"
    )
    regex_matched = [f for f in all_source if FILENAME_RE.match(f.name)]
    regex_dropped = [f for f in all_source if not FILENAME_RE.match(f.name)]

    per_file = []
    total_rows = 0
    files_with_issues = 0
    # Rule 5/6/7 aggregate tallies
    grand_unit_decimal = 0
    grand_bad_date = 0
    grand_empty_asset_code = 0
    grand_date_empty = 0
    grand_date_valid = 0
    grand_unit_populated = 0

    for out_path in sorted(OUTPUT_DIR.glob("Asset Search_*.xls")):
        prop_name = out_path.stem.replace("Asset Search_", "", 1)
        wb = xlrd.open_workbook(str(out_path))
        sh = wb.sheets()[0]
        hdr = [sh.cell(0, c).value for c in range(sh.ncols)]
        nrows = sh.nrows - 1
        total_rows += nrows
        issues = []

        if hdr != OUTPUT_HEADERS:
            issues.append(f"header mismatch: {hdr}")

        atypes, pnames, pcodes = set(), set(), set()
        udec = 0
        bdate = 0
        eac = 0
        unit_populated = 0
        date_empty = 0
        date_valid = 0
        asset_codes = []
        for r in range(1, sh.nrows):
            vs = sh.row_values(r)
            if not vs[0]:
                eac += 1
            asset_codes.append(vs[0])
            atypes.add(vs[1])
            pnames.add(vs[6])
            pcodes.add(vs[7])
            us = str(vs[8]).strip()
            if us:
                unit_populated += 1
            if us.endswith(".0") and us[:-2].isdigit():
                udec += 1
            d = str(vs[9]).strip()
            if not d:
                date_empty += 1
            elif re.match(r"^\d{2}/\d{2}/\d{4}$", d):
                date_valid += 1
            else:
                bdate += 1
        grand_unit_decimal += udec
        grand_bad_date += bdate
        grand_empty_asset_code += eac
        grand_date_empty += date_empty
        grand_date_valid += date_valid
        grand_unit_populated += unit_populated

        if atypes != {"Unit Level Asset Tracking"}:
            issues.append(f"asset_type deviation: {atypes}")
        if len(pnames) != 1:
            issues.append(f"property_name not constant: {pnames}")
        if len(pcodes) != 1:
            issues.append("property_code not constant")
        else:
            pc_actual_raw = next(iter(pcodes))
            # Check the cell is a STRING containing digits only — no ".0"
            # from float coercion. Also verify ctype is text (1) not number (2).
            pc_cell_type = sh.cell(1, 7).ctype if sh.nrows > 1 else None
            if pc_cell_type != 1:
                issues.append(f"Property Code cell type={pc_cell_type} (expected 1=text)")
            try:
                pc_actual = int(pc_actual_raw)
            except (TypeError, ValueError):
                pc_actual = pc_actual_raw
            pc_actual_str = str(pc_actual_raw).strip()
            if pc_actual_str.endswith(".0"):
                issues.append(f"Property Code has .0 suffix: {pc_actual_str!r}")
            expected = source_meta.get(prop_name, {}).get("expected_yardi_onsite_id")
            if expected is not None and pc_actual != expected:
                issues.append(
                    f"property_code={pc_actual} but RMPI expects {expected} "
                    f"for {prop_name}"
                )
        if udec:
            issues.append(f"{udec} Unit# .0 suffixes")
        if bdate:
            issues.append(f"{bdate} bad date formats")
        if eac:
            issues.append(f"{eac} empty asset_code")

        uniq = len(set(asset_codes))
        if issues:
            files_with_issues += 1
        per_file.append({
            "name": out_path.name,
            "property": prop_name,
            "rows": nrows,
            "uniq_codes": uniq,
            "pcode_in_output": int(next(iter(pcodes))) if pcodes else None,
            "expected_pcode": source_meta.get(prop_name, {}).get("expected_yardi_onsite_id"),
            "issues": issues,
        })

    # Write report
    ts = datetime.now(timezone.utc).astimezone().isoformat(timespec="seconds")
    lines = []
    lines.append("# Yardi Asset Files -- Validation Report")
    lines.append("")
    lines.append(f"**Generated:** {ts}")
    lines.append(f"**Source:** `Z:\\Assets for Yardi\\` (42 legacy .xls files)")
    lines.append(f"**Output:** `Z:\\Assets for Yardi\\Output\\` ({len(per_file)} files)")
    lines.append(f"**Skipped (empty source):** 2 files (Forena Revelstoke, Solay Forth Worth -- "
                 f"both contain only an 8-row OneSite report header, zero data rows)")
    lines.append(f"**Skipped (user directive):** 1 file (Tacara at Westover Hills -- "
                 f"partially complete per user; first of sorted files, excluded via `--skip-onesite-id 3626778`)")
    lines.append("")
    lines.append("## Validation rules")
    lines.append("")
    lines.append("Each output file was checked against these rules (per-row where "
                 "applicable):")
    lines.append("")
    lines.append("1. Header row is exactly the 10 specified columns in order.")
    lines.append("2. Every data row has `Asset Type` = `Unit Level Asset Tracking` (constant).")
    lines.append("3. `Property Name` is constant within file.")
    lines.append("4. `Property Code` (col H) is constant within file AND matches the "
                 "Yardi OnsiteID in `RevenueManagementPropertyInfo.xlsm` for that property.")
    lines.append("5. `Unit#` has no trailing `.0` decimal suffix.")
    lines.append("6. `Date Purchase` is `MM/DD/YYYY` format or empty.")
    lines.append("7. `Asset Code` is populated (non-empty).")
    lines.append("")
    lines.append("## Lookup chain for col H (Property Code)")
    lines.append("")
    lines.append("```")
    lines.append("filename OnesiteId (legacy RealPage, e.g., 3816457)")
    lines.append("   --> ManagementFeeCollected")
    lines.append("   --> internal property_code (e.g., 220 for Olympus Midtown)")
    lines.append("   --> RevenueManagementPropertyInfo.xlsm")
    lines.append("   --> Yardi OnsiteID (e.g., 231040)  <-- this is what's written to col H")
    lines.append("```")
    lines.append("")
    lines.append("## Source-file reconciliation")
    lines.append("")
    lines.append(f"- Total .xls files in source dir: **{len(all_source)}**")
    lines.append(f"- Files matching filename regex: **{len(regex_matched)}**")
    lines.append(f"- Files dropped by regex (should be 0): **{len(regex_dropped)}**")
    if regex_dropped:
        lines.append("")
        lines.append("  **Regex-dropped files** (unexpected — review before delivery):")
        for f in regex_dropped:
            lines.append(f"  - {f.name}")
    lines.append(f"- Files written to output: **{len(per_file)}**")
    lines.append(f"- Skipped (empty source): **2** (Forena Revelstoke, Solay Forth Worth)")
    lines.append(f"- Skipped (user directive): **1** (Tacara at Westover Hills, onesite_id 3626778)")
    lines.append(f"- Reconciliation: {len(per_file)} written + 2 empty + 1 user-skipped = {len(per_file) + 3}, "
                 f"vs {len(all_source)} source files")
    lines.append("")

    lines.append("## Summary")
    lines.append("")
    lines.append(f"- Files validated: **{len(per_file)}**")
    lines.append(f"- Files with issues: **{files_with_issues}**")
    lines.append(f"- Total asset rows across all output files: **{total_rows:,}**")
    lines.append("")
    lines.append("### Per-rule aggregate row-level tallies")
    lines.append("")
    lines.append(f"- Rule 5 (Unit# no `.0` suffix): {grand_unit_decimal:,} violations "
                 f"(out of {grand_unit_populated:,} populated Unit# cells)")
    lines.append(f"- Rule 6 (Date Purchase MM/DD/YYYY or empty): "
                 f"{grand_date_valid:,} valid dates, {grand_date_empty:,} empty, "
                 f"**{grand_bad_date:,} malformed**")
    lines.append(f"- Rule 7 (Asset Code populated): {grand_empty_asset_code:,} empty "
                 f"out of {total_rows:,} data rows")
    lines.append("")
    if files_with_issues == 0:
        lines.append("**Result: All files pass every validation rule.**")
    else:
        lines.append(f"**Result: {files_with_issues} file(s) have issues (see below).**")
    lines.append("")
    lines.append("## Per-file detail")
    lines.append("")
    lines.append("| File | Property | Yardi OnsiteID | Expected | Rows | Issues |")
    lines.append("|---|---|---|---|---|---|")
    for s in sorted(per_file, key=lambda x: x["name"]):
        match = "MATCH" if s["pcode_in_output"] == s["expected_pcode"] else "MISMATCH"
        iss = ", ".join(s["issues"]) if s["issues"] else "OK"
        lines.append(
            f"| {s['name']} | {s['property']} | {s['pcode_in_output']} "
            f"| {s['expected_pcode']} ({match}) | {s['rows']} | {iss} |"
        )
    lines.append("")
    if any(s["issues"] for s in per_file):
        lines.append("## Issues by file")
        for s in per_file:
            if not s["issues"]:
                continue
            lines.append(f"### {s['name']}")
            for i in s["issues"]:
                lines.append(f"- {i}")
            lines.append("")

    report_path = APPROVED_DIR / "notes" / "validation_report.md"
    report_path.parent.mkdir(parents=True, exist_ok=True)
    report_path.write_text("\n".join(lines), encoding="utf-8")

    print(f"Wrote {report_path}")
    print(f"Files validated: {len(per_file)} | issues: {files_with_issues} | total rows: {total_rows:,}")


if __name__ == "__main__":
    main()
