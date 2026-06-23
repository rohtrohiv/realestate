"""Intake page for the Z:\\app Workflow System.

Access: `@login_required` (anon → ADFS login) + email allow-list (non-owner → 403).
Draft lifecycle: one active draft per owner; autosave on edit; upload staged to
$WORKFLOW_ROOT/Research/.drafts/<uuid>/; promote writes Research/<slug>/ with
item.json + 7-section README + notes/ containing the uploads.
"""
from __future__ import annotations

import json
import logging
import mimetypes
import os
import re
import shutil
import sys as _sys
import time
import uuid
from datetime import datetime, timezone
from pathlib import Path

from django.conf import settings
from django.contrib.auth.decorators import login_required
from django.core.exceptions import PermissionDenied
from django.db import transaction
from django.contrib import messages
from django.http import FileResponse, Http404, JsonResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.template.loader import render_to_string
from django.urls import reverse
from django.utils.text import slugify
from django.views.decorators.csrf import csrf_exempt, ensure_csrf_cookie
from django.views.decorators.http import require_http_methods

from .models import PipelineApprovalEvent, PipelineDraft, PipelineItemOrder
from .readme_templates import render_readme, job_type_blurb
from . import state as pipeline_state

# Single source of truth is the WORKFLOW_ROOT env var (also read by
# Z:\app\workflow\_common.py). Inlined here because Z:\app\workflow\_common.py
# is on a network-drive path, not a Python package.
WORKFLOW_ROOT = Path(os.environ.get("WORKFLOW_ROOT", r"Z:\app"))

log = logging.getLogger(__name__)

MAX_FILE_BYTES = 10 * 1024 * 1024
MAX_FILES_PER_DRAFT = 20
# Explicit MIME allow-list — intentionally excludes text/html to avoid any
# future inline-rendering XSS risk if we ever serve attachments back.
ALLOWED_MIMES = {
    "image/png", "image/jpeg", "image/gif", "image/webp",
    "text/plain", "text/csv", "text/markdown",
    "application/pdf",
}
ALLOWED_EXTENSIONS = {".png", ".jpg", ".jpeg", ".gif", ".webp", ".txt", ".log", ".md", ".csv", ".pdf"}
SAFE_FILENAME_RE = re.compile(r"[^A-Za-z0-9._-]")
WINDOWS_RESERVED_STEMS = frozenset({
    "con", "prn", "aux", "nul",
    *(f"com{i}" for i in range(1, 10)),
    *(f"lpt{i}" for i in range(1, 10)),
})

# ── Stage navigator constants ────────────────────────────────────────
SLUG_RE = re.compile(r"^[a-z0-9][a-z0-9\-]{1,79}$")

_STAGE_CACHE: dict = {"ts": 0.0, "data": None}
_STAGE_TTL_SECONDS = 5  # short TTL → acceptable cross-worker staleness window

_ALLOWED_STAGES = {"research", "proposals", "approved", "done"}
_STAGE_TO_DIR = {
    "research":  WORKFLOW_ROOT / "Research",
    "proposals": WORKFLOW_ROOT / "Proposals",
    "approved":  WORKFLOW_ROOT / "Approved",
    "done":      WORKFLOW_ROOT / "Approved" / "Done",
}

_RESEARCH_STATUSES  = {"research"}
_IN_REVIEW_STATUSES = {"validating", "needs_revision", "pending_gpt", "pending_claude"}
_ON_HOLD_STATUSES   = {"on_hold"}
# Backlog: items that have a written-up direction but aren't actively scoped.
# Lives in Research/<slug>/ on disk (same shape as research items) — only the
# status string differentiates. Sits between research and active work.
_BACKLOG_STATUSES   = {"backlog"}
# Post-execution QA gate states. See plan
# C:\Users\Administrator\.claude\plans\i-am-confused-again-foamy-squid.md.
# All three live physically in Approved/<slug>/ but render in dedicated
# buckets so the queue is visible:
#   awaiting_qa            — submit_for_qa.py just sent the tester email
#   tester_approved        — short-lived; auto-merge fires next
#   awaiting_prod_confirm. — merged + deployed --test; waiting on Theresa
#   merge_blocked          — auto-merge hit a conflict; needs human resolution
_AWAITING_QA_STATUSES               = {"awaiting_qa"}
_TESTER_APPROVED_STATUSES           = {"tester_approved"}
_AWAITING_PROD_CONFIRMATION_STATUSES = {"awaiting_prod_confirmation", "merge_blocked"}


def _now_iso() -> str:
    return datetime.now(timezone.utc).astimezone().isoformat(timespec="seconds")

# A user-visible bucket "Awaiting Prod Confirmation" wraps the latter two.
_PROD_WAIT_BUCKET_STATUSES = (
    _TESTER_APPROVED_STATUSES | _AWAITING_PROD_CONFIRMATION_STATUSES
)

_IMAGE_EXTS = {".png", ".jpg", ".jpeg", ".gif", ".webp"}
_SUMMARY_MAX_CHARS = 280


def _extract_problem_summary(readme_path: Path) -> str:
    """Pull the first ~280 chars of the Problem section.

    Tries multiple heading variants so slightly-off README templates still
    yield summaries. Falls back to empty string if nothing matches.
    """
    try:
        text = readme_path.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return ""
    for pattern in (
        r"^##\s*1\.\s*Problem\b.*$",
        r"^##\s*Problem\b.*$",
        r"^#\s*1\.\s*Problem\b.*$",
        r"^#\s*Problem\b.*$",
    ):
        m = re.search(pattern, text, re.MULTILINE)
        if m:
            rest = text[m.end():]
            next_h = re.search(r"^#{1,3}\s+", rest, re.MULTILINE)
            body = rest[:next_h.start()] if next_h else rest
            body = re.sub(r"<!--.*?-->", "", body, flags=re.DOTALL).strip()
            body = re.sub(r"\s+", " ", body)
            if body:
                return body[:_SUMMARY_MAX_CHARS]
    return ""


def _list_note_files(item_dir: Path) -> list[dict]:
    notes = item_dir / "notes"
    if not notes.is_dir():
        return []
    return [
        {"name": p.name, "ext": p.suffix.lower(), "is_image": p.suffix.lower() in _IMAGE_EXTS}
        for p in sorted(notes.iterdir()) if p.is_file()
    ]


def _item_card(data: dict, *, stage_key: str, fallback_name: str,
               summary: str, notes: list[dict]) -> dict:
    """Build the per-item dict the navigator templates consume.

    Shared by the file-glob path (_read_stage_folder) and the DB path
    (_read_stages_db) so both backends render identical cards.
    """
    # Hold-state drift detector. Invariant:
    # (held_ts AND NOT resumed_ts) ⇔ (status == "on_hold").
    # If the stored state breaks this, log a WARNING and bucket the item
    # as on_hold (the safer choice — held_ts being set is operator intent).
    # Does NOT modify the stored item from a read path (concurrent-write race risk).
    currently_held = bool(data.get("held_ts")) and not bool(data.get("resumed_ts"))
    is_on_hold = data.get("status") == "on_hold"
    if currently_held != is_on_hold:
        log.warning(
            "hold-state drift detected slug=%s status=%r held_ts=%r resumed_ts=%r — bucketing as on_hold",
            data.get("slug") or fallback_name,
            data.get("status"), data.get("held_ts"), data.get("resumed_ts"),
        )
        # Shallow copy with status overridden so any in-memory caches don't
        # see the mutation.
        data = {**data, "status": "on_hold"}

    image_count = sum(1 for n in notes if n["is_image"])
    # Carry full unanswered-question objects so the index view can build
    # the per-page registry without re-loading the item.
    unanswered = [
        q for q in (data.get("claude_questions") or [])
        if not q.get("answered_ts")
    ]
    return {
        "slug":                       data.get("slug") or fallback_name,
        "title":                      data.get("title") or fallback_name,
        "created":                    data.get("created") or "",
        "completed":                  (data.get("execution") or {}).get("completed_ts") or "",
        "status":                     data.get("status") or "",
        "tags":                       data.get("tags") or [],
        "stage_dir":                  stage_key,
        "summary":                    summary,
        "notes":                      notes,
        "image_count":                image_count,
        "extra_image_count":          max(0, image_count - 3),
        "unanswered_questions":       unanswered,
        "unanswered_questions_count": len(unanswered),
        # Default to "django" for legacy items missing the field — matches
        # _common.py's new_item_json default and the form's default.
        "work_type":                  data.get("work_type") or "django",
        "hold_reason":                data.get("hold_reason") or "",
        "hold_prev_status":           data.get("hold_prev_status") or "",
        # QA fields surfaced to the UI (post-execution lifecycle)
        "qa_email_sent_ts":           ((data.get("qa") or {}).get("email_sent_ts") or ""),
        # Raw token only exists in json mode; DB mode stores a hash, so the
        # template falls back to the owner-session checklist link.
        "qa_email_token":             ((data.get("qa") or {}).get("email_token") or ""),
        "qa_tester_approved_ts":      ((data.get("qa") or {}).get("tester_approved_ts") or ""),
        "qa_merge_blocked_reason":    ((data.get("qa") or {}).get("merge_blocked_reason") or ""),
        "qa_merge_commit_sha":        ((data.get("qa") or {}).get("merge_commit_sha") or ""),
        "qa_rejected_reason":         ((data.get("qa") or {}).get("rejected_reason") or ""),
        "qa_rejected_from_status":    ((data.get("qa") or {}).get("rejected_from_status") or ""),
        "qa_force_complete_reason":   ((data.get("qa") or {}).get("force_complete_reason") or ""),
        "qa_force_complete_by":       ((data.get("qa") or {}).get("force_complete_by") or ""),
        "qa_force_complete_ts":       ((data.get("qa") or {}).get("force_complete_ts") or ""),
        # qa-flow-for-pipeline-tooling-items (2026-06-14): "branch" (default)
        # or "test_server" — controls Prepare-my-test button visibility.
        "qa_surface":                 data.get("qa_surface") or "branch",
        "qa_revision_history":        list((data.get("qa") or {}).get("revision_history") or []),
        "revision_rounds":            len(((data.get("qa") or {}).get("revision_history") or [])),
        "tester_name":                ((data.get("tester") or {}).get("name") or ""),
        "tester_email":               ((data.get("tester") or {}).get("email") or ""),
        # Fan-out agent state surfaced to the UI (Phase 1.5).
        "agent_pid_alive":            bool(
            ((data.get("execution") or {}).get("agent") or {}).get("pid_alive")
        ),
        "agent_started_ts":           (
            ((data.get("execution") or {}).get("agent") or {}).get("started_ts") or ""
        ),
        "agent_pid":                  (
            ((data.get("execution") or {}).get("agent") or {}).get("pid") or 0
        ),
        "execution_error":            ((data.get("execution") or {}).get("error") or ""),
    }


