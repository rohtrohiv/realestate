"""Views for /accounting/ — the AccountKeeper chat page + JSON API.

Three endpoints, all gated by ``ACCOUNTING_AGENT_ENABLED`` (404 when disabled
so an attacker can't probe for the feature's existence):

* ``GET  /accounting/``           — renders the chat page
* ``POST /accounting/api/new/``   — creates a new conversation
* ``POST /accounting/api/<id>/``  — sends a message and returns the reply
"""
from __future__ import annotations

import json
import logging

from django.conf import settings
from django.contrib.auth.decorators import login_required
from django.http import Http404, JsonResponse
from django.shortcuts import get_object_or_404, render
from django.views.decorators.http import require_POST

from . import agent
from .decorators import accounting_user_required
from .models import AccountingConversation, AccountingMessage

logger = logging.getLogger(__name__)

# Cap title at the first ~60 chars of the user's opening message so the sidebar
# stays readable.
TITLE_PREVIEW_LEN = 60


def _kill_switch_check():
    if not settings.ACCOUNTING_AGENT_ENABLED:
        raise Http404()


def _serialize_message(msg: AccountingMessage) -> dict:
    return {
        "id": msg.id,
        "role": msg.role,
        "content": msg.content,
        "created_at": msg.created_at.isoformat(),
    }


def _serialize_conversation(conv: AccountingConversation) -> dict:
    return {
        "id": conv.id,
        "title": conv.title or f"Conversation #{conv.pk}",
        "updated_at": conv.updated_at.isoformat(),
    }


@login_required
@accounting_user_required
def accounting_page(request):
    _kill_switch_check()
    conversations = list(
        AccountingConversation.objects.filter(user=request.user)[:50]
    )
    initial = [_serialize_conversation(c) for c in conversations]
    return render(request, "accounting/index.html", {
        "conversations_json": json.dumps(initial),
    })


@require_POST
@login_required
@accounting_user_required
def new_conversation(request):
    _kill_switch_check()
    conv = AccountingConversation.objects.create(user=request.user)
    return JsonResponse({"conv_id": conv.id, "title": ""})


@require_POST
@login_required
@accounting_user_required
def chat_api(request, conv_id: int):
    _kill_switch_check()

    try:
        body = json.loads(request.body.decode("utf-8") or "{}")
    except json.JSONDecodeError:
        return JsonResponse({"error": "invalid_json"}, status=400)

    user_message = (body.get("user_message") or "").strip()
    if not user_message:
        return JsonResponse({"error": "empty_message"}, status=400)

    conv = get_object_or_404(
        AccountingConversation, pk=conv_id, user=request.user
    )

    AccountingMessage.objects.create(
        conversation=conv, role="user", content=user_message,
    )

    if not conv.title:
        conv.title = user_message[:TITLE_PREVIEW_LEN]

    history = list(conv.messages.values("role", "content"))
    payload = [{"role": m["role"], "content": m["content"]} for m in history]

    try:
        result = agent.answer(payload)
    except Exception as exc:
        logger.exception("AccountKeeper agent call failed")
        return JsonResponse(
            {"error": "agent_error", "detail": str(exc)}, status=500,
        )

    assistant_msg = AccountingMessage.objects.create(
        conversation=conv,
        role="assistant",
        content=result["text"],
        input_tokens=result["input_tokens"],
        output_tokens=result["output_tokens"],
        cache_read_tokens=result["cache_read_tokens"],
        cache_creation_tokens=result["cache_creation_tokens"],
    )

    conv.save()  # bump updated_at; persist title

    return JsonResponse({
        "conv_id": conv.id,
        "title": conv.title,
        "msg_id": assistant_msg.id,
        "text": result["text"],
        "usage": {
            "input_tokens": result["input_tokens"],
            "output_tokens": result["output_tokens"],
            "cache_read_tokens": result["cache_read_tokens"],
            "cache_creation_tokens": result["cache_creation_tokens"],
        },
    })


@login_required
@accounting_user_required
def conversation_messages(request, conv_id: int):
    """Return the full message history for a conversation (sidebar click)."""
    _kill_switch_check()
    conv = get_object_or_404(
        AccountingConversation, pk=conv_id, user=request.user
    )
    msgs = [_serialize_message(m) for m in conv.messages.all()]
    return JsonResponse({
        "conv_id": conv.id,
        "title": conv.title,
        "messages": msgs,
    })


@require_POST
@login_required
@accounting_user_required
def delete_conversation(request, conv_id: int):
    _kill_switch_check()
    conv = get_object_or_404(
        AccountingConversation, pk=conv_id, user=request.user
    )
    conv.delete()
    return JsonResponse({"ok": True})
