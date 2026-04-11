"""
Olly Teams Bot — Django endpoint for Microsoft Bot Framework.

Handles incoming messages from Teams and supports proactive messaging.
Uses the existing Azure AD app registration (BOT_APP_ID / BOT_APP_SECRET in settings).

Endpoints:
    POST /api/bot/messages  — receives activities from Azure Bot Service

Proactive messaging:
    from dashboard.teams_bot import send_proactive_message
    send_proactive_message(user_email, "Hello from Olly!")
"""
import json
import asyncio
import traceback

from django.http import HttpResponse, JsonResponse
from django.views.decorators.csrf import csrf_exempt
from django.views.decorators.http import require_POST
from django.conf import settings

from botbuilder.core import (
    BotFrameworkAdapter,
    BotFrameworkAdapterSettings,
    TurnContext,
)
from botbuilder.schema import Activity, ActivityTypes


# ── Adapter (singleton) ────────────────────────────────────────────────────

_adapter = None

def _get_adapter() -> BotFrameworkAdapter:
    global _adapter
    if _adapter is None:
        _adapter = BotFrameworkAdapter(BotFrameworkAdapterSettings(
            app_id=getattr(settings, 'BOT_APP_ID', ''),
            app_password=getattr(settings, 'BOT_APP_SECRET', ''),
        ))
    return _adapter


# ── Activity handler ────────────────────────────────────────────────────────

async def _on_turn(turn_context: TurnContext):
    """Handle all incoming activities from Teams."""
    activity = turn_context.activity

    # ── Bot installed / conversation update ──
    if activity.type == ActivityTypes.conversation_update:
        if activity.members_added:
            for member in activity.members_added:
                # Don't greet ourselves
                if member.id != activity.recipient.id:
                    _save_conversation_reference(turn_context)
                    await turn_context.send_activity(
                        "Hey! I'm **Olly**, your AI assistant. "
                        "You can message me here anytime — I'll read and respond. "
                        "You can also say **\"Hey Olly, check your Teams\"** on the web app "
                        "and I'll come check this chat."
                    )
        return

    # ── Message from user ──
    if activity.type == ActivityTypes.message:
        _save_conversation_reference(turn_context)
        user_text = (activity.text or '').strip()

        if not user_text:
            return

        # Check if this is a URL for a pending monitor job
        import re
        url_match = re.search(r'(https?://\S+)', user_text)
        if url_match:
            await _handle_possible_monitor_url(turn_context, url_match.group(1))
            return

        # Check for stop/continue commands for monitor jobs
        text_lower = user_text.lower()
        if any(w in text_lower for w in ['stop', 'done', 'cancel', 'no more']):
            await _handle_monitor_stop(turn_context)
            return
        if any(w in text_lower for w in ['keep', 'continue', 'yes', 'keep watching']):
            await _handle_monitor_continue(turn_context)
            return

        # General message — acknowledge and store for when Olly checks in
        await turn_context.send_activity(
            "Got it! I've saved your message. Next time I check in, I'll respond to this. "
            "Or say **\"Hey Olly, check your Teams\"** on the web app for an immediate response."
        )
        return

    # ── Install update ──
    if activity.type == ActivityTypes.install_update:
        _save_conversation_reference(turn_context)
        return


def _save_conversation_reference(turn_context: TurnContext):
    """Save the conversation reference for proactive messaging later."""
    try:
        ref = TurnContext.get_conversation_reference(turn_context.activity)
        ref_dict = ref.as_dict() if hasattr(ref, 'as_dict') else _serialize_ref(ref)

        # Extract user info
        from_obj = turn_context.activity.from_property
        user_aad_id = getattr(from_obj, 'aad_object_id', '') or ''
        user_name = getattr(from_obj, 'name', '') or ''

        from dashboard.models import OllyBotConversation
        OllyBotConversation.objects.update_or_create(
            user_aad_id=user_aad_id,
            defaults={
                'user_name': user_name,
                'conversation_ref': json.dumps(ref_dict),
                'conversation_id': ref_dict.get('conversation', {}).get('id', ''),
            }
        )
    except Exception as e:
        print(f'[OllyBot] save_conversation_reference error: {e}')


def _serialize_ref(ref):
    """Serialize a ConversationReference to a dict."""
    return {
        'activity_id': getattr(ref, 'activity_id', None),
        'user': {'id': ref.user.id, 'name': ref.user.name} if ref.user else None,
        'bot': {'id': ref.bot.id, 'name': ref.bot.name} if ref.bot else None,
        'conversation': {
            'id': ref.conversation.id,
            'name': getattr(ref.conversation, 'name', None),
            'conversation_type': getattr(ref.conversation, 'conversation_type', None),
            'tenant_id': getattr(ref.conversation, 'tenant_id', None),
        } if ref.conversation else None,
        'channel_id': getattr(ref, 'channel_id', None),
        'service_url': getattr(ref, 'service_url', None),
    }


