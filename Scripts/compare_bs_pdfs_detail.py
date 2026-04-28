"""Deep-compare one BS PDF pair to see if Q1 2026 is missing content or just page breaks."""
import fitz
from pathlib import Path

Q4_2025 = Path(r"Z:\Investor Reports\Investor Reports\BS - Livcor\Q4 2025 Balance Sheet Investor Reports\Cadia Crossing BS Report.pdf")
Q1_2026 = Path(r"Z:\Investor Reports\Investor Reports\BS - Livcor\Q1 2026 Balance Sheet Investor Reports\Cadia Crossing BS Report.pdf")


def dump(pdf_path: Path, label: str):
    print(f"\n{'='*70}\n{label}: {pdf_path.name}\n{'='*70}")
    doc = fitz.open(pdf_path)
    print(f"pages={len(doc)}")
    for i, page in enumerate(doc, 1):
        print(f"\n--- page {i} ({page.rect.width:.1f} x {page.rect.height:.1f}) ---")
        text = page.get_text("text")
        lines = [l for l in text.splitlines() if l.strip()]
        print(f"({len(lines)} non-blank lines)")
        for l in lines:
            print(f"  {l}")
    doc.close()


dump(Q4_2025, "Q4 2025")
dump(Q1_2026, "Q1 2026")
