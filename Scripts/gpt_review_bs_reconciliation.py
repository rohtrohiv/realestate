"""Ask GPT-5 to review whether source xlsx subtotals match PDF values for all 8 BS Livcor properties.
Feeds the reviewer (1) the raw source subtotals per property and (2) the text extracted from each PDF,
then asks for a tie-out + anomaly assessment."""
import fitz
import json
import sys
from pathlib import Path
from openpyxl import load_workbook

sys.path.insert(0, r"Z:\app\workflow")
from _common import get_openai_key

Q1 = Path(r"Z:\Investor Reports\Investor Reports\BS - Livcor\Q1 2026 Balance Sheet Investor Reports")
Q4_REF = Path(r"Z:\Investor Reports\Investor Reports\BS - Livcor\Q4 2025 Balance Sheet Investor Reports")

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


def find_source(prop_id: str) -> Path | None:
    for p in Q1.glob(f"balancesheet_{prop_id}_*.xlsx"):
        if "_mod1" not in p.name and not p.name.startswith("~$") and not p.name.startswith("Modified_"):
            return p
    return None


def source_subtotals(path: Path) -> dict[str, float]:
    wb = load_workbook(path, read_only=True, data_only=True)
    ws = wb.active
    out = {}
    for row in ws.iter_rows(values_only=True):
        if len(row) < 3: continue
        label, amt = row[1], row[2]
        if isinstance(label, str) and amt is not None and "TOTAL" in label.upper():
            out[label.strip()] = float(amt)
    wb.close()
    return out


def pdf_text(path: Path) -> str:
    doc = fitz.open(path)
    out = []
    for i, page in enumerate(doc, 1):
        out.append(f"--- PAGE {i} ---")
        out.append(page.get_text("text"))
    doc.close()
    return "\n".join(out)


payload_parts = []
for pid, pname in PROPERTIES.items():
    src = find_source(pid)
    pdf_p = Q1 / f"{pname} BS Report.pdf"
    if src is None or not pdf_p.exists():
        continue
    subs = source_subtotals(src)
    subs_pretty = "\n".join(f"  {lab}: ${val:,.2f}" for lab, val in subs.items())
    txt = pdf_text(pdf_p)
    payload_parts.append(
        f"=== {pname} ({pid}) ===\n\n"
        f"SOURCE XLSX SUBTOTALS (from {src.name}):\n{subs_pretty}\n\n"
        f"PDF TEXT ({pdf_p.name}):\n{txt}\n"
    )

payload = "\n\n".join(payload_parts)

SYSTEM = """ROLE: Financial-reporting reviewer

TASK:
For each of the 8 LivCor properties, verify whether the dollar figures shown in the PDF
match the subtotals present in the source Yardi xlsx export.

Allow for:
- Whole-dollar rounding in PDF (source is two-decimal; PDF may round to nearest dollar)
- The PDF may omit categories whose balance is $0 (e.g., Intangible Assets if blank)
- The PDF collapses some categories into display groups — the key checks are:
    * Cash & cash equivalents ↔ TOTAL CASH & CASH EQUIVALENTS
    * Restricted cash ↔ TOTAL RESTRICTED CASH
    * Accounts receivable - property ↔ TOTAL ACCOUNTS RECEIVABLE - PROPERTY
    * Prepaids ↔ TOTAL PREPAIDS
    * AR - non-trade ↔ TOTAL AR - NON-TRADE
    * Total Current Assets ↔ TOTAL CURRENT ASSETS
    * Land ↔ TOTAL LAND
    * Building & building improvements ↔ TOTAL BUILDING & BUILDING IMPROVEMENTS
    * FF&E ↔ TOTAL FF&E
    * Accumulated depreciation ↔ TOTAL ACCUMULATED DEPRECIATION
    * Intangible assets, net ↔ TOTAL INTANGIBLE ASSETS, NET
    * Total Assets ↔ TOTAL ASSETS
    * Accounts payable ↔ TOTAL ACCOUNTS PAYABLE
    * Accrued expenses ↔ TOTAL ACCRUED EXPENSES
    * Security deposits & other liabilities ↔ TOTAL SECURITY DEPOSITS & OTHER LIABILITIES
    * Other liabilities ↔ TOTAL OTHER LIABILITIES
    * Mortgage payable ↔ TOTAL MORTGAGE PAYABLE
    * Total Liabilities ↔ TOTAL LIABILITIES
    * Retained earnings & equity ↔ TOTAL RETAINED EARNINGS & EQUITY
    * Total Liabilities & Equity ↔ TOTAL LIABILITIES & EQUITY

Also confirm: Total Assets = Total Liabilities & Equity (balance-sheet identity).

OUTPUT FORMAT (exactly):

## Reconciliation results

For each of the 8 properties, state:
  PROPERTY (id): ALL MATCH  /  MISMATCH: <specific line, source value, PDF value>

## Balance check

For each property, state whether Total Assets == Total Liabilities & Equity (tie-out).

## Notable observations

List anything a reviewer should flag for accounting — e.g., large quarter-over-quarter
swings, retained-earnings reversals, unlevered properties, suspicious negatives. Do NOT
repeat reconciliation results; just business-level flags.

## Verdict

One of:
  [VERDICT: PDFs tie to source — ready for investor distribution]
  [VERDICT: PDFs do NOT tie to source — investigate before distribution]

Be concise. Do not pad."""


def call_gpt(system: str, user: str) -> str:
    from openai import OpenAI
    client = OpenAI(api_key=get_openai_key())
    resp = client.chat.completions.create(
        model="gpt-5",
        messages=[
            {"role": "system", "content": system},
            {"role": "user", "content": user},
        ],
    )
    return resp.choices[0].message.content


if __name__ == "__main__":
    print(f"Payload size: {len(payload):,} chars")
    print("Calling GPT-5...")
    review = call_gpt(SYSTEM, payload)
    print("\n" + "=" * 70 + "\nGPT-5 REVIEW\n" + "=" * 70 + "\n")
    print(review)
    out = Path(r"c:\Users\Administrator\OneDrive - Olympus Property\Desktop\olympus-django-app\scripts\gpt_bs_review_2026_q1.md")
    out.write_text(review, encoding="utf-8")
    print(f"\nSaved: {out}")
