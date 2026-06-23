"""Daily Focus Meeting — dispatch + agenda logic.

Three main surfaces:
  - get_or_create_meeting_for_tomorrow() → DailyFocusMeeting | None
  - dispatch_intake_emails(meeting)      → dict
  - compile_and_patch_meeting(meeting)   → bool
"""
import base64
import json
import uuid
import zoneinfo
import logging
import urllib.parse
from datetime import date, datetime, timedelta, timezone

from django.conf import settings
from django.db.models import Q
from django.template.defaultfilters import urlize
from django.utils import timezone as dj_timezone
from django.utils.html import conditional_escape

from dashboard import graph_api

logger = logging.getLogger(__name__)

_DISPLAY_TZ = zoneinfo.ZoneInfo('America/Chicago')


def _local(dt: datetime) -> datetime:
    """Convert an aware UTC datetime to America/Chicago for display."""
    return dt.astimezone(_DISPLAY_TZ) if dt.tzinfo else dt.replace(tzinfo=timezone.utc).astimezone(_DISPLAY_TZ)

# ── Topic definitions ─────────────────────────────────────────────────────────

TOPICS = [
    {
        'key': 'blockers_risks',
        'label': 'Blockers / Risks',
        'has_structured_fields': True,
        'fields': [
            {'key': 'description',  'label': 'Describe the blocker or risk', 'type': 'textarea'},
            {'key': 'impacted_area','label': 'What is impacted?',            'type': 'text'},
            {'key': 'owner',        'label': 'Who owns the resolution?',     'type': 'text'},
            {'key': 'urgency',      'label': 'Urgency',
             'type': 'select',
             'options': ['Critical — stop everything', 'High — resolve today', 'Medium — this week', 'Low — tracking']},
        ],
    },
    {
        'key': 'priority_updates',
        'label': 'Priority Updates',
        'has_structured_fields': True,
        'fields': [
            {'key': 'update',    'label': 'What is the update?',           'type': 'textarea'},
            {'key': 'project',   'label': 'Project / initiative name',     'type': 'text'},
            {'key': 'milestone', 'label': 'Milestone or deliverable',      'type': 'text'},
            {'key': 'status',    'label': 'Status',
             'type': 'select',
             'options': ['On track', 'At risk', 'Delayed', 'Completed']},
        ],
    },
    {
        'key': 'decisions_needed',
        'label': 'Decisions Needed',
        'has_structured_fields': True,
        'fields': [
            {'key': 'decision',    'label': 'What decision is needed?',         'type': 'textarea'},
            {'key': 'options',     'label': 'Options available (one per line)', 'type': 'textarea'},
            {'key': 'by_when',     'label': 'Decision needed by',               'type': 'text'},
            {'key': 'decision_owner', 'label': 'Who makes the call?',           'type': 'text'},
        ],
    },
    {
        'key': 'cross_team',
        'label': 'Cross-Team Dependencies',
        'has_structured_fields': True,
        'fields': [
            {'key': 'dependency',   'label': 'What is needed from another team?',  'type': 'textarea'},
            {'key': 'from_team',    'label': 'Which team / person?',               'type': 'text'},
            {'key': 'needed_by',    'label': 'Needed by (date / time)',            'type': 'text'},
            {'key': 'impact_if_late','label': 'Impact if late',                    'type': 'textarea'},
        ],
    },
    {
        'key': 'timeline_concerns',
        'label': 'Timeline Concerns',
        'has_structured_fields': False,
        'fields': [],
    },
    {
        'key': 'resource_needs',
        'label': 'Resource Needs',
        'has_structured_fields': False,
        'fields': [],
    },
    {
        'key': 'escalations',
        'label': 'Escalations',
        'has_structured_fields': False,
        'fields': [],
    },
    {
        'key': 'project_updates',
        'label': 'Project Updates',
        'has_structured_fields': False,
        'fields': [],
    },
    {
        'key': 'operational_issues',
        'label': 'Operational Issues',
        'has_structured_fields': True,
        'fields': [
            {'key': 'issue',      'label': 'Describe the issue',               'type': 'textarea'},
            {'key': 'property',   'label': 'Property / location (if specific)', 'type': 'text'},
            {'key': 'root_cause', 'label': 'Known or suspected root cause',    'type': 'textarea'},
            {'key': 'action_taken','label': 'Action taken so far',             'type': 'textarea'},
        ],
    },
    {
        'key': 'client_investor',
        'label': 'Client/Investor Concerns',
        'has_structured_fields': False,
        'fields': [],
    },
    {
        'key': 'data_reporting',
        'label': 'Data/Reporting Issues',
        'has_structured_fields': False,
        'fields': [],
    },
    {
        'key': 'other',
        'label': 'Other',
        'has_structured_fields': False,
        'fields': [],
    },
]

TOPIC_KEYS = {t['key'] for t in TOPICS}
PRIORITY_LEVELS = ['must_discuss', 'if_time_allows', 'fyi_only']

# ── Internal helpers ──────────────────────────────────────────────────────────

def _olly_context_cache_get(email: str):
    from django.core.cache import cache
    return cache.get(f'df_olly_ctx:{email.lower()}')


def _olly_context_cache_set(email: str, value: dict):
    from django.core.cache import cache
    cache.set(f'df_olly_ctx:{email.lower()}', value, 60)


def build_olly_context(submission, topic_key: str, field_key: str = '') -> dict:
    """Gather lightweight context for the Olly draft endpoint.

    Returns ``{recent_calendar, open_research_items, warnings}``. Hard 5-second
    budget across all sources; on any per-source failure we attach a warning
    and continue. Cached per (attendee_email) for 60 seconds.
    """
    import os
    import json as _json
    import time as _time

    cached = _olly_context_cache_get(submission.attendee_email)
    if cached is not None:
        return cached

    deadline = _time.monotonic() + 5.0
    warnings = []
    context = {
        'attendee_email': submission.attendee_email,
        'attendee_name': submission.attendee_name,
        'topic_key': topic_key,
        'field_key': field_key,
        'recent_calendar': [],
        'open_research_items': [],
        'warnings': warnings,
    }

    # Recent calendar events (next 7 days)
    if _time.monotonic() < deadline:
        try:
            events = graph_api.list_user_events(submission.attendee_email, days=7) or []
            context['recent_calendar'] = [
                {
                    'subject': e.get('subject', '')[:120],
                    'start': (e.get('start') or {}).get('dateTime', ''),
                }
                for e in events[:15]
            ]
        except Exception as e:
            warnings.append(f'calendar: {e}')

    # Open research items (db backend: web_ai.pipeline_item; json backend:
    # Z:\app\Research\*\item.json — bounded)
    if _time.monotonic() < deadline:
        _use_db_items = False
        try:
            from mypipeline import state as _pipeline_state
            _use_db_items = _pipeline_state.use_db()
        except Exception:
            pass
        if _use_db_items:
            try:
                for item in _pipeline_state.list_by_status(
                        'research', 'validating', 'needs_revision',
                        'pending_gpt', 'pending_claude', 'rejected', 'backlog'):
                    if submission.attendee_email.lower() in _json.dumps(item).lower():
                        context['open_research_items'].append({
                            'slug': item.get('slug', ''),
                            'title': str(item.get('title') or item.get('slug') or '')[:120],
                            'status': item.get('status', ''),
                        })
                    if len(context['open_research_items']) >= 10:
                        break
            except Exception as e:
                warnings.append(f'research(db): {e}')
        try:
            research_root = r'Z:\app\Research'
            if not _use_db_items and os.path.isdir(research_root):
                seen = 0
                for entry in os.listdir(research_root):
                    if seen >= 200:
                        warnings.append('research scan capped at 200')
                        break
                    if _time.monotonic() >= deadline:
                        warnings.append('context truncated (deadline)')
                        break
                    ipath = os.path.join(research_root, entry, 'item.json')
                    if not os.path.isfile(ipath):
                        continue
                    seen += 1
                    try:
                        with open(ipath, 'r', encoding='utf-8') as fh:
                            item = _json.load(fh)
                    except Exception:
                        continue
                    if item.get('status') in ('done', 'on_hold'):
                        continue
                    title = item.get('title') or item.get('slug') or entry
                    if submission.attendee_email.lower() in _json.dumps(item).lower():
                        context['open_research_items'].append({
                            'slug': item.get('slug', entry),
                            'title': str(title)[:120],
                            'status': item.get('status', ''),
                        })
                    if len(context['open_research_items']) >= 10:
                        break
        except Exception as e:
            warnings.append(f'research: {e}')

    _olly_context_cache_set(submission.attendee_email, context)
    return context


