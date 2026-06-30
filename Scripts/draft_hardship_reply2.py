"""Replace the Tori reply draft: delete the old 'question' draft, create a new
threaded reply proposing $19,000 gross with 25% federal withholding, attach the
updated signed form. NOT sent - Theresa reviews & sends."""
import os, sys, django, urllib.parse, base64
sys.stdout.reconfigure(encoding="utf-8", errors="replace")
sys.path.insert(0, r"c:\Users\Administrator\OneDrive - Olympus Property\Desktop\olympus-django-app")
os.environ.setdefault("DJANGO_SETTINGS_MODULE", "olympusproperty.settings"); django.setup()

from dashboard.graph_api import _graph, _graph_post, _graph_patch, _graph_delete

U = "Theresa.Morgan@olympusproperty.com"
Q = urllib.parse.quote(U)
FORM = r"C:\Users\Administrator\Downloads\Hardship Form - Theresa Morgan COMPLETE.pdf"

# 1. delete any existing DRAFT replies in this thread
drafts = _graph(f"/users/{Q}/mailFolders/drafts/messages",
                {"$select": "id,subject", "$top": 25})
killed = 0
for m in drafts.get("value", []):
    if "Hardship Withdrawal Request" in (m.get("subject") or ""):
        if _graph_delete(f"/users/{Q}/messages/{m['id']}"):
            killed += 1
print("deleted old drafts:", killed)

# 2. find Tori's latest message, create a reply draft
res = _graph(f"/users/{Q}/messages", {
    "$search": '"Hardship Withdrawal Request"',
    "$select": "id,from,receivedDateTime", "$top": 10})
tori = [m for m in res.get("value", [])
        if "tbroz" in m.get("from", {}).get("emailAddress", {}).get("address", "").lower()]
tori.sort(key=lambda m: m.get("receivedDateTime", ""), reverse=True)
reply = _graph_post(f"/users/{Q}/messages/{tori[0]['id']}/createReply", {})
rid = reply["id"]

# 3. set body (our note + quoted original)
draft = _graph(f"/users/{Q}/messages/{rid}", {"$select": "body,webLink"})
orig = draft.get("body", {}).get("content", "")
MY_HTML = """
<div style="font-family: Calibri, sans-serif; font-size: 11pt; color:#222;">
<p>Hi Tori,</p>
<p>Thank you. I'd like to proceed with the full <b>$19,000</b> withdrawal, but with
<b>25% federal tax withheld</b> (approximately $4,733.50) rather than 0%. After that
withholding, the net of roughly <b>$14,266.50</b> covers my documented bills exactly,
and the withheld portion goes to the IRS toward the income tax and 10% early-withdrawal
penalty.</p>
<p>I've attached the updated, signed form reflecting the 25% election on the W-4R
(line 2). Please let me know if anything else is needed.</p>
<p>Thank you,<br>Theresa</p>
</div>
<br>
"""
_graph_patch(f"/users/{Q}/messages/{rid}",
             {"body": {"contentType": "HTML", "content": MY_HTML + orig}})

# 4. attach the updated signed form
with open(FORM, "rb") as fp:
    b64 = base64.b64encode(fp.read()).decode("ascii")
_graph_post(f"/users/{Q}/messages/{rid}/attachments", {
    "@odata.type": "#microsoft.graph.fileAttachment",
    "name": "Withdrawal - Hardship Form - Theresa Morgan (signed, 25% withholding).pdf",
    "contentType": "application/pdf",
    "contentBytes": b64,
})

print("New reply draft created (NOT sent).")
print("  Web link:", draft.get("webLink"))
