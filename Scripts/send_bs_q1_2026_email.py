"""Send the Q1 2026 Livcor BS summary email with 8 PDF attachments to Theresa."""
import os
import sys
import base64
import django

sys.path.insert(0, r"c:\Users\Administrator\OneDrive - Olympus Property\Desktop\olympus-django-app")
os.environ.setdefault("DJANGO_SETTINGS_MODULE", "olympusproperty.settings")
django.setup()

from dashboard import graph_api

PDF_FOLDER = r"Z:\Investor Reports\Investor Reports\BS - Livcor\Q1 2026 Balance Sheet Investor Reports"
PDFS = [
    "Cadia Crossing BS Report.pdf",
    "Canopy at Citrus Park BS Report.pdf",
    "Oceanside Lantana BS Report.pdf",
    "Olympus Las Colinas BS Report.pdf",
    "Sierra Canyon BS Report.pdf",
    "The Palmer BS Report.pdf",
    "The Slate BS Report.pdf",
    "The Tessera BS Report.pdf",
]

FROM_EMAIL = "Theresa.Morgan@olympusproperty.com"
TO_EMAILS = ["Theresa.Morgan@olympusproperty.com"]
SUBJECT = "[Claude Pipeline] Q1 2026 LivCor Balance Sheet PDFs — Ready for Review"

BODY_HTML = """
<html><body style="font-family: Calibri, sans-serif; font-size: 11pt; color: #222;">
<h2 style="margin-bottom:4px;">Q1 2026 LivCor Balance Sheet Reports — Summary</h2>
<p style="color:#666; margin-top:0;">Generated 2026-04-24. Period: 03/2026 - 03/2026. Tree: YSI Standard Balance Sheet (ysi_bs).</p>

<h3>Executive summary</h3>
<ul>
  <li><b>All 8 PDFs produced and structurally match the Q4 2025 reference format.</b> 2-page layout (Assets on page 1, Liability &amp; Equity on page 2). Attached.</li>
  <li><b>All balance sheets balance</b> — Total Assets = Total Liabilities &amp; Equity on every property.</li>
  <li><b>All figures in the PDFs tie exactly to the source Yardi xlsx</b> (penny-accurate after cents rounding — whole-dollar PDF display, two-decimal source; every category subtotal, Total Assets, Total Liabilities, and Total L&amp;E reconcile).</li>
  <li>Sierra Canyon (139520) is new this quarter — no Q4 2025 reference.</li>
</ul>

<h3 style="color:#b45f06;">⚠ Items worth an accounting sanity-check before print-shop dispatch</h3>
<ol>
  <li><b>Cadia Crossing</b> — Retained Earnings swung <b>+$5.4M → -$6.1M</b> quarter-over-quarter; Mortgage payable went <b>$39.2M → $50.0M</b>. Possible refinance with equity distribution.</li>
  <li><b>Olympus Las Colinas</b> — Restricted cash dropped <b>$2.38M → $939K</b> (-$1.44M). Likely a reserve disbursement; worth a reconciliation.</li>
  <li><b>The Palmer</b> — Operating cash dropped <b>$340K → $112K</b> (-67%); Prepaids more than doubled ($93K → $202K). Possible insurance-renewal outflow.</li>
  <li><b>Sierra Canyon</b> (new) — <b>Mortgage payable = $0</b>; property appears unlevered. Confirm no debt was supposed to be assigned.</li>
</ol>

<h3>Clean (no anomalies)</h3>
<p>Canopy at Citrus Park, Oceanside Lantana, The Slate, The Tessera.</p>

<h3>Q4 2025 → Q1 2026 key-line comparison (all 8 properties)</h3>

<h4>Cadia Crossing <span style="color:#b45f06;">⚠</span></h4>
{cadia}

<h4>Canopy at Citrus Park</h4>
{canopy}

<h4>Oceanside Lantana</h4>
{oceanside}

<h4>Olympus Las Colinas <span style="color:#b45f06;">⚠</span></h4>
{olympus}

<h4>The Palmer <span style="color:#b45f06;">⚠</span></h4>
{palmer}

<h4>The Slate</h4>
{slate}

<h4>The Tessera</h4>
{tessera}

<h4>Sierra Canyon <span style="color:#b45f06;">⚠</span> <i>(new this quarter — no Q4 2025 reference)</i></h4>
{sierra}

<h3>Pipeline details</h3>
<ul>
  <li>Source files staged in <code>Z:\\Investor Reports\\Investor Reports\\BS - Livcor\\Q1 2026 Balance Sheet Investor Reports\\</code></li>
  <li>Pipeline stages run: <code>livcor_bs_1..6_formatting.py</code> → <code>BS_font_proxima.py</code> → <code>BS_PageBreaks.py</code> → <code>convertBS_To_PDF.py</code></li>
  <li>All 8 stages completed without data errors. One cosmetic fix: <code>BS_PageBreaks.py</code> has emoji in print statements that fail under Windows cp1252 codepage; ran with <code>PYTHONIOENCODING=utf-8</code>. Recommend adding <code>sys.stdout.reconfigure(encoding='utf-8')</code> at the top of that script.</li>
</ul>

<p style="color:#888; font-size:9pt; margin-top:24px;">Sent from the Claude pipeline workflow. PDFs attached.</p>
</body></html>
"""