def _next_business_day(d: date) -> date:
    """Return the next weekday after *d*. Friday -> Monday, weekend -> Monday."""
    nxt = d + timedelta(days=1)
    # Mon=0 ... Sun=6
    while nxt.weekday() >= 5:
        nxt += timedelta(days=1)
    return nxt


def _iso_to_aware_dt(iso_str: str, tz_name: str = 'America/Chicago') -> datetime:
    """Parse an ISO datetime string from Graph (which returns local-tz strings
    for calendarView queries with the Prefer header) into a UTC-aware datetime."""
    import zoneinfo
    # Graph returns e.g. "2026-05-21T10:00:00.0000000" (no Z, local tz)
    dt_str = iso_str[:19]  # strip microseconds
    naive = datetime.fromisoformat(dt_str)
    try:
        local_tz = zoneinfo.ZoneInfo(tz_name)
        aware = naive.replace(tzinfo=local_tz)
    except Exception:
        # Fallback: treat as UTC
        aware = naive.replace(tzinfo=timezone.utc)
    return aware


def _build_subject(meeting) -> str:
    """[Daily Focus] Pre-meeting intake — Wed May 21"""
    day_name = meeting.meeting_date.strftime('%a %b ')
    return f'[Daily Focus] Pre-meeting intake — {day_name}{meeting.meeting_date.day}'


def _build_email_html(submission) -> str:
    """Yellow-callout intake email matching claude_question.py's style."""
    cta_url = f'{settings.DAILY_FOCUS_BASE_URL}/daily-focus/{submission.token}/'
    meeting = submission.meeting
    meeting_time = _local(meeting.start_dt).strftime('%I:%M %p').lstrip('0') + ' CT'
    body = (
        '<div style="font-family:DM Sans,Arial,sans-serif;max-width:600px;margin:0 auto;">'
        '<div style="background:#1C2C4A;padding:18px 24px;border-radius:8px 8px 0 0;">'
        '<h2 style="color:#59E6F6;margin:0;font-size:20px;">Daily Focus Meeting</h2>'
        f'<p style="color:#C7D2FE;margin:4px 0 0;font-size:13px;">'
        f'{meeting.meeting_date.strftime("%A, %B ")}{meeting.meeting_date.day}, {meeting.meeting_date.year} &middot; {meeting_time}</p>'
        '</div>'
        '<div style="background:#FDFCFA;border:1px solid #E5E7EB;border-top:none;'
        'padding:20px 24px;border-radius:0 0 8px 8px;">'
        f'<p style="margin:0 0 12px;color:#1C2C4A;font-size:15px;">'
        f'Hi {submission.attendee_name or submission.attendee_email.split("@")[0]},</p>'
        '<p style="background:#FEF3C7;border-left:3px solid #F59E0B;padding:10px 14px;'
        'margin:0 0 16px;border-radius:4px;font-size:13px;color:#1C2C4A;">'
        f'<b>Heads-up:</b> tomorrow\'s Daily Focus Meeting starts at {meeting_time}. '
        'Fill out your intake any time before then — additions auto-save as you type.</p>'
        '<p style="margin:0 0 20px;color:#374151;font-size:14px;">'
        'Click below to open the intake form. Add entries as work happens throughout '
        'the day; it will auto-submit 5 minutes before the meeting.</p>'
        f'<a href="{cta_url}" style="display:inline-block;background:#1C2C4A;color:#59E6F6;'
        'padding:12px 28px;border-radius:6px;text-decoration:none;font-weight:600;'
        'font-size:15px;letter-spacing:.02em;">Open tomorrow\'s intake form &#8594;</a>'
        '<p style="margin:20px 0 0;font-size:11px;color:#9CA3AF;">'
        'This link is unique to you. Form closes 5 minutes before the meeting.</p>'
        '</div>'
        '</div>'
    )
    return body


# ── Public API ────────────────────────────────────────────────────────────────

