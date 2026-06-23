"""Send a question to Theresa via email AND record it on the item's item.json.

Use ``ask_theresa()`` instead of ``graph_api.send_mail()`` whenever the email
is a question (scope clarification, tier choice, unlock request, etc.) — the
helper writes the question to item.json so the /my-pipeline/ UI can surface
a badge + answer popup. Non-question emails (status updates, tester QA mails,
IT tickets) keep using ``send_mail()`` directly.

Email is the durable backup channel; the in-app badge is the primary surface
per ``feedback_questions_via_app_or_email.md``.
"""
from __future__ import annotations

import json
import logging
import os
import uuid
from datetime import datetime, timezone
from pathlib import Path

from .graph_api import send_mail

log = logging.getLogger(__name__)

WORKFLOW_ROOT = Path(os.environ.get("WORKFLOW_ROOT", r"Z:\app"))
THERESA_EMAIL = "theresa.morgan@olympusproperty.com"

_PIPELINE_SUBDIRS = ("Research", "Proposals", "Approved", os.path.join("Approved", "Done"))


def _find_item_json(slug: str) -> Path | None:
    for sub in _PIPELINE_SUBDIRS:
        p = WORKFLOW_ROOT / sub / slug / "item.json"
        if p.is_file():
            return p
    return None


def _default_email_body(
    summary: str,
    choices: list[dict] | None,
    recommendation: str = "",
) -> str:
    body = ""
    if recommendation:
        body += (
            '<p style="background:#FEF3C7;border-left:3px solid #F59E0B;'
            'padding:8px 12px;margin:0 0 12px;">'
            f'<b>Claude recommends:</b> {recommendation}</p>'
        )
    body += f"<p>{summary}</p>"
    if choices:
        body += "<p><b>Choices:</b></p><ul>"
        for c in choices:
            key = c.get("key", "")
            label = c.get("label", "")
            desc = c.get("description") or ""
            body += f"<li><b>{key}</b> &mdash; {label}"
            if desc:
                body += f'<br/><span style="color:#6D6A63;font-size:12px;">{desc}</span>'
            body += "</li>"
        body += "</ul>"
    body += (
        '<p>Answer via the badge on '
        '<a href="https://10.200.155.11/my-pipeline/">/my-pipeline/</a> '
        '(primary) or by replying to this email (backup).</p>'
    )
    return body


def ask_theresa(
    slug: str,
    subject: str,
    summary: str,
    choices: list[dict] | None = None,
    free_text_allowed: bool = True,
    email_body_html: str = "",
    recommendation: str = "",
) -> str:
    """Email Theresa a question and record it on the item's item.json.

    Order of operations is intentional: ``send_mail()`` first, item.json
    second. If the email send fails the function raises and item.json is
    untouched — matches today's email-only UX (no email = no signal).
    Worst-case is "email sent but item.json write failed", which surfaces
    only as a missing badge (recoverable manually).

    Returns the question_id (uuid4-based) on success.

    Optional ``recommendation`` is shown both in the email body (highlighted
    callout) and on the /my-pipeline/ modal at the top, above the choices.
    Each ``choices`` entry can include an optional ``description`` key —
    a short trade-off note rendered under the choice label.
    """
    qid = "q-" + uuid.uuid4().hex[:12]
    asked_ts = datetime.now(timezone.utc).astimezone().isoformat(timespec="seconds")

    if not subject.startswith("[Claude"):
        subject = f"[Claude] {subject}"

    body_html = email_body_html or _default_email_body(summary, choices, recommendation)

    ok = send_mail(
        from_email=THERESA_EMAIL,
        to_emails=[THERESA_EMAIL],
        subject=subject,
        body_html=body_html,
    )
    if not ok:
        raise RuntimeError(f"ask_theresa({slug!r}): send_mail returned False")

    qtype = "multi_choice" if choices else "free_text"
    question_entry = {
        "id": qid,
        "asked_ts": asked_ts,
        "subject": subject,
        "summary": summary,
        "type": qtype,
        "choices": list(choices or []),
        "free_text_allowed": bool(free_text_allowed),
        "recommendation": recommendation or "",
        "answered_ts": None,
        "answered_choice": None,
        "answered_text": None,
        "answered_by": None,
    }

    from mypipeline import state as pipeline_state
    if pipeline_state.use_db():
        try:
            data = pipeline_state.load_item(slug)
        except pipeline_state.ItemNotFound:
            log.warning(
                "ask_theresa: no pipeline_item row for slug=%r; email sent but no badge will surface",
                slug,
            )
            return qid
        data.setdefault("claude_questions", []).append(question_entry)
        pipeline_state.save_item(data)
        return qid

    p = _find_item_json(slug)
    if p is None:
        log.warning(
            "ask_theresa: item.json not found for slug=%r; email sent but no badge will surface",
            slug,
        )
        return qid

    data = json.loads(p.read_text(encoding="utf-8"))
    data.setdefault("claude_questions", []).append(question_entry)
    tmp = p.with_suffix(".json.tmp")
    tmp.write_text(json.dumps(data, indent=2), encoding="utf-8")
    tmp.replace(p)
    return qid
