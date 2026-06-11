"""Shared approve/reject logic for the Z:\\app workflow pipeline.

Both the Django endpoint (workflow/views.py) and the Olly Teams bot command
handler call these functions. Pure side-effectful operations on the filesystem
and item.json — no HTTP framework or chat framework inside.

Auth model:
    Teams-bot path — sender's verified AAD identity is the credential; caller
    passes approver_email validated against Theresa's address before entering.
    Django-view path — signed token is the credential; token payload carries
    the slug and action, caller verifies the token before entering.
"""
from __future__ import annotations

import shutil
import sys
from datetime import datetime, timezone
from pathlib import Path
from typing import Optional

# Make Z:\app\workflow importable so we reuse _common
_WF_DIR = Path(r"Z:\app\workflow")
if str(_WF_DIR) not in sys.path:
    sys.path.insert(0, str(_WF_DIR))


THERESA_EMAIL = "theresa.morgan@olympusproperty.com"


def _now_iso() -> str:
    return datetime.now(timezone.utc).astimezone().isoformat(timespec="seconds")


def _common():
    import _common as c  # lazy; avoids import errors when Z:\ is unmounted
    return c


class WorkflowActionError(Exception):
    """Raised when an approve/reject action can't complete."""


def approve(slug: str, approver: str) -> dict:
    """Move a proposal to Approved\\, update item.json, notify Teams.

    Returns a dict describing the new state:
        {ok: True, title, slug, status, approved_folder}

    Raises WorkflowActionError on any blocker (missing folder, wrong status,
    destination conflict).
    """
    c = _common()
    try:
        data, item_dir = c.load_item(slug)
    except FileNotFoundError as e:
        raise WorkflowActionError(f"Item {slug!r} not found in any workflow folder.") from e

    if data["status"] in ("approved", "in_progress"):
        return {
            "ok": True,
            "title": data["title"],
            "slug": slug,
            "status": data["status"],
            "approved_folder": str(item_dir),
            "already": True,
        }
    if data["status"] == "done":
        return {
            "ok": True,
            "title": data["title"],
            "slug": slug,
            "status": "done",
            "approved_folder": str(item_dir),
            "already": True,
        }
    if data["status"] != "proposal":
        raise WorkflowActionError(
            f"Item status is {data['status']!r}; expected 'proposal'."
        )

    src = c.PROPOSALS_DIR / slug
    dst = c.APPROVED_DIR / slug
    if not src.is_dir():
        raise WorkflowActionError(f"Proposal folder missing: {src}")
    if dst.exists():
        raise WorkflowActionError(f"Destination already exists: {dst}")

    c.APPROVED_DIR.mkdir(parents=True, exist_ok=True)
    shutil.move(str(src), str(dst))

    data["status"] = "approved"
    approval = data.setdefault("approval", {
        "email_sent_ts": None, "email_token": None,
        "approved_ts": None, "approved_by": None, "reject_reason": None,
    })
    approval["approved_ts"] = _now_iso()
    approval["approved_by"] = approver
    c.save_item(data, dst)

    _notify_teams(data["title"], verb="Approved")

    return {
        "ok": True,
        "title": data["title"],
        "slug": slug,
        "status": "approved",
        "approved_folder": str(dst),
        "already": False,
    }


def reject(slug: str, reason: str, rejector: str) -> dict:
    """Move a proposal back to Research\\ with reason captured."""
    c = _common()
    try:
        data, item_dir = c.load_item(slug)
    except FileNotFoundError as e:
        raise WorkflowActionError(f"Item {slug!r} not found in any workflow folder.") from e

    if data["status"] != "proposal":
        raise WorkflowActionError(
            f"Item status is {data['status']!r}; expected 'proposal'."
        )

    reason = (reason or "").strip()[:2000]
    if not reason:
        raise WorkflowActionError("Rejection reason is required.")

    src = c.PROPOSALS_DIR / slug
    dst = c.RESEARCH_DIR / slug
    if not src.is_dir():
        raise WorkflowActionError(f"Proposal folder missing: {src}")
    if dst.exists():
        raise WorkflowActionError(f"Research folder already exists: {dst}")

    shutil.move(str(src), str(dst))
    data["status"] = "needs_revision"
    data["approval"]["reject_reason"] = reason
    data["approval"]["rejected_by"] = rejector
    data["approval"]["rejected_ts"] = _now_iso()
    c.save_item(data, dst)

    return {
        "ok": True,
        "title": data["title"],
        "slug": slug,
        "status": "needs_revision",
        "research_folder": str(dst),
        "reason": reason,
    }


def _notify_teams(title: str, verb: str) -> None:
    try:
        from dashboard.teams_bot import send_proactive_message
        send_proactive_message(
            user_email=THERESA_EMAIL,
            html=f"✅ <strong>{verb}:</strong> {title}. Claude will pick up next session.",
        )
    except Exception as e:
        print(f"[workflow] teams notify failed: {e}")


# ── Helpers for the Teams-bot command handler ───────────────────────────────

def is_theresa(email: Optional[str]) -> bool:
    """Case-insensitive check that an email belongs to Theresa."""
    return (email or "").strip().lower() == THERESA_EMAIL
