"""Regression check: confirm every IS PDF text span is >= 8pt (readable).
Compares Q1 2026 vs Q4 2025 reference to show the fix worked."""
import fitz
from pathlib import Path

Q4 = Path(r"Z:\Investor Reports\Investor Reports\IS - Livcor\Q4 2025 Income Statement Investor Reports")
Q1 = Path(r"Z:\Investor Reports\Investor Reports\IS - Livcor\Q1 2026 Income Statement Investor Reports")

MIN_READABLE_PT = 8.0


def fonts_in_pdf(path: Path) -> list[tuple[str, float]]:
    doc = fitz.open(path)
    spans = []
    for page in doc:
        for block in page.get_text("dict")["blocks"]:
            if "lines" not in block:
                continue
            for line in block["lines"]:
                for span in line["spans"]:
                    spans.append((span.get("font", "?"), round(span.get("size", 0), 2)))
    doc.close()
    return spans


def summary(path: Path):
    if not path.exists():
        return None
    spans = fonts_in_pdf(path)
    if not spans:
        return {"min": 0, "max": 0, "n_spans": 0, "pages": 0}
    sizes = [s for _, s in spans]
    doc = fitz.open(path); pages = len(doc); doc.close()
    return {
        "min": min(sizes),
        "max": max(sizes),
        "n_spans": len(spans),
        "pages": pages,
        "unique_sizes": sorted(set(sizes)),
    }


PROPS = [
    "Cadia Crossing", "Canopy at Citrus Park", "Oceanside Lantana",
    "Olympus Las Colinas", "The Palmer", "The Slate", "The Tessera",
]

print(f"{'Property':<25} {'Q4 2025 min→max pt':<22} {'Q1 2026 min→max pt':<22} {'Q4 pages':<10} {'Q1 pages':<10} {'Verdict'}")
print("-" * 115)
any_regression = False
for p in PROPS:
    q4 = summary(Q4 / f"{p} IS Report.pdf")
    q1 = summary(Q1 / f"{p} IS Report.pdf")
    q4_str = f"{q4['min']}→{q4['max']}" if q4 else "missing"
    q1_str = f"{q1['min']}→{q1['max']}" if q1 else "missing"
    q4_pages = q4['pages'] if q4 else '-'
    q1_pages = q1['pages'] if q1 else '-'
    if q1 is None:
        verdict = "FAIL (PDF missing)"
        any_regression = True
    elif q1["min"] < MIN_READABLE_PT:
        verdict = f"FAIL (min {q1['min']}pt < {MIN_READABLE_PT}pt)"
        any_regression = True
    else:
        verdict = "OK"
    print(f"{p:<25} {q4_str:<22} {q1_str:<22} {q4_pages!s:<10} {q1_pages!s:<10} {verdict}")

print()
if any_regression:
    print("!!! REGRESSION: at least one PDF has font below readable threshold. !!!")
else:
    print(f"All 7 Q1 2026 IS PDFs have readable fonts (>= {MIN_READABLE_PT}pt). Ready for review.")

print("\n--- Q1 2026 unique font sizes per property ---")
for p in PROPS:
    q1 = summary(Q1 / f"{p} IS Report.pdf")
    if q1:
        print(f"  {p:<25}  sizes={q1['unique_sizes']}, pages={q1['pages']}, spans={q1['n_spans']}")