def classify_with_olly(submission, free_text: str) -> dict:
    """Take a user's free-form intent string and ask Claude Haiku to:

    - Pick the best matching topic_key from TOPICS
    - Fill in that topic's fields with a draft
    - Choose a priority_level
    - Optionally raise a clarifying_question if details are too thin

    Returns:
        {
            'topic_key': str,                  # from TOPIC_KEYS
            'fields':    dict[str, str],       # keyed by field.key for that topic
            'priority_level': str,             # one of PRIORITY_LEVELS
            'clarifying_question': str | None, # non-empty if Olly needs more info
            'confidence': float,               # 0..1
        }

    Raises on Anthropic error or missing API key.
    """
    from django.conf import settings as _s

    api_key = getattr(_s, 'ANTHROPIC_API_KEY', '') or ''
    if not api_key:
        raise RuntimeError('ANTHROPIC_API_KEY is not configured on this environment.')

    import anthropic as _anthropic

    # Build topic schema summary for the prompt — Olly needs the keys + field
    # shapes to know what to fill in.
    schema_lines = []
    for t in TOPICS:
        key = t['key']
        label = t['label']
        if t.get('has_structured_fields') and t.get('fields'):
            fnames = ', '.join(f['key'] for f in t['fields'])
            schema_lines.append(f'- {key} ("{label}"): fields={fnames}')
        else:
            schema_lines.append(f'- {key} ("{label}"): fields=_text')
    schema_block = '\n'.join(schema_lines)

    existing = json.dumps(submission.responses or {}, default=str)[:4000]

    system_prompt = (
        "You are Olly, classifying a Daily Focus Meeting attendee's free-form "
        "intent into the structured agenda schema. Pick ONE topic and draft its "
        "fields concisely (1-3 sentences each, factual, no marketing tone). "
        "Always draft the fields from whatever the user gave you, even if it's "
        "thin — an imperfect draft the user can edit beats asking a question. "
        "Set clarifying_question to null in nearly all cases. ONLY ask a "
        "clarifying_question when the text is so ambiguous you cannot confidently "
        "pick any topic at all; never ask just to enrich or refine a field you "
        "could already fill with a reasonable guess.\n\n"
        "Available topics (schema):\n"
        f"{schema_block}\n\n"
        "Priority levels: must_discuss, if_time_allows, fyi_only. Default to "
        "if_time_allows when uncertain.\n\n"
        "Respond with ONLY a single-line JSON object — no prose, no markdown — "
        "matching this shape exactly:\n"
        '{"topic_key": "...", "fields": {...}, "priority_level": "...", '
        '"clarifying_question": null | "...", "confidence": 0.0-1.0}'
    )

    user_message = (
        f"User intent:\n{(free_text or '').strip()[:2000]}\n\n"
        f"Existing submitted entries (avoid duplicating these):\n{existing}\n\n"
        "Classify and draft."
    )

    client = _anthropic.Anthropic(api_key=api_key)
    resp = client.messages.create(
        model='claude-haiku-4-5-20251001',
        max_tokens=600,
        system=system_prompt,
        messages=[{'role': 'user', 'content': user_message}],
    )
    raw = resp.content[0].text if resp.content else '{}'

    # Strip code fences if Claude wrapped it in markdown despite the instruction
    raw_stripped = raw.strip()
    if raw_stripped.startswith('```'):
        raw_stripped = raw_stripped.strip('`')
        # Drop leading "json" hint line if present
        if raw_stripped.lower().startswith('json'):
            raw_stripped = raw_stripped[4:]
        raw_stripped = raw_stripped.strip()

    try:
        result = json.loads(raw_stripped)
    except json.JSONDecodeError:
        # If Claude returned non-JSON, surface a clarifying-question fallback so
        # the UI can still recover gracefully.
        return {
            'topic_key': '',
            'fields': {},
            'priority_level': 'if_time_allows',
            'clarifying_question': 'Could you give me a bit more detail about what you want to add?',
            'confidence': 0.0,
        }

    # Validate + clamp
    topic_key = result.get('topic_key', '')
    if topic_key not in TOPIC_KEYS:
        topic_key = ''
    fields = result.get('fields') or {}
    if not isinstance(fields, dict):
        fields = {}
    priority_level = result.get('priority_level', '')
    if priority_level not in PRIORITY_LEVELS:
        priority_level = 'if_time_allows'
    clarifying_question = result.get('clarifying_question') or None
    if isinstance(clarifying_question, str) and not clarifying_question.strip():
        clarifying_question = None
    try:
        confidence = float(result.get('confidence', 0.0))
    except (TypeError, ValueError):
        confidence = 0.0

    return {
        'topic_key': topic_key,
        'fields': fields,
        'priority_level': priority_level,
        'clarifying_question': clarifying_question,
        'confidence': max(0.0, min(1.0, confidence)),
    }


def refresh_meeting_from_graph(meeting):
    """Re-fetch the meeting's live state from Graph and update is_cancelled / times.

    The dispatch flow creates a meeting row once and rarely revisits it.
    Cancellations made in Outlook AFTER the row was created don't propagate
    until someone explicitly refreshes — which is what this does.

    Idempotent: returns the in-memory meeting object (re-fetched from DB
    after any update) so callers can see the latest is_cancelled.
    """
    from dashboard.models import DailyFocusMeeting
    try:
        url = (
            f'/users/{urllib.parse.quote(meeting.organizer_email)}'
            f'/events/{meeting.event_id}?$select=isCancelled,start,end,subject'
        )
        evt = graph_api._graph(url)
        if not evt:
            return meeting
        new_cancelled = bool(evt.get('isCancelled', False))
        update_fields = []
        if meeting.is_cancelled != new_cancelled:
            meeting.is_cancelled = new_cancelled
            update_fields.append('is_cancelled')
        if update_fields:
            meeting.save(update_fields=update_fields)
            logger.info(
                f'[daily_focus] Refreshed meeting {meeting.pk} '
                f'({meeting.meeting_date}) is_cancelled -> {new_cancelled}'
            )
    except Exception as e:
        logger.warning(f'[daily_focus] refresh_meeting_from_graph error: {e}')
    return meeting


def _carry_over_from_cancelled(target_meeting):
    """Forward saved entries from cancelled prior meetings into target.

    Walks all DailyFocusMeeting rows for the same organizer with:
      - meeting_date < target.meeting_date
      - is_cancelled = True
      - carried_over_at IS NULL (not yet processed)

    For each, copies every saved entry from each submission into the matching
    attendee's submission on target (creating it if needed). Clones get fresh
    entry_ids and a ``_carried_from`` marker. Stamps source.carried_over_at to
    prevent re-runs.

    Idempotent: re-invoking on the same target is a no-op once the source
    is stamped.
    """
    from dashboard.models import DailyFocusMeeting, DailyFocusSubmission

    if target_meeting.is_cancelled:
        return  # No point seeding a cancelled meeting

    prior_cancelled = DailyFocusMeeting.objects.filter(
        organizer_email=target_meeting.organizer_email,
        meeting_date__lt=target_meeting.meeting_date,
        is_cancelled=True,
        carried_over_at__isnull=True,
    ).order_by('meeting_date')

    for source in prior_cancelled:
        carried_any = False
        for source_sub in source.submissions.all():
            entries_to_carry = []
            for topic_key, entries in (source_sub.responses or {}).items():
                if not isinstance(entries, list):
                    continue
                for e in entries:
                    if isinstance(e, dict) and e.get('entry_state') == 'saved':
                        entries_to_carry.append((topic_key, e))
            if not entries_to_carry:
                continue

            target_sub, _ = DailyFocusSubmission.objects.get_or_create(
                meeting=target_meeting,
                attendee_email=source_sub.attendee_email,
                defaults={
                    'attendee_name': source_sub.attendee_name,
                    'attendee_role': source_sub.attendee_role,
                    'token': uuid.uuid4().hex,
                },
            )
            target_responses = target_sub.responses or {}
            source_date_str = source.meeting_date.isoformat()
            for topic_key, entry in entries_to_carry:
                new_entry = dict(entry)
                new_entry['entry_id']      = uuid.uuid4().hex
                # Mark drafts so the user can review/edit before they auto-finalize.
                # Saved would surface them immediately on the next compile; draft
                # gives Theresa a chance to amend stale items.
                new_entry['entry_state']   = 'draft'
                new_entry['_carried_from'] = source_date_str
                target_responses.setdefault(topic_key, []).append(new_entry)
            target_sub.responses = target_responses
            target_sub.save(update_fields=['responses'])
            carried_any = True

        source.carried_over_at = dj_timezone.now()
        source.save(update_fields=['carried_over_at'])
        if carried_any:
            logger.info(
                f'[daily_focus] Carried over saved entries from cancelled '
                f'{source.meeting_date} into {target_meeting.meeting_date}'
            )


