"""DB-backed pipeline item state — single API for views + workflow scripts.

Replaces direct item.json reads/writes (pipeline-items-from-files-to-db).
The item.json-shaped dict stays the in-memory interchange format everywhere;
this module is the only place that maps it to/from the web_ai.pipeline_*
tables. ``PipelineItem.doc`` holds the full dict verbatim (minus raw email
tokens); the other columns/tables are query projections recomputed on every
``save_item``.

Backend selection (``state_backend()``):
    1. ``PIPELINE_STATE_BACKEND`` env var ("json" | "db") if set — lets a
       tester run a DB-mode server pre-cutover without touching live state.
    2. ``Z:\\app\\workflow\\.state_backend`` flag file if readable — the
       cutover switch. Flipping its content from "json" to "db" cuts the
       admin workstation (views + every Z:\\app\\workflow script) over.
    3. Default: "db" when Z:\\app is NOT readable (Linux test/prod servers,
       tester laptops), "json" when it is (admin workstation, pre-cutover).

Token policy (README §2): raw tokens are never persisted in the DB. On save,
``qa.email_token`` / ``approval.email_token`` raw values are replaced with
``*_token_hash`` (SHA-256 hex). Lookup is by hash via
``find_awaiting_qa_by_token`` / ``find_pending_approval_by_token``, each
scoped to its own table, with a 30-day expiry on ``email_sent_ts``.
"""
from __future__ import annotations

import copy
import hashlib
import logging
import os
import re
from datetime import datetime, timedelta, timezone
from pathlib import Path

from django.db import transaction
from django.utils import timezone as dj_tz

log = logging.getLogger(__name__)

WORKFLOW_ROOT = Path(os.environ.get("WORKFLOW_ROOT", r"Z:\app"))
_BACKEND_FLAG_FILE = WORKFLOW_ROOT / "workflow" / ".state_backend"

TOKEN_MAX_AGE = timedelta(days=30)

_SUMMARY_MAX_CHARS = 280


class ItemNotFound(Exception):
    """Raised by load_item when no DB row exists for the slug."""


# ── Backend selection ────────────────────────────────────────────────────────

def state_backend() -> str:
    """Return "json" or "db" — see module docstring for resolution order."""
    env = (os.environ.get("PIPELINE_STATE_BACKEND") or "").strip().lower()
    if env in ("json", "db"):
        return env
    try:
        if _BACKEND_FLAG_FILE.is_file():
            val = _BACKEND_FLAG_FILE.read_text(encoding="utf-8").strip().lower()
            if val in ("json", "db"):
                return val
    except OSError:
        pass
    try:
        if WORKFLOW_ROOT.is_dir():
            return "json"
    except OSError:
        pass
    return "db"


def use_db() -> bool:
    return state_backend() == "db"


# ── Small helpers ────────────────────────────────────────────────────────────

def sha256_hex(raw: str) -> str:
    return hashlib.sha256((raw or "").encode("utf-8")).hexdigest()


def parse_ts(value) -> datetime | None:
    """Parse an item.json ISO timestamp into an aware datetime (or None)."""
    if not value or not isinstance(value, str):
        return None
    s = value.strip()
    if s.endswith("Z"):
        s = s[:-1] + "+00:00"
    try:
        dt = datetime.fromisoformat(s)
    except ValueError:
        return None
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt


def now_iso() -> str:
    return datetime.now(timezone.utc).astimezone().isoformat(timespec="seconds")


def extract_problem_summary(readme_text: str) -> str:
    """First ~280 chars of README §1 — same heuristics as the navigator."""
    for pattern in (
        r"^##\s*1\.\s*Problem\b.*$",
        r"^##\s*Problem\b.*$",
        r"^#\s*1\.\s*Problem\b.*$",
        r"^#\s*Problem\b.*$",
    ):
        m = re.search(pattern, readme_text or "", re.MULTILINE)
        if m:
            rest = readme_text[m.end():]
            next_h = re.search(r"^#{1,3}\s+", rest, re.MULTILINE)
            body = rest[: next_h.start()] if next_h else rest
            body = re.sub(r"<!--.*?-->", "", body, flags=re.DOTALL).strip()
            body = re.sub(r"\s+", " ", body)
            if body:
                return body[:_SUMMARY_MAX_CHARS]
    return ""


