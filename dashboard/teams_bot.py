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
import functools
import traceback
from asgiref.sync import sync_to_async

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


def _with_db_cleanup(fn):
    """Close the current thread's Django DB connection after `fn` returns.

    Used on functions passed through `sync_to_async(thread_sensitive=False)`
    in this module. asgiref runs each call in a thread from its executor; the
    thread opens its own Django connection from the pool and would otherwise
    leave it idle until the gunicorn worker recycles (per Muhammad's
    idle-connection report 2026-05-19).
    """
    @functools.wraps(fn)
    def wrapper(*args, **kwargs):
        try:
            return fn(*args, **kwargs)
        finally:
            try:
                from django.db import connections as _conns
                _conns.close_all()
            except Exception:
                pass
    return wrapper


# ── Adapter (singleton) ────────────────────────────────────────────────────

_adapter = None

def _get_adapter() -> BotFrameworkAdapter:
    global _adapter
    if _adapter is None:
        _adapter = BotFrameworkAdapter(BotFrameworkAdapterSettings(
            app_id=getattr(settings, 'BOT_APP_ID', ''),
            app_password=getattr(settings, 'BOT_APP_SECRET', ''),
            channel_auth_tenant=getattr(settings, 'AZURE_TENANT_ID', ''),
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
                    await sync_to_async(_save_conversation_reference, thread_sensitive=False)(turn_context)
                    await turn_context.send_activity(
                        "Hey! I'm **Olly**, your AI assistant. "
                        "You can message me here anytime — I'll read and respond. "
                        "You can also say **\"Hey Olly, check your Teams\"** on the web app "
                        "and I'll come check this chat."
                    )
        return

    # ── Message from user ──
    if activity.type == ActivityTypes.message:
        await sync_to_async(_save_conversation_reference, thread_sensitive=False)(turn_context)
        user_text = (activity.text or '').strip()

        if not user_text:
            return

        # ── Z:\app workflow approval commands ──
        # Format: "approve <slug>"  or  "reject <slug>: <reason>"
        # Sender identity (verified by Teams) is the credential — only Theresa can approve.
        _wf_lower = user_text.lower().strip()
        if _wf_lower.startswith('approve ') or _wf_lower.startswith('reject '):
            handled = await _handle_workflow_command(turn_context, user_text)
            if handled:
                return
            # If not handled (e.g. sender isn't Theresa), fall through to AI chat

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

        # Chat with Olly AI
        await _handle_ai_chat(turn_context, user_text)
        return

    # ── Install update ──
    if activity.type == ActivityTypes.install_update:
        await sync_to_async(_save_conversation_reference, thread_sensitive=False)(turn_context)
        return


@_with_db_cleanup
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


async def _handle_workflow_command(turn_context: TurnContext, user_text: str) -> bool:
    """Recognise Z:\\app workflow approve/reject commands and redirect to email.

    The approval pipeline is email-based (the admin machine polls Theresa's
    inbox and executes actions locally where Z:\\app\\ is accessible).
    Production Django can't reach Z:\\app\\ directly, so we don't try to
    execute the action here — we just acknowledge and point Theresa back to
    the approval email.

    Returns True if the message was recognised as a workflow command (and a
    redirect reply was sent). False if it wasn't — caller falls through to AI
    chat.
    """
    import re

    text = (user_text or '').strip()
    text_lower = text.lower()

    m_approve = re.match(r'^approve\s+([a-z0-9][a-z0-9\-]{1,79})\s*$', text_lower)
    m_reject = re.match(r'^reject\s+([a-z0-9][a-z0-9\-]{1,79})\s*(?::\s*(.+))?$', text, re.IGNORECASE)

    if not (m_approve or m_reject):
        return False  # Not a workflow command; let AI chat handle it

    slug = (m_approve or m_reject).group(1).lower()
    verb = 'approve' if m_approve else 'reject'
    subject = f"{verb.upper()} {slug}"
    await turn_context.send_activity(
        f"ℹ️ I hear you on `{verb} {slug}`, but the workflow pipeline is **email-based**, "
        f"not Teams. To {verb} it, open the approval email in Outlook and tap the "
        f"**{verb.capitalize()}** button — or send a new email to yourself with subject "
        f"`{subject}`. The poller processes replies every ~90 seconds."
    )
    return True


async def _handle_ai_chat(turn_context: TurnContext, user_text: str):
    """Run user message through Olly AI and reply in Teams."""
    try:
        from_obj = turn_context.activity.from_property
        user_aad_id = getattr(from_obj, 'aad_object_id', '') or ''
        user_name = getattr(from_obj, 'name', '') or 'there'

        # All ORM + Anthropic calls run in a sync thread
        reply_text = await sync_to_async(_get_ai_reply, thread_sensitive=False)(
            user_text, user_aad_id, user_name
        )
        await turn_context.send_activity(reply_text)

    except Exception as e:
        print(f'[OllyBot] AI chat error: {traceback.format_exc()}')
        await turn_context.send_activity(
            "Sorry, I hit an error processing that. Try again in a moment!"
        )


@_with_db_cleanup
def _get_ai_reply(user_text: str, user_aad_id: str, user_name: str) -> str:
    """Synchronous: look up user, build context, call Claude, save history.

    Uses keyword routing to only load relevant data:
      - People questions → employee directory
      - Portfolio questions → occupancy/KPI data
      - General → base Olly context only (fastest)
    """
    import anthropic
    import datetime
    from dashboard.models import OllyEmployee, OllyKnowledge, OllyBotConversation
    from django.db.models import Max, Avg, Sum

    api_key = getattr(settings, 'ANTHROPIC_API_KEY', '')
    if not api_key:
        return "I'm not configured with an AI key yet. Ask the dev team!"

    # ── Identify the user ──
    user_email = ''
    user_title = ''
    user_property = ''
    if user_aad_id:
        try:
            from dashboard.graph_api import _graph
            import urllib.parse
            graph_user = _graph(f'/users/{urllib.parse.quote(user_aad_id)}',
                                {'$select': 'mail,jobTitle,displayName'})
            user_email = graph_user.get('mail', '') or ''
            user_title = graph_user.get('jobTitle', '') or ''
            user_name = graph_user.get('displayName', '') or user_name
        except Exception:
            pass

    emp = None
    if user_email:
        emp = OllyEmployee.objects.filter(
            email__iexact=user_email, employment_status='Active'
        ).first()
    if emp:
        user_title = user_title or emp.job_title
        user_property = emp.property_name or ''

    # ── Load conversation history ──
    bot_conv = None
    if user_aad_id:
        bot_conv = OllyBotConversation.objects.filter(user_aad_id=user_aad_id).first()

    chat_history = []
    if bot_conv and bot_conv.chat_history:
        try:
            chat_history = json.loads(bot_conv.chat_history)[-18:]
        except Exception:
            chat_history = []

    # ── Strip Teams HTML/mention tags from text ──
    import re
    clean_text = re.sub(r'<at>[^<]*</at>', '', user_text).strip()
    clean_text = re.sub(r'<[^>]+>', '', clean_text).strip()

    # ── Classify the question to decide what data to load ──
    text_lower = clean_text.lower() if clean_text else user_text.lower()

    needs_people = any(kw in text_lower for kw in [
        'who is', 'who are', 'manager', 'supervisor', 'staff', 'employee',
        'contact', 'email for', 'phone', 'works at', 'assigned to',
        'business manager', 'maintenance', 'leasing', 'regional',
        'birthday', 'birth date', 'how long', 'tenure', 'hire date',
        'hired', 'when did', 'when was', 'reports to', 'work at',
        'my boss', 'my manager', 'my supervisor', 'my team', 'my property',
    ])

    needs_portfolio = any(kw in text_lower for kw in [
        'occupancy', 'revenue', 'delinquency', 'exposure', 'units',
        'portfolio', 'properties', 'how many', 'total', 'average',
        'rent', 'income', 'kpi', 'move-in', 'move-out', 'renewal',
    ])

    # ── Reminder intent (schedule a deferred Teams DM) ──
    reminder_section = ''
    try:
        from dashboard.olly_reminders import (
            wants_reminder as _olly_wants_reminder,
            parse_reminder_request as _olly_parse_reminder,
            create_reminder as _olly_create_reminder,
        )
        if user_email and _olly_wants_reminder(text_lower):
            _parsed = _olly_parse_reminder(clean_text)
            if _parsed:
                _r = _olly_create_reminder(
                    user_email=user_email,
                    send_at=_parsed['send_at'],
                    message=_parsed['message'],
                    created_by=f'olly-teams@{user_email}',
                )
                # Parallel write — also create an Outlook calendar event with
                # the reminder flag on, so it surfaces in the speaker's Outlook
                # calendar in addition to the Teams DM. Best-effort: if Graph
                # fails the Teams DM is still scheduled and we just log.
                _cal_link = ''
                try:
                    from dashboard.graph_api import create_calendar_reminder
                    _cal = create_calendar_reminder(
                        user_email,
                        _parsed['message'][:200],
                        _parsed['send_at'],
                        body_html=f'<p>Olly reminder: {_parsed["message"]}</p>',
                        reminder_minutes_before=0,
                    )
                    if _cal and _cal.get('webLink'):
                        _cal_link = _cal['webLink']
                except Exception as _cal_exc:
                    print(f'[OllyBot] calendar reminder write failed (Teams DM still scheduled): {_cal_exc}')
                _when = _parsed['send_at'].strftime('%b %d at %I:%M %p %Z').replace(' at 0', ' at ').strip()
                _outlook_note = ' Outlook event also added.' if _cal_link else ''
                reminder_section = (
                    f'ACTION COMPLETED — Scheduled reminder #{_r.pk} for {_when}. '
                    f'Content: "{_parsed["message"]}".{_outlook_note} '
                    f'It will arrive as a DM here in this Teams chat'
                    f'{" and an Outlook calendar reminder." if _cal_link else "."}\n'
                    f'INSTRUCTIONS: Confirm in ONE short sentence with the time AND '
                    f'gently suggest using Olly on olympusproperty.ai for tighter timing. '
                    f'Example: "Got it - I\'ll ping you on {_when} about {_parsed["message"]}. '
                    f'Heads up: for tighter timing, ask me through Olly on olympusproperty.ai — '
                    f'the Teams reminder runs on a 15-minute sweep so it can land a bit late."\n'
                    f'CRITICAL: Do NOT say "I\'ll watch the clock", "I\'m monitoring the time", '
                    f'"I\'ll keep an eye out", or anything implying you stay active waiting. '
                    f'You schedule it once and the system delivers; you do not stand by.\n\n'
                )
            else:
                reminder_section = (
                    'REMINDER INTENT — user wants a reminder but no specific time was given.\n'
                    'INSTRUCTIONS: Ask them when to fire it, giving examples like '
                    '"in 3 days", "tomorrow at 9am", "next Monday at 2pm". '
                    'Do NOT create the reminder yet. Confirm the time in their NEXT message.\n\n'
                )
    except Exception as _rem_exc:
        print(f'[OllyBot] Reminder intent error: {_rem_exc}')

    # ── People data (only when needed) ──
    people_section = ''
    if needs_people:
        try:
            print(f'[OllyBot] People search triggered for: {text_lower[:80]}')

            # Self-lookup: if the user asks about "my" anything, inject their record
            if emp and any(w in text_lower for w in ['my boss', 'my manager', 'my supervisor',
                    'my team', 'my property', 'my hire', 'my tenure', 'my birthday']):
                people_section = (
                    f'YOUR EMPLOYEE RECORD ({user_name}):\n'
                    f'- Title: {emp.job_title}\n'
                    f'- Property: {emp.property_name}\n'
                    f'- Supervisor: {emp.supervisor_name}\n'
                    f'- Hire date: {emp.hire_date}\n'
                    + (f'- Original hire: {emp.original_hire_date}\n' if emp.original_hire_date and emp.original_hire_date != emp.hire_date else '')
                    + (f'- Tenure: {emp.tenure_years:.1f} years\n' if emp.tenure_years else '')
                    + (f'- Birthday: {emp.birth_date.strftime("%b %d")}\n' if emp.birth_date else '')
                    + '\n'
                )
            # Search for employees matching keywords in the question
            # Extract likely property or person name from the question
            search_results = []

            # Try matching by property name
            all_props = OllyEmployee.objects.filter(
                employment_status='Active'
            ).values_list('property_name', flat=True).distinct()
            matched_prop = None
            for prop in all_props:
                if prop and prop.lower() in text_lower:
                    matched_prop = prop
                    break
            # Also try partial match (e.g. "1818 church" matching "1818 Church Street")
            if not matched_prop:
                import re
                words = re.findall(r'\b[a-z0-9]+\b', text_lower)
                for prop in all_props:
                    if prop and all(w in prop.lower() for w in words if len(w) > 2 and w not in (
                        'who', 'the', 'for', 'what', 'and', 'are', 'how', 'manager', 'staff',
                        'business', 'maintenance', 'leasing', 'assigned', 'works',
                    )):
                        matched_prop = prop
                        break

            if matched_prop:
                staff = list(OllyEmployee.objects.filter(
                    property_name=matched_prop, employment_status='Active'
                ).values_list('first_name', 'last_name', 'job_title', 'email',
                              'supervisor_name', 'hire_date', 'original_hire_date',
                              'tenure_years', 'birth_date')[:20])
                if staff:
                    people_section = f'STAFF AT {matched_prop.upper()}:\n'
                    for fn, ln, title, email, sup, hire, orig_hire, tenure, bday in staff:
                        line = f'- {fn} {ln} — {title} ({email})'
                        if sup:
                            line += f' | Supervisor: {sup}'
                        if hire:
                            line += f' | Last hire: {hire}'
                        if orig_hire and orig_hire != hire:
                            line += f' | Original hire: {orig_hire}'
                        if tenure:
                            line += f' | Tenure: {tenure:.1f} yrs'
                        if bday:
                            line += f' | Birthday: {bday.strftime("%b %d")}'
                        people_section += line + '\n'
                    people_section += '\n'
                else:
                    people_section = f'No active employees found at "{matched_prop}".\n\n'
            else:
                # Try matching by person name
                name_words = [w for w in text_lower.split() if len(w) > 2 and w not in (
                    'who', 'the', 'for', 'what', 'and', 'are', 'how', 'manager',
                    'staff', 'business', 'maintenance', 'leasing', 'contact',
                    'email', 'phone', 'assigned', 'when', 'long', 'has', 'been',
                    'birthday', 'birth', 'date', 'tenure', 'hired', 'hire',
                    'does', 'work', 'reports',
                )]
                if name_words:
                    from django.db.models import Q
                    q = Q()
                    for w in name_words[:3]:
                        q |= Q(first_name__icontains=w) | Q(last_name__icontains=w)
                    matches = list(OllyEmployee.objects.filter(
                        q, employment_status='Active'
                    ).values_list('first_name', 'last_name', 'job_title', 'email',
                                  'property_name', 'supervisor_name', 'hire_date',
                                  'original_hire_date', 'tenure_years', 'birth_date')[:10])
                    if matches:
                        people_section = 'EMPLOYEE SEARCH RESULTS:\n'
                        for fn, ln, title, email, prop, sup, hire, orig_hire, tenure, bday in matches:
                            line = f'- {fn} {ln} — {title} at {prop} ({email})'
                            if sup:
                                line += f' | Supervisor: {sup}'
                            if hire:
                                line += f' | Last hire: {hire}'
                            if orig_hire and orig_hire != hire:
                                line += f' | Original hire: {orig_hire}'
                            if tenure:
                                line += f' | Tenure: {tenure:.1f} yrs'
                            if bday:
                                line += f' | Birthday: {bday.strftime("%b %d")}'
                            people_section += line + '\n'
                        people_section += '\n'
        except Exception:
            pass

    # ── Portfolio data (only when needed) ──
    portfolio_section = ''
    if needs_portfolio:
        try:
            from dashboard.models import OlympusLeaseTrendAnalysis
            snap_date = OlympusLeaseTrendAnalysis.objects.aggregate(
                m=Max('snapshotdate'))['m']
            if snap_date:
                snap_qs = OlympusLeaseTrendAnalysis.objects.filter(
                    snapshotdate=snap_date, percentage_occupacy__gt=0)
                total_units = OlympusLeaseTrendAnalysis.objects.filter(
                    snapshotdate=snap_date).aggregate(s=Sum('total_units'))['s'] or 0
                avg_occ = round(snap_qs.aggregate(a=Avg('percentage_occupacy'))['a'] or 0, 1)
                prop_count = OlympusLeaseTrendAnalysis.objects.filter(
                    snapshotdate=snap_date).values('property_number').distinct().count()

                rev = exp = deli = 'N/A'
                try:
                    from django.db import connection
                    with connection.cursor() as cur:
                        cur.execute(
                            'SELECT total_rental_income, exposure, delinquency '
                            'FROM web_ai."OlympusLeaseKpisTrendMonthly" '
                            'WHERE total_rental_income IS NOT NULL '
                            'ORDER BY "enddateofmonth" DESC LIMIT 1'
                        )
                        row = cur.fetchone()
                        if row:
                            rev = f'${row[0]:,.0f}' if row[0] else 'N/A'
                            exp = round((row[1] or 0) * 100, 1)
                            deli = round((row[2] or 0) * 100, 1)
                except Exception:
                    pass

                portfolio_section = (
                    f'PORTFOLIO SNAPSHOT ({snap_date}):\n'
                    f'- {prop_count} properties | {total_units:,} units | {avg_occ}% occupancy\n'
                    f'- Revenue: {rev} | Exposure: {exp}% | Delinquency: {deli}%\n\n'
                )
        except Exception:
            pass

    # ── Learned knowledge (always lightweight, ~20 items) ──
    knowledge_section = ''
    try:
        kb = list(OllyKnowledge.objects.filter(is_active=True).order_by(
            '-times_referenced', '-updated_at')[:20])
        if kb:
            knowledge_section = 'OLLY KNOWLEDGE:\n' + '\n'.join(
                f'- [{k.category}] {k.title}: {k.content}' for k in kb
            ) + '\n\n'
    except Exception:
        pass

    # ── Build system prompt ──
    # IMPORTANT: tz-aware Chicago time. Naive datetime.now() on a UTC server
    # gave the LLM a 5-hour-ahead "current time" which it then used to
    # compute relative reminders (e.g. "in 5 min" came back as 4:16 PM
    # instead of 11:16 AM CDT). Verified 2026-04-30.
    from zoneinfo import ZoneInfo
    now = datetime.datetime.now(ZoneInfo("America/Chicago"))
    system_prompt = (
        f"You are Olly, the AI assistant for Olympus Property Management.\n"
        f"TIME: {now.strftime('%A, %B %d, %Y %I:%M %p %Z')}\n"
        f"CHANNEL: Microsoft Teams (direct chat)\n\n"

        f"YOU ARE TALKING TO: {user_name}\n"
        + (f"Email: {user_email}\n" if user_email else "")
        + (f"Title: {user_title}\n" if user_title else "")
        + (f"Property: {user_property}\n" if user_property else "")
        + "\n"

        f"RESPONSE STYLE:\n"
        f"- Be CONCISE. This is Teams chat, not a report. Keep replies short.\n"
        f"- Lead with the key answer in 1-2 sentences.\n"
        f"- Use **bold** for emphasis. Teams supports markdown.\n"
        f"- NEVER invent numbers. If you don't have data, say so.\n"
        f"- For deep analysis, suggest the web app at olympusproperty.ai.\n"
        f"- BIRTHDAYS: Only share month and day (e.g. April 19). NEVER reveal the birth year or age.\n\n"

        + reminder_section
        + portfolio_section
        + people_section
        + knowledge_section
    )

    # ── Model routing ──
    model = 'claude-haiku-4-5-20251001'
    max_tokens = 600
    complex_keywords = ['email', 'draft', 'report', 'compare', 'analyze',
                       'across all', 'every property', 'write a', 'explain']
    if any(kw in text_lower for kw in complex_keywords):
        model = 'claude-sonnet-4-6'
        max_tokens = 1200

    # ── Build messages ──
    messages = list(chat_history)
    messages.append({'role': 'user', 'content': user_text})

    # ── Call Claude ──
    client = anthropic.Anthropic(api_key=api_key)
    response = client.messages.create(
        model=model,
        max_tokens=max_tokens,
        system=system_prompt,
        messages=messages,
    )
    reply_text = response.content[0].text

    # ── Save conversation history ──
    chat_history.append({'role': 'user', 'content': user_text})
    chat_history.append({'role': 'assistant', 'content': reply_text})
    chat_history = chat_history[-18:]
    if bot_conv:
        bot_conv.chat_history = json.dumps(chat_history)
        bot_conv.save(update_fields=['chat_history'])

    return reply_text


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
        # deserialize() may not map camelCase JSON keys properly —
        # ensure critical fields are set from the raw body
        if not activity.service_url and body.get('serviceUrl'):
            activity.service_url = body['serviceUrl']
        if not activity.channel_id and body.get('channelId'):
            activity.channel_id = body['channelId']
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
                           message: str = '', html: str = '',
                           importance: str = 'normal') -> bool:
    """Send a proactive message to a user via the Olly Teams bot.

    Provide either user_aad_id or user_email to identify the user.
    importance: 'normal', 'high', or 'urgent'.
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
            activity = Activity(
                type=ActivityTypes.message,
                text=html if html else message,
                text_format='xml' if html else 'plain',
            )
            if importance and importance != 'normal':
                activity.importance = importance
                activity.channel_data = {'notification': {'alertInMeeting': True}, 'importance': importance}
            await turn_context.send_activity(activity)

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
