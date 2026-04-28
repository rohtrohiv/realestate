"""Create an Outlook DRAFT (not sent) in Theresa's mailbox with the Q1 2026 LivCor IS summary
and 7 PDF attachments. Theresa reviews/edits and sends herself."""
import os
import sys
import base64
import django
import urllib.parse

sys.path.insert(0, r"c:\Users\Administrator\OneDrive - Olympus Property\Desktop\olympus-django-app")
os.environ.setdefault("DJANGO_SETTINGS_MODULE", "olympusproperty.settings")
django.setup()

from dashboard.graph_api import _graph_post

PDF_FOLDER = r"Z:\Investor Reports\Investor Reports\IS - Livcor\Q1 2026 Income Statement Investor Reports"
PDFS = [
    "Cadia Crossing IS Report.pdf",
    "Canopy at Citrus Park IS Report.pdf",
    "Oceanside Lantana IS Report.pdf",
    "Olympus Las Colinas IS Report.pdf",
    "The Palmer IS Report.pdf",
    "The Slate IS Report.pdf",
    "The Tessera IS Report.pdf",
]

USER_EMAIL = "Theresa.Morgan@olympusproperty.com"
SUBJECT = "Q1 2026 LivCor Income Statement Reports"

# (label, Q4 2025 value, Q1 2026 value, note)
CADIA = [
    ("Rental Income", 1255580, 1287972, ""),
    ("Other Income", 240590, 249805, ""),
    ("Total Operating Revenue", 1496170, 1537777, ""),
    ("General & Administrative", 29643, 29225, ""),
    ("Payroll & Benefits", 149339, 104611, "-30%"),
    ("Management Fee", 46446, 39533, ""),
    ("Repair & Maintenance", 25002, 16386, ""),
    ("Contract Services", 26832, 21461, ""),
    ("Utility Expense", 140498, 130030, ""),
    ("Insurance & Taxes", 140782, 145681, ""),
    ("Marketing", 17587, 21653, ""),
    ("Turnover Expense", 22708, 4289, "-81%"),
    ("Total Operating Expense", 598836, 512870, "-14%"),
    ("Net Operating Income", 897334, 1024907, "+14%"),
    ("Partnership & Other Expenses", 414480, 1005558, "+$591K"),
    ("Net Income", 482853, 19349, "-96%"),
]
CANOPY = [
    ("Rental Income", 1743584, 1778228, ""),
    ("Other Income", 225314, 197265, ""),
    ("Total Operating Revenue", 1968898, 1975493, ""),
    ("General & Administrative", 28288, 50318, "+78%"),
    ("Payroll & Benefits", 164908, 151079, ""),
    ("Management Fee", 59548, 54469, ""),
    ("Repair & Maintenance", 16571, 18057, ""),
    ("Contract Services", 32978, 26922, ""),
    ("Utility Expense", 104769, 98154, ""),
    ("Insurance & Taxes", 458691, 381684, ""),
    ("Marketing", 29116, 24899, ""),
    ("Turnover Expense", 32243, 25754, ""),
    ("Total Operating Expense", 927112, 831336, ""),
    ("Net Operating Income", 1041786, 1144157, "+10%"),
    ("Partnership & Other Expenses", 425208, 388647, ""),
    ("Net Income", 616578, 755510, "+23%"),
]
OCEAN = [
    ("Rental Income", 2222382, 2217644, ""),
    ("Other Income", 304147, 292023, ""),
    ("Total Operating Revenue", 2526529, 2509667, ""),
    ("General & Administrative", 35924, 38699, ""),
    ("Payroll & Benefits", 213838, 158906, "-26%"),
    ("Management Fee", 47759, 47853, ""),
    ("Repair & Maintenance", 27376, 15580, ""),
    ("Contract Services", 84073, 87529, ""),
    ("Utility Expense", 102194, 110632, ""),
    ("Insurance & Taxes", 515591, 518116, ""),
    ("Marketing", 22546, 16899, ""),
    ("Turnover Expense", 24620, 13674, ""),
    ("Total Operating Expense", 1073922, 1007887, ""),
    ("Net Operating Income", 1452607, 1501780, ""),
    ("Partnership & Other Expenses", 860897, 780201, ""),
    ("Net Income", 591710, 721579, "+22%"),
]
OLYMPUS = [
    ("Rental Income", 1789421, 1768073, ""),
    ("Other Income", 237259, 232237, ""),
    ("Total Operating Revenue", 2026680, 2000310, ""),
    ("General & Administrative", 55580, 58803, ""),
    ("Payroll & Benefits", 196299, 195087, ""),
    ("Management Fee", 58978, 58175, ""),
    ("Repair & Maintenance", 37516, 21116, "-44%"),
    ("Contract Services", 42417, 43542, ""),
    ("Utility Expense", 118805, 116903, ""),
    ("Insurance & Taxes", 541883, 574811, ""),
    ("Marketing", 27557, 21282, ""),
    ("Turnover Expense", 30458, 22520, ""),
    ("Total Operating Expense", 1109493, 1112240, ""),
    ("Net Operating Income", 917187, 888071, ""),
    ("Partnership & Other Expenses", 342246, 351445, ""),
    ("Net Income", 574941, 536626, ""),
]
PALMER = [
    ("Rental Income", 1294526, 1281116, ""),
    ("Other Income", 180061, 159857, ""),
    ("Total Operating Revenue", 1474587, 1440973, ""),
    ("General & Administrative", 33465, 42879, ""),
    ("Payroll & Benefits", 142373, 122466, ""),
    ("Management Fee", 24126, 18378, ""),
    ("Repair & Maintenance", 16713, 20378, ""),
    ("Contract Services", 61075, 6130, "-90%"),
    ("Utility Expense", 81486, 91147, ""),
    ("Insurance & Taxes", 114721, 303993, "+165%"),
    ("Marketing", 31401, 29010, ""),
    ("Turnover Expense", 36830, 28842, ""),
    ("Total Operating Expense", 542188, 663223, "+22%"),
    ("Net Operating Income", 932399, 777750, "-17%"),
    ("Partnership & Other Expenses", 649223, 571885, ""),
    ("Net Income", 283176, 205866, "-27%"),
]
SLATE = [
    ("Rental Income", 1208968, 1188534, ""),
    ("Other Income", 169249, 151271, ""),
    ("Total Operating Revenue", 1378217, 1339805, ""),
    ("General & Administrative", 22093, 25791, ""),
    ("Payroll & Benefits", 149814, 118257, "-21%"),
    ("Management Fee", 43402, 32103, ""),
    ("Repair & Maintenance", 26029, 15918, ""),
    ("Contract Services", 33121, 23565, ""),
    ("Utility Expense", 115436, 93203, ""),
    ("Insurance & Taxes", 254778, 246069, ""),
    ("Marketing", 26841, 25531, ""),
    ("Turnover Expense", 29082, 29015, ""),
    ("Total Operating Expense", 700595, 609452, "-13%"),
    ("Net Operating Income", 677622, 730353, "+8%"),
    ("Partnership & Other Expenses", 274991, 268591, ""),
    ("Net Income", 402631, 461762, "+15%"),
]
TESSERA = [
    ("Rental Income", 975221, 1007924, ""),
    ("Other Income", 178070, 176793, ""),
    ("Total Operating Revenue", 1153291, 1184717, ""),
    ("General & Administrative", 25830, 23719, ""),
    ("Payroll & Benefits", 135563, 134890, ""),
    ("Management Fee", 34592, 25851, ""),
    ("Repair & Maintenance", 25704, 21351, ""),
    ("Contract Services", 26490, 36854, ""),
    ("Utility Expense", 80731, 73116, ""),
    ("Insurance & Taxes", 138422, 136306, ""),
    ("Marketing", 25146, 21999, ""),
    ("Turnover Expense", 19578, 11133, ""),
    ("Total Operating Expense", 512055, 485219, ""),
    ("Net Operating Income", 641236, 699498, ""),
    ("Partnership & Other Expenses", 637562, 542117, ""),
    ("Net Income", 3674, 157381, "large rebound"),
]


