"""Create a threaded REPLY DRAFT (NOT sent) to Tori Broz's hardship email,
asking whether the plan allows a tax/penalty gross-up. Theresa reviews & sends."""
import os, sys, django, urllib.parse
sys.stdout.reconfigure(encoding="utf-8", errors="replace")
sys.path.insert(0, r"c:\Users\Administrator\OneDrive - Olympus Property\Desktop\olympus-django-app")
os.environ.setdefault("DJANGO_SETTINGS_MODULE", "olympusproperty.settings"); django.setup()

from dashboard.graph_api import _graph, _graph_post, _graph_patch

U = "Theresa.Morgan@olympusproperty.com"

# 1. find Tori's most recent message in the thread
res = _graph(f"/users/{urllib.parse.quote(U)}/messages", {
    "$search": '"Hardship Withdrawal Request"',
    "$select": "id,from,receivedDateTime",
    "$top": 10,
})
tori = [m for m in res.get("value", [])
        if "tbroz" in m.get("from", {}).get("emailAddress", {}).get("address", "").lower()]
tori.sort(key=lambda m: m.get("receivedDateTime", ""), reverse=True)
mid = tori[0]["id"]
print("replying to Tori msg:", tori[0]["receivedDateTime"])

# 2. create a reply draft (prefills To: Tori, RE: subject, quoted original)
reply = _graph_post(f"/users/{urllib.parse.quote(U)}/messages/{mid}/createReply", {})
rid = reply["id"]

# 3. prepend our message above the quoted history
draft = _graph(f"/users/{urllib.parse.quote(U)}/messages/{rid}", {"$select": "body,webLink"})
orig = draft.get("body", {}).get("content", "")

MY_HTML = """
<div style="font-family: Calibri, sans-serif; font-size: 11pt; color:#222;">
<p>Hi Tori,</p>
<p>Thank you. One question before I confirm: the $14,266.50 matches my documented
bills exactly, but since I'm electing 0% withholding I'll owe the income tax plus the
10% early-withdrawal penalty (roughly $5,000) at tax time. Does the plan allow me to
include those anticipated taxes and the penalty in the hardship amount &mdash; i.e., a
gross-up to about $19,000 &mdash; so that after taxes I'm left with enough to actually
cover the bills?</p>
<p>If the plan only permits the documented expense amount, that's completely fine &mdash;
please proceed with <b>$14,266.50</b> and no taxes withheld.</p>
<p>Thank you,<br>Theresa</p>
</div>
<br>
"""

_graph_patch(f"/users/{urllib.parse.quote(U)}/messages/{rid}",
             {"body": {"contentType": "HTML", "content": MY_HTML + orig}})

print("Reply draft created (NOT sent).")
print("  Web link:", draft.get("webLink"))
