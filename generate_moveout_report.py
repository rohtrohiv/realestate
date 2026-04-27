"""
generate_moveout_report.py
--------------------------
Generates a Reasons for Move Outs Excel report (Reasons + ReasonsByProp tabs)
from OneSite XLS files in the ReasonForMoveOuts folder.

Source data : C:/Users/.../Reports/PowerBIReportsFile/Reports/ReasonForMoveOuts
Reference   : 1 Reasons for Moveout2024.xlsm
Output      : 1 Reasons for Moveout2026.xlsx
"""

import os
import re
import collections
import xlrd
import openpyxl
from openpyxl.styles import Font, PatternFill, Alignment, Border, Side
from openpyxl.utils import get_column_letter

# ── Paths ──────────────────────────────────────────────────────────────────────
SOURCE_FOLDER  = (
    "C:/Users/CharlotteRamirez/OneDrive - Olympus Property"
    "/Reports/PowerBIReportsFile/Reports/ReasonForMoveOuts"
)
REFERENCE_FILE = (
    "C:/Users/CharlotteRamirez/AppData/Local/Temp/moveout2024.xlsm"
)
OUTPUT_FILE = (
    "C:/Users/CharlotteRamirez/OneDrive - Olympus Property"
    "/Reports/1 Reasons for Moveout2026.xlsx"
)

# ── Category definitions (ordered, matches reference) ─────────────────────────
CATEGORIES = [
    "Affordability",
    "COVID",
    "Dissatisfied",
    "Employment",
    "Familial Change",
    "Health",
    "Home Purchase",
    "Location",
    "Military",
    "Other",
    "Skip/Evict/ForcedMove",
    "Transfer",
    "Unknown",
]

# Fallback category for any unmapped reason
FALLBACK_CAT = "Other"

# Supplementary exact-match overrides for reasons not in the 2024 reference
EXTRA_MAPPINGS = {
    "new build":                             "Home Purchase",
    "buy house":                             "Home Purchase",
    "immigration status change":             "Familial Change",
    "need a bigger space (not willing to transfer)": "Familial Change",
    "moving in with partner/family":         "Familial Change",
    "needs a 3 bedroom home":                "Familial Change",
    "outgrown space":                        "Familial Change",
    "moving to senior living facility":      "Health",
    "need ada housing":                      "Health",
    "resident passed away":                  "Health",
    "illness in family":                     "Health",
    "asked to move due to payment history":  "Skip/Evict/ForcedMove",
    "non-payment and vacant unit/":          "Skip/Evict/ForcedMove",
    "mutual due to non compliance of community policies": "Skip/Evict/ForcedMove",
    "forced eviction":                       "Skip/Evict/ForcedMove",
    "non-renewalof lease for housekeeping standards": "Skip/Evict/ForcedMove",
    "tos":                                   "Skip/Evict/ForcedMove",
    "less expensive apartment":              "Affordability",
    "pricing increase":                      "Affordability",
    "can no longer afford":                  "Affordability",
    "has become too expensive":              "Affordability",
    "something more affordable":             "Affordability",
    "pcs":                                   "Military",
    "international military":               "Military",
    "moving to dallas":                      "Employment",
    "moving out of town for work":           "Employment",
    "no longer working in midland":          "Employment",
    "no longer living in midland":           "Location",
    "need to live in dallas county":         "Location",
    "moving to a different city.":           "Location",
    "moving to a new area":                  "Location",
    "something new":                         "Other",
    "lifestyle changes":                     "Other",
    "personal reason":                       "Unknown",
    "chose not to say":                      "Unknown",
    "peniding":                              "Unknown",
    "decided not to move":                   "Unknown",
}

