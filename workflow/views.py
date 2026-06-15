"""Desktop/browser fallback approval endpoints.

Most approvals now flow through Olly Teams bot (see dashboard/teams_bot.py
and workflow/actions.py). These endpoints remain as a fallback for
desktop-on-network users who prefer a link click.
"""
from __future__ import annotations

import sys
from pathlib import Path

from django.http import HttpResponseBadRequest
from django.shortcuts import render
from django.views.decorators.http import require_http_methods

# Make Z:\app\workflow importable for _common
_WF_DIR = Path(r"Z:\app\workflow")
if str(_WF_DIR) not in sys.path:
    sys.path.insert(0, str(_WF_DIR))

from . import actions


def _common():
    import _common as c
    return c


def _render_response(request, *, title: str, body_html: str, status: int = 200):
    return render(
        request,
        "workflow/result.html",
        {"page_title": title, "body_html": body_html},
        status=status,
    )


def _verify_token_local(token: str, max_age_seconds: int = 30 * 24 * 3600) -> dict:
    """Server-safe duplicate of _common.verify_approval_token — same secret,
    salt, and TTL, but with no Z:\\ import so approval links also work on
    hosts that can't see the network share (db backend)."""
    import os
    from itsdangerous import BadSignature, SignatureExpired, URLSafeTimedSerializer

    secret = os.environ.get("WORKFLOW_APPROVAL_SECRET")
    if not secret:
        raise ValueError("WORKFLOW_APPROVAL_SECRET is not set in the environment")
    serializer = URLSafeTimedSerializer(secret_key=secret, salt="zapp-workflow-approval-v1")
    try:
        payload = serializer.loads(token, max_age=max_age_seconds)
    except SignatureExpired as e:
        raise ValueError(f"Token expired: {e}") from e
    except BadSignature as e:
        raise ValueError(f"Bad token signature: {e}") from e
    if not isinstance(payload, dict) or "slug" not in payload or "action" not in payload:
        raise ValueError("Malformed token payload")
    return payload


def _verify_token(token: str, expected_action: str):
    try:
        try:
            c = _common()
            payload = c.verify_approval_token(token)
        except ImportError:
            # Z:\app\workflow not importable (server) — verify locally.
            payload = _verify_token_local(token)
    except ValueError as e:
        return None, str(e)
    if payload.get("action") != expected_action:
        return None, f"Token action mismatch: expected {expected_action}, got {payload.get('action')}"
    return payload, None


@require_http_methods(["GET"])
def approve(request, token: str):
    payload, err = _verify_token(token, "approve")
    if err:
        return _render_response(
            request,
            title="Approval link invalid",
            body_html=f"<p>{err}</p>",
            status=400,
        )
    slug = payload["slug"]
    try:
        result = actions.approve(slug, approver=actions.THERESA_EMAIL)
    except actions.WorkflowActionError as e:
        return _render_response(request, title="Cannot approve", body_html=f"<p>{e}</p>", status=400)

    if result.get("already"):
        return _render_response(
            request,
            title="Already processed",
            body_html=f"<p>{result['title']}</p><p>Current status: <code>{result['status']}</code>.</p>",
        )
    return _render_response(
        request,
        title="Approved",
        body_html=(
            f"<h2>✅ {result['title']}</h2>"
            "<p>The item has moved to <code>Approved\\</code> and Claude has been notified via Teams.</p>"
            f"<p style='color:#6D6A63;font-size:12px;'>slug: <code>{slug}</code></p>"
        ),
    )


@require_http_methods(["GET"])
def reject(request, token: str):
    payload, err = _verify_token(token, "reject")
    if err:
        return _render_response(
            request,
            title="Reject link invalid",
            body_html=f"<p>{err}</p>",
            status=400,
        )
    slug = payload["slug"]
    from mypipeline import state as pipeline_state
    try:
        if pipeline_state.use_db():
            data = pipeline_state.load_item(slug)
        else:
            data, _ = _common().load_item(slug)
    except (FileNotFoundError, pipeline_state.ItemNotFound):
        return _render_response(
            request,
            title="Item not found",
            body_html=f"<p>Item {slug!r} not found.</p>",
            status=404,
        )
    return render(
        request,
        "workflow/reject_form.html",
        {"title": data["title"], "slug": slug, "token": token},
    )


@require_http_methods(["POST"])
def reject_submit(request, token: str):
    payload, err = _verify_token(token, "reject")
    if err:
        return HttpResponseBadRequest(f"Token invalid: {err}")
    slug = payload["slug"]
    reason = (request.POST.get("reason") or "").strip()
    if not reason:
        return _render_response(request, title="Reason required", body_html="<p>Please provide a reason.</p>", status=400)
    try:
        result = actions.reject(slug, reason=reason, rejector=actions.THERESA_EMAIL)
    except actions.WorkflowActionError as e:
        return _render_response(request, title="Cannot reject", body_html=f"<p>{e}</p>", status=400)

    return _render_response(
        request,
        title="Rejected",
        body_html=(
            f"<h2>✗ {result['title']}</h2>"
            "<p>Moved back to <code>Research\\</code> with your reason recorded.</p>"
            f"<details style='margin-top:12px;'><summary>Your reason</summary><pre>{result['reason']}</pre></details>"
        ),
    )
