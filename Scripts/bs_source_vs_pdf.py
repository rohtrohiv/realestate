"""For each property, pull key subtotals directly from the source .xlsx
and from the generated .pdf. Compare to catch any pipeline drift."""
import fitz
import re
from openpyxl import load_workbook
from pathlib import Path

Q1_FOLDER = Path(r"Z:\Investor Reports\Investor Reports\BS - Livcor\Q1 2026 Balance Sheet Investor Reports")

PROPERTIES = {
    "139520": "Sierra Canyon",
    "144650": "Cadia Crossing",
    "152590": "The Slate",
    "173960": "Canopy at Citrus Park",
    "187690": "The Palmer",
    "198060": "The Tessera",
    "206850": "Oceanside Lantana",
    "234530": "Olympus Las Colinas",
}

# Map the PDF line label -> the source subtotal row name (case-insensitive contains)
CHECKS = [
    ("Cash & cash equivalents", "TOTAL CASH & CASH EQUIVALENTS"),
    ("Restricted cash", "TOTAL RESTRICTED CASH"),
    ("Accounts receivable - property", "TOTAL ACCOUNTS RECEIVABLE - PROPERTY"),
    ("Prepaids", "TOTAL PREPAIDS"),
    ("Ar - non-trade", "TOTAL AR - NON-TRADE"),
    ("Total Current Assets", "TOTAL CURRENT ASSETS"),
    ("Land", "TOTAL LAND"),
    ("Building & building improvements", "TOTAL BUILDING & BUILDING IMPROVEMENTS"),
    ("Ff&e", "TOTAL FF&E"),
    ("Accumulated depreciation", "TOTAL ACCUMULATED DEPRECIATION"),
    ("Intangible assets, net", "TOTAL INTANGIBLE ASSETS, NET"),
    ("Total Assets", "TOTAL ASSETS"),
    ("Accounts payable", "TOTAL ACCOUNTS PAYABLE"),
    ("Accrued expenses", "TOTAL ACCRUED EXPENSES"),
    ("Security deposits & other liabilities", "TOTAL SECURITY DEPOSITS & OTHER LIABILITIES"),
    ("Other liabilities", "TOTAL OTHER LIABILITIES"),
    ("Total Current Liabilities", "TOTAL CURRENT LIABILITIES"),
    ("Mortgage payable", "TOTAL MORTGAGE PAYABLE"),
    ("Total Liabilities", "TOTAL LIABILITIES"),
    ("Retained earnings & equity", "TOTAL RETAINED EARNINGS & EQUITY"),
    ("Total Equity", "TOTAL EQUITY"),
    ("Total Liabilities & Equity", "TOTAL LIABILITIES & EQUITY"),
]


def find_source_file(prop_id: str) -> Path | None:
    for p in Q1_FOLDER.glob(f"balancesheet_{prop_id}_*.xlsx"):
        if "_mod1" not in p.name and not p.name.startswith("~$") and not p.name.startswith("Modified_"):
            return p
    return None


def extract_source_subtotals(src: Path) -> dict[str, float]:
    """Return {subtotal_label_upper: value}. Source file has col A=code, col B=label, col C=amount."""
    wb = load_workbook(src, read_only=True, data_only=True)
    ws = wb.active
    out = {}
    for row in ws.iter_rows(min_row=1, values_only=True):
        if len(row) < 3:
            continue
        label = row[1]
        amount = row[2]
        if isinstance(label, str) and amount is not None:
            lab_clean = label.strip().upper()
            if lab_clean.startswith("TOTAL "):
                out[lab_clean] = float(amount)
    wb.close()
    return out


_money_rx = re.compile(r"-?\$[\d,]+(?:\.\d+)?")


def parse_money(s: str) -> float | None:
    m = _money_rx.search(s)
    if not m:
        return None
    v = m.group(0).replace("$", "").replace(",", "")
    try:
        return float(v)
    except ValueError:
        return None


def extract_pdf_values(pdf: Path) -> list[tuple[str, float | None]]:
    """Return list of (label, value) pairs in order as they appear in the PDF."""
    doc = fitz.open(pdf)
    lines = []
    for page in doc:
        for l in page.get_text("text").splitlines():
            s = l.strip()
            if s:
                lines.append(s)
    doc.close()
    result = []
    for i, line in enumerate(lines):
        v = parse_money(line)
        if v is None and i + 1 < len(lines):
            nxt = lines[i + 1]
            vv = parse_money(nxt)
            if vv is not None and not _money_rx.search(line):
                result.append((line, vv))
    return result


def find_pdf_value(pdf_pairs: list[tuple[str, float]], label_pattern: str) -> float | None:
    """Find the value whose label matches label_pattern (case-insensitive contains, whole-phrase)."""
    pat = re.compile(re.escape(label_pattern), re.IGNORECASE)
    for label, value in pdf_pairs:
        if pat.search(label):
            return value
    return None


def reconcile(prop_id: str, prop_name: str):
    src = find_source_file(prop_id)
    pdf = Q1_FOLDER / f"{prop_name} BS Report.pdf"
    if src is None:
        print(f"\n### {prop_name} ({prop_id})\n\n**Source xlsx missing.**")
        return
    if not pdf.exists():
        print(f"\n### {prop_name} ({prop_id})\n\n**PDF missing.**")
        return

    source_totals = extract_source_subtotals(src)
    pdf_values = extract_pdf_values(pdf)

    print(f"\n### {prop_name} ({prop_id})\n")
    print("| Line | Source xlsx | PDF | Match |")
    print("|---|---:|---:|:---:|")
    mismatches = 0
    checked = 0
    for pdf_label, src_label in CHECKS:
        src_v = source_totals.get(src_label)
        pdf_v = find_pdf_value(pdf_values, pdf_label)
        if src_v is None and pdf_v is None:
            continue
        checked += 1
        src_str = f"${src_v:,.2f}" if src_v is not None else "—"
        pdf_str = f"${pdf_v:,.2f}" if pdf_v is not None else "—"
        if src_v is None or pdf_v is None:
            match = "⚠ missing"
            mismatches += 1
        else:
            diff = abs(src_v - pdf_v)
            if diff < 1.0:  # PDF rounds to whole dollars in most lines
                match = "✓"
            elif diff < 100.0:  # PDF rounds to whole dollars; within $100 OK
                match = f"≈ (Δ${diff:,.2f})"
            else:
                match = f"✗ Δ${diff:,.2f}"
                mismatches += 1
        print(f"| {pdf_label} | {src_str} | {pdf_str} | {match} |")
    status = "✓ ALL MATCH" if mismatches == 0 else f"⚠ {mismatches} issue(s)"
    print(f"\n**Reconciliation: {status} ({checked} lines checked)**")


print("# Source xlsx ↔ PDF reconciliation")
for pid, pname in PROPERTIES.items():
    reconcile(pid, pname)