# Keyword patterns for anything still unmapped (applied after exact match)
KEYWORD_RULES = [
    (["transfer to sister site", "sister to sister", "transfer to 402", "transfer to 109",
      "transfer to 3 bedroom", "employee transfer to", "transferring to"], "Transfer"),
    (["military", "pcs", "deployment"], "Military"),
    (["bought", "buy home", "buy house", "purchase home", "purchasing home",
      "new build", "new construction"], "Home Purchase"),
    (["afford", "pricing", "price increase", "price too", "rent increase",
      "rent too", "cheaper", "financial", "money problem", "lower rent",
      "cost too", "expensive"], "Affordability"),
    (["evict", "non-payment", "forced move", "skip", "non-compliance",
      "housekeeping", "lease violation"], "Skip/Evict/ForcedMove"),
    (["transfer"], "Transfer"),
    (["job", "work", "employ", "career", "relocat"], "Employment"),
    (["family", "child", "baby", "pregnant", "marriage", "divorce",
      "roommate", "partner", "spouse"], "Familial Change"),
    (["health", "illness", "sick", "medical", "hospice", "senior living",
      "ada", "disability", "passed away", "deceased"], "Health"),
    (["covid", "pandemic"], "COVID"),
    (["location", "commute", "closer to", "farther from", "city", "state",
      "area", "neighborhood"], "Location"),
]


def infer_category(reason):
    """Best-effort category inference for unmapped reasons."""
    key = reason.lower()
    # Exact extra mapping
    if key in EXTRA_MAPPINGS:
        return EXTRA_MAPPINGS[key]
    # Keyword scanning
    for keywords, cat in KEYWORD_RULES:
        if any(kw in key for kw in keywords):
            return cat
    return FALLBACK_CAT

# Period label – trailing 2 years from 2026
PERIOD = "2024-2026 YTD"

# ── Step 1: Build reason → category map from the reference file ───────────────
def build_reason_cat_map(ref_path):
    wb = openpyxl.load_workbook(ref_path, data_only=True, read_only=True)
    ws = wb["Reasons"]
    rows = list(ws.iter_rows(values_only=True))
    mapping = {}
    for row in rows[20:]:          # data starts after row 20
        reason = row[0]
        cat    = row[1]
        if reason and cat:
            key = str(reason).strip().lower()
            val = str(cat).strip()
            # Normalise case variations from the reference
            if val.lower() == "covid":
                val = "COVID"
            elif val.lower() == "employment":
                val = "Employment"
            elif val.lower() == "other":
                val = "Other"
            else:
                val = val.title()
            mapping[key] = val
    return mapping


# ── Step 2: Parse one XLS file, return {reason: count} for Former Residents ──
def parse_xls(path):
    wb = xlrd.open_workbook(path)
    ws = wb.sheet_by_index(0)

    # Check parameter type
    param_type = ""
    for r in range(ws.nrows):
        v = str(ws.cell_value(r, 0)).strip()
        if v.startswith("Parameters:"):
            param_type = v
            break
    if "Former Residents" not in param_type:
        return None, None   # skip NTV files

    # Find the "Category" header row
    header_row = None
    for r in range(ws.nrows):
        v = str(ws.cell_value(r, 0)).strip()
        if v == "Category":
            header_row = r
            break
    if header_row is None:
        return {}, None

    # Get property name from filename
    fname = os.path.basename(path)
    # Format: {id}_{name}_Reasons for Move Outs_{suffix}.xls
    m = re.match(r"^\d+_(.*?)_Reasons for Move Outs_\d+\.xls$", fname, re.IGNORECASE)
    prop_name = m.group(1).strip() if m else fname
    # Strip zHistorical- prefix
    prop_name = re.sub(r"^zHistorical-", "", prop_name).strip()

    # Parse data rows
    reasons = {}
    for r in range(header_row + 1, ws.nrows):
        col0 = str(ws.cell_value(r, 0)).strip()
        col3 = str(ws.cell_value(r, 3)).strip()
        col4 = ws.cell_value(r, 4)

        # Reason rows: col3 has reason text, col4 has count
        if col3 and col3 not in ("Reason", "Category") and col4 != "":
            try:
                cnt = int(float(col4))
            except (ValueError, TypeError):
                cnt = 0
            if cnt > 0:
                reasons[col3.strip()] = reasons.get(col3.strip(), 0) + cnt

    return reasons, prop_name


