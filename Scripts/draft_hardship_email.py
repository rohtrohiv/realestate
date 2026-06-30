"""Create an Outlook DRAFT (NOT sent) in Theresa's mailbox: hardship withdrawal form
to the Plan Representative, with the signed form + 2 medical bills attached.
Theresa reviews and sends herself."""
import os
import sys
import base64
import django
import urllib.parse

sys.path.insert(0, r"c:\Users\Administrator\OneDrive - Olympus Property\Desktop\olympus-django-app")
os.environ.setdefault("DJANGO_SETTINGS_MODULE", "olympusproperty.settings")
django.setup()

from dashboard.graph_api import _graph_post

USER_EMAIL = "Theresa.Morgan@olympusproperty.com"
TO = "tbroz@mand.com"
SUBJECT = "Hardship Withdrawal Request - Theresa Morgan (Contract 171390)"

DL = r"C:\Users\Administrator\Downloads"
# (disk filename, attachment display name, mime)
FILES = [
    ("Hardship Form - Theresa Morgan COMPLETE.pdf",
     "Withdrawal - Hardship Form - Theresa Morgan (signed).pdf", "application/pdf"),
    ("OralSurgeryAssociates.pdf",
     "Oral Surgery Associates - Treatment Estimate.pdf", "application/pdf"),
    ("Fessler.png",
     "Fesler Orthodontics - Treatment Estimate.png", "image/png"),
]

BODY_HTML = """
<html><body style="font-family: Calibri, sans-serif; font-size: 11pt; color:#222;">
<p>Hello,</p>
<p>Attached is my completed Withdrawal &ndash; Hardship form (GP4597US) for contract
<b>171390</b>, along with supporting medical documentation for my dependent son's
treatment (oral surgery and orthodontics).</p>
<p>As Plan Representative, please review Sections 1&ndash;5 and complete Sections 6&ndash;8,
then submit to John Hancock. The attached W-4R reflects my election of 0% federal
withholding.</p>
<p>Please let me know if you need anything further.</p>
<p>Thank you,<br>Theresa Morgan</p>
</body></html>
"""

attachments = []
for disk, name, mime in FILES:
    path = os.path.join(DL, disk)
    with open(path, "rb") as fp:
        b64 = base64.b64encode(fp.read()).decode("ascii")
    attachments.append({
        "@odata.type": "#microsoft.graph.fileAttachment",
        "name": name,
        "contentType": mime,
        "contentBytes": b64,
    })
    print(f"  attached: {name} ({os.path.getsize(path):,} bytes)")

message = {
    "subject": SUBJECT,
    "body": {"contentType": "HTML", "content": BODY_HTML},
    "toRecipients": [{"emailAddress": {"address": TO}}],
    "attachments": attachments,
}

print(f"Creating DRAFT in {USER_EMAIL}'s mailbox -> To: {TO}")
result = _graph_post(f"/users/{urllib.parse.quote(USER_EMAIL)}/messages", message)
print("\nDraft created (NOT sent).")
print("  ID:", result.get("id"))
print("  Web link:", result.get("webLink"))
