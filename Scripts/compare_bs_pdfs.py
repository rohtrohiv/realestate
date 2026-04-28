"""Compare Q4 2025 vs Q1 2026 BS Livcor PDFs for structural parity."""
import fitz
from pathlib import Path

Q4_2025 = Path(r"Z:\Investor Reports\Investor Reports\BS - Livcor\Q4 2025 Balance Sheet Investor Reports")
Q1_2026 = Path(r"Z:\Investor Reports\Investor Reports\BS - Livcor\Q1 2026 Balance Sheet Investor Reports")

PROPERTIES = [
    "Cadia Crossing",
    "Canopy at Citrus Park",
    "Oceanside Lantana",
    "Olympus Las Colinas",
    "The Palmer",
    "The Slate",
    "The Tessera",
]


def fingerprint(pdf_path: Path):
    doc = fitz.open(pdf_path)
    pages = []
    for p in doc:
        rect = p.rect
        text = p.get_text("text")
        lines = [l for l in text.splitlines() if l.strip()]
        pages.append({
            "width": round(rect.width, 1),
            "height": round(rect.height, 1),
            "rotation": p.rotation,
            "line_count": len(lines),
            "first_line": lines[0] if lines else "",
            "last_line": lines[-1] if lines else "",
        })
    doc.close()
    return pages


def compare_one(name: str):
    a = Q4_2025 / f"{name} BS Report.pdf"
    b = Q1_2026 / f"{name} BS Report.pdf"
    if not a.exists():
        return f"[MISSING 2025] {name}"
    if not b.exists():
        return f"[MISSING 2026] {name}"
    fa = fingerprint(a)
    fb = fingerprint(b)
    if len(fa) != len(fb):
        return f"[PAGE COUNT DIFF] {name}: 2025={len(fa)}p, 2026={len(fb)}p"
    diffs = []
    for i, (pa, pb) in enumerate(zip(fa, fb), 1):
        if pa["width"] != pb["width"] or pa["height"] != pb["height"]:
            diffs.append(f"  p{i} size: 2025={pa['width']}x{pa['height']} vs 2026={pb['width']}x{pb['height']}")
        if pa["rotation"] != pb["rotation"]:
            diffs.append(f"  p{i} rotation: 2025={pa['rotation']} vs 2026={pb['rotation']}")
        if abs(pa["line_count"] - pb["line_count"]) > 2:
            diffs.append(f"  p{i} line_count: 2025={pa['line_count']} vs 2026={pb['line_count']}")
    status = "IDENTICAL STRUCTURE" if not diffs else "DIFFERS"
    header = f"[{status}] {name} ({len(fa)}p, {fa[0]['width']}x{fa[0]['height']})"
    return "\n".join([header] + diffs) if diffs else header


print("=" * 70)
print("Q4 2025 vs Q1 2026 BS Livcor PDF structural comparison")
print("=" * 70)
for name in PROPERTIES:
    print(compare_one(name))
    print()

print("2026-only:")
extra_2026 = {p.stem for p in Q1_2026.glob("*.pdf")} - {p.stem for p in Q4_2025.glob("*.pdf")}
for e in sorted(extra_2026):
    print(f"  {e}")
