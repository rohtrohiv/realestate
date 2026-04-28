"""Extract key BS line items from each Q4 2025 and Q1 2026 PDF and emit markdown tables."""
import fitz
import re
from pathlib import Path

Q4 = Path(r"Z:\Investor Reports\Investor Reports\BS - Livcor\Q4 2025 Balance Sheet Investor Reports")
Q1 = Path(r"Z:\Investor Reports\Investor Reports\BS - Livcor\Q1 2026 Balance Sheet Investor Reports")

PROPERTIES = [
    "Cadia Crossing",
    "Canopy at Citrus Park",
    "Oceanside Lantana",
    "Olympus Las Colinas",
    "The Palmer",
    "The Slate",
    "The Tessera",
]

LINE_PATTERNS = [
    ("Cash & cash equivalents", r"Cash & cash equivalents"),
    ("Restricted cash", r"Restricted cash"),
    ("AR - property", r"Accounts receivable - property"),
    ("Prepaids", r"Prepaids$"),
    ("Total Current Assets", r"Total Current Assets"),
    ("Land", r"Land$"),
    ("Building & improvements", r"Building & building improvements"),
    ("Total Assets", r"Total Assets$"),
    ("Accounts payable", r"Accounts payable"),
    ("Mortgage payable", r"Mortgage payable"),
    ("Total Liabilities", r"Total Liabilities$"),
    ("Retained Earnings", r"Retained earnings & equity"),
    ("Total Liab & Equity", r"Total Liabilities & Equity"),
]


def extract_lines(pdf_path: Path):
    """Return list of non-blank lines across all pages."""
    if not pdf_path.exists():
        return None
    doc = fitz.open(pdf_path)
    lines = []
    for page in doc:
        for line in page.get_text("text").splitlines():
            s = line.strip()
            if s:
                lines.append(s)
    doc.close()
    return lines


def find_value_after(lines, pattern):
    """Given a list of lines, find the one matching pattern (case-insensitive) and return the next line (which holds the $ amount)."""
    rx = re.compile(pattern, re.IGNORECASE)
    for i, line in enumerate(lines):
        if rx.search(line):
            if i + 1 < len(lines):
                return lines[i + 1].strip()
    return "—"


def compare_one(name: str):
    q4 = extract_lines(Q4 / f"{name} BS Report.pdf")
    q1 = extract_lines(Q1 / f"{name} BS Report.pdf")
    if q4 is None or q1 is None:
        print(f"\n### {name}\n\n(missing PDF: Q4 2025={q4 is not None}, Q1 2026={q1 is not None})")
        return
    print(f"\n### {name}\n")
    print("| Line | Q4 2025 | Q1 2026 |")
    print("|---|---|---|")
    for label, pat in LINE_PATTERNS:
        v4 = find_value_after(q4, pat)
        v1 = find_value_after(q1, pat)
        print(f"| {label} | {v4} | **{v1}** |")


for p in PROPERTIES:
    compare_one(p)

print("\n### Sierra Canyon *(new this quarter — no Q4 2025 reference)*\n")
q1 = extract_lines(Q1 / "Sierra Canyon BS Report.pdf")
if q1 is None:
    print("(PDF missing)")
else:
    print("| Line | Q1 2026 |")
    print("|---|---|")
    for label, pat in LINE_PATTERNS:
        v1 = find_value_after(q1, pat)
        print(f"| {label} | **{v1}** |")
