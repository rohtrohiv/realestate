"""Intake page for the Z:\\app Workflow System.

Access: `@login_required` (anon → ADFS login) + email allow-list (non-owner → 403).
Draft lifecycle: one active draft per owner; autosave on edit; upload staged to
$WORKFLOW_ROOT/Research/.drafts/<uuid>/; promote writes Research/<slug>/ with
item.json + 7-section README + notes/ containing the uploads.
"""
from __future__ import annotations

import json
import logging
import os
import re
import shutil
import uuid
from datetime import datetime, timezone
from pathlib import Path

from django.conf import settings
from django.contrib.auth.decorators import login_required
from django.core.exceptions import PermissionDenied
from django.db import transaction
from django.http import JsonResponse
from django.shortcuts import get_object_or_404, render
from django.utils.text import slugify
from django.views.decorators.csrf import ensure_csrf_cookie
from django.views.decorators.http import require_http_methods

from .models import PipelineDraft
from .readme_templates import render_readme, job_type_blurb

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
        draft.problem = (data.get("problem") or "").strip()
        draft.save()
        return JsonResponse({
            "id": str(draft.id),
            "updated_ts": draft.updated_ts.isoformat(),
            "files": _list_attachments(draft.id),
        })

    # GET
    draft = _current_draft_or_new(email)
    return render(request, "mypipeline/index.html", {
        "page": "my-pipeline",
        "draft": draft,
        "files": _list_attachments(draft.id),
        "job_type_choices": PipelineDraft.JOB_TYPE_CHOICES,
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
        "Your entire response must be a single JSON object and NOTHING else. "
        "No preamble. No markdown. No code fences. No trailing commentary. "
        "Exact shape:\n"
        '{"title": "...", "problem": "...", "notes": "short coaching"}'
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
        "tags": ["intake", draft.job_type],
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
        staging_target.rename(final_target)

        with transaction.atomic():
            draft.promoted_to_slug = slug
            draft.save(update_fields=["promoted_to_slug", "updated_ts"])

        log.info("mypipeline.promote draft=%s -> %s user=%s", draft.id, slug, email)
        return JsonResponse({"slug": slug})
    except Exception as e:
        shutil.rmtree(staging_target, ignore_errors=True)
        log.exception("mypipeline.promote failed: %s", e)
        return JsonResponse({"error": f"Promote failed: {e}"}, status=500)
