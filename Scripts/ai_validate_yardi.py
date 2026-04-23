"""Ask Claude + GPT to independently validate the Yardi transformation
output. Writes their verdicts to the Approved item's notes/ folder.
"""
from __future__ import annotations

import os
import sys
from pathlib import Path

sys.path.insert(0, r"c:\Users\Administrator\OneDrive - Olympus Property\Desktop\olympus-django-app")
os.environ.setdefault("DJANGO_SETTINGS_MODULE", "olympusproperty.settings")
import django  # noqa: E402
django.setup()

from django.conf import settings  # noqa: E402

APPROVED = Path(r"Z:\app\Approved\Done\yardi-asset-file-standardization-pipeline")
REPORT_PATH = APPROVED / "notes" / "validation_report.md"
COMMAND_PATH = Path(settings.BASE_DIR) / "dashboard" / "management" / "commands" / "transform_yardi_assets.py"


def build_prompt():
    report = REPORT_PATH.read_text(encoding="utf-8")
    command = COMMAND_PATH.read_text(encoding="utf-8")
    # Dynamically count output files so the prompt doesn't go stale
    output_count = len(list(Path(r"Z:\Assets for Yardi\Output").glob("Asset Search_*.xls")))
    # Read a snippet of one actual output file to give the reviewer real data
    import xlrd
    wb = xlrd.open_workbook(r"Z:\Assets for Yardi\Output\Asset Search_Olympus Midtown.xls")
    sh = wb.sheets()[0]
    sample_rows = []
    sample_rows.append(" | ".join(str(sh.cell(0, c).value) for c in range(sh.ncols)))
    for r in range(1, min(6, sh.nrows)):
        sample_rows.append(" | ".join(str(sh.cell(r, c).value) for c in range(sh.ncols)))
    sample = "\n".join(sample_rows)

    return f"""You are validating a one-shot data-transformation pipeline before the
output is delivered to a manager for Yardi ingest. The pipeline transforms
42 legacy RealPage OneSite `.xls` asset-list files into a 10-column
standardized format for Yardi.

**What changed from spec interpretation:** column H "Property Code" must
be the **current Yardi OnsiteID** (6-digit PMS # from
`RevenueManagementPropertyInfo.xlsm`), not the filename's legacy RealPage
OnesiteId and not Olympus's internal property_code. The lookup chain is
filename onesite_id → ManagementFeeCollected → internal property_code →
RMPI.xlsm → Yardi OnsiteID.

**What's being delivered:** {output_count} output files (2 source files were empty —
report headers only, no data rows — and were skipped; Tacara at Westover Hills
IS INCLUDED per user's confirmation). Trust the numbers in the validation
report below over any expectation from prior runs.

**Your job:** read the validation report below and the command source,
decide whether the {output_count} produced output files are correct for delivery,
and flag any risk or gap. Be specific: cite filenames or row numbers
when you flag something.

Respond in this exact shape:

```
VERDICT: [APPROVE | REVISE | REJECT]

SUMMARY: <one paragraph>

CONCERNS (if any):
- <concern 1>
- <concern 2>
```

---

# Validation report

{report}

---

# Sample row from one output (Asset Search_Olympus Midtown.xls)

Header + first 5 data rows (pipe-separated):
{sample}

---

# Command source (dashboard/management/commands/transform_yardi_assets.py)

```python
{command}
```
"""


def call_claude(prompt: str) -> str:
    import anthropic
    client = anthropic.Anthropic(api_key=settings.ANTHROPIC_API_KEY)
    resp = client.messages.create(
        model="claude-opus-4-7",
        max_tokens=2000,
        messages=[{"role": "user", "content": prompt}],
    )
    return "".join(b.text for b in resp.content if getattr(b, "type", None) == "text")


def call_gpt(prompt: str) -> str:
    from openai import OpenAI
    api_key = getattr(settings, "OPENAI_API_KEY", None) or os.environ.get("OPENAI_API_KEY")
    if not api_key:
        return "SKIP: OPENAI_API_KEY not configured"
    client = OpenAI(api_key=api_key)
    resp = client.chat.completions.create(
        model="gpt-5",
        messages=[{"role": "user", "content": prompt}],
    )
    return resp.choices[0].message.content


def main():
    prompt = build_prompt()
    print(f"Prompt size: {len(prompt):,} chars")

    print("\n=== CLAUDE ===")
    claude_out = call_claude(prompt)
    (APPROVED / "notes" / "ai_validation_claude.md").write_text(claude_out, encoding="utf-8")
    print(claude_out[:500])

    print("\n=== GPT-5 ===")
    gpt_out = call_gpt(prompt)
    (APPROVED / "notes" / "ai_validation_gpt.md").write_text(gpt_out, encoding="utf-8")
    print(gpt_out[:500])


if __name__ == "__main__":
    main()