def _upsert_meeting_from_graph_event(event: dict, organizer_email: str = None):
    """Get-or-create a DailyFocusMeeting from a Graph event dict.

    Shared upsert path used by both ``get_or_create_meeting_for_tomorrow``
    (dispatch cron) and ``rebind_submission_to_next_meeting`` (intake-time
    rebind). On first create, fetches the full event body via the dedicated
    event endpoint (calendarView may truncate large bodies). On subsequent
    calls, refreshes only ``start_dt``, ``end_dt``, and ``is_cancelled``;
    ``original_body_html`` is treated as immutable.

    Returns the DailyFocusMeeting row. Does NOT trigger carry-over — callers
    that want that step should run it after.
    """
    from dashboard.models import DailyFocusMeeting

    if organizer_email is None:
        organizer_email = settings.DAILY_FOCUS_ORGANIZER_EMAIL

    event_id = event['id']
    start_dt = _iso_to_aware_dt(event['start']['dateTime'])
    end_dt   = _iso_to_aware_dt(event['end']['dateTime'])

    meeting, created = DailyFocusMeeting.objects.get_or_create(
        event_id=event_id,
        defaults={
            'organizer_email': organizer_email,
            'meeting_date': start_dt.date(),
            'start_dt': start_dt,
            'end_dt': end_dt,
            'subject': event.get('subject', settings.DAILY_FOCUS_MEETING_SUBJECT),
            'is_cancelled': event.get('isCancelled', False),
            'original_body_html': '',  # populated below on create
        },
    )

    if created:
        # Fetch full body from the dedicated event endpoint (calendarView may truncate)
        try:
            full_event = graph_api._graph(
                f'/users/{urllib.parse.quote(organizer_email)}'
                f'/events/{event_id}?$select=body'
            )
            meeting.original_body_html = full_event.get('body', {}).get('content', '')
        except Exception as e:
            logger.warning(f'[daily_focus] Could not fetch full event body: {e}')
            meeting.original_body_html = event.get('body', {}).get('content', '')
        meeting.save()
        logger.info(f'[daily_focus] Created meeting row for event_id={event_id[:16]}')
    else:
        # Refresh live fields only; never touch original_body_html
        DailyFocusMeeting.objects.filter(pk=meeting.pk).update(
            start_dt=start_dt,
            end_dt=end_dt,
            is_cancelled=event.get('isCancelled', False),
        )
        meeting.refresh_from_db()
        logger.info(f'[daily_focus] Updated meeting row for event_id={event_id[:16]}')

    return meeting


def get_or_create_meeting_for_tomorrow():
    """Fetch the next business day's Daily Focus Meeting from Graph and upsert.

    Runs from the dispatch cron at weekdays 10:35 (after today's 10:00-10:30
    meeting ends). Friday 10:35 looks up Monday's intake.

    Also runs the phase-3 carry-over so saved entries from cancelled prior
    meetings forward to this one.

    Returns DailyFocusMeeting or None if no meeting on that date.
    """
    target_date = _next_business_day(date.today())

    event = graph_api.get_event_on_date(
        settings.DAILY_FOCUS_ORGANIZER_EMAIL,
        target_date,
        settings.DAILY_FOCUS_MEETING_SUBJECT,
    )
    if event is None:
        logger.info(f'[daily_focus] No meeting found for {target_date.isoformat()}, skipping.')
        return None

    meeting = _upsert_meeting_from_graph_event(event, settings.DAILY_FOCUS_ORGANIZER_EMAIL)

    # Phase 3: forward any saved entries from cancelled prior meetings into
    # this one. Idempotent: source rows get carried_over_at stamped on first
    # pass and skipped thereafter.
    try:
        _carry_over_from_cancelled(meeting)
    except Exception as e:
        logger.warning(f'[daily_focus] carry_over_from_cancelled error (non-fatal): {e}')

    return meeting


def dispatch_intake_emails(meeting) -> dict:
    """Send intake emails to all configured attendees.

    Creates DailyFocusSubmission rows (one per attendee, idempotent) and
    sends each attendee a unique CTA email.  Stamps ``meeting.intake_sent_at``.

    Returns ``{'sent': N, 'skipped': [list of emails]}``.
    """
    from dashboard.models import DailyFocusSubmission

    sent = 0
    skipped = []

    for attendee in settings.DAILY_FOCUS_ATTENDEES:
        email = attendee['email']
        sub, created = DailyFocusSubmission.objects.get_or_create(
            meeting=meeting,
            attendee_email=email,
            defaults={
                'attendee_name': attendee.get('name', ''),
                'attendee_role': attendee.get('role', 'required'),
                'token': uuid.uuid4().hex,
            },
        )
        html = _build_email_html(sub)
        subject = _build_subject(meeting)
        ok = graph_api.send_mail(
            from_email=settings.DAILY_FOCUS_ORGANIZER_EMAIL,
            to_emails=[email],
            subject=subject,
            body_html=html,
        )
        if ok:
            sent += 1
            logger.info(f'[daily_focus] Intake email sent to {email}')
        else:
            skipped.append(email)
            logger.warning(f'[daily_focus] Failed to send intake email to {email}')

    meeting.intake_sent_at = dj_timezone.now()
    meeting.save(update_fields=['intake_sent_at'])

    return {'sent': sent, 'skipped': skipped}


def _submission_is_empty(sub) -> bool:
    """A submission counts as empty (skip in agenda) when every selected-topic
    entry has only blank field values AND additional_notes is blank."""
    if (sub.additional_notes or '').strip():
        return False
    responses = sub.responses or {}
    selected = sub.selected_topics or []
    for topic_key in selected:
        entries = responses.get(topic_key)
        if not entries:
            continue
        if isinstance(entries, dict):
            entries = [entries]
        if not isinstance(entries, list):
            continue
        for entry in entries:
            if not isinstance(entry, dict):
                continue
            for k, v in entry.items():
                if k == 'entry_id':
                    continue
                if v is None:
                    continue
                if isinstance(v, str) and v.strip():
                    return False
                if not isinstance(v, str) and v:
                    return False
    return True


def _render_value(value) -> str:
    """HTML-escape then urlize a user-submitted value. Empty inputs return ''."""
    if value is None:
        return ''
    text = str(value)
    if not text.strip():
        return ''
    return urlize(conditional_escape(text), autoescape=True)


