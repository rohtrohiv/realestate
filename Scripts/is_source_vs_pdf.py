"""Reconcile Q1 2026 IS: source xlsx subtotals vs PDF rendered values for all 7 properties."""
import fitz
import re
from openpyxl import load_workbook
from pathlib import Path

Q1 = Path(r"Z:\Investor Reports\Investor Reports\IS - Livcor\Q1 2026 Income Statement Investor Reports")

PROPERTIES = {
    "144650": "Cadia Crossing",
    "152590": "The Slate",
    "173960": "Canopy at Citrus Park",
    "187690": "The Palmer",
    "198060": "The Tessera",
    "206850": "Oceanside Lantana",
    "234530": "Olympus Las Colinas",
}

CHECKS = [
    ("Total Operating Revenue", "TOTAL REVENUES"),
    ("Total Operating Expense", "TOTAL OPERATING EXPENSES"),
    ("Net Operating Income", "NET OPERATING INCOME"),
    ("Net Income", "NET (LOSS) / PROFIT"),
]


def find_source(prop_id: str) -> Path | None:
    for p in Q1.glob(f"incomestatement_{prop_id}_*.xlsx"):
        if "_mod1" not in p.name and not p.name.startswith("~$") and not p.name.startswith("Modified_"):
            return p
    return None


def source_totals(path: Path) -> dict[str, float]:
    wb = load_workbook(path, read_only=True, data_only=True)
    ws = wb.active
    out = {}
    for row in ws.iter_rows(values_only=True):
        if len(row) < 3: continue
        label, amt = row[1], row[2]
        if isinstance(label, str) and amt is not None:
            L = label.strip().upper()
            if L.startswith("TOTAL ") or L.startswith("NET "):
                out[L] = float(amt)
    wb.close()
    return out


_money = re.compile(r"-?\$?[\d,]+(?:\.\d+)?")


def parse_amt(s: str) -> float | None:
    m = _money.search(s.replace(",", "_"))
    if not m: return None
    v = s.strip().replace("$", "").replace(",", "")
    try: return float(v)
    except ValueError: return None


def pdf_values(pdf: Path) -> dict[str, float]:
    doc = fitz.open(pdf)
    lines = []
    for page in doc:
        for l in page.get_text("text").splitlines():
            s = l.strip()
            if s:
                lines.append(s)
    doc.close()
    # Values appear below their label. Walk linearly.
    result = {}
    labels = ["Rental Income", "Other Income", "Total Operating Revenue",
              "General & Administrative", "Payroll & Benefits", "Management Fee",
              "Repair & Maintenance", "Contract Services", "Utility Expense",
              "Insurance & Taxes", "Marketing", "Turnover Expense",
              "Total Operating Expense", "Net Operating Income",
              "Partnership & Other Expenses", "Net Income"]
    for lbl in labels:
        for i, line in enumerate(lines):
            if line.strip() == lbl:
                # next line should be the Current Month value
                if i + 1 < len(lines):
                    v = parse_amt(lines[i + 1])
                    if v is not None:
                        result[lbl] = v
                break
    return result


def reconcile(pid: str, pname: str) -> int:
    src = find_source(pid)
    pdf = Q1 / f"{pname} IS Report.pdf"
    if not src or not pdf.exists():
        print(f"\n### {pname} ({pid})\n**missing**")
        return 1

    src_tot = source_totals(src)
    pdf_vals = pdf_values(pdf)

    print(f"\n### {pname} ({pid})\n")
    print("| PDF line | PDF value | Source row | Source value | Match |")
    print("|---|---:|---|---:|:---:|")
    mismatches = 0
    for pdf_label, src_key in CHECKS:
        pv = pdf_vals.get(pdf_label)
        sv = src_tot.get(src_key)
        if pv is None or sv is None:
            print(f"| {pdf_label} | {pv} | {src_key} | {sv} | ? |")
            mismatches += 1
            continue
        diff = abs(pv - sv)
        ok = "OK" if diff < 1.0 else (f"~ ({diff:.2f})" if diff < 100 else f"FAIL ({diff:.2f})")
        print(f"| {pdf_label} | ${pv:,.0f} | {src_key} | ${sv:,.2f} | {ok} |")
        if diff >= 1.0:
            mismatches += 1
    return mismatches


total_issues = 0
for pid, pname in PROPERTIES.items():
    total_issues += reconcile(pid, pname)

print(f"\n### Summary\nTotal mismatches across all properties: **{total_issues}**")