def _readme_summary_for(doc: dict) -> str:
    """Best-effort §1 summary refresh when the README on Z:\\ is readable."""
    readme_path = (doc.get("readme_path") or "").strip()
    if not readme_path:
        return ""
    p = Path(readme_path)
    try:
        if p.is_file():
            return extract_problem_summary(p.read_text(encoding="utf-8", errors="replace"))
    except OSError:
        pass
    return ""


# ── README §6 parser ─────────────────────────────────────────────────────────
# Duplicated from Z:\app\workflow\_common.py so repo code (views, management
# commands) never needs a sys.path hack onto the network share. Keep the two
# in sync if the checklist format ever changes.

_SECTION_6_HEADER_RE = re.compile(r"^##\s*6\.\s*Verification\s+plan.*?$", re.M | re.I)
_NEXT_H2_RE = re.compile(r"^##\s+\S", re.M)
_H3_RE = re.compile(r"^###\s+(.+?)\s*$", re.M)
_CHECKBOX_ITEM_RE = re.compile(r"^-\s*\[\s*[ xX]?\s*\]\s+(.+?)\s*$", re.M)


def parse_section_6_items(readme_text: str) -> list[dict]:
    """Pull §6 checklist items out of a README.

    Returns a list of {"section": str, "idx": int, "text": str} entries —
    same shape as _common.parse_section_6_items.
    """
    if not readme_text:
        return []
    header_match = _SECTION_6_HEADER_RE.search(readme_text)
    if not header_match:
        return []
    rest = readme_text[header_match.end():]
    next_h2 = _NEXT_H2_RE.search(rest)
    body = rest[: next_h2.start()] if next_h2 else rest

    h3_matches = list(_H3_RE.finditer(body))
    spans: list[tuple[str, int, int]] = []
    if not h3_matches:
        spans.append(("(unsectioned)", 0, len(body)))
    else:
        if h3_matches[0].start() > 0:
            spans.append(("(unsectioned)", 0, h3_matches[0].start()))
        for i, m in enumerate(h3_matches):
            end = h3_matches[i + 1].start() if i + 1 < len(h3_matches) else len(body)
            spans.append((m.group(1).strip(), m.end(), end))

    items: list[dict] = []
    for section_name, start, end in spans:
        chunk = body[start:end]
        for idx, item_match in enumerate(_CHECKBOX_ITEM_RE.finditer(chunk)):
            text = item_match.group(1).strip()
            if text:
                items.append({"section": section_name, "idx": idx, "text": text})
    return items


# ── Token stripping (raw → hash, §2 token policy) ───────────────────────────

def _strip_raw_token(block: dict | None) -> None:
    """Replace block['email_token'] (raw) with email_token_hash in place."""
    if not isinstance(block, dict):
        return
    raw = block.get("email_token")
    if raw:
        block["email_token_hash"] = sha256_hex(str(raw))
        block["email_token"] = None


# ── dict → rows projection ───────────────────────────────────────────────────