# ── Step 3: Aggregate data ────────────────────────────────────────────────────
def aggregate(reason_cat_map):
    # overall: {reason: count}
    overall_reasons = collections.defaultdict(int)
    # by prop: {prop_name: {reason: count}}
    by_prop = collections.OrderedDict()

    files = sorted(os.listdir(SOURCE_FOLDER))
    processed = 0
    skipped = 0

    for fname in files:
        if not fname.lower().endswith(".xls"):
            continue
        path = os.path.join(SOURCE_FOLDER, fname)
        reasons, prop_name = parse_xls(path)
        if reasons is None:
            skipped += 1
            continue

        processed += 1
        for reason, cnt in reasons.items():
            overall_reasons[reason] += cnt

        if prop_name not in by_prop:
            by_prop[prop_name] = collections.defaultdict(int)
        for reason, cnt in reasons.items():
            by_prop[prop_name][reason] += cnt

    print(f"Parsed {processed} Former Residents files, skipped {skipped} NTV files.")
    return overall_reasons, by_prop


def map_to_categories(reason_dict, reason_cat_map):
    """Collapse reason->count into category->count."""
    cat_counts = collections.defaultdict(int)
    unmapped = {}
    for reason, cnt in reason_dict.items():
        cat = reason_cat_map.get(reason.lower())
        if cat is None:
            cat = infer_category(reason)
            if cat == FALLBACK_CAT:
                unmapped[reason] = cnt
        cat_counts[cat] += cnt
    return cat_counts, unmapped


# ── Step 4: Style helpers ─────────────────────────────────────────────────────
HDR_FILL  = PatternFill("solid", fgColor="1F6B75")   # teal
ALT_FILL  = PatternFill("solid", fgColor="EEF6F7")   # light teal
TOT_FILL  = PatternFill("solid", fgColor="D9EFF0")   # softer teal
HDR_FONT  = Font(bold=True, color="FFFFFF", size=11)
LBL_FONT  = Font(bold=True, size=10)
VAL_FONT  = Font(size=10)
TOT_FONT  = Font(bold=True, size=10)

THIN = Side(style="thin", color="B0C4C8")
BORDER = Border(top=THIN, bottom=THIN, left=THIN, right=THIN)

def hdr_cell(ws, row, col, value):
    c = ws.cell(row=row, column=col, value=value)
    c.font = HDR_FONT
    c.fill = HDR_FILL
    c.alignment = Alignment(horizontal="center", vertical="center")
    c.border = BORDER
    return c

def lbl_cell(ws, row, col, value, fill=None):
    c = ws.cell(row=row, column=col, value=value)
    c.font = LBL_FONT
    if fill:
        c.fill = fill
    c.alignment = Alignment(vertical="center")
    c.border = BORDER
    return c

def val_cell(ws, row, col, value, fill=None, bold=False):
    c = ws.cell(row=row, column=col, value=value)
    c.font = TOT_FONT if bold else VAL_FONT
    if fill:
        c.fill = fill
    c.alignment = Alignment(horizontal="right", vertical="center")
    c.border = BORDER
    return c

def num_fmt(c):
    c.number_format = "#,##0"
    return c