async def _handle_possible_monitor_url(turn_context: TurnContext, url: str):
    """Check if there's a pending monitor job waiting for a URL."""
    try:
        from dashboard.models import OllyMonitorJob
        user_aad_id = getattr(turn_context.activity.from_property, 'aad_object_id', '')

        # Find pending jobs for this user
        from django.contrib.auth.models import User
        pending_jobs = OllyMonitorJob.objects.filter(status='pending_url')
        for job in pending_jobs:
            job.url = url.rstrip('.,;:)')
            job.status = 'active'
            job.save(update_fields=['url', 'status', 'updated_at'])
            await turn_context.send_activity(
                f"**Monitor #{job.pk} is now active!**\n\n"
                f"Watching: {url[:80]}\n\n"
                f"Looking for: {job.condition}\n\n"
                f"Checking every {job.interval_minutes} minutes. "
                f"I'll post updates here each time I check."
            )
            return

        # No pending job — just acknowledge the URL
        await turn_context.send_activity(
            f"Got the URL: {url[:80]}\n\n"
            f"I don't have a pending monitor job for it right now. "
            f"To start monitoring, say **\"Hey Olly, monitor this site\"** on the web app first, "
            f"then paste the URL here."
        )
    except Exception as e:
        print(f'[OllyBot] handle_monitor_url error: {e}')
        await turn_context.send_activity("Got the URL — I'll pick it up on my next check.")


async def _handle_monitor_stop(turn_context: TurnContext):
    """Stop any condition_met monitor jobs."""
    try:
        from dashboard.models import OllyMonitorJob
        met_jobs = OllyMonitorJob.objects.filter(status='condition_met')
        if met_jobs.exists():
            count = met_jobs.update(status='stopped')
            await turn_context.send_activity(
                f"Stopped {count} monitor job(s). Let me know if you need me to watch anything else!"
            )
        else:
            await turn_context.send_activity(
                "No active monitors to stop right now."
            )
    except Exception as e:
        print(f'[OllyBot] handle_monitor_stop error: {e}')


async def _handle_monitor_continue(turn_context: TurnContext):
    """Reactivate condition_met monitor jobs."""
    try:
        from dashboard.models import OllyMonitorJob
        met_jobs = OllyMonitorJob.objects.filter(status='condition_met')
        if met_jobs.exists():
            for job in met_jobs:
                job.status = 'active'
                job.last_result = 'User requested continued monitoring.'
                job.save(update_fields=['status', 'last_result', 'updated_at'])
            await turn_context.send_activity(
                f"Reactivated! I'll keep checking every {job.interval_minutes} minutes "
                f"and let you know if anything changes."
            )
        else:
            await turn_context.send_activity("No monitors waiting for your response right now.")
    except Exception as e:
        print(f'[OllyBot] handle_monitor_continue error: {e}')


# ── Django view ─────────────────────────────────────────────────────────────

@csrf_exempt
@require_POST
def bot_messages(request):
    """Django view that receives Bot Framework activities from Azure."""
    try:
        body = json.loads(request.body)
        activity = Activity().deserialize(body)
        auth_header = request.META.get('HTTP_AUTHORIZATION', '')

        adapter = _get_adapter()

        # Run the async handler in a new event loop
        loop = asyncio.new_event_loop()
        try:
            loop.run_until_complete(
                adapter.process_activity(activity, auth_header, _on_turn)
            )
        finally:
            loop.close()

        return HttpResponse(status=200)
    except Exception as e:
        print(f'[OllyBot] bot_messages error: {traceback.format_exc()}')
        return HttpResponse(status=200)  # Always 200 to avoid Bot Service retries


# ── Proactive messaging ─────────────────────────────────────────────────────

def send_proactive_message(user_aad_id: str = None, user_email: str = None,
                           message: str = '', html: str = '') -> bool:
    """Send a proactive message to a user via the Olly Teams bot.

    Provide either user_aad_id or user_email to identify the user.
    Returns True on success.
    """
    try:
        from dashboard.models import OllyBotConversation

        # Find conversation reference
        conv = None
        if user_aad_id:
            conv = OllyBotConversation.objects.filter(user_aad_id=user_aad_id).first()
        if not conv and user_email:
            # Look up AAD ID from email
            from dashboard.graph_api import _graph
            import urllib.parse
            try:
                user_data = _graph(f'/users/{urllib.parse.quote(user_email)}', {'$select': 'id'})
                aad_id = user_data.get('id', '')
                if aad_id:
                    conv = OllyBotConversation.objects.filter(user_aad_id=aad_id).first()
            except Exception:
                pass

        if not conv or not conv.conversation_ref:
            print(f'[OllyBot] No conversation reference for user {user_aad_id or user_email}')
            return False

        ref_dict = json.loads(conv.conversation_ref)

        # Build ConversationReference from stored dict
        from botbuilder.schema import ConversationReference, ConversationAccount, ChannelAccount
        ref = ConversationReference(
            activity_id=ref_dict.get('activity_id'),
            user=ChannelAccount(**ref_dict['user']) if ref_dict.get('user') else None,
            bot=ChannelAccount(**ref_dict['bot']) if ref_dict.get('bot') else None,
            conversation=ConversationAccount(
                id=ref_dict['conversation']['id'],
                name=ref_dict['conversation'].get('name'),
                conversation_type=ref_dict['conversation'].get('conversation_type'),
                tenant_id=ref_dict['conversation'].get('tenant_id'),
            ) if ref_dict.get('conversation') else None,
            channel_id=ref_dict.get('channel_id'),
            service_url=ref_dict.get('service_url'),
        )

        adapter = _get_adapter()

        async def _callback(turn_context: TurnContext):
            if html:
                await turn_context.send_activity(Activity(
                    type=ActivityTypes.message,
                    text=message or '',
                    text_format='html' if html else 'plain',
                ))
            else:
                await turn_context.send_activity(message)

        loop = asyncio.new_event_loop()
        try:
            loop.run_until_complete(
                adapter.continue_conversation(ref, _callback, getattr(settings, 'BOT_APP_ID', ''))
            )
        finally:
            loop.close()

        return True
    except Exception as e:
        print(f'[OllyBot] send_proactive_message error: {traceback.format_exc()}')
        return False