def _attachments_inline_html(attachments) -> str:
    """Return inline <img> tags using cid: refs for Outlook rendering."""
    if not attachments:
        return ''
    parts = []
    for att in attachments:
        cid = f'df-att-{att.id}@daily-focus'
        parts.append(
            f'<div style="margin:6px 0;">'
            f'<img src="cid:{cid}" alt="{conditional_escape(att.filename)}" '
            f'style="max-width:600px;border:1px solid #E5E7EB;border-radius:4px;">'
            f'</div>'
        )
    return ''.join(parts)


def compile_agenda(meeting) -> str:
    """Build an HTML agenda from all (submitted | auto-submitted) responses.

    Buckets: Must Discuss → Blockers → Decisions Needed → At-Risk Projects
             → FYI Updates → Action Items.

    Schema (v2): responses[topic_key] is a list of entry dicts, each with an
    entry_id. Empty drafts are silently skipped per Theresa's preference.

    Preserves meeting.original_body_html at the bottom (never re-fetches
    from Graph — that field is the immutable pre-PATCH snapshot).
    """
    from dashboard.models import DailyFocusAttachment

    submissions_qs = (
        meeting.submissions
        .filter(Q(submitted_at__isnull=False) | Q(auto_submitted_at__isnull=False))
        .order_by('attendee_name', 'submitted_at', 'auto_submitted_at')
    )
    submissions = [s for s in submissions_qs if not _submission_is_empty(s)]

    # Pre-fetch all attachments for these submissions
    attachments_by_entry = {}
    if submissions:
        atts = DailyFocusAttachment.objects.filter(
            submission_id__in=[s.id for s in submissions]
        )
        for att in atts:
            attachments_by_entry.setdefault(att.entry_id, []).append(att)

    buckets = {
        'must_discuss':     [],
        'blockers':         [],
        'decisions':        [],
        'at_risk':          [],
        'fyi_updates':      [],
        'action_items':     [],
    }

    def _topic_label(key):
        for t in TOPICS:
            if t['key'] == key:
                return t['label']
        return key

    for sub in submissions:
        sub_priority_fallback = sub.priority_level or ''
        name = sub.attendee_name or sub.attendee_email.split('@')[0]
        selected = sub.selected_topics or []
        responses = sub.responses or {}
        notes = sub.additional_notes or ''

        # Phase 3: include any topic that has entries with content, regardless of
        # whether it's still in selected_topics. Phase 2's UX could leave entries
        # orphaned when a topic got unselected — those should still surface on
        # the agenda. Union of selected + topics with content, preserving order
        # (selected first, then any extras in TOPICS declaration order).
        topics_with_content = [
            k for k in TOPIC_KEYS
            if isinstance(responses.get(k), list) and any(
                isinstance(e, dict) and any(
                    v for k2, v in e.items()
                    if k2 not in ('entry_id', 'entry_state', 'priority_level') and v
                )
                for e in responses.get(k, [])
            )
        ]
        all_topics = list(dict.fromkeys(list(selected) + topics_with_content))

        for topic_key in all_topics:
            label = _topic_label(topic_key)
            raw_entries = responses.get(topic_key, [])
            # Backward-compat: tolerate dict / str / list shapes
            if isinstance(raw_entries, dict):
                raw_entries = [raw_entries]
            elif isinstance(raw_entries, str):
                raw_entries = [{'_text': raw_entries}]
            elif not isinstance(raw_entries, list):
                raw_entries = []

            for entry in raw_entries:
                if not isinstance(entry, dict):
                    continue

                # Phase 3: skip drafts. Only entries the user (or finalize cron)
                # has explicitly marked saved appear in the agenda. Backward-compat:
                # entries without an entry_state key (pre-phase-3 data) are treated
                # as saved so existing meetings continue to render.
                entry_state = entry.get('entry_state', 'saved')
                if entry_state != 'saved':
                    continue

                # Phase 3: per-entry priority. Fall back to submission priority
                # for pre-phase-3 data; default to '' if neither set.
                priority = (entry.get('priority_level') or sub_priority_fallback or '').strip()

                # Render entry content
                rendered_field_lines = []
                for fk, fv in entry.items():
                    if fk in ('entry_id', 'entry_state', 'priority_level'):
                        continue
                    rendered = _render_value(fv)
                    if rendered:
                        if fk == '_text':
                            rendered_field_lines.append(
                                f'<span style="color:#374151;margin-left:12px;">{rendered}</span>'
                            )
                        else:
                            rendered_field_lines.append(
                                f'<span style="color:#374151;margin-left:12px;">'
                                f'{conditional_escape(fk)}: {rendered}</span>'
                            )
                entry_id = entry.get('entry_id', '')
                attachments_html = _attachments_inline_html(
                    attachments_by_entry.get(entry_id, [])
                )
                if not rendered_field_lines and not attachments_html:
                    continue

                entry_lines = [f'<b>{conditional_escape(name)}</b> — {conditional_escape(label)}']
                entry_lines.extend(rendered_field_lines)
                entry_html = '<br>'.join(entry_lines)
                if attachments_html:
                    entry_html += attachments_html

                # Phase 3 bucket routing: priority-driven > topic-driven.
                # If the entry has an explicit priority (must_discuss / fyi_only),
                # it dominates the topic-based default bucket.
                if priority == 'must_discuss':
                    buckets['must_discuss'].append(entry_html)
                elif priority == 'fyi_only':
                    buckets['fyi_updates'].append(entry_html)
                elif topic_key in ('blockers_risks',):
                    buckets['blockers'].append(entry_html)
                elif topic_key in ('decisions_needed',):
                    buckets['decisions'].append(entry_html)
                elif topic_key in ('timeline_concerns', 'priority_updates',):
                    buckets['at_risk'].append(entry_html)
                else:
                    # No explicit priority + non-categorized topic → FYI default.
                    buckets['fyi_updates'].append(entry_html)

        if notes.strip():
            rendered_notes = _render_value(notes.strip())
            buckets['action_items'].append(
                f'<b>{conditional_escape(name)}</b> — Notes: {rendered_notes}'
            )

    # Render agenda HTML
    bucket_config = [
        ('must_discuss', '🔴 Must Discuss', '#FEE2E2', '#DC2626'),
        ('blockers',     '🚧 Blockers',     '#FEF3C7', '#D97706'),
        ('decisions',    '🤔 Decisions Needed', '#EDE9FE', '#7C3AED'),
        ('at_risk',      '⚠️ At-Risk / Updates', '#FFF7ED', '#EA580C'),
        ('fyi_updates',  'ℹ️ FYI Updates',  '#F0FDF4', '#16A34A'),
        ('action_items', '✅ Action Items / Notes', '#F0F9FF', '#0284C7'),
    ]

    sections_html = ''
    for bucket_key, title, bg, border in bucket_config:
        items = buckets[bucket_key]
        if not items:
            continue
        items_html = ''.join(f'<li style="margin:6px 0;">{item}</li>' for item in items)
        sections_html += (
            f'<div style="margin:0 0 16px;padding:14px 18px;background:{bg};'
            f'border-left:4px solid {border};border-radius:6px;">'
            f'<h3 style="margin:0 0 10px;font-size:15px;color:#1C2C4A;">{title}</h3>'
            f'<ul style="margin:0;padding-left:18px;font-size:13px;color:#374151;">'
            f'{items_html}</ul></div>'
        )

    if not sections_html:
        sections_html = (
            '<p style="color:#6B7280;font-style:italic;">'
            'No submissions received before the agenda was compiled.</p>'
        )

    sub_count = len(submissions)
    total_count = meeting.submissions.count()
    compiled_at = _local(dj_timezone.now()).strftime('%I:%M %p').lstrip('0') + ' CT'

    agenda_html = (
        '<!-- DF_AGENDA_START -->'
        '<div style="font-family:DM Sans,Arial,sans-serif;">'
        f'<div style="background:#1C2C4A;padding:14px 20px;border-radius:8px 8px 0 0;">'
        f'<h2 style="color:#59E6F6;margin:0;font-size:18px;">Daily Focus Meeting — Agenda</h2>'
        f'<p style="color:#C7D2FE;margin:4px 0 0;font-size:12px;">'
        f'Compiled {compiled_at} &middot; {sub_count}/{total_count} submissions received</p>'
        f'</div>'
        f'<div style="border:1px solid #E5E7EB;border-top:none;padding:16px 20px;">'
        f'{sections_html}'
        f'</div>'
        f'</div>'
        '<!-- DF_AGENDA_END -->'
    )

    # Append original body so nothing Theresa wrote is lost
    if meeting.original_body_html:
        agenda_html += (
            '<hr style="margin:20px 0;border:none;border-top:1px solid #E5E7EB;">'
            '<h3 style="font-family:DM Sans,Arial,sans-serif;color:#6B7280;font-size:13px;'
            'margin:0 0 8px;">Original meeting body</h3>'
            + meeting.original_body_html
        )

    return agenda_html