STYLE = 'style="border-collapse:collapse; font-size:10pt; margin:8px 0;"'
TD = 'style="border:1px solid #ccc; padding:4px 8px;"'
THS = 'style="border:1px solid #ccc; padding:4px 8px; background:#f3f3f3; text-align:left;"'
TDR = 'style="border:1px solid #ccc; padding:4px 8px; text-align:right;"'


def fmt(n):
    return f"${n:,.0f}" if n is not None else "—"


def table(rows):
    head = f'<tr><th {THS}>Line</th><th {THS}>Q4 2025</th><th {THS}>Q1 2026</th><th {THS}>Note</th></tr>'
    body = []
    for r in rows:
        lbl, q4, q1, note = r
        # Bold the totals/NOI/NI
        bold_lbl = f'<b>{lbl}</b>' if lbl in ("Total Operating Revenue", "Total Operating Expense",
                                               "Net Operating Income", "Net Income") else lbl
        body.append(f'<tr><td {TD}>{bold_lbl}</td><td {TDR}>{fmt(q4)}</td><td {TDR}><b>{fmt(q1)}</b></td><td {TD}>{note}</td></tr>')
    return f'<table {STYLE}>{head}{"".join(body)}</table>'


BODY_HTML = f"""
<html><body style="font-family: Calibri, sans-serif; font-size: 11pt; color: #222;">

<p>Attached are the Q1 2026 LivCor Income Statement reports for all 7 properties.</p>

<h3>Summary</h3>
<ul>
  <li>All 7 PDFs produced for period 01/2026 - 03/2026 from Yardi tree <code>YSI Standard Income Statement (ysi_is)</code>.</li>
  <li><b>All figures in the PDFs tie to source xlsx</b> — verified by an independent GPT-5 review. Verdict: <i>"PDFs tie to source — ready for investor distribution."</i></li>
  <li><b>Readable at 100% zoom — no manual enlargement needed at the print shop.</b> Q4 2025 PDFs had 2pt font (required ~500% manual zoom); Q1 2026 PDFs are at ~10pt font. Scaling fix: <code>convertIS_To_PDF.py</code> now unconstrained height (<code>FitToPagesTall=99</code>), 0.5" margins, and physical truncation of phantom rows via <code>SpecialCells(xlCellTypeLastCell)</code>.</li>
  <li>Scope: 7 properties (Sierra Canyon 139520 was removed from scope).</li>
</ul>

<h3 style="color:#b45f06;">Items worth an accounting sanity-check before print-shop dispatch</h3>
<ol>
  <li><b>Cadia Crossing</b> — Net Income $482K → $19K (<b>-96%</b>) because Partnership &amp; Other jumped $414K → $1.0M (the same refinance/distribution that shows on the BS side).</li>
  <li><b>The Palmer</b> — Insurance &amp; Taxes jumped $114K → $304K (<b>+165%</b>); Contract Services dropped $61K → $6K (<b>-90%</b>). Net Income -27%.</li>
  <li><b>Canopy at Citrus Park</b> — G&amp;A jumped $28K → $50K (<b>+78%</b>). Operating expenses otherwise steady.</li>
  <li><b>The Tessera</b> — Net Income rebounded $4K → $157K (Q4 was nearly break-even).</li>
</ol>

<h3>Clean (no material anomalies)</h3>
<p>Oceanside Lantana, Olympus Las Colinas, The Slate.</p>

<h3>Q4 2025 → Q1 2026 comparison (all 7 properties)</h3>

<h4>Cadia Crossing <span style="color:#b45f06;">⚠</span></h4>
{table(CADIA)}

<h4>Canopy at Citrus Park <span style="color:#b45f06;">⚠</span></h4>
{table(CANOPY)}

<h4>Oceanside Lantana</h4>
{table(OCEAN)}

<h4>Olympus Las Colinas</h4>
{table(OLYMPUS)}

<h4>The Palmer <span style="color:#b45f06;">⚠</span></h4>
{table(PALMER)}

<h4>The Slate</h4>
{table(SLATE)}

<h4>The Tessera</h4>
{table(TESSERA)}

<p style="color:#666; font-size:9pt; margin-top:24px;">Pipeline: <code>livcor_bs_1..6_formatting.py → IS_font_proxima.py → convertIS_To_PDF.py</code> (patched 2026-04-24 per research item <code>livcor-is-pdf-scaling-fix</code>). Attached: 7 PDFs.</p>

</body></html>
"""


attachments = []
for f in PDFS:
    path = os.path.join(PDF_FOLDER, f)
    with open(path, "rb") as fp:
        b64 = base64.b64encode(fp.read()).decode("ascii")
    attachments.append({
        "@odata.type": "#microsoft.graph.fileAttachment",
        "name": f,
        "contentType": "application/pdf",
        "contentBytes": b64,
    })

message = {
    "subject": SUBJECT,
    "body": {"contentType": "HTML", "content": BODY_HTML},
    "attachments": attachments,
}

print(f"Creating DRAFT in {USER_EMAIL}'s mailbox")
print(f"Subject: {SUBJECT}")
print(f"Body length: {len(BODY_HTML):,} chars, {len(attachments)} attachments")

result = _graph_post(f"/users/{urllib.parse.quote(USER_EMAIL)}/messages", message)
draft_id = result.get("id")
web_link = result.get("webLink")

print(f"\nDraft created.")
print(f"  ID: {draft_id}")
print(f"  Web link: {web_link}")