def save_item(data: dict, readme_path: str | None = None) -> None:
    """Upsert the item dict into the DB (doc + all projections).

    ``data`` is mutated in place only to strip raw tokens (hashes are written
    back so callers see the same state the DB holds). ``readme_path`` updates
    the stored README pointer when the caller knows where the spec lives.
    """
    from .models import (
        PipelineItem, PipelineItemApproval, PipelineItemExecution,
        PipelineItemQA, PipelineItemQuestion, PipelineItemReviewer,
        PipelineItemTester,
    )

    slug = (data.get("slug") or "").strip()
    if not slug:
        raise ValueError("save_item: dict has no slug")

    _strip_raw_token(data.get("approval"))
    _strip_raw_token(data.get("qa"))
    if readme_path:
        data["readme_path"] = str(readme_path)

    doc = copy.deepcopy(data)
    approval = doc.get("approval") or {}
    qa = doc.get("qa") or {}
    execution = doc.get("execution") or {}
    tester = doc.get("tester") or {}

    summary = _readme_summary_for(doc)

    with transaction.atomic():
        defaults = {
            "title": doc.get("title") or slug,
            "status": doc.get("status") or "research",
            "work_type": (doc.get("work_type") or "django"),
            "owner": doc.get("owner") or "theresa",
            "created_ts": parse_ts(doc.get("created")),
            "target_branch": doc.get("target_branch"),
            "base_branch": doc.get("base_branch"),
            "readme_path": doc.get("readme_path") or "",
            "tags": [str(t)[:32] for t in (doc.get("tags") or [])],
            "doc": doc,
        }
        if summary:
            defaults["problem_summary"] = summary
        item, _created = PipelineItem.objects.update_or_create(slug=slug, defaults=defaults)

        for name, rv in (doc.get("reviewers") or {}).items():
            rv = rv or {}
            PipelineItemReviewer.objects.update_or_create(
                item=item, name=str(name)[:16],
                defaults={
                    "verdict": rv.get("verdict"),
                    "ts": parse_ts(rv.get("ts")),
                    "model": rv.get("model"),
                },
            )

        PipelineItemApproval.objects.update_or_create(
            item=item,
            defaults={
                "email_sent_ts": parse_ts(approval.get("email_sent_ts")),
                "email_token_hash": approval.get("email_token_hash"),
                "approved_ts": parse_ts(approval.get("approved_ts")),
                "approved_by": approval.get("approved_by"),
                "reject_reason": approval.get("reject_reason"),
            },
        )

        PipelineItemQA.objects.update_or_create(
            item=item,
            defaults={
                "email_sent_ts": parse_ts(qa.get("email_sent_ts")),
                "email_token_hash": qa.get("email_token_hash"),
                "tester_approved_ts": parse_ts(qa.get("tester_approved_ts")),
                "tester_approved_by": qa.get("tester_approved_by"),
                "checklist_submitted_ts": parse_ts(qa.get("checklist_submitted_ts")),
                "checklist_submitted_by": qa.get("checklist_submitted_by"),
                "checklist_results": qa.get("checklist_results") or [],
                "checklist_items": qa.get("checklist_items") or [],
                "start_url": qa.get("start_url") or "",
                "merge_to_ui_improvements_ts": parse_ts(qa.get("merge_to_ui_improvements_ts")),
                "merge_commit_sha": (qa.get("merge_commit_sha") or None),
                "merge_blocked_reason": qa.get("merge_blocked_reason"),
                "prod_confirmed_ts": parse_ts(qa.get("prod_confirmed_ts")),
                "prod_confirmed_by": qa.get("prod_confirmed_by"),
                "rejected_ts": parse_ts(qa.get("rejected_ts")),
                "rejected_by": qa.get("rejected_by"),
                "rejected_reason": qa.get("rejected_reason"),
                "revision_history": qa.get("revision_history") or [],
                "session_closed_ts": parse_ts(qa.get("session_closed_ts")),
            },
        )

        PipelineItemExecution.objects.update_or_create(
            item=item,
            defaults={
                "started_ts": parse_ts(execution.get("started_ts")),
                "completed_ts": parse_ts(execution.get("completed_ts")),
                "commit_refs": [str(c)[:40] for c in (execution.get("commit_refs") or [])],
                "agent": execution.get("agent") or {},
            },
        )

        PipelineItemTester.objects.update_or_create(
            item=item,
            defaults={
                "name": (tester.get("name") or None),
                "email": (tester.get("email") or None),
            },
        )

        seen_qids = set()
        for q in (doc.get("claude_questions") or []):
            qid = (q.get("id") or "").strip()
            if not qid:
                continue
            seen_qids.add(qid)
            PipelineItemQuestion.objects.update_or_create(
                item=item, question_id=qid[:32],
                defaults={
                    "asked_ts": parse_ts(q.get("asked_ts")),
                    "subject": q.get("subject") or "",
                    "summary": q.get("summary") or "",
                    "question_type": q.get("type") or "free_text",
                    "choices": q.get("choices") or [],
                    "recommendation": q.get("recommendation") or None,
                    "recommended_key": q.get("recommended_key") or None,
                    "answered_ts": parse_ts(q.get("answered_ts")),
                    "answered_text": q.get("answered_text"),
                    "answered_choice": q.get("answered_choice"),
                    "answered_by": q.get("answered_by"),
                },
            )
        PipelineItemQuestion.objects.filter(item=item).exclude(
            question_id__in=seen_qids).delete()