def _list_event_inline_attachment_cids(organizer_email: str, event_id: str) -> set:
    """Return the set of df-att-* contentIds already attached to the Graph event.

    Used for idempotency when retrying compile_and_patch_meeting — Graph does
    not dedupe by contentId, so we must check before re-uploading.
    """
    try:
        result = graph_api._graph(
            f'/users/{urllib.parse.quote(organizer_email)}/events/{event_id}/attachments',
            {'$select': 'id,name,contentId'},
        )
        existing = set()
        for att in result.get('value', []):
            cid = att.get('contentId') or ''
            if cid.startswith('df-att-'):
                existing.add(cid)
        return existing
    except Exception as e:
        logger.warning(f'[daily_focus] could not list event attachments: {e}')
        return set()


def _upload_attachment_to_event(organizer_email: str, event_id: str, attachment) -> bool:
    """Upload a single DailyFocusAttachment to a Graph event as an inline file.

    Returns True on success.
    """
    try:
        with open(attachment.storage_path, 'rb') as fh:
            content_b64 = base64.b64encode(fh.read()).decode('ascii')
        cid = f'df-att-{attachment.id}@daily-focus'
        payload = {
            '@odata.type': '#microsoft.graph.fileAttachment',
            'name': attachment.filename,
            'contentType': attachment.content_type,
            'isInline': True,
            'contentId': cid,
            'contentBytes': content_b64,
        }
        graph_api._graph_post(
            f'/users/{urllib.parse.quote(organizer_email)}'
            f'/events/{event_id}/attachments',
            payload,
        )
        return True
    except Exception as e:
        logger.warning(f'[daily_focus] attachment upload failed (id={attachment.id}): {e}')
        return False


def compile_and_patch_meeting(meeting) -> bool:
    """Compile agenda, PATCH it into the Outlook event body, and ensure each
    inline image is uploaded as a Graph fileAttachment with matching contentId.

    Safe to call N times — agenda is rebuilt from ``original_body_html`` each
    time, attachment upload is idempotent (skips contentIds already on the
    event).

    Returns True on success, False on Graph error.
    """
    from dashboard.models import DailyFocusAttachment

    html = compile_agenda(meeting)

    # Upload attachments first so cid: refs in the HTML resolve when Outlook
    # renders. Idempotency: only upload contentIds not already present.
    referenced_sub_ids = [
        s.id for s in meeting.submissions
        .filter(Q(submitted_at__isnull=False) | Q(auto_submitted_at__isnull=False))
    ]
    attachments = list(
        DailyFocusAttachment.objects.filter(submission_id__in=referenced_sub_ids)
    ) if referenced_sub_ids else []
    if attachments:
        existing_cids = _list_event_inline_attachment_cids(
            meeting.organizer_email, meeting.event_id
        )
        for att in attachments:
            cid = f'df-att-{att.id}@daily-focus'
            if cid in existing_cids:
                continue
            _upload_attachment_to_event(meeting.organizer_email, meeting.event_id, att)

    ok = graph_api.update_calendar_event_body(
        meeting.organizer_email,
        meeting.event_id,
        html,
    )
    now = dj_timezone.now()
    if ok:
        meeting.agenda_html = html
        meeting.agenda_compiled_at = now
        meeting.agenda_patched_at = now
        meeting.last_error = ''
        meeting.save(update_fields=['agenda_html', 'agenda_compiled_at', 'agenda_patched_at', 'last_error'])
        logger.info(f'[daily_focus] Agenda patched for meeting {meeting.pk} ({meeting.meeting_date})')
    else:
        meeting.last_error = f'Graph PATCH failed at {now.isoformat()}'
        meeting.save(update_fields=['last_error'])
        logger.error(f'[daily_focus] Agenda PATCH failed for meeting {meeting.pk}')
    return ok