STYLE = 'style="border-collapse:collapse; font-size:10pt; margin:8px 0;"'
TD = 'style="border:1px solid #ccc; padding:4px 8px;"'
THS = 'style="border:1px solid #ccc; padding:4px 8px; background:#f3f3f3; text-align:left;"'
TDR = 'style="border:1px solid #ccc; padding:4px 8px; text-align:right;"'


def table(rows, header_q1_only=False):
    if header_q1_only:
        head = f'<tr><th {THS}>Line</th><th {THS}>Q1 2026</th></tr>'
    else:
        head = f'<tr><th {THS}>Line</th><th {THS}>Q4 2025</th><th {THS}>Q1 2026</th><th {THS}>Match</th></tr>'
    body = []
    for r in rows:
        if header_q1_only:
            body.append(f'<tr><td {TD}>{r[0]}</td><td {TDR}>{r[1]}</td></tr>')
        else:
            body.append(f'<tr><td {TD}>{r[0]}</td><td {TDR}>{r[1]}</td><td {TDR}><b>{r[2]}</b></td><td {TD}>{r[3]}</td></tr>')
    return f'<table {STYLE}>{head}{"".join(body)}</table>'


# Per-property rows: (line, q4_2025, q1_2026, match_note)
CADIA = [
    ("Cash & cash equivalents", "$160,369", "$172,992", ""),
    ("Restricted cash", "$24,667", "$24,667", ""),
    ("AR - property", "$20,560", "$12,971", ""),
    ("Prepaids", "$91,972", "$53,774", ""),
    ("Total Current Assets", "$295,765", "$271,224", ""),
    ("Land", "$7,179,246", "$7,179,246", ""),
    ("Building & improvements", "$51,327,132", "$51,338,832", ""),
    ("Total Assets", "$45,255,565", "$44,719,053", ""),
    ("Accounts payable", "$19,925", "$14,301", ""),
    ("Mortgage payable", "$39,179,000", "$49,985,000", "+$10.8M"),
    ("Total Liabilities", "$39,840,868", "$50,795,807", ""),
    ("Retained Earnings", "$5,414,697", "-$6,076,755", "swing -$11.5M"),
    ("Total Liab & Equity", "$45,255,565", "$44,719,053", "✓"),
]
CANOPY = [
    ("Cash & cash equivalents", "$208,738", "$182,728", ""),
    ("Restricted cash", "$96,719", "$96,719", ""),
    ("AR - property", "$58,243", "$43,726", ""),
    ("Prepaids", "$210,646", "$123,586", ""),
    ("Total Current Assets", "$591,949", "$471,457", ""),
    ("Land", "$7,081,623", "$7,081,623", ""),
    ("Building & improvements", "$59,413,334", "$59,450,061", ""),
    ("Total Assets", "$54,726,912", "$54,091,545", ""),
    ("Accounts payable", "$19,959", "$26,724", ""),
    ("Mortgage payable", "$44,655,934", "$44,428,239", ""),
    ("Total Liabilities", "$45,297,837", "$45,335,690", ""),
    ("Retained Earnings", "$9,429,076", "$8,755,855", ""),
    ("Total Liab & Equity", "$54,726,912", "$54,091,545", "✓"),
]
OCEAN = [
    ("Cash & cash equivalents", "$213,863", "$202,690", ""),
    ("Restricted cash", "$261,307", "$261,307", ""),
    ("AR - property", "$30,462", "$22,559", ""),
    ("Prepaids", "$259,529", "$160,158", ""),
    ("Total Current Assets", "$771,719", "$646,713", ""),
    ("Land", "$16,068,532", "$16,068,532", ""),
    ("Building & improvements", "$94,338,373", "$94,382,481", ""),
    ("Total Assets", "$98,629,949", "$97,420,516", ""),
    ("Accounts payable", "$17,417", "$15,710", ""),
    ("Mortgage payable", "$60,231,000", "$60,231,000", ""),
    ("Total Liabilities", "$60,828,277", "$61,219,177", ""),
    ("Retained Earnings", "$37,801,672", "$36,201,339", ""),
    ("Total Liab & Equity", "$98,629,949", "$97,420,516", "✓"),
]
OLYMPUS = [
    ("Cash & cash equivalents", "$233,570", "$120,086", ""),
    ("Restricted cash", "$2,381,025", "$939,143", "-$1.44M"),
    ("AR - property", "$38,704", "$35,800", ""),
    ("Prepaids", "$135,770", "$83,385", ""),
    ("Total Current Assets", "$2,805,624", "$1,199,257", ""),
    ("Land", "$9,075,554", "$9,075,554", ""),
    ("Building & improvements", "$73,457,912", "$73,481,129", ""),
    ("Total Assets", "$78,982,715", "$76,367,813", ""),
    ("Accounts payable", "$15,492", "$23,677", ""),
    ("Mortgage payable", "$32,260,912", "$32,080,971", ""),
    ("Total Liabilities", "$34,652,117", "$33,032,960", ""),
    ("Retained Earnings", "$44,330,598", "$43,334,854", ""),
    ("Total Liab & Equity", "$78,982,715", "$76,367,813", "✓"),
]
PALMER = [
    ("Cash & cash equivalents", "$340,501", "$112,181", "-67%"),
    ("Restricted cash", "$1,414,161", "$1,412,815", ""),
    ("AR - property", "$76,690", "$85,754", ""),
    ("Prepaids", "$92,929", "$201,721", "+$108K"),
    ("Total Current Assets", "$2,359,798", "$1,877,528", ""),
    ("Land", "$6,453,225", "$6,453,225", ""),
    ("Building & improvements", "$53,325,104", "$53,340,014", ""),
    ("Total Assets", "$51,874,544", "$50,812,735", ""),
    ("Accounts payable", "$10,724", "$6,835", ""),
    ("Mortgage payable", "$40,950,000", "$40,950,000", ""),
    ("Total Liabilities", "$41,626,297", "$41,434,254", ""),
    ("Retained Earnings", "$10,248,247", "$9,378,481", ""),
    ("Total Liab & Equity", "$51,874,544", "$50,812,735", "✓"),
]
SLATE = [
    ("Cash & cash equivalents", "$241,216", "$179,119", ""),
    ("Restricted cash", "$125,502", "$125,502", ""),
    ("AR - property", "$52,139", "$58,033", ""),
    ("Prepaids", "$145,927", "$84,353", ""),
    ("Total Current Assets", "$573,333", "$465,413", ""),
    ("Land", "$2,461,864", "$2,461,864", ""),
    ("Building & improvements", "$39,185,245", "$39,247,122", ""),
    ("Total Assets", "$32,528,278", "$32,088,767", ""),
    ("Accounts payable", "$14,402", "$12,290", ""),
    ("Mortgage payable", "$28,925,000", "$28,925,000", ""),
    ("Total Liabilities", "$29,353,455", "$29,522,347", ""),
    ("Retained Earnings", "$3,174,822", "$2,566,420", ""),
    ("Total Liab & Equity", "$32,528,278", "$32,088,767", "✓"),
]
TESSERA = [
    ("Cash & cash equivalents", "$132,875", "$126,086", ""),
    ("Restricted cash", "$1,990", "$1,990", ""),
    ("AR - property", "$9,676", "$13,574", ""),
    ("Prepaids", "$77,647", "$48,628", ""),
    ("Total Current Assets", "$223,137", "$196,824", ""),
    ("Land", "$6,597,372", "$6,597,372", ""),
    ("Building & improvements", "$60,694,666", "$60,702,222", ""),
    ("Total Assets", "$58,431,461", "$57,798,345", ""),
    ("Accounts payable", "$13,220", "$12,025", ""),
    ("Mortgage payable", "$42,005,000", "$42,005,000", ""),
    ("Total Liabilities", "$42,626,286", "$42,730,979", ""),
    ("Retained Earnings", "$15,805,176", "$15,067,366", ""),
    ("Total Liab & Equity", "$58,431,461", "$57,798,345", "✓"),
]
SIERRA = [
    ("Cash & cash equivalents", "$84,109"),
    ("Restricted cash", "$3,250"),
    ("AR - property", "$26,092"),
    ("Prepaids", "$48,960"),
    ("Total Current Assets", "$170,641"),
    ("Land", "$4,359,596"),
    ("Building & improvements", "$36,685,742"),
    ("Total Assets", "$31,279,570"),
    ("Accounts payable", "$10,450"),
    ("Mortgage payable", "$0 (unlevered)"),
    ("Total Liabilities", "$403,964"),
    ("Retained Earnings", "$30,875,606"),
    ("Total Liab & Equity", "$31,279,570 ✓"),
]

body = BODY_HTML.format(
    cadia=table(CADIA),
    canopy=table(CANOPY),
    oceanside=table(OCEAN),
    olympus=table(OLYMPUS),
    palmer=table(PALMER),
    slate=table(SLATE),
    tessera=table(TESSERA),
    sierra=table(SIERRA, header_q1_only=True),
)

attachments = []
for f in PDFS:
    path = os.path.join(PDF_FOLDER, f)
    if not os.path.exists(path):
        print(f"MISSING: {path}")
        sys.exit(1)
    with open(path, "rb") as fp:
        b64 = base64.b64encode(fp.read()).decode("ascii")
    attachments.append({"name": f, "content": b64, "content_type": "application/pdf"})
    print(f"attached: {f} ({os.path.getsize(path):,} bytes)")

print(f"\nSending to {TO_EMAILS} from {FROM_EMAIL}")
print(f"Subject: {SUBJECT}")
print(f"Body length: {len(body):,} chars")
print(f"Attachments: {len(attachments)}")

ok = graph_api.send_mail(
    from_email=FROM_EMAIL,
    to_emails=TO_EMAILS,
    subject=SUBJECT,
    body_html=body,
    attachments=attachments,
)
print("SENT OK" if ok else "SEND FAILED")