# ── Reads ────────────────────────────────────────────────────────────────────

def load_row(slug: str):
    """Return the PipelineItem row or raise ItemNotFound."""
    from .models import PipelineItem
    try:
        return PipelineItem.objects.get(slug=slug)
    except PipelineItem.DoesNotExist:
        raise ItemNotFound(f"No pipeline_item row for slug {slug!r}")


def load_item(slug: str) -> dict:
    """Return the item dict (deep copy of doc) or raise ItemNotFound."""
    return copy.deepcopy(load_row(slug).doc)


def item_exists(slug: str) -> bool:
    from .models import PipelineItem
    return PipelineItem.objects.filter(slug=slug).exists()


def list_rows(statuses: list[str] | None = None):
    """Queryset of PipelineItem rows, optionally filtered by status."""
    from .models import PipelineItem
    qs = PipelineItem.objects.all()
    if statuses:
        qs = qs.filter(status__in=list(statuses))
    return qs


def list_by_status(*statuses: str) -> list[dict]:
    return [copy.deepcopy(r.doc) for r in list_rows(list(statuses))]


def list_active() -> list[dict]:
    """Every item not in a terminal state (excludes done + rejected)."""
    from .models import PipelineItem
    return [
        copy.deepcopy(r.doc)
        for r in PipelineItem.objects.exclude(status__in=["done", "rejected"])
    ]


def delete_item(slug: str) -> bool:
    from .models import PipelineItem
    deleted, _ = PipelineItem.objects.filter(slug=slug).delete()
    return bool(deleted)


# ── Token lookups (hash compare, status + 30-day expiry scoped) ──────────────

def find_awaiting_qa_by_token(raw_token: str) -> dict | None:
    """Item dict for an awaiting_qa item whose QA token matches, else None."""
    from .models import PipelineItemQA
    raw_token = (raw_token or "").strip()
    if not raw_token:
        return None
    h = sha256_hex(raw_token)
    row = (
        PipelineItemQA.objects
        .filter(email_token_hash=h, item__status="awaiting_qa")
        .select_related("item")
        .first()
    )
    if row is None:
        return None
    if not row.email_sent_ts or row.email_sent_ts < dj_tz.now() - TOKEN_MAX_AGE:
        log.warning("find_awaiting_qa_by_token: token expired for %s", row.item_id)
        return None
    return copy.deepcopy(row.item.doc)


def find_pending_approval_by_token(raw_token: str) -> dict | None:
    """Item dict for a proposal whose approval token matches, else None."""
    from .models import PipelineItemApproval
    raw_token = (raw_token or "").strip()
    if not raw_token:
        return None
    h = sha256_hex(raw_token)
    row = (
        PipelineItemApproval.objects
        .filter(email_token_hash=h, item__status="proposal")
        .select_related("item")
        .first()
    )
    if row is None:
        return None
    if not row.email_sent_ts or row.email_sent_ts < dj_tz.now() - TOKEN_MAX_AGE:
        log.warning("find_pending_approval_by_token: token expired for %s", row.item_id)
        return None
    return copy.deepcopy(row.item.doc)


def qa_token_matches(data: dict, raw_token: str) -> bool:
    """Check a raw token against an item dict's QA token.

    Works in both backends: DB-mode dicts carry qa.email_token_hash; json-mode
    dicts still carry the raw qa.email_token. Constant shape either way.
    """
    raw_token = (raw_token or "").strip()
    if not raw_token:
        return False
    qa = data.get("qa") or {}
    expected_hash = (qa.get("email_token_hash") or "").strip()
    if expected_hash:
        return sha256_hex(raw_token) == expected_hash
    expected_raw = (qa.get("email_token") or "").strip()
    return bool(expected_raw) and raw_token == expected_raw