# ── Step 5: Build Reasons sheet ───────────────────────────────────────────────
def build_reasons_sheet(ws, overall_reasons, reason_cat_map):
    ws.title = "Reasons"

    # --- Section 1: Category summary ---
    hdr_cell(ws, 1, 1, "Category")
    hdr_cell(ws, 1, 2, PERIOD)
    ws.column_dimensions["A"].width = 30
    ws.column_dimensions["B"].width = 16

    cat_counts, unmapped = map_to_categories(overall_reasons, reason_cat_map)
    grand_total = sum(cat_counts.values())

    row = 2
    for i, cat in enumerate(CATEGORIES):
        cnt = cat_counts.get(cat, 0)
        fill = ALT_FILL if i % 2 == 0 else None
        lbl_cell(ws, row, 1, cat, fill)
        num_fmt(val_cell(ws, row, 2, cnt, fill))
        row += 1

    # Total row
    lbl_cell(ws, row, 1, "Grand Total", TOT_FILL)
    num_fmt(val_cell(ws, row, 2, grand_total, TOT_FILL, bold=True))
    row += 2

    # --- Section 2: Detail by reason ---
    hdr_cell(ws, row, 1, "Reason")
    hdr_cell(ws, row, 2, "Category")
    hdr_cell(ws, row, 3, PERIOD)
    ws.column_dimensions["C"].width = 16
    row += 1

    # Sort by category then reason
    sorted_reasons = sorted(overall_reasons.items(), key=lambda x: (
        reason_cat_map.get(x[0].lower(), FALLBACK_CAT), x[0].lower()
    ))

    current_cat = None
    for i, (reason, cnt) in enumerate(sorted_reasons):
        cat = reason_cat_map.get(reason.lower(), FALLBACK_CAT)
        fill = ALT_FILL if i % 2 == 0 else None
        lbl_cell(ws, row, 1, reason, fill)
        val_cell(ws, row, 2, cat, fill)
        num_fmt(val_cell(ws, row, 3, cnt, fill))
        row += 1

    if unmapped:
        print(f"  Warning: {len(unmapped)} reasons were not in the reference mapping "
              f"and defaulted to '{FALLBACK_CAT}'.")


# ── Step 6: Build ReasonsByProp sheet ────────────────────────────────────────
def build_reasons_by_prop_sheet(ws, by_prop, reason_cat_map):
    ws.title = "ReasonsByProp"

    ws.column_dimensions["A"].width = 32
    ws.column_dimensions["B"].width = 16

    # Property selector header
    hdr_cell(ws, 1, 1, "All Properties")
    hdr_cell(ws, 1, 2, PERIOD)

    # One section per property
    start_row = 3
    for prop_name, reason_dict in sorted(by_prop.items()):
        # Property name row
        c = ws.cell(row=start_row, column=1, value=prop_name)
        c.font = Font(bold=True, size=12, color="1F6B75")
        c.alignment = Alignment(vertical="center")
        start_row += 1

        # Category header
        hdr_cell(ws, start_row, 1, "Category")
        hdr_cell(ws, start_row, 2, PERIOD)
        start_row += 1

        cat_counts, _ = map_to_categories(reason_dict, reason_cat_map)
        prop_total = sum(cat_counts.values())

        for i, cat in enumerate(CATEGORIES):
            cnt = cat_counts.get(cat, 0)
            fill = ALT_FILL if i % 2 == 0 else None
            lbl_cell(ws, start_row, 1, cat, fill)
            num_fmt(val_cell(ws, start_row, 2, cnt, fill))
            start_row += 1

        # Property total
        lbl_cell(ws, start_row, 1, "Total", TOT_FILL)
        num_fmt(val_cell(ws, start_row, 2, prop_total, TOT_FILL, bold=True))
        start_row += 2   # gap between properties


# ── Main ──────────────────────────────────────────────────────────────────────
def main():
    print("Building reason -> category map from reference file...")
    reason_cat_map = build_reason_cat_map(REFERENCE_FILE)
    print(f"  Loaded {len(reason_cat_map)} reason mappings.")

    print("Parsing XLS source files...")
    overall_reasons, by_prop = aggregate(reason_cat_map)
    print(f"  Found {len(overall_reasons)} unique reasons across {len(by_prop)} properties.")

    print("Building Excel workbook...")
    wb = openpyxl.Workbook()

    # Reasons sheet (default sheet)
    ws_reasons = wb.active
    build_reasons_sheet(ws_reasons, overall_reasons, reason_cat_map)

    # ReasonsByProp sheet
    ws_rbp = wb.create_sheet()
    build_reasons_by_prop_sheet(ws_rbp, by_prop, reason_cat_map)

    print(f"Saving to: {OUTPUT_FILE}")
    wb.save(OUTPUT_FILE)
    print("Done.")


if __name__ == "__main__":
    main()