def email_agenda_to_attendees(meeting, force: bool = False) -> bool:
    """Compile the agenda and EMAIL it to every attendee, in place of patching
    the Outlook event body.

    Patching the event body (the old behaviour, fired on every submit) made
    Outlook send a "meeting updated" notice to all attendees every time anyone
    added an item — the noise Nehal asked us to stop. Instead we send the
    compiled agenda as a single branded email ~15 min before the meeting.

    Idempotent: skips if the agenda was already emailed for this meeting unless
    ``force`` is set. Returns True if an email was sent, False if skipped or on
    a Graph send failure.
    """
    if meeting.agenda_emailed_at and not force:
        logger.info(
            f'[daily_focus] agenda already emailed for meeting {meeting.pk} '
            f'({meeting.meeting_date}); skipping'
        )
        return False

    html = compile_agenda(meeting)
    now = dj_timezone.now()

    # Persist the compiled agenda regardless of the send outcome.
    meeting.agenda_html = html
    meeting.agenda_compiled_at = now

    start_local = _local(meeting.start_dt).strftime('%I:%M %p').lstrip('0') + ' CT'
    body_html = (
        '<div style="font-family:DM Sans,Arial,sans-serif;color:#1C2C4A;">'
        f'<p style="font-size:14px;line-height:1.5;margin:0 0 14px;">'
        f"Today's <strong>Daily Focus Meeting</strong> starts at "
        f'<strong>{start_local}</strong>. Here is the agenda compiled from '
        f"everyone's submissions:</p>"
        f'{html}'
        '</div>'
    )
    subject = f'Daily Focus Agenda — {meeting.meeting_date:%b %d, %Y}'
    to_emails = [a['email'] for a in settings.DAILY_FOCUS_ATTENDEES if a.get('email')]

    ok = graph_api.send_mail(
        from_email=meeting.organizer_email,
        to_emails=to_emails,
        subject=subject,
        body_html=body_html,
    )
    if ok:
        meeting.agenda_emailed_at = now
        # Stamp agenda_patched_at too so the finalize command's idempotency
        # filter (agenda_patched_at__isnull) treats this meeting as delivered
        # and stops re-selecting it on subsequent ticks. We no longer PATCH
        # Outlook, so this is purely a "delivered" marker now.
        meeting.agenda_patched_at = now
        meeting.last_error = ''
        meeting.save(update_fields=[
            'agenda_html', 'agenda_compiled_at', 'agenda_emailed_at',
            'agenda_patched_at', 'last_error',
        ])
        logger.info(
            f'[daily_focus] agenda emailed to {len(to_emails)} attendee(s) '
            f'for meeting {meeting.pk} ({meeting.meeting_date})'
        )
    else:
        meeting.last_error = f'Agenda email failed at {now.isoformat()}'
        meeting.save(update_fields=['agenda_html', 'agenda_compiled_at', 'last_error'])
        logger.error(f'[daily_focus] agenda email FAILED for meeting {meeting.pk}')
    return ok


# ── Intake auto-rebind (cancelled → next scheduled) ──────────────────────────

def is_meeting_still_current(meeting):
    """Ask Graph: is *meeting*'s Outlook event still on the calendar and uncancelled?

    Returns:
      - True  if event exists, is not cancelled, and ``end_dt >= now()``.
      - False if Graph returns 404, the event is cancelled, or it has ended.
      - None  on transient errors (timeout / 5xx). Caller renders the page as-is
              and does NOT rebind, so a flaky Graph call never silently boots
              the user off the right meeting.

    Cached for ``DAILY_FOCUS_REBIND_GRAPH_CACHE_SECONDS`` to avoid hammering
    Graph on rapid refreshes. None is never cached.
    """
    from django.core.cache import cache

    cache_key = f'df_current:{meeting.event_id}'
    cached = cache.get(cache_key)
    if cached is not None:
        return cached

    try:
        event = graph_api._graph(
            f'/users/{urllib.parse.quote(meeting.organizer_email)}'
            f'/events/{meeting.event_id}',
            {'$select': 'id,isCancelled,start,end'},
        )
    except Exception as e:
        msg = str(e).lower()
        # Treat 404 / not-found / item-not-found as definitive "cancelled/gone".
        if '404' in msg or 'not found' in msg or 'itemnotfound' in msg:
            cache.set(cache_key, False, settings.DAILY_FOCUS_REBIND_GRAPH_CACHE_SECONDS)
            return False
        # Anything else (timeout, 5xx, network) is transient — do not cache,
        # do not rebind. Render as-is.
        logger.warning(f'[daily_focus] is_meeting_still_current transient error: {e}')
        return None

    if event.get('isCancelled', False):
        cache.set(cache_key, False, settings.DAILY_FOCUS_REBIND_GRAPH_CACHE_SECONDS)
        return False

    try:
        end_iso = (event.get('end') or {}).get('dateTime', '')
        if not end_iso:
            cache.set(cache_key, False, settings.DAILY_FOCUS_REBIND_GRAPH_CACHE_SECONDS)
            return False
        end_dt = _iso_to_aware_dt(end_iso)
    except Exception as e:
        logger.warning(f'[daily_focus] is_meeting_still_current parse error: {e}')
        return None

    result = end_dt >= dj_timezone.now()
    cache.set(cache_key, result, settings.DAILY_FOCUS_REBIND_GRAPH_CACHE_SECONDS)
    return result


def find_next_scheduled_meeting(organizer_email: str, from_dt: datetime) -> dict | None:
    """Return the earliest non-cancelled Daily Focus event in Outlook strictly
    after ``from_dt`` and within ``DAILY_FOCUS_REBIND_LOOKAHEAD_DAYS``.

    Mirrors ``graph_api.get_event_on_date``'s shape exactly: same Prefer header,
    same $select, same ISO format. Subject filter is post-fetch to match the
    existing helper's brittleness profile (series-exception subject edits are a
    known limitation, not introduced here).

    Returns the raw Graph event dict, or None if nothing matches.
    """
    import json as _json
    import urllib.request

    from_local = from_dt.astimezone(_DISPLAY_TZ) if from_dt.tzinfo else from_dt.replace(tzinfo=_DISPLAY_TZ)
    end_local = from_local + timedelta(days=settings.DAILY_FOCUS_REBIND_LOOKAHEAD_DAYS)
    start_str = from_local.strftime('%Y-%m-%dT%H:%M:%S')
    end_str   = end_local.strftime('%Y-%m-%dT%H:%M:%S')

    try:
        token = graph_api.get_access_token()
        url = (
            f'{graph_api.GRAPH_BASE}/users/{urllib.parse.quote(organizer_email)}/calendarView'
            f'?startDateTime={urllib.parse.quote(start_str)}'
            f'&endDateTime={urllib.parse.quote(end_str)}'
            f'&$select=id,subject,start,end,isCancelled,body,attendees'
            f'&$orderby=start/dateTime'
            f'&$top=50'
        )
        req = urllib.request.Request(url, headers={
            'Authorization': f'Bearer {token}',
            'Accept': 'application/json',
            'Prefer': 'outlook.timezone="Central Standard Time"',
        })
        with urllib.request.urlopen(req, timeout=20) as resp:
            result = _json.loads(resp.read())
    except Exception as e:
        logger.warning(f'[daily_focus] find_next_scheduled_meeting error: {e}')
        return None

    target_subject = settings.DAILY_FOCUS_MEETING_SUBJECT
    for event in result.get('value', []):
        if event.get('isCancelled', False):
            continue
        if event.get('subject') != target_subject:
            continue
        # Defensive: skip events that have already ended (calendarView windows
        # can include in-progress events whose start is in the past).
        try:
            ev_end = _iso_to_aware_dt((event.get('end') or {}).get('dateTime', ''))
            if ev_end < dj_timezone.now():
                continue
        except Exception:
            continue
        return event
    return None


def _is_destination_empty(destination) -> bool:
    """Empty-destination heuristic for the rebind merge step (§5.6).

    True iff the destination has no selected_topics, no responses, and no
    additional_notes — the common "freshly-created destination" path.
    """
    if destination.selected_topics:
        return False
    if destination.responses:
        return False
    if (destination.additional_notes or '').strip():
        return False
    return True


