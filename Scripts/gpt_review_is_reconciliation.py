"""Ask GPT-5 to independently review Q1 2026 IS PDF vs source xlsx tie-out."""
import fitz
import sys
from pathlib import Path
from openpyxl import load_workbook

sys.path.insert(0, r"Z:\app\workflow")
from _common import get_openai_key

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


def find_source(prop_id: str) -> Path | None:
    for p in Q1.glob(f"incomestatement_{prop_id}_*.xlsx"):
        if "_mod1" not in p.name and not p.name.startswith("~$") and not p.name.startswith("Modified_"):
            return p
    return None


def source_totals_text(path: Path) -> str:
    wb = load_workbook(path, read_only=True, data_only=True)
    ws = wb.active
    out = []
    for row in ws.iter_rows(values_only=True):
        if len(row) < 3: continue
        label, amt = row[1], row[2]
        if isinstance(label, str) and amt is not None:
            L = label.strip().upper()
            if L.startswith("TOTAL ") or L.startswith("NET "):
                out.append(f"  {label.strip()}: ${amt:,.2f}")
    wb.close()
    return "\n".join(out)


def pdf_text(path: Path) -> str:
    doc = fitz.open(path)
    out = []
    for page in doc:
        out.append(page.get_text("text"))
    doc.close()
    return "\n".join(out)


payload_parts = []
for pid, pname in PROPERTIES.items():
    src = find_source(pid)
    pdf = Q1 / f"{pname} IS Report.pdf"
    if not src or not pdf.exists():
        continue
    payload_parts.append(
        f"=== {pname} ({pid}) ===\n\n"
        f"SOURCE XLSX subtotals (TOTAL / NET rows):\n{source_totals_text(src)}\n\n"
        f"PDF TEXT ({pdf.name}):\n{pdf_text(pdf)}\n"
    )

payload = "\n\n".join(payload_parts)

SYSTEM = """ROLE: Financial-reporting reviewer for quarterly LivCor investor Income Statements.

TASK: For each of the 7 LivCor properties, verify whether the dollar figures rendered in the PDF
match the subtotals in the source Yardi xlsx.

Key mappings PDF label -> source subtotal:
  Rental Income            <- TOTAL RENTAL INCOME + TOTAL BAD DEBT & COLLECTIONS (combined)
  Other Income             <- TOTAL OTHER INCOME
  Total Operating Revenue  <- TOTAL REVENUES
  General & Administrative <- TOTAL ADMINISTRATIVE
  Payroll & Benefits       <- TOTAL PAYROLL
  Management Fee           <- TOTAL MANAGEMENT FEES
  Repair & Maintenance     <- TOTAL REPAIRS & MAINTENANCE
  Contract Services        <- TOTAL CONTRACT SERVICES
  Utility Expense          <- sum of TOTAL UTILITY - ELECTRIC, GAS, WATER & SEWER
  Insurance & Taxes        <- TOTAL INSURANCE + TOTAL REAL ESTATE TAXES
  Marketing                <- TOTAL MARKETING
  Turnover Expense         <- TOTAL TURNOVER EXPENSES
  Total Operating Expense  <- TOTAL OPERATING EXPENSES
  Net Operating Income     <- NET OPERATING INCOME
  Partnership & Other      <- TOTAL OTHER EXPENSES minus TOTAL DEPRECIATION & AMORTIZATION
  Net Income               <- derived: Total Op Rev - Total Op Exp - Partnership & Other

Allow whole-dollar rounding. PDF values may omit cents.

OUTPUT (concise):

## Reconciliation
Per property: "PROPERTY (id): ALL MATCH" or "MISMATCH: <line>, PDF=$X vs source=$Y"

## Balance check
Per property: Net Income = Total Op Rev - Total Op Exp - Partnership & Other (whole-dollar)? YES or NO.

## Notable observations
Business-level flags only — large quarter swings, negative values, unusual items. Skip reconciliation repeats.

## Verdict
One of:
  [VERDICT: PDFs tie to source — ready for investor distribution]
  [VERDICT: PDFs do NOT tie to source — investigate before distribution]
"""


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
    out = Path(r"c:\Users\Administrator\OneDrive - Olympus Property\Desktop\olympus-django-app\scripts\gpt_is_review_2026_q1.md")
    out.write_text(review, encoding="utf-8")
    print(f"\nSaved: {out}")