def _read_stage_folder(stage_key: str, base: Path) -> list[dict]:
    if not base.is_dir():
        return []
    items = []
    for entry in base.iterdir():
        if not entry.is_dir() or entry.name.startswith("."):
            continue
        if stage_key == "approved" and entry.name == "Done":
            continue
        item_json = entry / "item.json"
        if not item_json.is_file():
            continue
        try:
            data = json.loads(item_json.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            continue
        items.append(_item_card(
            data,
            stage_key=stage_key,
            fallback_name=entry.name,
            summary=_extract_problem_summary(entry / "README.md"),
            notes=_list_note_files(entry),
        ))
    return items


# Statuses that bucket into Research\ — mirrors the physical-folder layout the
# json backend uses, so DB-mode cards carry the same stage_dir values.
_DB_RESEARCH_BUCKET = (
    _RESEARCH_STATUSES | _IN_REVIEW_STATUSES | _BACKLOG_STATUSES
)


def _stage_key_for_status(data: dict) -> str:
    status = data.get("status") or ""
    if status == "on_hold":
        status = data.get("hold_prev_status") or "research"
    if status in _DB_RESEARCH_BUCKET:
        return "research"
    if status == "proposal":
        return "proposals"
    # Terminal states bucket into "done" so the navigator doesn't surface them
    # in active flows. "rejected" was previously listed in _IN_REVIEW_STATUSES
    # (which made it appear under IN REVIEW); removing it from that set without
    # a dedicated branch here would let it default to "approved" (the wrong
    # bucket). Treat it as a terminal state alongside "done".
    if status in ("done", "rejected"):
        return "done"
    return "approved"


def _read_stages_db() -> tuple[list[dict], list[dict], list[dict], list[dict]]:
    """DB-backend equivalent of the four _read_stage_folder calls.

    Notes/summary still come from Z:\\ when it's readable (admin workstation);
    on servers the cards fall back to the snapshotted problem_summary column
    and an empty notes list.
    """
    from .models import PipelineItem

    buckets: dict[str, list[dict]] = {
        "research": [], "proposals": [], "approved": [], "done": [],
    }
    try:
        z_readable = _STAGE_TO_DIR["research"].is_dir()
    except OSError:
        z_readable = False

    for row in PipelineItem.objects.all():
        data = row.doc or {}
        if not data:
            continue
        stage_key = _stage_key_for_status(data)
        summary = row.problem_summary or ""
        notes: list[dict] = []
        if z_readable:
            readme_path = (data.get("readme_path") or "").strip()
            if readme_path:
                item_dir = Path(readme_path).parent
                if item_dir.is_dir():
                    notes = _list_note_files(item_dir)
                    if not summary:
                        summary = _extract_problem_summary(item_dir / "README.md")
        buckets[stage_key].append(_item_card(
            data,
            stage_key=stage_key,
            fallback_name=row.slug,
            summary=summary,
            notes=notes,
        ))
    return (buckets["research"], buckets["proposals"],
            buckets["approved"], buckets["done"])


def _sort_key_created(iso_str: str):
    if not iso_str:
        return datetime.min.replace(tzinfo=timezone.utc)
    try:
        s = iso_str.replace("Z", "+00:00") if iso_str.endswith("Z") else iso_str
        dt = datetime.fromisoformat(s)
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return dt
    except ValueError:
        return datetime.min.replace(tzinfo=timezone.utc)


def _scan_stages() -> dict:
    now = time.time()
    if _STAGE_CACHE["data"] is not None and (now - _STAGE_CACHE["ts"]) < _STAGE_TTL_SECONDS:
        return _STAGE_CACHE["data"]

    if pipeline_state.use_db():
        # DB backend: works from any host that can reach Postgres — no Z:\
        # dependency, so the old "Navigator only available on admin
        # workstation" guard doesn't apply here.
        research_items, proposals_items, approved_items, closed = _read_stages_db()
    else:
        # Guard (json backend only): WORKFLOW_ROOT (Z:\app) only exists on the
        # admin workstation. On Linux servers (test/prod), return an explicit
        # "use admin workstation" notice instead of scanning phantom relative
        # paths.
        if not _STAGE_TO_DIR["research"].is_dir():
            data = {"un_researched": [], "in_review": [], "on_hold": [], "backlog": [],
                    "proposals": [], "approved": [], "awaiting_qa": [],
                    "awaiting_prod_confirmation": [], "closed": [],
                    "error": "Navigator only available on admin workstation (Z:\\app not accessible)"}
            _STAGE_CACHE["ts"] = now
            _STAGE_CACHE["data"] = data
            return data

        research_items  = _read_stage_folder("research",  _STAGE_TO_DIR["research"])
        proposals_items = _read_stage_folder("proposals", _STAGE_TO_DIR["proposals"])
        approved_items  = _read_stage_folder("approved",  _STAGE_TO_DIR["approved"])
        closed          = _read_stage_folder("done",      _STAGE_TO_DIR["done"])

    un_researched  = [it for it in research_items if it["status"] in _RESEARCH_STATUSES]
    in_review      = [it for it in research_items if it["status"] in _IN_REVIEW_STATUSES]
    backlog        = [it for it in research_items if it["status"] in _BACKLOG_STATUSES]

    # On-hold items are pulled across ALL stage directories — an item paused
    # while approved (e.g. waiting on an external dependency) appears in the
    # On Hold bucket regardless of which stage folder it physically sits in.
    on_hold = (
        [it for it in research_items  if it["status"] in _ON_HOLD_STATUSES]
        + [it for it in proposals_items if it["status"] in _ON_HOLD_STATUSES]
        + [it for it in approved_items  if it["status"] in _ON_HOLD_STATUSES]
    )

    # Post-execution QA buckets pulled from approved-stage items.
    awaiting_qa = [
        it for it in approved_items if it["status"] in _AWAITING_QA_STATUSES
    ]
    awaiting_prod_confirmation = [
        it for it in approved_items if it["status"] in _PROD_WAIT_BUCKET_STATUSES
    ]

    # The proposals/approved buckets exclude items currently on hold or in
    # any post-execution QA state so the same slug doesn't render twice.
    proposals = [it for it in proposals_items if it["status"] not in _ON_HOLD_STATUSES]
    _hidden_from_approved = (
        _ON_HOLD_STATUSES
        | _AWAITING_QA_STATUSES
        | _PROD_WAIT_BUCKET_STATUSES
    )
    approved = [it for it in approved_items if it["status"] not in _hidden_from_approved]

    # Un-researched priority:
    #   1. User-pinned items (have a PipelineItemOrder.sort_key) come first,
    #      ordered by sort_key ascending (smaller = higher priority).
    #   2. Everything else defaults to OLDEST-FIRST (FIFO by created date).
    # To pin an item to the top, drag it up in the UI (writes a sort_key).
    # Items with no explicit sort_key naturally sort by age.
    order_map = dict(PipelineItemOrder.objects.values_list("slug", "sort_key"))
    DEFAULT_SORT_KEY = 1e12
    for it in un_researched:
        it["sort_key"] = order_map.get(it["slug"], DEFAULT_SORT_KEY)
    un_researched.sort(
        key=lambda it: (it["sort_key"], _sort_key_created(it["created"]).timestamp())
    )

    for bucket in (in_review, on_hold, backlog, proposals, approved,
                   awaiting_qa, awaiting_prod_confirmation):
        bucket.sort(key=lambda it: _sort_key_created(it["created"]), reverse=True)
    closed.sort(key=lambda it: _sort_key_created(it["completed"] or it["created"]), reverse=True)

    data = {
        "un_researched": un_researched,
        "in_review": in_review,
        "on_hold": on_hold,
        "backlog": backlog,
        "proposals": proposals,
        "approved": approved,
        "awaiting_qa": awaiting_qa,
        "awaiting_prod_confirmation": awaiting_prod_confirmation,
        "closed": closed,
        "error": "",
    }
    _STAGE_CACHE["ts"] = now
    _STAGE_CACHE["data"] = data
    return data


def _scan_stages_safe() -> dict:
    try:
        return _scan_stages()
    except Exception as e:
        log.exception("mypipeline._scan_stages failed: %s", e)
        return {"un_researched": [], "in_review": [], "on_hold": [], "backlog": [],
                "proposals": [], "approved": [], "closed": [], "error": str(e)}


def _invalidate_stage_cache() -> None:
    _STAGE_CACHE["ts"] = 0.0
    _STAGE_CACHE["data"] = None


def _owner_emails() -> set[str]:
    raw = getattr(settings, "WORKFLOW_OWNER_EMAILS", "theresa.morgan@olympusproperty.com")
    return {e.strip().lower() for e in raw.split(",") if e.strip()}


def _require_owner(request) -> str:
    email = (request.user.email or "").strip().lower()
    if not email or email not in _owner_emails():
        raise PermissionDenied("Not an owner of this pipeline.")
    return email


def _draft_dir(draft_id) -> Path:
    return WORKFLOW_ROOT / "Research" / ".drafts" / str(draft_id)


def _safe_name(name: str) -> str:
    base = Path(name).name
    cleaned = SAFE_FILENAME_RE.sub("_", base)[:120]
    return cleaned or "upload"


def _current_draft_or_new(email: str) -> PipelineDraft:
    draft = (
        PipelineDraft.objects
        .filter(owner_email=email, promoted_to_slug__isnull=True)
        .order_by("-updated_ts")
        .first()
    )
    if draft is None:
        draft = PipelineDraft.objects.create(owner_email=email)
        _draft_dir(draft.id).mkdir(parents=True, exist_ok=True)
    return draft


def _list_attachments(draft_id) -> list[dict]:
    d = _draft_dir(draft_id)
    if not d.is_dir():
        return []
    return [
        {"name": p.name, "size": p.stat().st_size}
        for p in sorted(d.iterdir())
        if p.is_file()
    ]


def _safe_slug(base: str, existing_check):
    """Pick the first slug `base`, `base-2`, `base-3`, ... that is not a
    Windows reserved name and passes `existing_check(slug) == False`.
    """
    slug = base
    suffix = 2
    while suffix <= 100:
        if slug.lower() not in WINDOWS_RESERVED_STEMS and not existing_check(slug):
            return slug
        slug = f"{base}-{suffix}"
        suffix += 1
    return None


@login_required
@ensure_csrf_cookie
def index(request):
    email = _require_owner(request)

    if request.method == "POST":
        try:
            data = json.loads(request.body or b"{}")
        except json.JSONDecodeError:
            return JsonResponse({"error": "invalid JSON"}, status=400)
        draft = _current_draft_or_new(email)
        draft.title = (data.get("title") or "").strip()[:200]
        job_type = data.get("job_type", "fix")
        draft.job_type = job_type if job_type in dict(PipelineDraft.JOB_TYPE_CHOICES) else "fix"
        work_type = data.get("work_type", "django")
        draft.work_type = work_type if work_type in dict(PipelineDraft.WORK_TYPE_CHOICES) else "django"
        draft.problem = (data.get("problem") or "").strip()
        draft.save()
        return JsonResponse({
            "id": str(draft.id),
            "updated_ts": draft.updated_ts.isoformat(),
            "files": _list_attachments(draft.id),
        })

    # GET
    draft = _current_draft_or_new(email)
    stages = _scan_stages_safe()
    # Build the questions registry: { slug: [unanswered_question_dict, ...] }.
    # The badge HTML reads only the count from the per-item dict; the modal JS
    # reads the full list from this registry on click.
    registry = {}
    for bucket_name, bucket in stages.items():
        if not isinstance(bucket, list):
            continue
        for it in bucket:
            qs = it.get("unanswered_questions") or []
            if qs:
                registry[it["slug"]] = qs
    return render(request, "mypipeline/index.html", {
        "page": "my-pipeline",
        "draft": draft,
        "files": _list_attachments(draft.id),
        "job_type_choices": PipelineDraft.JOB_TYPE_CHOICES,
        "work_type_choices": PipelineDraft.WORK_TYPE_CHOICES,
        "current_work_type": draft.work_type or "django",
        "stages": stages,
        "claude_questions_registry_json": json.dumps(registry),
        "pipeline_fanout_enabled": bool(getattr(settings, "PIPELINE_FANOUT_ENABLED", False)),
    })


@login_required
@require_http_methods(["POST"])
def upload(request, draft_id):
    email = _require_owner(request)
    draft = get_object_or_404(
        PipelineDraft, id=draft_id, owner_email=email, promoted_to_slug__isnull=True
    )

    files = request.FILES.getlist("files") or []
    if not files:
        return JsonResponse({"error": "no files"}, status=400)

    draft_path = _draft_dir(draft.id)
    draft_path.mkdir(parents=True, exist_ok=True)
    existing = [p for p in draft_path.iterdir() if p.is_file()]
    if len(existing) + len(files) > MAX_FILES_PER_DRAFT:
        return JsonResponse({"error": f"max {MAX_FILES_PER_DRAFT} files per draft"}, status=413)

    for f in files:
        if f.size > MAX_FILE_BYTES:
            return JsonResponse(
                {"error": f"{f.name!r} exceeds {MAX_FILE_BYTES // (1024 * 1024)}MB"},
                status=413,
            )
        mime = (f.content_type or "").lower()
        ext = Path(f.name or "").suffix.lower()
        if mime not in ALLOWED_MIMES or ext not in ALLOWED_EXTENSIONS:
            return JsonResponse(
                {"error": f"{f.name!r}: unsupported (mime={mime!r}, ext={ext!r})"},
                status=415,
            )
        stored = f"{uuid.uuid4().hex[:8]}_{_safe_name(f.name)}"
        with (draft_path / stored).open("wb") as w:
            for chunk in f.chunks():
                w.write(chunk)

    log.info("mypipeline.upload draft=%s user=%s files=%d", draft.id, email, len(files))
    return JsonResponse({"files": _list_attachments(draft.id)})


@login_required
@require_http_methods(["POST"])
def delete_attachment(request, draft_id):
    """Delete one attachment from a draft's staging dir.

    POST JSON: {"name": "<exact filename as listed>"}
    Refuses if the resolved path escapes the draft's staging dir.
    """
    email = _require_owner(request)
    draft = get_object_or_404(
        PipelineDraft, id=draft_id, owner_email=email, promoted_to_slug__isnull=True
    )

    try:
        body = json.loads(request.body or b"{}")
    except json.JSONDecodeError:
        return JsonResponse({"error": "invalid JSON"}, status=400)

    name = (body.get("name") or "").strip()
    if not name:
        return JsonResponse({"error": "name is required"}, status=400)

    # Disallow path separators and parent-dir traversal in the supplied name.
    if "/" in name or "\\" in name or name in (".", ".."):
        return JsonResponse({"error": "invalid filename"}, status=400)

    draft_path = _draft_dir(draft.id).resolve()
    target = (draft_path / name).resolve()
    try:
        target.relative_to(draft_path)
    except ValueError:
        return JsonResponse({"error": "path escape"}, status=400)

    if not target.is_file():
        return JsonResponse({"error": f"no such attachment: {name}"}, status=404)

    try:
        target.unlink()
    except OSError as e:
        return JsonResponse({"error": f"delete failed: {e}"}, status=500)

    log.info("mypipeline.delete_attachment draft=%s user=%s name=%s",
             draft.id, email, name)
    return JsonResponse({"files": _list_attachments(draft.id)})


@login_required
@require_http_methods(["POST"])
def refine(request, draft_id):
    email = _require_owner(request)
    draft = get_object_or_404(
        PipelineDraft, id=draft_id, owner_email=email, promoted_to_slug__isnull=True
    )
    try:
        payload = json.loads(request.body or b"{}")
    except json.JSONDecodeError:
        return JsonResponse({"error": "invalid JSON"}, status=400)
    guidance = (payload.get("guidance") or "").strip()[:4000]

    api_key = getattr(settings, "ANTHROPIC_API_KEY", "")
    if not api_key:
        return JsonResponse(
            {"error": "AI refinement unavailable (no API key configured)"}, status=503
        )

    import anthropic
    model = getattr(settings, "MYPIPELINE_REFINE_MODEL", "claude-sonnet-4-6")
    max_tokens = int(getattr(settings, "MYPIPELINE_REFINE_MAX_TOKENS", 1200))
    client = anthropic.Anthropic(api_key=api_key, timeout=30.0)

    system = (
        "You are Olly, helping Theresa draft a pipeline proposal. "
        f"Current job type: {draft.job_type.upper()}. {job_type_blurb(draft.job_type)} "
        "ALSO classify the work as one of: "
        "'django' (touches the olympus-django-app repo — views, models, templates, "
        "settings, migrations, the dashboard / mypipeline apps); or "
        "'automation' (standalone Z:\\ work only — scheduler config, Selenium scripts, "
        "file movers, monitors; no Django code). "
        "Default to 'django' if ambiguous (safer fallback). "
        "Your entire response must be a single JSON object and NOTHING else. "
        "No preamble. No markdown. No code fences. No trailing commentary. "
        "Exact shape:\n"
        '{"title": "...", "problem": "...", "suggested_work_type": "django|automation", "notes": "short coaching"}'
    )
    user = f"Title: {draft.title}\n\nProblem: {draft.problem}\n\nGuidance: {guidance or '(none)'}"

    try:
        resp = client.messages.create(
            model=model,
            max_tokens=max_tokens,
            system=system,
            messages=[{"role": "user", "content": user}],
        )
    except Exception as e:
        log.exception("mypipeline.refine failed: %s", e)
        return JsonResponse({"error": "Olly call failed; try again."}, status=502)

    text = "".join(b.text for b in resp.content if getattr(b, "type", None) == "text")
    parsed = _parse_refine_json(text)
    if parsed is None:
        log.warning("mypipeline.refine unparseable output: %r", text[:400])
        return JsonResponse(
            {"error": "Olly returned unparseable text", "raw": text[:500]}, status=502
        )
    return JsonResponse(parsed)


_CODE_FENCE_RE = re.compile(r"```(?:json)?\s*(.*?)\s*```", re.DOTALL | re.IGNORECASE)


def _parse_refine_json(text: str) -> dict | None:
    """Robust JSON extraction for Claude's replies.

    Handles:
      1. Raw JSON
      2. JSON wrapped in ```json ... ``` or ``` ... ```
      3. JSON with a prose preamble (e.g. "Here is the refined text:\n{...}")
    """
    if not text:
        return None
    # 1. Try raw
    try:
        return json.loads(text)
    except json.JSONDecodeError:
        pass
    # 2. Strip code fences
    m = _CODE_FENCE_RE.search(text)
    if m:
        try:
            return json.loads(m.group(1))
        except json.JSONDecodeError:
            pass
    # 3. Find first { and matching last }
    start = text.find("{")
    end = text.rfind("}")
    if start != -1 and end != -1 and end > start:
        try:
            return json.loads(text[start:end + 1])
        except json.JSONDecodeError:
            pass
    return None


@login_required
@require_http_methods(["POST"])
def promote(request, draft_id):
    email = _require_owner(request)
    draft = get_object_or_404(
        PipelineDraft, id=draft_id, owner_email=email, promoted_to_slug__isnull=True
    )
    if not draft.title.strip() or not draft.problem.strip():
        return JsonResponse(
            {"error": "Title and problem are required before promoting."}, status=400
        )

    # Write to a temporary staging subfolder first; atomic rename to the final
    # slug only after every file lands. Minimises the partial-failure window.
    research_dir = WORKFLOW_ROOT / "Research"
    research_dir.mkdir(parents=True, exist_ok=True)

    staging_name = f".promoting-{draft.id.hex[:12]}"
    staging_target = research_dir / staging_name
    if staging_target.exists():
        shutil.rmtree(staging_target, ignore_errors=True)
    staging_target.mkdir(parents=True, exist_ok=False)

    base = slugify(draft.title)[:50] or f"draft-{draft.id.hex[:8]}"
    slug = _safe_slug(base, lambda s: (research_dir / s).exists())
    if slug is None:
        shutil.rmtree(staging_target, ignore_errors=True)
        return JsonResponse({"error": "Cannot resolve slug collision."}, status=500)

    now_iso = datetime.now(timezone.utc).astimezone().isoformat(timespec="seconds")
    item_json = {
        "slug": slug,
        "title": draft.title,
        "created": now_iso,
        "status": "research",
        "owner": "claude",
        "reviewers": {
            "gpt":    {"verdict": None, "ts": None, "model": None},
            "claude": {"verdict": None, "ts": None, "model": None},
        },
        "approval": {
            "email_sent_ts": None, "email_token": None,
            "approved_ts": None, "approved_by": None, "reject_reason": None,
        },
        "execution": {"started_ts": None, "completed_ts": None, "commit_refs": []},
        # Two-bucket classification — django / automation.
        # Drives session-launcher behaviour at /my-pipeline/.
        "work_type": draft.work_type or "django",
        "classification_history": [],
        "tags": ["intake", draft.job_type, draft.work_type or "django"],
    }
    try:
        (staging_target / "item.json").write_text(json.dumps(item_json, indent=2), encoding="utf-8")
        (staging_target / "README.md").write_text(
            render_readme(
                draft.job_type,
                title=draft.title,
                slug=slug,
                created=now_iso,
                problem=draft.problem,
            ),
            encoding="utf-8",
        )
        (staging_target / "notes").mkdir()
        (staging_target / "reviews").mkdir()

        draft_staging = _draft_dir(draft.id)
        if draft_staging.exists():
            for p in list(draft_staging.iterdir()):
                if p.is_file():
                    shutil.move(str(p), str(staging_target / "notes" / p.name))
            try:
                draft_staging.rmdir()
            except OSError:
                pass

        final_target = research_dir / slug
        if final_target.exists():
            shutil.rmtree(staging_target, ignore_errors=True)
            return JsonResponse(
                {"error": "Slug conflict during finalisation; please retry."}, status=409
            )
        # On Z:\ (network share) the rename can race AV/indexer holding handles
        # on freshly-written files inside staging_target — retry briefly.
        for attempt, delay in enumerate((0, 0.5, 1.0, 2.0)):
            if delay:
                time.sleep(delay)
            try:
                staging_target.rename(final_target)
                break
            except PermissionError:
                if attempt == 3:
                    raise

        with transaction.atomic():
            draft.promoted_to_slug = slug
            draft.save(update_fields=["promoted_to_slug", "updated_ts"])

        if pipeline_state.use_db():
            try:
                pipeline_state.save_item(
                    item_json, readme_path=str(final_target / "README.md"))
            except Exception:
                log.exception("mypipeline.promote: db row create failed for %s", slug)

        log.info("mypipeline.promote draft=%s -> %s user=%s", draft.id, slug, email)
        _invalidate_stage_cache()
        return JsonResponse({"slug": slug})
    except Exception as e:
        shutil.rmtree(staging_target, ignore_errors=True)
        log.exception("mypipeline.promote failed: %s", e)
        return JsonResponse({"error": f"Promote failed: {e}"}, status=500)


# ═══════════════════════════════════════════════════════════════════════
# Stage navigator endpoints (note_file, approve_item, reject_item, reorder)
# ═══════════════════════════════════════════════════════════════════════

# workflow/actions.py is a real Django app in this project; it handles its
# OWN Z:\app\workflow\ sys.path injection internally for _common lookup.
# No path hacks needed here.
from workflow import actions as wf_actions


@login_required
@require_http_methods(["POST"])
def add_feedback(request, stage, slug):
    """Append a timestamped feedback note to <item_dir>/notes/review_feedback.md.

    POST JSON: {"note": "..."}.
    """
    email = _require_owner(request)
    if stage not in _ALLOWED_STAGES:
        return JsonResponse({"error": "unknown stage"}, status=400)
    if not SLUG_RE.match(slug):
        return JsonResponse({"error": "invalid slug"}, status=400)

    base = _STAGE_TO_DIR[stage].resolve()
    item_dir = (base / slug).resolve()
    try:
        item_dir.relative_to(base)
    except ValueError:
        return JsonResponse({"error": "path escape"}, status=400)
    if not item_dir.is_dir():
        return JsonResponse({"error": "not found"}, status=404)

    try:
        payload = json.loads(request.body or b"{}")
    except json.JSONDecodeError:
        return JsonResponse({"error": "invalid JSON"}, status=400)
    note = (payload.get("note") or "").strip()[:10000]
    if not note:
        return JsonResponse({"error": "note required"}, status=400)

    notes_dir = item_dir / "notes"
    notes_dir.mkdir(parents=True, exist_ok=True)
    feedback_path = notes_dir / "review_feedback.md"
    ts = datetime.now(timezone.utc).astimezone().isoformat(timespec="seconds")
    entry = f"\n---\n### {ts} — {email}\n\n{note}\n"
    try:
        with feedback_path.open("a", encoding="utf-8") as f:
            if feedback_path.stat().st_size == 0:
                f.write("# Review Feedback\n\n"
                        "Timestamped notes from Theresa about this item. "
                        "Claude reads this file when picking up the item.\n")
            f.write(entry)
    except OSError as e:
        return JsonResponse({"error": f"write failed: {e}"}, status=500)

    _invalidate_stage_cache()
    log.info("mypipeline.add_feedback stage=%s slug=%s by=%s len=%d",
             stage, slug, email, len(note))
    return JsonResponse({"ok": True, "slug": slug, "stage": stage,
                         "bytes": len(entry)})


@login_required
@require_http_methods(["GET"])
def item_detail(request, stage, slug):
    """Return full item.json + README.md for a pipeline item.

    Used by the nav's click-to-open detail modal. Owner-gated; path-sandboxed.
    """
    _require_owner(request)
    if stage not in _ALLOWED_STAGES:
        raise Http404("unknown stage")
    if not SLUG_RE.match(slug):
        raise Http404("invalid slug")

    if pipeline_state.use_db():
        try:
            item = pipeline_state.load_item(slug)
        except pipeline_state.ItemNotFound:
            raise Http404("not found")
        # README / notes / feedback live on Z:\ — readable on the admin
        # workstation, gracefully empty on servers.
        readme = ""
        notes: list[dict] = []
        feedback = ""
        readme_path = (item.get("readme_path") or "").strip()
        if readme_path:
            p = Path(readme_path)
            try:
                if p.is_file():
                    readme = p.read_text(encoding="utf-8", errors="replace")
                item_dir = p.parent
                if item_dir.is_dir():
                    notes = _list_note_files(item_dir)
                    fb_path = item_dir / "notes" / "review_feedback.md"
                    if fb_path.is_file():
                        feedback = fb_path.read_text(encoding="utf-8", errors="replace")
            except OSError:
                pass
        return JsonResponse({
            "slug": slug,
            "stage": stage,
            "item": item,
            "readme": readme,
            "notes": notes,
            "feedback": feedback,
        })

    base = _STAGE_TO_DIR[stage].resolve()
    item_dir = (base / slug).resolve()
    try:
        item_dir.relative_to(base)
    except ValueError:
        raise Http404("path escape")
    if not item_dir.is_dir():
        raise Http404("not found")

    item = {}
    try:
        item = json.loads((item_dir / "item.json").read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        pass

    readme = ""
    try:
        readme = (item_dir / "README.md").read_text(encoding="utf-8", errors="replace")
    except OSError:
        pass

    notes = _list_note_files(item_dir)

    # Load existing review feedback if present
    feedback = ""
    fb_path = item_dir / "notes" / "review_feedback.md"
    if fb_path.is_file():
        try:
            feedback = fb_path.read_text(encoding="utf-8", errors="replace")
        except OSError:
            pass

    return JsonResponse({
        "slug": slug,
        "stage": stage,
        "item": item,
        "readme": readme,
        "notes": notes,
        "feedback": feedback,
    })


@login_required
@require_http_methods(["GET"])
def note_file(request, stage, slug, filename):
    """Serve an image from <stage>/<slug>/notes/<filename> inline.

    Images only (_IMAGE_EXTS: png/jpg/jpeg/gif/webp). PDFs/text notes are
    intentionally out of scope for this iteration.

    Four independent path-traversal guards: stage whitelist + slug regex +
    image-extension whitelist + .resolve().relative_to(base) containment.
    """
    _require_owner(request)
    if stage not in _ALLOWED_STAGES:
        raise Http404("unknown stage")
    if not SLUG_RE.match(slug):
        raise Http404("invalid slug")
    ext = Path(filename).suffix.lower()
    if ext not in _IMAGE_EXTS:
        raise Http404("disallowed extension")
    if "/" in filename or "\\" in filename or ".." in filename:
        raise Http404("bad filename")

    base = _STAGE_TO_DIR[stage].resolve()
    target = (base / slug / "notes" / filename).resolve()
    try:
        target.relative_to(base)
    except ValueError:
        raise Http404("path escape")
    if not target.is_file():
        raise Http404("not found")

    mtype, _ = mimetypes.guess_type(str(target))
    resp = FileResponse(
        target.open("rb"),
        as_attachment=False,
        content_type=mtype or "application/octet-stream",
    )
    resp["Cache-Control"] = "private, max-age=60"
    return resp


@login_required
@require_http_methods(["POST"])
def approve_item(request, slug):
    email = _require_owner(request)
    if not SLUG_RE.match(slug):
        return JsonResponse({"error": "invalid slug"}, status=400)
    try:
        result = wf_actions.approve(slug, approver=email)
    except wf_actions.WorkflowActionError as e:
        return JsonResponse({"error": str(e)}, status=409)

    event_logged = True
    try:
        PipelineApprovalEvent.objects.create(
            slug=slug, decision="approve", approver_email=email, note=""
        )
    except Exception as e:
        event_logged = False
        log.exception("mypipeline.approve ledger insert failed slug=%s: %s", slug, e)

    # When an item leaves un-researched (promoted to approved), drop its order row.
    PipelineItemOrder.objects.filter(slug=slug).delete()

    _invalidate_stage_cache()
    log.info(
        "mypipeline.approve slug=%s by=%s already=%s event_logged=%s",
        slug, email,
        result.get("already", False) if isinstance(result, dict) else False,
        event_logged,
    )
    return JsonResponse({
        "ok": True,
        "slug": slug,
        "title": (result or {}).get("title", slug),
        "already": (result or {}).get("already", False),
        "event_logged": event_logged,
    })


@login_required
@require_http_methods(["POST"])
def reject_item(request, slug):
    email = _require_owner(request)
    if not SLUG_RE.match(slug):
        return JsonResponse({"error": "invalid slug"}, status=400)
    try:
        payload = json.loads(request.body or b"{}")
    except json.JSONDecodeError:
        return JsonResponse({"error": "invalid JSON"}, status=400)
    reason = (payload.get("reason") or "").strip()[:2000]
    if not reason:
        return JsonResponse({"error": "reason required"}, status=400)

    try:
        result = wf_actions.reject(slug, reason=reason, rejector=email)
    except wf_actions.WorkflowActionError as e:
        return JsonResponse({"error": str(e)}, status=409)

    event_logged = True
    try:
        PipelineApprovalEvent.objects.create(
            slug=slug, decision="reject", approver_email=email, note=reason
        )
    except Exception as e:
        event_logged = False
        log.exception("mypipeline.reject ledger insert failed slug=%s: %s", slug, e)

    _invalidate_stage_cache()
    log.info(
        "mypipeline.reject slug=%s by=%s reason_len=%d event_logged=%s",
        slug, email, len(reason), event_logged,
    )
    return JsonResponse({
        "ok": True,
        "slug": slug,
        "title": (result or {}).get("title", slug),
        "event_logged": event_logged,
    })


@login_required
@require_http_methods(["POST"])
def toggle_hold(request, slug):
    """Toggle an item between its working status and on_hold.

    Items can be held from Research/, Proposals/, or Approved/. Resume
    restores the previous status (held in ``hold_prev_status``) and writes
    ``resumed_ts``.

    POST JSON: {"action": "hold"|"resume", "reason": "<freeform>"}
    If action omitted, we toggle based on current status. ``reason`` is
    captured on hold and shown on the on-hold card.
    """
    _require_owner(request)
    if not SLUG_RE.match(slug):
        return JsonResponse({"error": "invalid slug"}, status=400)

    item_path = None
    if pipeline_state.use_db():
        try:
            data = pipeline_state.load_item(slug)
        except pipeline_state.ItemNotFound:
            return JsonResponse({"error": "not found"}, status=404)
    else:
        # Search all three working stage dirs — Research/, Proposals/, Approved/.
        # First match wins (slugs are unique per directory by convention).
        item_dir = None
        for stage_key in ("research", "proposals", "approved"):
            base = _STAGE_TO_DIR[stage_key].resolve()
            candidate = (base / slug).resolve()
            try:
                candidate.relative_to(base)
            except ValueError:
                continue
            if candidate.is_dir() and (candidate / "item.json").is_file():
                item_dir = candidate
                break
        if item_dir is None:
            return JsonResponse({"error": "not found"}, status=404)

        item_path = item_dir / "item.json"
        try:
            data = json.loads(item_path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError) as e:
            return JsonResponse({"error": f"cannot read item.json: {e}"}, status=500)

    current = data.get("status") or ""
    try:
        body = json.loads(request.body or b"{}")
    except json.JSONDecodeError:
        body = {}
    action = (body.get("action") or "").strip().lower()
    reason = (body.get("reason") or "").strip()

    # An item is hold-eligible from any working status (research, in-review,
    # proposal, or approved). Closed items aren't.
    active_statuses = (
        _RESEARCH_STATUSES | _IN_REVIEW_STATUSES
        | {"validated", "approved"}
    )

    # All hold/resume mutations route through the _hold helper module so the
    # invariant (held_ts AND NOT resumed_ts) ⇔ (status == "on_hold") is the
    # responsibility of one place. See mypipeline/_hold.py.
    from ._hold import set_held, set_resumed

    if action == "hold":
        if current not in active_statuses:
            return JsonResponse(
                {"error": f"cannot hold from status {current!r}"}, status=409,
            )
        set_held(data, reason=reason)
    elif action == "resume":
        if current != "on_hold":
            return JsonResponse(
                {"error": f"cannot resume from status {current!r}"}, status=409,
            )
        set_resumed(data)
        # Drop the stale reason on resume so it doesn't carry into the next hold
        data.pop("hold_reason", None)
    else:
        # Auto-toggle
        if current == "on_hold":
            set_resumed(data)
            data.pop("hold_reason", None)
            action = "resume"
        elif current in active_statuses:
            set_held(data, reason=reason)
            action = "hold"
        else:
            return JsonResponse(
                {"error": f"cannot toggle hold from status {current!r}"}, status=409,
            )

    try:
        if item_path is None:
            pipeline_state.save_item(data)
        else:
            item_path.write_text(json.dumps(data, indent=2), encoding="utf-8")
    except OSError as e:
        return JsonResponse({"error": f"failed to write item.json: {e}"}, status=500)

    _invalidate_stage_cache()
    log.info("mypipeline.toggle_hold slug=%s action=%s new_status=%s reason=%r",
             slug, action, data["status"], reason)
    return JsonResponse({"ok": True, "slug": slug, "action": action,
                         "new_status": data["status"]})


@login_required
@require_http_methods(["POST"])
def toggle_backlog(request, slug):
    """Toggle an item between active research and backlog.

    POST JSON (optional): {"action": "park"|"resume"}.
    If action omitted, toggles based on current status.

    "park" — move from research/in-review/on_hold → backlog (preserve prior
    status under ``backlog_prev_status`` so resume can restore it).
    "resume" — restore from backlog to the prior status (default: research).
    """
    _require_owner(request)
    if not SLUG_RE.match(slug):
        return JsonResponse({"error": "invalid slug"}, status=400)

    item_path = None
    if pipeline_state.use_db():
        try:
            data = pipeline_state.load_item(slug)
        except pipeline_state.ItemNotFound:
            return JsonResponse({"error": "not found"}, status=404)
    else:
        base = _STAGE_TO_DIR["research"].resolve()
        item_dir = (base / slug).resolve()
        try:
            item_dir.relative_to(base)
        except ValueError:
            return JsonResponse({"error": "path escape"}, status=400)
        if not item_dir.is_dir():
            return JsonResponse({"error": "not found"}, status=404)

        item_path = item_dir / "item.json"
        try:
            data = json.loads(item_path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError) as e:
            return JsonResponse({"error": f"cannot read item.json: {e}"}, status=500)

    current = data.get("status") or ""
    try:
        body = json.loads(request.body or b"{}")
    except json.JSONDecodeError:
        body = {}
    action = (body.get("action") or "").strip().lower()

    parkable = _RESEARCH_STATUSES | _IN_REVIEW_STATUSES | _ON_HOLD_STATUSES
    now_iso = datetime.now(timezone.utc).astimezone().isoformat(timespec="seconds")

    if action == "park":
        if current not in parkable:
            return JsonResponse(
                {"error": f"cannot park from status {current!r}"}, status=409,
            )
        data.setdefault("backlog_prev_status", current)
        data["status"] = "backlog"
        data["backlogged_ts"] = now_iso
    elif action == "resume":
        if current != "backlog":
            return JsonResponse(
                {"error": f"cannot resume backlog from status {current!r}"}, status=409,
            )
        prev = data.pop("backlog_prev_status", None) or "research"
        data["status"] = prev
        data["backlog_resumed_ts"] = now_iso
    else:
        if current == "backlog":
            prev = data.pop("backlog_prev_status", None) or "research"
            data["status"] = prev
            data["backlog_resumed_ts"] = now_iso
            action = "resume"
        elif current in parkable:
            data.setdefault("backlog_prev_status", current)
            data["status"] = "backlog"
            data["backlogged_ts"] = now_iso
            action = "park"
        else:
            return JsonResponse(
                {"error": f"cannot toggle backlog from status {current!r}"}, status=409,
            )

    try:
        if item_path is None:
            pipeline_state.save_item(data)
        else:
            item_path.write_text(json.dumps(data, indent=2), encoding="utf-8")
    except OSError as e:
        return JsonResponse({"error": f"failed to write item.json: {e}"}, status=500)

    _invalidate_stage_cache()
    log.info("mypipeline.toggle_backlog slug=%s action=%s new_status=%s",
             slug, action, data["status"])
    return JsonResponse({"ok": True, "slug": slug, "action": action,
                         "new_status": data["status"]})


# ─────────────────────────────────────────────────────────────────────────
# QA gate endpoints (Components 5 + 7). See plan
# C:\Users\Administrator\.claude\plans\i-am-confused-again-foamy-squid.md.
# ─────────────────────────────────────────────────────────────────────────

# Whitelist for prod-confirm endpoint per memory
# feedback_no_prod_deploy_without_explicit_approval.md.
_PROD_CONFIRM_ALLOWED = {
    "theresa.morgan@olympusproperty.com",
    "rohit.dadlani@olympusproperty.com",
    "morgan.smith@olympusproperty.com",
}


def _load_approved_item(slug: str):
    """Load a post-approval item's state dict and return
    (data, item_dir, item_path, err).

    json backend: locates item.json under Approved/<slug>/ (path-sandboxed).
    db backend:   loads the dict from web_ai.pipeline_item; item_dir and
                  item_path come back as None — _save_item_json understands
                  that sentinel and writes through mypipeline.state instead.
    Each endpoint's own status guard still applies either way.
    """
    if not SLUG_RE.match(slug):
        return None, None, None, JsonResponse({"error": "invalid slug"}, status=400)

    if pipeline_state.use_db():
        try:
            data = pipeline_state.load_item(slug)
        except pipeline_state.ItemNotFound:
            return None, None, None, JsonResponse({"error": "not found in Approved/"}, status=404)
        except Exception as e:
            log.exception("_load_approved_item db read failed slug=%s", slug)
            return None, None, None, JsonResponse(
                {"error": f"cannot read pipeline item: {e}"}, status=500)
        return data, None, None, None

    base = _STAGE_TO_DIR["approved"].resolve()
    item_dir = (base / slug).resolve()
    try:
        item_dir.relative_to(base)
    except ValueError:
        return None, None, None, JsonResponse({"error": "path escape"}, status=400)
    if not item_dir.is_dir():
        return None, None, None, JsonResponse({"error": "not found in Approved/"}, status=404)
    item_path = item_dir / "item.json"
    try:
        data = json.loads(item_path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as e:
        return None, None, None, JsonResponse(
            {"error": f"cannot read item.json: {e}"}, status=500)
    return data, item_dir, item_path, None


def _save_item_json(item_path, data):
    if item_path is None:
        # db backend — _load_approved_item returned the None sentinel.
        pipeline_state.save_item(data)
        return
    item_path.write_text(json.dumps(data, indent=2), encoding="utf-8")


def _fire_workflow_subprocess(script_name: str, *args: str) -> None:
    """Spawn one of the Z:\\app\\workflow\\ helpers in the background. Logs
    failures but doesn't raise — the endpoint already returned by the time
    this kicks off.

    qa-pass-merge-trigger-reliability (2026-06-14): redirects child stdout +
    stderr to a per-spawn file under Z:\\app\\logs\\spawns\\ instead of
    DEVNULL, so a child that dies before reaching its own error handling
    (bad interpreter, missing module, wrong host) leaves a diagnosable
    trace. Falls back to DEVNULL only when Z:\\ is unreachable so we never
    block a click on a transient SMB issue.
    """
    import datetime as _dt
    import subprocess
    from pathlib import Path as _P
    script = _P(r"Z:\app\workflow") / script_name
    cmd = [_sys.executable, str(script), *args]
    spawn_log_path = None
    log_handle = None
    try:
        spawn_dir = _P(r"Z:\app\logs\spawns")
        spawn_dir.mkdir(parents=True, exist_ok=True)
        ts = _dt.datetime.now(_dt.timezone.utc).strftime("%Y%m%dT%H%M%SZ")
        slug_arg = (args[0] if args else "noargs")
        safe_slug = "".join(c if (c.isalnum() or c in "-_") else "_" for c in slug_arg)[:80]
        spawn_log_path = spawn_dir / f"{script_name.replace('.py','')}-{safe_slug}-{ts}.log"
        log_handle = open(spawn_log_path, "w", encoding="utf-8")
    except (OSError, PermissionError) as exc:
        log.warning(
            "mypipeline: spawn-log redirect failed (%s); falling back to DEVNULL "
            "for %s — child failures will be silent.", exc, script_name,
        )
    try:
        subprocess.Popen(
            cmd,
            cwd=str(_P(r"c:\Users\Administrator\OneDrive - Olympus Property\Desktop\olympus-django-app")),
            stdout=(log_handle if log_handle else subprocess.DEVNULL),
            stderr=subprocess.STDOUT if log_handle else subprocess.DEVNULL,
        )
        if spawn_log_path:
            log.info("mypipeline: spawned %s (log: %s)", " ".join(cmd), spawn_log_path)
        else:
            log.info("mypipeline: spawned %s", " ".join(cmd))
    except Exception as exc:
        if log_handle:
            try:
                log_handle.close()
            except Exception:
                pass
        log.exception("mypipeline: failed to spawn %s: %s", script_name, exc)


@login_required
@require_http_methods(["POST"])
def qa_approve(request, slug):
    """Manual fallback for the ✅ Mark QA passed button on an awaiting_qa item.

    Flips qa.tester_approved_ts/by, status → tester_approved, then fires
    merge_to_ui_improvements.py as a subprocess. Used when the tester reply
    didn't get caught by the poller (lost email, tester busy, etc.).
    """
    _require_owner(request)
    data, item_dir, item_path, err = _load_approved_item(slug)
    if err is not None:
        return err

    current = data.get("status") or ""
    if current != "awaiting_qa":
        return JsonResponse(
            {"error": f"qa-approve requires status=awaiting_qa; got {current!r}"},
            status=409)

    qa = data.setdefault("qa", {})
    qa["tester_approved_ts"] = _now_iso()
    qa["tester_approved_by"] = (
        getattr(request.user, "email", "") or "manual-button"
    )
    data["status"] = "tester_approved"
    _save_item_json(item_path, data)
    _invalidate_stage_cache()
    log.info("mypipeline.qa_approve slug=%s by=%s", slug, qa["tester_approved_by"])
    # Fire the merge inline (not via cron) — the scheduler runs on a different
    # host that doesn't have the Django repo, so process_tester_approved.py
    # silently fails with `OSError: [WinError 267] The directory name is
    # invalid`. By spawning here on the workstation we always have DJANGO_REPO
    # accessible. _fire_workflow_subprocess is fire-and-forget so the click
    # returns immediately; merge_to_ui_improvements.py handles its own logging,
    # state writes, and email-to-Theresa on success/conflict.
    _fire_workflow_subprocess("merge_to_ui_improvements.py", slug)
    return JsonResponse({"ok": True, "slug": slug, "new_status": data["status"],
                         "merge_queued": True})


@login_required
@require_http_methods(["POST"])
def qa_override(request, slug):
    """⛔ Override the QA-tester step (for trivial low-risk changes).

    Records qa.override_*, status → tester_approved (so merge proceeds), then
    fires merge_to_ui_improvements.py. Reason is mandatory; recorded for audit.
    """
    _require_owner(request)
    data, item_dir, item_path, err = _load_approved_item(slug)
    if err is not None:
        return err

    current = data.get("status") or ""
    if current not in ("awaiting_qa", "approved", "in_progress"):
        return JsonResponse(
            {"error": f"qa-override invalid from status {current!r}"},
            status=409)

    try:
        body = json.loads(request.body or b"{}")
    except json.JSONDecodeError:
        body = {}
    reason = (body.get("reason") or "").strip()
    if not reason:
        return JsonResponse({"error": "reason is required"}, status=400)

    qa = data.setdefault("qa", {})
    qa["override_reason"] = reason
    qa["override_by"] = (
        getattr(request.user, "email", "") or "manual-button"
    )
    qa["override_ts"] = _now_iso()
    data["status"] = "tester_approved"
    _save_item_json(item_path, data)
    _invalidate_stage_cache()
    log.info("mypipeline.qa_override slug=%s by=%s reason=%r",
             slug, qa["override_by"], reason[:120])
    return JsonResponse({"ok": True, "slug": slug, "new_status": data["status"]})


# ─────────────────────────────────────────────────────────────────────────────
# One-click QA prep — "Prepare my test" on awaiting-QA cards.
# POST /my-pipeline/qa-prep/<slug>/start/  → worktree + dev server on a
# per-item port (background thread), GET …/status/ polls until ready,
# POST …/stop/ tears it all down. See mypipeline/qa_prep.py.
# ─────────────────────────────────────────────────────────────────────────────


def _owner_or_qa_token(request, data) -> str:
    """Owner allow-list, with the qa.email_token as a fallback — the same
    credential the qa_checklist page accepts, so an assigned tester who isn't
    a pipeline owner can use the prep endpoints from their checklist link."""
    try:
        return _require_owner(request)
    except PermissionDenied:
        token = (request.GET.get("token") or request.POST.get("token") or "").strip()
        if pipeline_state.qa_token_matches(data, token):
            return (getattr(request.user, "email", "") or "").strip().lower() or "tester-token"
        raise


def _qa_prep_links(slug: str, data: dict, port: int, raw_token: str = "") -> dict:
    """Ready-to-click links for a prepped test environment.

    The feature link points at the prep server's port; its landing page comes
    from qa.start_url (README §6 ``QA-Start-URL:`` line, captured at
    submit_for_qa time). When start_url is absent the link falls back to /
    and feature_label says "Open the test site" so it doesn't over-promise.

    The checklist link is deliberately origin-RELATIVE, not on the prep port:
    the item's branch may predate the qa_checklist page entirely (tester hit
    a 404 this way on 2026-06-11), while the server that rendered the card or
    checklist is guaranteed to have the route.
    """
    qa = data.get("qa") or {}
    start_url = (qa.get("start_url") or "").strip()
    has_start_url = bool(start_url)
    if not has_start_url:
        start_url = "/"
    if not start_url.startswith("/"):
        start_url = "/" + start_url
    # DB backend stores only the token hash, so the raw token (when the caller
    # arrived via a tokened checklist link) is passed through instead.
    token = (raw_token or qa.get("email_token") or "").strip()
    links = {
        "feature": f"http://localhost:{port}{start_url}",
        "feature_label": "Open the feature" if has_start_url else "Open the test site",
    }
    if token:
        links["checklist"] = f"/my-pipeline/qa/{slug}/?token={token}"
    return links


@login_required
@require_http_methods(["POST"])
def qa_prep_start(request, slug):
    """Kick off QA environment prep on a background thread. 202 immediately;
    the card polls qa_prep_status until ready/error."""
    data, item_dir, item_path, err = _load_approved_item(slug)
    if err is not None:
        return err
    _owner_or_qa_token(request, data)

    current = data.get("status") or ""
    if current != "awaiting_qa":
        return JsonResponse(
            {"error": f"qa-prep requires status=awaiting_qa; got {current!r}"},
            status=409)

    from . import qa_prep
    state = qa_prep.start_async(slug)
    log.info("mypipeline.qa_prep_start slug=%s state=%s", slug, state["state"])
    return JsonResponse({"ok": True, "slug": slug, **state}, status=202)


@login_required
@require_http_methods(["GET"])
def qa_prep_status(request, slug):
    """JSON poll target: {state: idle|starting|ready|error, error, links}."""
    data, item_dir, item_path, err = _load_approved_item(slug)
    if err is not None:
        return err
    _owner_or_qa_token(request, data)

    from . import qa_prep
    state = qa_prep.effective_state(slug, data)
    payload = {"ok": True, "slug": slug, **state}
    if state["state"] == "ready" and state.get("port"):
        raw_token = (request.GET.get("token") or request.POST.get("token") or "").strip()
        payload["links"] = _qa_prep_links(slug, data, state["port"], raw_token=raw_token)
    return JsonResponse(payload)


@login_required
@require_http_methods(["POST"])
def qa_prep_stop(request, slug):
    """Stop the test server and remove the QA worktree."""
    data, item_dir, item_path, err = _load_approved_item(slug)
    if err is not None:
        return err
    _owner_or_qa_token(request, data)

    from . import qa_prep
    try:
        qa_prep.teardown(slug)
    except Exception as e:
        log.exception("mypipeline.qa_prep_stop failed slug=%s", slug)
        return JsonResponse({"error": f"teardown failed: {e}"}, status=500)
    log.info("mypipeline.qa_prep_stop slug=%s", slug)
    return JsonResponse({"ok": True, "slug": slug, "state": "idle"})


def _escalate_to_human_review(slug: str, data: dict, item_dir: Path) -> None:
    """Flip status to needs_human_review and email Theresa with the full
    rejection history. Called when the retry cap is exceeded."""
    data["status"] = "needs_human_review"
    if item_dir is None:
        pipeline_state.save_item(data)
    else:
        from mypipeline.agent_runner import _save_item
        _save_item(data, item_dir)
    _invalidate_stage_cache()

    history = (data.get("qa") or {}).get("revision_history") or []
    rounds_summary = "\n".join(
        f"  Round {i+1} ({r.get('ts','?')}): {r.get('reason','')[:140]}"
        for i, r in enumerate(history)
    )
    try:
        from dashboard.graph_api import send_mail
        send_mail(
            from_email="Theresa.Morgan@olympusproperty.com",
            to_emails=[settings.PIPELINE_NEEDS_HUMAN_REVIEW_EMAIL],
            subject=f"[Claude pipeline] \U0001f6d1 {slug} — stuck after {len(history)} rejections",
            body_html=(
                f"<div style=\"font-family: 'DM Sans', sans-serif; color: #1C2C4A;\">"
                f"<p><b>{data.get('title', slug)}</b> has been rejected "
                f"{len(history)} times in a row. Auto-relaunch is paused.</p>"
                f"<p>Rounds:</p><pre style=\"background:#FDFCFA; border:1px solid #ccc; padding:8px;\">"
                f"{rounds_summary}</pre>"
                f"<p>Click <b>Force relaunch</b> on /my-pipeline/ to override "
                f"the cap, or close the item if the spec is fundamentally wrong.</p>"
                f"</div>"
            ),
        )
    except Exception as exc:
        log.warning("_escalate_to_human_review: email failed slug=%s: %s", slug, exc)


def _run_reject_sync(slug: str, reason: str, user_email: str) -> bool:
    """Run reject_to_research.py synchronously. Returns True on success."""
    import subprocess as _sp
    from pathlib import Path as _P
    script = _P(r"Z:\app\workflow") / "reject_to_research.py"
    cmd = [_sys.executable, str(script), slug, "--reason", reason, "--by", user_email]
    try:
        result = _sp.run(
            cmd,
            cwd=str(_P(r"c:\Users\Administrator\OneDrive - Olympus Property\Desktop\olympus-django-app")),
            capture_output=True, text=True, timeout=60,
        )
        if result.returncode != 0:
            log.warning("reject_to_research.py failed slug=%s rc=%d stderr=%s",
                        slug, result.returncode, (result.stderr or "")[:500])
            return False
        return True
    except Exception as exc:
        log.exception("reject_to_research.py error slug=%s: %s", slug, exc)
        return False


# Mirrors reject_to_research.py's REJECTABLE_STATUSES.
_REJECTABLE_STATUSES = {
    "awaiting_qa", "tester_approved", "awaiting_prod_confirmation", "merge_blocked",
}


def _reject_item_db(slug: str, reason: str, user_email: str) -> bool:
    """DB-inline equivalent of reject_to_research.py's state effects, for
    servers that can't spawn the Z:\\ script. Records qa.rejected_*, appends
    to qa.revision_history, resets the QA cycle fields, and flips status to
    needs_revision. The physical folder move (Approved → Research on Z:\\)
    is skipped — folders are cosmetic in the db backend and the workstation
    reconciles them next time it touches the item."""
    try:
        data = pipeline_state.load_item(slug)
    except pipeline_state.ItemNotFound:
        log.warning("_reject_item_db: no row for slug=%s", slug)
        return False

    current = data.get("status") or ""
    if current not in _REJECTABLE_STATUSES:
        log.warning("_reject_item_db: cannot reject %s from status=%r", slug, current)
        return False

    now = _now_iso()
    qa = data.setdefault("qa", {})
    qa["rejected_ts"] = now
    qa["rejected_by"] = user_email
    qa["rejected_reason"] = reason
    qa["rejected_from_status"] = current
    qa.setdefault("revision_history", []).append({
        "from_status": current, "reason": reason, "ts": now, "by": user_email,
    })
    qa["email_sent_ts"] = None
    qa["email_token"] = None
    qa["email_token_hash"] = None
    qa["tester_approved_ts"] = None
    qa["tester_approved_by"] = None
    qa["merge_to_ui_improvements_ts"] = None
    qa["merge_commit_sha"] = None
    qa["merge_blocked_reason"] = None
    qa["prod_confirmed_ts"] = None
    qa["prod_confirmed_by"] = None
    data["status"] = "needs_revision"
    pipeline_state.save_item(data)
    return True


def _reject_item(slug: str, reason: str, user_email: str) -> bool:
    """Route a QA rejection to reject_to_research.py when the workstation
    script is reachable (it also moves the folder + emails Theresa), else to
    the DB-inline path. Returns True on success."""
    script = Path(r"Z:\app\workflow") / "reject_to_research.py"
    try:
        script_available = script.is_file()
    except OSError:
        script_available = False
    if script_available:
        return _run_reject_sync(slug, reason, user_email)
    if pipeline_state.use_db():
        return _reject_item_db(slug, reason, user_email)
    log.warning("_reject_item: no reject path available for slug=%s", slug)
    return False


def _maybe_auto_relaunch(slug: str) -> dict | None:
    """If auto-relaunch is enabled and under the retry cap, spawn a new agent.
    Returns the agent state dict on success, None otherwise."""
    if not settings.PIPELINE_AUTO_RELAUNCH_ON_REJECT:
        return None
    try:
        from mypipeline.agent_runner import (
            spawn_agent, CapExceeded, SelfModifyingConflict, _load_item, _pid_alive,
        )
        data, item_dir = _load_item(slug)

        # Guard: don't spawn if prior agent is still alive.
        prior_agent = (data.get("execution") or {}).get("agent") or {}
        if _pid_alive(prior_agent.get("pid", 0)):
            log.warning("auto-relaunch skipped — prior agent still running pid=%s",
                        prior_agent.get("pid"))
            return None

        revision_count = len((data.get("qa") or {}).get("revision_history") or [])
        if revision_count > settings.PIPELINE_MAX_REVISION_ROUNDS:
            _escalate_to_human_review(slug, data, item_dir)
            return None

        prompt, work_type, _title = _build_seeded_prompt(slug)
        return spawn_agent(slug, prompt, work_type)
    except (CapExceeded, SelfModifyingConflict) as e:
        log.warning("auto-relaunch deferred for slug=%s: %s", slug, e)
        return None
    except Exception:
        log.exception("auto-relaunch failed for slug=%s", slug)
        return None


@login_required
@require_http_methods(["POST"])
def force_relaunch(request, slug):
    """Force-relaunch an agent for a needs_human_review item, bypassing the
    retry cap. Form-POSTed from the UI chip."""
    _require_owner(request)
    try:
        prompt, work_type, _ = _build_seeded_prompt(slug)
    except _LauncherError as e:
        messages.error(request, f"Could not relaunch {slug}: {e.payload.get('error', str(e))}")
        return redirect("mypipeline:index")
    try:
        from mypipeline.agent_runner import spawn_agent, CapExceeded, SelfModifyingConflict
        spawn_agent(slug, prompt, work_type)
        messages.success(request, f"Agent re-launched for {slug}.")
    except (CapExceeded, SelfModifyingConflict) as e:
        messages.error(request, f"Could not relaunch {slug}: {e}")
    except Exception as e:
        log.exception("force_relaunch failed slug=%s", slug)
        messages.error(request, f"Could not relaunch {slug}: {e}")
    return redirect("mypipeline:index")


@login_required
@require_http_methods(["POST"])
def qa_reject(request, slug):
    """❌ Mark QA failed on an awaiting_qa item.

    Captures the reason, runs reject_to_research.py synchronously (moves the
    folder back to Research/<slug>/ with status=needs_revision), then
    optionally auto-relaunches a new agent if the feature flag is on.
    """
    _require_owner(request)
    if not SLUG_RE.match(slug):
        return JsonResponse({"error": "invalid slug"}, status=400)

    try:
        body = json.loads(request.body or b"{}")
    except json.JSONDecodeError:
        body = {}
    reason = (body.get("reason") or "").strip()
    if not reason:
        return JsonResponse({"error": "reason is required"}, status=400)

    user_email = getattr(request.user, "email", "") or "manual-button"

    # Run reject synchronously so auto-relaunch can read updated state.
    ok = _reject_item(slug, reason, user_email)
    _invalidate_stage_cache()
    log.info("mypipeline.qa_reject slug=%s by=%s reason=%r sync_ok=%s",
             slug, user_email, reason[:120], ok)

    relaunched = None
    if ok:
        relaunched = _maybe_auto_relaunch(slug)

    return JsonResponse({
        "ok": True, "slug": slug,
        "queued": "reject_to_research.py",
        "auto_relaunched": bool(relaunched),
    })


# ─────────────────────────────────────────────────────────────────────────────
# Interactive QA checklist (replaces wall-of-text QA email body)
#
# Tester clicks a link in the QA email → lands here → renders each §6 README
# item as a Pass/Fail/Skip row with an optional note. Submit:
#   - All Pass + no notes  → fires the same path as qa_approve()
#   - Any Fail             → fires qa_reject() with failed-items as the reason,
#                            then scaffolds a follow-up Research item with the
#                            failed lines + tester notes pre-filled in §1
#   - Pass + notes-present → still approves; notes go to qa.revision_history
#                            for a future Research pass
# ─────────────────────────────────────────────────────────────────────────────

def _parse_section_6_from_readme(item_dir: Path) -> list[dict]:
    """Read the item's README.md and return parsed §6 items.

    Delegates to mypipeline.state.parse_section_6_items (same parser the
    Z:\\app\\workflow scripts use via _common).
    """
    readme = item_dir / "README.md"
    if not readme.is_file():
        return []
    try:
        text = readme.read_text(encoding="utf-8")
    except OSError:
        return []
    return pipeline_state.parse_section_6_items(text)


def _qa_checklist_items(data: dict, item_dir: Path | None) -> list[dict]:
    """Checklist items for the QA page.

    Prefers the qa.checklist_items snapshot (written at submit_for_qa time so
    the page renders on servers that can't read the README on Z:\\); falls
    back to parsing README §6 when the file is reachable.
    """
    items = list((data.get("qa") or {}).get("checklist_items") or [])
    if items:
        return items
    if item_dir is not None:
        return _parse_section_6_from_readme(item_dir)
    readme_path = (data.get("readme_path") or "").strip()
    if readme_path:
        p = Path(readme_path)
        try:
            if p.is_file():
                return pipeline_state.parse_section_6_items(
                    p.read_text(encoding="utf-8"))
        except OSError:
            pass
    return []


@login_required
def qa_checklist(request, slug):
    """Render and accept the interactive QA checklist.

    URL: /my-pipeline/qa/<slug>/?token=<email_token>

    Auth: the emailed token (compared against the stored hash in the db
    backend, the raw value in the json backend), OR an owner session — so
    Theresa can open the checklist from the navigator card, where the raw
    token isn't available in the db backend.

    GET → renders qa_checklist.html with §6 items as Pass/Fail/Skip rows.
    POST → persists checklist_results, then flips status via the existing
           qa_approve / qa_reject logic. Token-authed POSTs are rate-limited
           to 10/hour per token (§2 token policy).
    """
    if not SLUG_RE.match(slug):
        raise Http404("invalid slug")

    data, item_dir, item_path, err = _load_approved_item(slug)
    if err is not None:
        raise Http404("item not found")

    token = (request.GET.get("token") or request.POST.get("token") or "").strip()
    token_ok = pipeline_state.qa_token_matches(data, token)
    if not token_ok:
        try:
            _require_owner(request)
        except PermissionDenied:
            raise Http404("invalid or missing token")

    if request.method == "POST" and token_ok:
        from django.core.cache import cache
        rl_key = f"qa-checklist-rl:{pipeline_state.sha256_hex(token)[:32]}"
        cache.add(rl_key, 0, 3600)
        try:
            submissions = cache.incr(rl_key)
        except ValueError:
            submissions = 1
        if submissions > 10:
            return JsonResponse(
                {"error": "Too many checklist submissions for this token; "
                          "try again in an hour."}, status=429)

    current = data.get("status") or ""
    if current != "awaiting_qa":
        messages.info(
            request,
            f"This item is no longer open for QA — status={current!r}.",
        )
        return redirect("mypipeline:index")

    items = _qa_checklist_items(data, item_dir)

    if request.method == "POST":
        return _qa_checklist_submit(request, slug, data, item_dir, item_path, items)

    saved = (data.get("qa") or {}).get("checklist_results") or []
    saved_by_key = {(r.get("section"), r.get("idx")): r for r in saved}
    # Attach any previously-saved verdict/note so a re-open shows partial work
    for it in items:
        prev = saved_by_key.get((it["section"], it["idx"]))
        it["verdict"] = (prev or {}).get("verdict", "")
        it["note"] = (prev or {}).get("note", "")

    context = {
        "slug": slug,
        "title": data.get("title", slug),
        "branch": f"pipeline/{slug}",
        "tester_email": (data.get("tester") or {}).get("email") or "",
        "items": items,
        "token": token,
        "item_count": len(items),
    }
    return render(request, "mypipeline/qa_checklist.html", context)


def _qa_checklist_done(request, slug, data, results, outcome):
    """Render the self-contained post-submit confirmation page.

    Deliberately a render, not a redirect: the checklist is often served by a
    temporary QA prep server, and a relative redirect resolves against that
    host — which may be stopped moments later, leaving the tester on a
    connection-refused page even though their submit succeeded.
    Double-submit is guarded upstream: qa_checklist() re-checks
    status == "awaiting_qa" before dispatching here, so a refresh-resubmit is
    a no-op redirect to the index, never a second approve/reject.
    """
    counts = {"pass": 0, "fail": 0, "skip": 0}
    for row in results:
        counts[row["verdict"]] = counts.get(row["verdict"], 0) + 1
    return render(request, "mypipeline/qa_checklist_done.html", {
        "title": data.get("title", slug),
        "slug": slug,
        "pass_count": counts["pass"],
        "fail_count": counts["fail"],
        "skip_count": counts["skip"],
        "outcome": outcome,
    })


def _qa_checklist_submit(request, slug, data, item_dir, item_path, items):
    """Persist checklist_results, then dispatch to approve or reject."""
    results: list[dict] = []
    fails: list[dict] = []
    notes_present: list[dict] = []
    for it in items:
        key_v = f"verdict_{it['section']}_{it['idx']}"
        key_n = f"note_{it['section']}_{it['idx']}"
        verdict = (request.POST.get(key_v) or "").strip().lower()
        if verdict not in ("pass", "fail", "skip"):
            verdict = "skip"
        note = (request.POST.get(key_n) or "").strip()
        row = {
            "section": it["section"],
            "idx": it["idx"],
            "text": it["text"],
            "verdict": verdict,
            "note": note,
        }
        results.append(row)
        if verdict == "fail":
            fails.append(row)
        elif note:
            notes_present.append(row)

    qa = data.setdefault("qa", {})
    qa["checklist_results"] = results
    qa["checklist_submitted_ts"] = _now_iso()
    qa["checklist_submitted_by"] = getattr(request.user, "email", "") or "anon"
    _save_item_json(item_path, data)

    user_email = qa["checklist_submitted_by"]

    if fails:
        reason_lines = ["Tester flagged the following checklist items as failed:"]
        for row in fails:
            reason_lines.append(f"- [{row['section']}] {row['text']}")
            if row["note"]:
                reason_lines.append(f"  Tester note: {row['note']}")
        reason = "\n".join(reason_lines)

        ok = _reject_item(slug, reason, user_email)
        _invalidate_stage_cache()
        log.info("mypipeline.qa_checklist FAIL slug=%s by=%s n_fails=%d reject_ok=%s",
                 slug, user_email, len(fails), ok)
        if ok:
            _scaffold_tester_followup(parent_slug=slug, fails=fails, tester_email=user_email)
            _maybe_auto_relaunch(slug)
        return _qa_checklist_done(request, slug, data, results, outcome="revision")

    # All pass — same path as qa_approve button
    qa["tester_approved_ts"] = _now_iso()
    qa["tester_approved_by"] = user_email
    data["status"] = "tester_approved"
    _save_item_json(item_path, data)
    _invalidate_stage_cache()
    log.info("mypipeline.qa_checklist PASS slug=%s by=%s n_notes=%d",
             slug, user_email, len(notes_present))

    if notes_present:
        history = qa.setdefault("revision_history", [])
        history.append({
            "ts": _now_iso(),
            "kind": "tester_notes_on_pass",
            "by": user_email,
            "notes": [{"section": r["section"], "text": r["text"], "note": r["note"]}
                      for r in notes_present],
        })
        _save_item_json(item_path, data)

    _fire_workflow_subprocess("merge_to_ui_improvements.py", slug)
    return _qa_checklist_done(request, slug, data, results, outcome="merged")


def _scaffold_tester_followup(parent_slug: str, fails: list[dict], tester_email: str) -> None:
    """Spawn new_item.py + submit_for_review.py for a parent's failed-items.

    Fire-and-forget. Failures are logged but don't bubble up to the QA submit.
    """
    if not fails:
        return
    import subprocess as _sp
    from pathlib import Path as _P

    short_uid = uuid.uuid4().hex[:8]
    child_slug = f"{parent_slug}-issue-{short_uid}"
    child_slug = child_slug[:80]  # SLUG_RE caps at 80 chars
    title = f"Follow-up: tester flagged issues on {parent_slug}"

    new_item = _P(r"Z:\app\workflow") / "new_item.py"
    submit_for_review = _P(r"Z:\app\workflow") / "submit_for_review.py"
    workflow_cwd = str(_P(r"c:\Users\Administrator\OneDrive - Olympus Property\Desktop\olympus-django-app"))

    try:
        rc = _sp.run(
            [_sys.executable, str(new_item), child_slug, title, "tester-feedback", "auto-scaffold"],
            cwd=workflow_cwd, capture_output=True, text=True, timeout=30,
        )
        if rc.returncode != 0:
            log.warning("scaffold_tester_followup: new_item.py rc=%d stderr=%s",
                        rc.returncode, (rc.stderr or "")[:300])
            return
    except Exception as exc:
        log.exception("scaffold_tester_followup: new_item.py spawn failed: %s", exc)
        return

    # Replace §1 of the new README with the parent context + failed items
    child_readme = WORKFLOW_ROOT / "Research" / child_slug / "README.md"
    if child_readme.is_file():
        try:
            body = child_readme.read_text(encoding="utf-8")
            problem_block_lines = [
                f"Tester ({tester_email}) flagged failed items on parent `{parent_slug}` "
                f"during interactive QA. Verbatim quotes:",
                "",
            ]
            for row in fails:
                problem_block_lines.append(f"**[{row['section']}]** {row['text']}")
                if row["note"]:
                    problem_block_lines.append(f"> Tester note: {row['note']}")
                problem_block_lines.append("")
            problem_block = "\n".join(problem_block_lines)
            # Replace the empty §1 placeholder with the populated block
            new_body = re.sub(
                r"(## 1\. Problem\s*\n)(<!--.*?-->)?\s*\n",
                lambda m: m.group(1) + "\n" + problem_block + "\n",
                body, count=1, flags=re.S,
            )
            child_readme.write_text(new_body, encoding="utf-8")
        except OSError as exc:
            log.warning("scaffold_tester_followup: README write failed: %s", exc)

    # Auto-submit for review per the auto-submit rule
    try:
        _sp.Popen(
            [_sys.executable, str(submit_for_review), child_slug],
            cwd=workflow_cwd, stdout=_sp.DEVNULL, stderr=_sp.DEVNULL,
        )
        log.info("scaffold_tester_followup: created %s and submitted for review",
                 child_slug)
    except Exception as exc:
        log.exception("scaffold_tester_followup: submit_for_review spawn failed: %s", exc)


@login_required
@require_http_methods(["POST"])
def confirm_prod_deployed(request, slug):
    """✅ Theresa-only: confirm she ran deploy.py --prod, then move to Done.

    Whitelist-gated per memory feedback_no_prod_deploy_without_explicit_approval.md.
    Sets qa.prod_confirmed_ts/by, then fires complete_item.py with the
    --from-prod-confirm flag (which makes the gate pass).
    """
    _require_owner(request)
    user_email = (getattr(request.user, "email", "") or "").lower().strip()
    if user_email not in _PROD_CONFIRM_ALLOWED:
        return JsonResponse(
            {"error": "prod-deploy confirm requires whitelist (Theresa/Rohit/Morgan)"},
            status=403)

    data, item_dir, item_path, err = _load_approved_item(slug)
    if err is not None:
        return err

    current = data.get("status") or ""
    if current != "awaiting_prod_confirmation":
        return JsonResponse(
            {"error": f"confirm-prod-deployed requires status=awaiting_prod_confirmation; "
             f"got {current!r}"},
            status=409)

    qa = data.setdefault("qa", {})
    qa["prod_confirmed_ts"] = _now_iso()
    qa["prod_confirmed_by"] = user_email
    _save_item_json(item_path, data)
    _invalidate_stage_cache()

    # Build commit-refs to pass to complete_item.py from execution.commit_refs
    # plus the merge SHA, to give a complete audit trail.
    commit_args = list((data.get("execution") or {}).get("commit_refs") or [])
    if qa.get("merge_commit_sha"):
        commit_args.append(qa["merge_commit_sha"])
    _fire_workflow_subprocess("complete_item.py", slug, *commit_args, "--from-prod-confirm")
    log.info("mypipeline.confirm_prod_deployed slug=%s by=%s", slug, user_email)
    return JsonResponse({"ok": True, "slug": slug, "queued": "complete_item.py"})


@login_required
@require_http_methods(["POST"])
def reject_after_qa(request, slug):
    """❌ Reject from any post-approve stage. Available to Theresa, the
    whitelisted prod approvers, OR the assigned tester for this item.
    """
    _require_owner(request)
    user_email = (getattr(request.user, "email", "") or "").lower().strip()

    data, item_dir, item_path, err = _load_approved_item(slug)
    if err is not None:
        return err

    tester_email = ((data.get("tester") or {}).get("email") or "").lower().strip()
    if user_email not in _PROD_CONFIRM_ALLOWED and user_email != tester_email:
        return JsonResponse(
            {"error": "reject-after-qa restricted to Theresa, prod approvers, or the assigned tester"},
            status=403)

    try:
        body = json.loads(request.body or b"{}")
    except json.JSONDecodeError:
        body = {}
    reason = (body.get("reason") or "").strip()
    if not reason:
        return JsonResponse({"error": "reason is required"}, status=400)

    ok = _reject_item(slug, reason, user_email)
    _invalidate_stage_cache()
    log.info("mypipeline.reject_after_qa slug=%s by=%s reason=%r sync_ok=%s",
             slug, user_email, reason[:120], ok)

    relaunched = None
    if ok:
        relaunched = _maybe_auto_relaunch(slug)

    return JsonResponse({
        "ok": True, "slug": slug,
        "queued": "reject_to_research.py",
        "auto_relaunched": bool(relaunched),
    })


def _find_merge_sha(slug: str, commit_refs: list[str] | None = None) -> str | None:
    """Return a SHA on origin/feature/ui-improvements that indicates the
    pipeline branch was merged, or None if no evidence found.

    Three detection strategies in order — required because real merges take
    several shapes that a single strategy will miss:

      1. SUBJECT-PATTERN MATCH on base's recent merges.
      2. BRANCH-TIP ANCESTRY (fast-forward merges).
      3. COMMIT_REFS ANCESTRY (squash merges / deleted branches).
    """
    import subprocess
    branch = f"pipeline/{slug}"
    base = "origin/feature/ui-improvements"
    repo = Path(_LAUNCH_REPO_PATH)
    subprocess.run(["git", "-C", str(repo), "fetch", "origin", "--quiet"],
                   capture_output=True, timeout=30)

    # Strategy 1 — subject-pattern match.
    r = subprocess.run(
        ["git", "-C", str(repo), "log", "--format=%H",
         "--grep", f"Merge.*pipeline/{slug}", "-100", base],
        capture_output=True, text=True, timeout=15,
    )
    if r.returncode == 0 and (r.stdout or "").strip():
        return (r.stdout or "").splitlines()[0].strip()

    # Strategy 2 — branch tip is ancestor of base (FF merges).
    chk = subprocess.run(
        ["git", "-C", str(repo), "rev-parse", f"origin/{branch}"],
        capture_output=True, text=True, timeout=10,
    )
    if chk.returncode == 0:
        branch_sha = (chk.stdout or "").strip()
        anc = subprocess.run(
            ["git", "-C", str(repo), "merge-base", "--is-ancestor",
             branch_sha, base],
            capture_output=True, timeout=10,
        )
        if anc.returncode == 0:
            return branch_sha

    # Strategy 3 — committed SHAs from item.json (squash/deleted-branch).
    for sha in (commit_refs or []):
        if not sha:
            continue
        anc = subprocess.run(
            ["git", "-C", str(repo), "merge-base", "--is-ancestor", sha, base],
            capture_output=True, timeout=10,
        )
        if anc.returncode == 0:
            return sha

    return None


def _commit_iso_ts(sha: str) -> str | None:
    import subprocess
    repo = Path(_LAUNCH_REPO_PATH)
    r = subprocess.run(
        ["git", "-C", str(repo), "show", "-s", "--format=%cI", sha],
        capture_output=True, text=True, timeout=10,
    )
    if r.returncode != 0:
        return None
    return (r.stdout or "").strip() or None


@login_required
@require_http_methods(["POST"])
def force_complete(request, slug):
    """Mark an item as done when the operator has already deployed it to prod
    out-of-band (manual deploy, or auto-merge runner failed). Requires the
    pipeline branch to already be merged into feature/ui-improvements on origin
    — refuses otherwise."""
    _require_owner(request)
    data, item_dir, item_path, err = _load_approved_item(slug)
    if err is not None:
        return err

    if data.get("status") != "tester_approved":
        return JsonResponse(
            {"error": f"force-complete requires status=tester_approved; "
                      f"got {data.get('status')!r}"},
            status=409,
        )

    try:
        body = json.loads(request.body or b"{}")
    except json.JSONDecodeError:
        body = {}
    reason = (body.get("reason") or "").strip()
    if not reason:
        return JsonResponse({"error": "reason is required"}, status=400)

    # Pass commit_refs so Strategy 3 (squash-merge / deleted-branch case)
    # has the original SHAs to check ancestry against.
    commit_refs = (data.get("execution") or {}).get("commit_refs") or []
    merge_sha = _find_merge_sha(slug, commit_refs=commit_refs)
    if not merge_sha:
        return JsonResponse(
            {"error": f"pipeline/{slug} is not merged into "
                      f"origin/feature/ui-improvements; run "
                      f"merge_to_ui_improvements.py first."},
            status=409,
        )
    merge_ts = _commit_iso_ts(merge_sha) or _now_iso()

    by = getattr(request.user, "email", "") or "manual-button"
    now = _now_iso()
    qa = data.setdefault("qa", {})
    qa["merge_to_ui_improvements_ts"] = merge_ts
    qa["merge_commit_sha"] = merge_sha
    qa["prod_confirmed_ts"] = now
    qa["prod_confirmed_by"] = by
    qa["force_complete_reason"] = reason
    qa["force_complete_by"] = by
    qa["force_complete_ts"] = now
    data["status"] = "awaiting_prod_confirmation"  # transient — complete_item flips to done
    _save_item_json(item_path, data)
    _invalidate_stage_cache()

    # Fire complete_item.py with --from-prod-confirm so it skips QA re-prompts.
    _fire_workflow_subprocess(
        "complete_item.py", slug, merge_sha, "--from-prod-confirm"
    )

    return JsonResponse(
        {"ok": True, "slug": slug, "merge_sha": merge_sha, "moved_to": "done"},
        status=202,
    )


@login_required
@require_http_methods(["POST"])
def resume_merge(request, slug):
    """🔄 Re-fire merge_to_ui_improvements.py after Theresa manually resolved
    a merge conflict. Only valid for items currently in merge_blocked.
    """
    _require_owner(request)
    data, item_dir, item_path, err = _load_approved_item(slug)
    if err is not None:
        return err

    current = data.get("status") or ""
    if current != "merge_blocked":
        return JsonResponse(
            {"error": f"resume-merge requires status=merge_blocked; got {current!r}"},
            status=409)

    _fire_workflow_subprocess("merge_to_ui_improvements.py", slug)
    log.info("mypipeline.resume_merge slug=%s", slug)
    return JsonResponse({"ok": True, "slug": slug, "queued": "merge_to_ui_improvements.py"})


@login_required
@require_http_methods(["POST"])
def delete_item(request, stage, slug):
    """Permanently delete a pipeline item from any stage.

    Owner-gated. Deletes the item folder (including its notes/ and reviews/
    subfolders) from whichever stage directory it lives in, plus the
    PipelineItemOrder row if present.

    PipelineApprovalEvent ledger rows for the slug are PRESERVED (audit
    history; they don't occupy disk space and they don't reference the
    item dir after deletion).

    Stages accepted: {research, proposals, approved, done}. The caller
    must match the actual location; passing the wrong stage yields 404.
    """
    _require_owner(request)
    if stage not in _ALLOWED_STAGES:
        return JsonResponse({"error": f"unknown stage {stage!r}"}, status=400)
    if not SLUG_RE.match(slug):
        return JsonResponse({"error": "invalid slug"}, status=400)

    use_db = pipeline_state.use_db()
    base = _STAGE_TO_DIR[stage].resolve()
    item_dir = (base / slug).resolve()
    try:
        item_dir.relative_to(base)
    except ValueError:
        return JsonResponse({"error": "path escape"}, status=400)
    folder_exists = item_dir.is_dir()
    if not folder_exists and not (use_db and pipeline_state.item_exists(slug)):
        return JsonResponse({"error": "not found"}, status=404)

    # Record a summary for the log before we delete
    title_for_log = slug
    status_for_log = ""
    if use_db:
        try:
            db_doc = pipeline_state.load_item(slug)
            title_for_log = db_doc.get("title") or slug
            status_for_log = db_doc.get("status") or ""
        except pipeline_state.ItemNotFound:
            pass
    if status_for_log == "":
        try:
            data = json.loads((item_dir / "item.json").read_text(encoding="utf-8"))
            title_for_log = data.get("title") or slug
            status_for_log = data.get("status") or ""
        except (OSError, json.JSONDecodeError):
            pass

    if folder_exists:
        try:
            shutil.rmtree(str(item_dir))
        except OSError as e:
            return JsonResponse({"error": f"rmtree failed: {e}"}, status=500)

    # Drop the DB row in BOTH backends — in json mode the row is a pre-cutover
    # seed copy that would otherwise resurrect the item at cutover re-import.
    try:
        pipeline_state.delete_item(slug)
    except Exception:
        # Tables may not exist yet (pre-migration environments) — non-fatal.
        log.warning("delete_item: db row delete failed slug=%s", slug, exc_info=True)

    PipelineItemOrder.objects.filter(slug=slug).delete()
    _invalidate_stage_cache()
    log.info(
        "mypipeline.delete_item stage=%s slug=%s status_was=%s title=%r",
        stage, slug, status_for_log, title_for_log,
    )
    return JsonResponse({
        "ok": True, "slug": slug, "stage": stage,
        "title": title_for_log, "status_was": status_for_log,
    })


@login_required
@require_http_methods(["POST"])
def reorder_un_researched(request):
    """Update sort_key for un-researched items.

    POST JSON: {"order": ["slug1", "slug2", ...]}  — the new desired order
    (top to bottom). We assign sort_key = index*100, leaving gaps for
    future drag-in-between inserts.

    Rule: the item Claude is currently researching (the top of the queue
    at request start) is LOCKED. If the client sends an order that would
    move that slug away from position 0, we reject (409) with the
    expected-locked-slug so the client can re-render.

    Only non-ignored slugs in un-researched are recognized; other slugs
    in the payload are silently dropped.
    """
    _require_owner(request)
    try:
        payload = json.loads(request.body or b"{}")
    except json.JSONDecodeError:
        return JsonResponse({"error": "invalid JSON"}, status=400)
    requested = payload.get("order") or []
    if not isinstance(requested, list) or not all(isinstance(s, str) for s in requested):
        return JsonResponse({"error": "order must be a list of strings"}, status=400)

    # Current scan determines locked slug and valid slug set
    stages = _scan_stages()
    un_researched = stages.get("un_researched") or []
    valid_slugs = {it["slug"] for it in un_researched}
    if not un_researched:
        return JsonResponse({"ok": True, "order": []})

    locked_slug = un_researched[0]["slug"]

    # Filter the request to slugs that are actually in un-researched
    new_order = [s for s in requested if s in valid_slugs]
    # Any missing valid slugs get appended in their current relative order
    for it in un_researched:
        if it["slug"] not in new_order:
            new_order.append(it["slug"])

    if new_order[0] != locked_slug:
        return JsonResponse(
            {"error": "cannot reorder the locked (currently-researching) item",
             "locked_slug": locked_slug}, status=409,
        )

    # Upsert sort_keys
    with transaction.atomic():
        for idx, slug in enumerate(new_order):
            if not SLUG_RE.match(slug):
                continue  # silently skip bad slugs
            PipelineItemOrder.objects.update_or_create(
                slug=slug,
                defaults={"sort_key": float(idx) * 100.0},
            )

    _invalidate_stage_cache()
    log.info("mypipeline.reorder order=%s", new_order)
    return JsonResponse({"ok": True, "order": new_order})


def _find_item_dir_any_stage(slug: str) -> Path | None:
    """Locate an item folder across the four pipeline stage dirs."""
    if not SLUG_RE.match(slug):
        return None
    for base_dir in (
        _STAGE_TO_DIR["research"],
        _STAGE_TO_DIR["proposals"],
        _STAGE_TO_DIR["approved"],
        _STAGE_TO_DIR["done"],
    ):
        try:
            base = base_dir.resolve()
        except OSError:
            continue
        candidate = (base_dir / slug).resolve()
        try:
            candidate.relative_to(base)
        except ValueError:
            continue
        if candidate.is_dir() and (candidate / "item.json").is_file():
            return candidate
    return None


@login_required
@require_http_methods(["POST"])
def answer_question(request, slug, question_id):
    """Record Theresa's answer to a Claude question on the item's item.json.

    Auth: owner-only (same gate as every other my-pipeline endpoint).
    CSRF: enforced by Django's global CsrfViewMiddleware. The index view
    already sets the CSRF cookie via ``@ensure_csrf_cookie`` so the modal
    JS can read it before POSTing.

    No reply email is fired — Claude reads ``answered_*`` fields from
    item.json on next session start. See README §2 "No reply email".
    """
    email = _require_owner(request)

    # Validate question_id shape: ask_theresa() generates "q-<12-hex>".
    if not (isinstance(question_id, str) and 6 < len(question_id) <= 64):
        return JsonResponse({"error": "invalid question_id"}, status=400)

    item_path = None
    if pipeline_state.use_db():
        if not SLUG_RE.match(slug):
            return JsonResponse({"error": "item not found"}, status=404)
        try:
            data = pipeline_state.load_item(slug)
        except pipeline_state.ItemNotFound:
            return JsonResponse({"error": "item not found"}, status=404)
    else:
        item_dir = _find_item_dir_any_stage(slug)
        if item_dir is None:
            return JsonResponse({"error": "item not found"}, status=404)

        item_path = item_dir / "item.json"
        try:
            data = json.loads(item_path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError) as e:
            return JsonResponse({"error": f"cannot read item.json: {e}"}, status=500)

    questions = data.get("claude_questions") or []
    target = next((q for q in questions if q.get("id") == question_id), None)
    if target is None:
        return JsonResponse({"error": "question not found"}, status=404)
    if target.get("answered_ts"):
        return JsonResponse({"error": "already answered"}, status=409)

    try:
        body = json.loads(request.body or b"{}")
    except json.JSONDecodeError:
        return JsonResponse({"error": "invalid JSON"}, status=400)
    choice = (body.get("choice") or "").strip()
    text = (body.get("text") or "").strip()

    # At least one of choice / text must be provided.
    if not choice and not text:
        return JsonResponse({"error": "choice or text required"}, status=400)

    # Defense in depth: validate against the question's own constraints,
    # even though the modal UI restricts to legal values.
    if choice:
        valid_keys = {c.get("key") for c in (target.get("choices") or [])}
        if choice not in valid_keys:
            return JsonResponse({"error": "invalid choice"}, status=400)
    if text and not target.get("free_text_allowed", True):
        return JsonResponse(
            {"error": "free text not permitted on this question"}, status=400,
        )

    target["answered_ts"] = datetime.now(timezone.utc).astimezone().isoformat(timespec="seconds")
    target["answered_choice"] = choice or None
    target["answered_text"] = text or None
    target["answered_by"] = email

    if item_path is None:
        pipeline_state.save_item(data)
    else:
        tmp = item_path.with_suffix(".json.tmp")
        try:
            tmp.write_text(json.dumps(data, indent=2), encoding="utf-8")
            tmp.replace(item_path)
        except OSError as e:
            return JsonResponse({"error": f"failed to write item.json: {e}"}, status=500)

    remaining = sum(
        1 for q in (data.get("claude_questions") or [])
        if not q.get("answered_ts")
    )
    _invalidate_stage_cache()
    log.info(
        "mypipeline.answer_question slug=%s qid=%s by=%s remaining=%d",
        slug, question_id, email, remaining,
    )
    return JsonResponse({
        "ok": True,
        "answered_ts": target["answered_ts"],
        "remaining_unanswered": remaining,
    })


# ═══════════════════════════════════════════════════════════════════════
# Session launcher — Phase 2 of two-tier-pipeline-system
# Theresa clicks "🚀 Launch" on an Approved row; this endpoint returns a
# seeded prompt + branch info that she pastes into a fresh Claude window.
# Discussion items use a separate path (Phase 3) — they get a Teams DM
# instead of a paste-able prompt.
# ═══════════════════════════════════════════════════════════════════════

# Path constants used in the django/automation seeded prompts.
# Kept here (not in the .txt templates) so they're discoverable via grep
# and easy to update when the repo or deploy script moves.
_LAUNCH_REPO_PATH = r"c:\Users\Administrator\OneDrive - Olympus Property\Desktop\olympus-django-app"
_LAUNCH_DEPLOY_SCRIPT = r"Z:\app\deploy.py"


def _launcher_disabled_response():
    return JsonResponse({
        "error": (
            "Pipeline launcher is currently disabled "
            "(PIPELINE_LAUNCHER_ENABLED env var). "
            "Set PIPELINE_LAUNCHER_ENABLED=1 and restart to re-enable."
        ),
    }, status=503)


def _launcher_enabled() -> bool:
    """Kill switch — env var lets ops disable the launcher without redeploy."""
    return os.environ.get("PIPELINE_LAUNCHER_ENABLED", "1").strip() not in ("", "0", "false", "False")


class _LauncherError(Exception):
    """Raised by _build_seeded_prompt when a 4xx/5xx response is appropriate.
    Holds the status code + JSON-ready error dict for the view to forward."""

    def __init__(self, status: int, payload: dict):
        super().__init__(payload.get("error", "launcher error"))
        self.status = status
        self.payload = payload


def _resolve_approved_item_dir(slug: str) -> Path:
    """Validate slug, return the item dir if it exists. Checks Approved/ first,
    then Research/ (for QA-rejected items in needs_revision status).
    Raises _LauncherError with the right status code on failure."""
    if not SLUG_RE.match(slug):
        raise _LauncherError(400, {"error": "invalid slug"})
    for stage in ("approved", "research"):
        base = _STAGE_TO_DIR[stage].resolve()
        item_dir = (base / slug).resolve()
        try:
            item_dir.relative_to(base)
        except ValueError:
            continue
        if item_dir.is_dir():
            return item_dir
    raise _LauncherError(404, {"error": "item not found in Approved/ or Research/"})


def _build_seeded_prompt(slug: str, *, stamp_in_progress: bool = True) -> tuple[str, str, str]:
    """Render the seeded launch prompt for the approved item ``slug``.

    Returns ``(prompt, work_type, title)``. Reused by both ``session_launcher``
    (paste-modal path) and ``launch_agent`` (fanout path).

    Raises ``_LauncherError`` on validation/IO/render failure.
    """
    if pipeline_state.use_db():
        if not SLUG_RE.match(slug):
            raise _LauncherError(400, {"error": "invalid slug"})
        try:
            data = pipeline_state.load_item(slug)
        except pipeline_state.ItemNotFound:
            raise _LauncherError(404, {"error": "item not found in Approved/ or Research/"})
        item_path = None
        readme_path = (data.get("readme_path") or "").strip() or f"(README for {slug} on Z:\\)"
    else:
        item_dir = _resolve_approved_item_dir(slug)
        item_path = item_dir / "item.json"
        try:
            data = json.loads(item_path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError) as e:
            raise _LauncherError(500, {"error": f"cannot read item.json: {e}"})
        readme_path = str(item_dir / "README.md")

    if stamp_in_progress:
        mutated = False
        exec_block = data.setdefault("execution", {})
        if not exec_block.get("started_ts"):
            exec_block["started_ts"] = _now_iso()
            mutated = True
        if data.get("status") == "approved":
            data["status"] = "in_progress"
            mutated = True
        if mutated:
            try:
                if item_path is None:
                    pipeline_state.save_item(data)
                else:
                    item_path.write_text(
                        json.dumps(data, indent=2, ensure_ascii=False) + "\n",
                        encoding="utf-8",
                    )
                _invalidate_stage_cache()
            except OSError as e:
                log.warning("_build_seeded_prompt: failed to stamp in_progress on %s: %s",
                            slug, e)

    work_type = (data.get("work_type") or "django").lower()
    if work_type not in {"django", "automation"}:
        work_type = "django"
    title = data.get("title") or slug
    branch = f"pipeline/{slug}"
    template_name = f"mypipeline/launch_prompts/{work_type}.txt"

    # Rejection metadata for re-launch prompts (Step 3 of auto-relaunch).
    qa = data.get("qa") or {}
    rejected_reason = qa.get("rejected_reason") or ""
    rejected_by = qa.get("rejected_by") or ""
    revision_round = len(qa.get("revision_history") or [])
    max_revision_rounds = settings.PIPELINE_MAX_REVISION_ROUNDS

    try:
        prompt = render_to_string(template_name, {
            "slug": slug,
            "title": title,
            "branch": branch,
            "readme_path": readme_path,
            "repo_path": _LAUNCH_REPO_PATH,
            "deploy_script": _LAUNCH_DEPLOY_SCRIPT,
            "rejected_reason": rejected_reason,
            "rejected_by": rejected_by,
            "revision_round": revision_round,
            "max_revision_rounds": max_revision_rounds,
        }).strip()
    except Exception as e:
        log.exception("_build_seeded_prompt: template render failed slug=%s wt=%s: %s",
                      slug, work_type, e)
        raise _LauncherError(
            500,
            {"error": f"prompt template missing or invalid for work_type={work_type!r}"},
        )
    return prompt, work_type, title


@login_required
@require_http_methods(["GET"])
def session_launcher(request, slug):
    """Return a seeded launch prompt for the approved item ``slug``.

    Response shape:
        {
          "ok":         true,
          "slug":       "<slug>",
          "title":      "<title>",
          "work_type":  "django" | "automation",
          "branch":     "pipeline/<slug>"     # django only
          "prompt":     "<paste-into-claude>"
        }
    """
    _require_owner(request)
    if not _launcher_enabled():
        return _launcher_disabled_response()
    try:
        prompt, work_type, title = _build_seeded_prompt(slug)
    except _LauncherError as e:
        return JsonResponse(e.payload, status=e.status)
    branch = f"pipeline/{slug}"
    return JsonResponse({
        "ok": True,
        "slug": slug,
        "title": title,
        "work_type": work_type,
        "branch": branch if work_type == "django" else "",
        "prompt": prompt,
    })


# ─────────────────────────────────────────────────────────────────────────────
# Fan-out launcher — POST /my-pipeline/launch-agent/<slug>/
# Spawns a detached `claude -p` agent in an isolated git worktree.
# Feature-flagged behind settings.PIPELINE_FANOUT_ENABLED (default OFF).
# ─────────────────────────────────────────────────────────────────────────────


@login_required
@require_http_methods(["POST"])
def launch_agent(request, slug):
    """Spawn a background Claude agent for the approved item ``slug``.

    Returns 202 ``{ok, slug, pid, log_path, worktree, started_ts, log_url}``
    on success. 429 when the parallel cap is reached, 409 on a self-modifying
    conflict, 413 if the seeded prompt is too long, 503 when fan-out is
    disabled by feature flag.
    """
    _require_owner(request)
    if not settings.PIPELINE_FANOUT_ENABLED:
        return JsonResponse({"error": "fanout disabled"}, status=503)
    try:
        prompt, work_type, _title = _build_seeded_prompt(slug)
    except _LauncherError as e:
        return JsonResponse(e.payload, status=e.status)

    # Import locally — agent_runner pulls in psutil/Popen helpers that don't
    # need to be loaded for any other mypipeline view.
    from .agent_runner import (
        spawn_agent, CapExceeded, SelfModifyingConflict, PromptTooLongError,
    )
    try:
        state = spawn_agent(slug, prompt, work_type)
    except CapExceeded:
        return JsonResponse(
            {"error": "max parallel agents reached"}, status=429,
        )
    except SelfModifyingConflict as e:
        return JsonResponse(
            {"error": str(e), "conflicting_slug": e.other}, status=409,
        )
    except PromptTooLongError as e:
        return JsonResponse({"error": str(e)}, status=413)
    except FileNotFoundError as e:
        return JsonResponse({"error": str(e)}, status=404)
    except OSError as e:
        log.exception("launch_agent: spawn failed slug=%s: %s", slug, e)
        return JsonResponse({"error": str(e)}, status=500)

    state["log_url"] = reverse("mypipeline:agent_log", args=[slug])
    _invalidate_stage_cache()
    return JsonResponse({"ok": True, "slug": slug, **state}, status=202)


@login_required
@require_http_methods(["GET"])
def running_agents(request):
    """Return the current set of running agents for the UI poll."""
    _require_owner(request)
    if not settings.PIPELINE_FANOUT_ENABLED:
        return JsonResponse({"ok": True, "enabled": False, "agents": []})
    from .agent_runner import list_running
    return JsonResponse({"ok": True, "enabled": True, "agents": list_running()})


@login_required
@require_http_methods(["GET"])
def agent_log(request, slug):
    """Return the last N lines of the agent log for ``slug`` as text/plain.

    Phase 1.5: non-live tail-of-log render. SSE streaming is a follow-up.
    """
    from django.http import HttpResponse
    _require_owner(request)
    if not SLUG_RE.match(slug):
        return JsonResponse({"error": "invalid slug"}, status=400)

    # Look in Approved/ first, then Done/ — items completed mid-stream may
    # already have moved.
    candidates = [
        _STAGE_TO_DIR["approved"].resolve() / slug / "notes" / "agent.log",
        _STAGE_TO_DIR["done"].resolve() / slug / "notes" / "agent.log",
    ]
    log_path = next((p for p in candidates if p.is_file()), None)
    if log_path is None:
        return HttpResponse("(no log file yet)", content_type="text/plain; charset=utf-8",
                            status=404)

    try:
        with log_path.open("rb") as f:
            f.seek(0, os.SEEK_END)
            size = f.tell()
            block = min(size, 64 * 1024)
            f.seek(size - block)
            tail = f.read().decode("utf-8", errors="replace")
        lines = tail.splitlines()[-500:]
    except OSError as e:
        return HttpResponse(f"(log read failed: {e})",
                            content_type="text/plain; charset=utf-8", status=500)

    resp = HttpResponse("\n".join(lines), content_type="text/plain; charset=utf-8")
    resp["Cache-Control"] = "no-cache"
    return resp


# ─────────────────────────────────────────────────────────────────────────────
# Cron endpoints — pipeline back-half, triggered by the Z:\app scheduler runners
#
# The scheduler runs its runners under system Python from a non-interactive
# context that cannot import this project (it lives under OneDrive; the files
# are cloud-only placeholders → ModuleNotFoundError: olympusproperty). So the
# runners (process_tester_approved.py, fanout_reconcile.py) crash-looped for
# days. Fix: the runners are now thin HTTP callers that POST here; the real
# work runs INSIDE the web process, where the venv + project import correctly.
#
# Auth: localhost-only + shared secret (same shape as
# dashboard.views.scheduler_notify). No session/CSRF — the runner has no login.
# ─────────────────────────────────────────────────────────────────────────────
_CRON_SECRET = "oly-pipeline-cron-2026"
_LOCALHOST_ADDRS = {"127.0.0.1", "::1"}


def _cron_authorized(request) -> bool:
    """True only for a localhost POST carrying the shared cron secret."""
    if request.META.get("REMOTE_ADDR") not in _LOCALHOST_ADDRS:
        return False
    try:
        data = json.loads(request.body or b"{}")
    except (json.JSONDecodeError, ValueError):
        return False
    return data.get("secret") == _CRON_SECRET


def _clear_merge_lock(slug: str, expected_ts: str, reason: str) -> None:
    """Compare-and-swap clear of qa.merge_started_ts so the next tick retries,
    without clobbering a concurrent writer's lock."""
    try:
        d2 = pipeline_state.load_item(slug)
        q2 = d2.get("qa") or {}
        if q2.get("merge_started_ts") == expected_ts:
            q2["merge_started_ts"] = None
            q2.setdefault("merge_blocked_reason", f"{reason}; see web log")
            d2["qa"] = q2
            pipeline_state.save_item(d2)
    except Exception as e:
        log.warning("cron merge: cannot clear lock for %s: %s", slug, e)


def run_tester_approved_merges() -> dict:
    """Merge every tester-approved item into feature/ui-improvements + deploy
    --test. Shared by the cron HTTP endpoint AND the in-process tick (see
    mypipeline.apps). Same lock-and-spawn logic the old
    process_tester_approved.py runner had, but it runs in the web process so
    merge_to_ui_improvements.py is invoked with the venv Python
    (``sys.executable``) that can actually import the project. Returns a
    summary: ``{"processed": [...], "failed": [...], "skipped": [...]}``.
    """
    import subprocess

    merge_script = WORKFLOW_ROOT / "workflow" / "merge_to_ui_improvements.py"
    stale_lock_minutes = 30
    processed, failed, skipped = [], [], []

    def _now_iso():
        return datetime.now(timezone.utc).astimezone().isoformat(timespec="seconds")

    def _age_minutes(iso_ts):
        try:
            dt = datetime.fromisoformat(iso_ts)
        except (TypeError, ValueError):
            return 9999.0
        return (datetime.now(dt.tzinfo) - dt).total_seconds() / 60.0

    for data in pipeline_state.list_by_status("tester_approved"):
        slug = data.get("slug")
        if not slug:
            continue
        qa = data.get("qa") or {}
        if qa.get("merge_to_ui_improvements_ts"):
            continue  # already merged
        started = qa.get("merge_started_ts")
        if started and _age_minutes(started) < stale_lock_minutes:
            skipped.append(slug)  # another tick is still working on it
            continue

        # Lock before spawning so a concurrent tick sees it.
        lock_ts = _now_iso()
        qa["merge_started_ts"] = lock_ts
        data["qa"] = qa
        try:
            pipeline_state.save_item(data)
        except Exception as e:
            log.error("cron merge: lock-write failed for %s: %s", slug, e)
            failed.append(slug)
            continue

        try:
            rc = subprocess.run(
                [_sys.executable, str(merge_script), slug],
                capture_output=True, text=True, timeout=600,
            )
        except Exception as e:
            log.exception("cron merge: subprocess failed for %s", slug)
            _clear_merge_lock(slug, lock_ts, f"{type(e).__name__}: {e}")
            failed.append(slug)
            continue

        if rc.returncode == 0:
            processed.append(slug)
        else:
            log.warning("cron merge: %s rc=%s stderr=%s",
                        slug, rc.returncode, (rc.stderr or "")[-1000:])
            _clear_merge_lock(slug, lock_ts, f"merge exit {rc.returncode}")
            failed.append(slug)

    return {"processed": processed, "failed": failed, "skipped": skipped}


@csrf_exempt
@require_http_methods(["POST"])
def cron_process_tester_approved(request):
    """HTTP wrapper around run_tester_approved_merges() (localhost + secret)."""
    if not _cron_authorized(request):
        return JsonResponse({"error": "unauthorized"}, status=403)
    return JsonResponse({"ok": True, **run_tester_approved_merges()})


@csrf_exempt
@require_http_methods(["POST"])
def cron_reconcile_agents(request):
    """Run the fan-out agent reconcile (PID liveness + per-agent timeout).

    Replacement for the crash-looping
    Z:\\app\\scheduler\\runners\\fanout_reconcile.py import.
    """
    if not _cron_authorized(request):
        return JsonResponse({"error": "unauthorized"}, status=403)
    from .agent_runner import reconcile_agents
    try:
        actions = reconcile_agents()
    except Exception as e:
        log.exception("cron reconcile failed")
        return JsonResponse({"ok": False, "error": str(e)}, status=500)
    return JsonResponse({"ok": True, "actions": actions})