def _merge_responses(source_responses: dict, dest_responses: dict) -> dict:
    """Merge phase-2 responses (dict[topic] -> list[entry]) per §5.6 semantics.

    For topics in both: destination's entries come first, then source entries
    whose entry_id does NOT collide with a destination entry_id. On collision,
    destination wins (the user already chose to keep the destination entry).
    """
    src = source_responses or {}
    dst = dest_responses or {}
    merged = {}
    all_topics = set(src.keys()) | set(dst.keys())
    for topic in all_topics:
        dst_entries = dst.get(topic) or []
        src_entries = src.get(topic) or []
        # Coerce non-list values to empty lists (defensive against v1 leftovers)
        if not isinstance(dst_entries, list):
            dst_entries = []
        if not isinstance(src_entries, list):
            src_entries = []
        if topic not in src:
            merged[topic] = dst_entries
            continue
        if topic not in dst:
            merged[topic] = src_entries
            continue
        # Both present — destination first, append non-colliding source entries
        dst_entry_ids = {
            e.get('entry_id') for e in dst_entries
            if isinstance(e, dict) and e.get('entry_id')
        }
        combined = list(dst_entries)
        for entry in src_entries:
            if not isinstance(entry, dict):
                continue
            if entry.get('entry_id') in dst_entry_ids:
                continue  # collision — destination wins
            combined.append(entry)
        merged[topic] = combined
    return merged


def rebind_submission_to_next_meeting(submission):
    """Rebind ``submission`` from a cancelled meeting to the next scheduled one.

    Returns ``(destination_meeting, destination_submission)`` on success,
    or ``None`` if no future Daily Focus is on the calendar within the
    lookahead window (caller renders the cancelled_no_future template).

    Idempotent: a second call for an already-migrated source returns the
    existing destination tuple without re-copying.
    """
    from django.db import transaction
    from dashboard.models import (
        DailyFocusAttachment,
        DailyFocusSubmission,
    )

    with transaction.atomic():
        # Serialize concurrent rebinds (two tabs / poller-vs-intake race).
        source = (
            DailyFocusSubmission.objects
            .select_for_update()
            .select_related('meeting')
            .get(pk=submission.pk)
        )

        # Idempotency guard — already migrated.
        if source.migrated_to_id:
            dest = (
                DailyFocusSubmission.objects
                .select_related('meeting')
                .get(pk=source.migrated_to_id)
            )
            return (dest.meeting, dest)

        next_event = find_next_scheduled_meeting(
            source.meeting.organizer_email,
            dj_timezone.now(),
        )
        if next_event is None:
            return None

        # Upsert destination meeting from the Graph event dict.
        dest_meeting = _upsert_meeting_from_graph_event(
            next_event,
            source.meeting.organizer_email,
        )

        # If the rebind would land us back on the same meeting (shouldn't
        # happen because find_next_scheduled_meeting skips cancelled events,
        # but defend against weird Graph edge cases), bail.
        if dest_meeting.pk == source.meeting_id:
            logger.warning(
                f'[daily_focus] rebind would land on same meeting pk={dest_meeting.pk}; skipping'
            )
            return None

        # Get-or-create destination submission for the same attendee.
        dest_sub, created = DailyFocusSubmission.objects.get_or_create(
            meeting=dest_meeting,
            attendee_email=source.attendee_email,
            defaults={
                'attendee_name': source.attendee_name,
                'attendee_role': source.attendee_role,
                'token': uuid.uuid4().hex,
            },
        )

        # Lock the destination too so concurrent rebinds/intake hits don't
        # race the field copy.
        dest_sub = (
            DailyFocusSubmission.objects
            .select_for_update()
            .get(pk=dest_sub.pk)
        )

        merge_line = (
            f'[Merged from cancelled meeting on '
            f'{source.meeting.meeting_date.strftime("%Y-%m-%d")}]'
        )

        if created or _is_destination_empty(dest_sub):
            # Common path: destination is empty — verbatim copy.
            dest_sub.selected_topics = list(source.selected_topics or [])
            dest_sub.responses = dict(source.responses or {})
            dest_sub.priority_level = source.priority_level
            dest_sub.additional_notes = source.additional_notes
            dest_sub.version = max(source.version, dest_sub.version) + 1
            # Carry submitted state forward so compile_agenda counts the
            # destination as a real submission. Without this, the carried-over
            # saved entries are stranded — the row is filtered out before any
            # entry-level rendering even happens.
            dest_sub.submitted_at = source.submitted_at
            dest_sub.auto_submitted_at = source.auto_submitted_at
        else:
            # Non-empty destination — apply documented merge semantics.
            # selected_topics: dedup union preserving destination order.
            seen = set(dest_sub.selected_topics or [])
            merged_topics = list(dest_sub.selected_topics or [])
            for t in (source.selected_topics or []):
                if t not in seen:
                    merged_topics.append(t)
                    seen.add(t)
            dest_sub.selected_topics = merged_topics

            # responses: per-topic merge.
            dest_sub.responses = _merge_responses(
                source.responses or {}, dest_sub.responses or {}
            )

            # priority_level: keep destination's (set intentionally on surviving meeting).
            # additional_notes: concat with merge marker.
            src_notes = (source.additional_notes or '').strip()
            dst_notes = (dest_sub.additional_notes or '').strip()
            parts = []
            if dst_notes:
                parts.append(dst_notes)
            if src_notes:
                parts.append(src_notes)
            parts.append(merge_line)
            dest_sub.additional_notes = '\n\n'.join(parts)

            dest_sub.version = max(source.version, dest_sub.version) + 1
            # Merge-path submitted state: if either side was submitted, the
            # destination should count as submitted in the compile. Earlier
            # timestamp wins on ties (treat null as "not yet submitted").
            if source.submitted_at and not dest_sub.submitted_at:
                dest_sub.submitted_at = source.submitted_at
            if source.auto_submitted_at and not dest_sub.auto_submitted_at:
                dest_sub.auto_submitted_at = source.auto_submitted_at

        dest_sub.save(update_fields=[
            'selected_topics', 'responses', 'priority_level',
            'additional_notes', 'version',
            'submitted_at', 'auto_submitted_at',
        ])

        # Re-FK attachments — storage_path intentionally NOT touched (§5.5).
        DailyFocusAttachment.objects.filter(submission_id=source.pk).update(
            submission_id=dest_sub.pk,
        )

        # Freeze the source — back-pointer + timestamp.
        source.migrated_to = dest_sub
        source.migrated_at = dj_timezone.now()
        source.save(update_fields=['migrated_to', 'migrated_at'])

        logger.info(
            f'[daily_focus] rebound submission {source.pk} '
            f'(meeting {source.meeting.meeting_date}) -> {dest_sub.pk} '
            f'(meeting {dest_meeting.meeting_date})'
        )

    # The carried-over entries are now saved on the destination meeting's
    # submissions, so they will be included when that meeting's agenda is
    # emailed (~15 min before it starts). We intentionally do NOT patch the
    # Outlook body here — that would notify every attendee on a rebind.

    return (dest_meeting, dest_sub)
