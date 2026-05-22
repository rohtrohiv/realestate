"""Daily Focus Meeting — dispatch + agenda logic.

Three main surfaces:
  - get_or_create_meeting_for_tomorrow() → DailyFocusMeeting | None
  - dispatch_intake_emails(meeting)      → dict
  - compile_and_patch_meeting(meeting)   → bool
"""
import base64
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
        'font-size:15px;letter-spacing:.02em;">Open today\'s intake form &#8594;</a>'
        '<p style="margin:20px 0 0;font-size:11px;color:#9CA3AF;">'
        'This link is unique to you. Form closes 5 minutes before the meeting.</p>'
        '</div>'
        '</div>'
    )
    return body


# ── Public API ────────────────────────────────────────────────────────────────

def get_or_create_meeting_for_tomorrow():
    """Fetch the next business day's Daily Focus Meeting from Graph and upsert.

    Runs from the dispatch cron at weekdays 10:35 (after today's 10:00-10:30
    meeting ends). Friday 10:35 looks up Monday's intake.

    On first create, fetches the full event body from the dedicated event endpoint
    (calendarView can truncate large bodies) and stores it as ``original_body_html``.
    On subsequent calls, refreshes only ``start_dt``, ``end_dt``, and ``is_cancelled``.

    Returns DailyFocusMeeting or None if no meeting on that date.
    """
    from dashboard.models import DailyFocusMeeting

    target_date = _next_business_day(date.today())

    event = graph_api.get_event_on_date(
        settings.DAILY_FOCUS_ORGANIZER_EMAIL,
        target_date,
        settings.DAILY_FOCUS_MEETING_SUBJECT,
    )
    if event is None:
        logger.info(f'[daily_focus] No meeting found for {target_date.isoformat()}, skipping.')
        return None

    event_id = event['id']
    start_dt = _iso_to_aware_dt(event['start']['dateTime'])
    end_dt   = _iso_to_aware_dt(event['end']['dateTime'])

    meeting, created = DailyFocusMeeting.objects.get_or_create(
        event_id=event_id,
        defaults={
            'organizer_email': settings.DAILY_FOCUS_ORGANIZER_EMAIL,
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
                f'/users/{urllib.parse.quote(settings.DAILY_FOCUS_ORGANIZER_EMAIL)}'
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


def compile_agenda(meeting) -> str:
    """Build an HTML agenda from all submitted responses for this meeting.

    Buckets: Must Discuss → Blockers → Decisions Needed → At-Risk Projects
             → FYI Updates → Action Items.

    Preserves meeting.original_body_html at the bottom (never re-fetches
    from Graph — that field is the immutable pre-PATCH snapshot).

    Wraps the agenda block in HTML comment markers for debuggability.
    """
    from dashboard.models import DailyFocusSubmission

    submissions = list(
        meeting.submissions.filter(submitted_at__isnull=False)
        .order_by('attendee_name', 'submitted_at')
    )

    # Bucket structure
    buckets = {
        'must_discuss':     [],
        'blockers':         [],
        'decisions':        [],
        'at_risk':          [],
        'fyi_updates':      [],
        'action_items':     [],
    }

    for sub in submissions:
        priority = sub.priority_level or 'if_time_allows'
        name = sub.attendee_name or sub.attendee_email.split('@')[0]
        selected = sub.selected_topics or []
        responses = sub.responses or {}
        notes = sub.additional_notes or ''

        # Route by priority_level
        if priority == 'must_discuss':
            target_list = buckets['must_discuss']
        elif priority == 'fyi_only':
            target_list = buckets['fyi_updates']
        else:
            target_list = None  # will be filed per-topic

        def _topic_label(key):
            for t in TOPICS:
                if t['key'] == key:
                    return t['label']
            return key

        # Build per-topic entries
        for topic_key in selected:
            label = _topic_label(topic_key)
            topic_data = responses.get(topic_key, {})
            entry_lines = [f'<b>{name}</b> — {label}']
            if isinstance(topic_data, dict):
                for fk, fv in topic_data.items():
                    if fv:
                        entry_lines.append(f'<span style="color:#374151;margin-left:12px;">{fk}: {fv}</span>')
            elif isinstance(topic_data, str) and topic_data:
                entry_lines.append(f'<span style="color:#374151;margin-left:12px;">{topic_data}</span>')
            entry_html = '<br>'.join(entry_lines)

            if target_list is not None:
                target_list.append(entry_html)
            elif topic_key in ('blockers_risks',):
                buckets['blockers'].append(entry_html)
            elif topic_key in ('decisions_needed',):
                buckets['decisions'].append(entry_html)
            elif topic_key in ('timeline_concerns', 'priority_updates',):
                buckets['at_risk'].append(entry_html)
            else:
                # Default bucket by priority
                if priority == 'must_discuss':
                    buckets['must_discuss'].append(entry_html)
                else:
                    buckets['fyi_updates'].append(entry_html)

        # Additional notes → action items bucket
        if notes.strip():
            buckets['action_items'].append(
                f'<b>{name}</b> — Notes: {notes.strip()}'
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


def compile_and_patch_meeting(meeting) -> bool:
    """Compile agenda and PATCH it into the Outlook event body.

    Safe to call N times — each call rebuilds from ``original_body_html``
    (stored in DB at create-time, never re-fetched) so the meeting body
    never accumulates prior agendas.

    Returns True on success, False on Graph error.
    """
    html = compile_agenda(meeting)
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
