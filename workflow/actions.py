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


def _state():
    from mypipeline import state as s  # lazy; mirrors _common()
    return s


class WorkflowActionError(Exception):
    """Raised when an approve/reject action can't complete."""


def _move_folder_best_effort(src, dst, parent) -> None:
    """db backend: stage folders on Z:\\ are cosmetic (README/notes only) —
    keep them in the matching bucket when the share is reachable, but never
    fail the action over a file problem."""
    try:
        if src.is_dir() and not dst.exists():
            parent.mkdir(parents=True, exist_ok=True)
            shutil.move(str(src), str(dst))
    except OSError as e:
        print(f"[workflow] folder move {src} -> {dst} skipped: {e}")


def approve(slug: str, approver: str) -> dict:
    """Approve a proposal: flip status + approval fields, move the stage
    folder Proposals\\ → Approved\\, notify Teams.

    json backend: the folder move is load-bearing (folders ARE the state).
    db backend:   the DB row is the state; the folder move is best-effort.

    Returns a dict describing the new state:
        {ok: True, title, slug, status, approved_folder}

    Raises WorkflowActionError on any blocker (missing item, wrong status,
    destination conflict).
    """
    use_db = _state().use_db()
    if use_db:
        s = _state()
        try:
            data = s.load_item(slug)
        except s.ItemNotFound as e:
            raise WorkflowActionError(f"Item {slug!r} not found.") from e
        item_dir = (data.get("readme_path") or "").rsplit("README.md", 1)[0] or slug
    else:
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

    data["status"] = "approved"
    approval = data.setdefault("approval", {
        "email_sent_ts": None, "email_token": None,
        "approved_ts": None, "approved_by": None, "reject_reason": None,
    })
    approval["approved_ts"] = _now_iso()
    approval["approved_by"] = approver

    if use_db:
        s = _state()
        dst = None
        try:
            c = _common()
            src, dst = c.PROPOSALS_DIR / slug, c.APPROVED_DIR / slug
            _move_folder_best_effort(src, dst, c.APPROVED_DIR)
        except Exception as e:
            print(f"[workflow] approve: Z:\\ folder sync skipped: {e}")
        readme = dst / "README.md" if dst is not None and dst.is_dir() else None
        s.save_item(data, readme_path=str(readme) if readme and readme.is_file() else None)
        approved_folder = str(dst) if dst is not None else slug
    else:
        c = _common()
        src = c.PROPOSALS_DIR / slug
        dst = c.APPROVED_DIR / slug
        if not src.is_dir():
            raise WorkflowActionError(f"Proposal folder missing: {src}")
        if dst.exists():
            raise WorkflowActionError(f"Destination already exists: {dst}")
        c.APPROVED_DIR.mkdir(parents=True, exist_ok=True)
        shutil.move(str(src), str(dst))
        c.save_item(data, dst)
        approved_folder = str(dst)

    _notify_teams(data["title"], verb="Approved")

    return {
        "ok": True,
        "title": data["title"],
        "slug": slug,
        "status": "approved",
        "approved_folder": approved_folder,
        "already": False,
    }


def reject(slug: str, reason: str, rejector: str) -> dict:
    """Reject a proposal back to Research\\ with reason captured."""
    use_db = _state().use_db()
    if use_db:
        s = _state()
        try:
            data = s.load_item(slug)
        except s.ItemNotFound as e:
            raise WorkflowActionError(f"Item {slug!r} not found.") from e
    else:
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

    data["status"] = "needs_revision"
    approval = data.setdefault("approval", {})
    approval["reject_reason"] = reason
    approval["rejected_by"] = rejector
    approval["rejected_ts"] = _now_iso()

    if use_db:
        s = _state()
        dst = None
        try:
            c = _common()
            src, dst = c.PROPOSALS_DIR / slug, c.RESEARCH_DIR / slug
            _move_folder_best_effort(src, dst, c.RESEARCH_DIR)
        except Exception as e:
            print(f"[workflow] reject: Z:\\ folder sync skipped: {e}")
        readme = dst / "README.md" if dst is not None and dst.is_dir() else None
        s.save_item(data, readme_path=str(readme) if readme and readme.is_file() else None)
        research_folder = str(dst) if dst is not None else slug
    else:
        c = _common()
        src = c.PROPOSALS_DIR / slug
        dst = c.RESEARCH_DIR / slug
        if not src.is_dir():
            raise WorkflowActionError(f"Proposal folder missing: {src}")
        if dst.exists():
            raise WorkflowActionError(f"Research folder already exists: {dst}")
        shutil.move(str(src), str(dst))
        c.save_item(data, dst)
        research_folder = str(dst)

    return {
        "ok": True,
        "title": data["title"],
        "slug": slug,
        "status": "needs_revision",
        "research_folder": research_folder,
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
