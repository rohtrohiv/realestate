"""Parse and create Olly deferred Teams reminders from natural-language text.

Usage (from either the web chat or Teams bot intent router):

    from dashboard.olly_reminders import (
        wants_reminder, parse_reminder_request, create_reminder,
    )

    if wants_reminder(user_msg):
        parsed = parse_reminder_request(user_msg)
        if parsed:
            create_reminder(user_email, parsed['send_at'], parsed['message'],
                            created_by='olly-web')
            # inject ACTION COMPLETED into system prompt
        else:
            # inject ASK-FOR-TIME hint into system prompt

Time expressions supported:
    in N (minute|hour|day|week)s
    tomorrow [at H[:MM] [am|pm]]
    next (monday|tuesday|...|sunday) [at H[:MM] [am|pm]]
    (monday|...|sunday) [at H[:MM] [am|pm]]   -> next occurrence
    in a (minute|hour|day|week)               -> N=1
    in an (hour)                              -> N=1

Dates default to America/Chicago. Default time when omitted is 9:00 AM CT.
"""

from __future__ import annotations

import re
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo


DEFAULT_TZ = ZoneInfo('America/Chicago')
DEFAULT_HOUR = 9  # 9 AM CT when only a date is given

_KEYWORDS = (
    'remind me', 'set a reminder', 'set reminder',
    'schedule a reminder', 'send me a reminder',
    'ping me', 'remind me in', 'remind me on', 'remind me at',
    'remind me tomorrow', 'remind me next',
    'remind me to', 'remind us',
)

_DAY_NAMES = {
    'monday': 0, 'tuesday': 1, 'wednesday': 2, 'thursday': 3,
    'friday': 4, 'saturday': 5, 'sunday': 6,
}


def wants_reminder(text: str) -> bool:
    """True if the text looks like a reminder request."""
    if not text:
        return False
    t = text.lower()
    return any(k in t for k in _KEYWORDS)


def _parse_clock(phrase: str) -> tuple[int, int] | None:
    """Parse 'at 9', 'at 9am', 'at 9:30 pm' etc. Returns (hour, minute) or None."""
    m = re.search(
        r'\bat\s+(\d{1,2})(?::(\d{2}))?\s*(am|pm|a\.m\.|p\.m\.)?\b',
        phrase, re.IGNORECASE
    )
    if not m:
        return None
    hour = int(m.group(1))
    minute = int(m.group(2) or 0)
    mer = (m.group(3) or '').lower().replace('.', '')
    if mer == 'pm' and hour < 12:
        hour += 12
    elif mer == 'am' and hour == 12:
        hour = 0
    if not (0 <= hour <= 23 and 0 <= minute <= 59):
        return None
    return hour, minute


def _parse_time(text: str, now: datetime) -> datetime | None:
    """Try to extract a send_at datetime from ``text``. Returns None if unparseable."""
    t = text.lower()

    # "in N (unit)" or "in a/an (unit)"
    m = re.search(
        r'\bin\s+(\d+|a|an)\s+(minutes?|mins?|hours?|hrs?|days?|weeks?)\b', t
    )
    if m:
        qty_raw = m.group(1)
        qty = 1 if qty_raw in ('a', 'an') else int(qty_raw)
        unit = m.group(2)
        if unit.startswith('min'):
            return now + timedelta(minutes=qty)
        if unit.startswith('hour') or unit.startswith('hr'):
            return now + timedelta(hours=qty)
        if unit.startswith('day'):
            dt = now + timedelta(days=qty)
        elif unit.startswith('week'):
            dt = now + timedelta(weeks=qty)
        else:
            return None
        # If a clock time is also specified, apply it; otherwise use DEFAULT_HOUR.
        clock = _parse_clock(t)
        if clock:
            dt = dt.replace(hour=clock[0], minute=clock[1], second=0, microsecond=0)
        else:
            dt = dt.replace(hour=DEFAULT_HOUR, minute=0, second=0, microsecond=0)
        return dt

    # "tomorrow [at ...]"
    if 'tomorrow' in t:
        dt = now + timedelta(days=1)
        clock = _parse_clock(t)
        if clock:
            dt = dt.replace(hour=clock[0], minute=clock[1], second=0, microsecond=0)
        else:
            dt = dt.replace(hour=DEFAULT_HOUR, minute=0, second=0, microsecond=0)
        return dt

    # "next monday [at ...]" or "next week"
    m = re.search(r'\bnext\s+(monday|tuesday|wednesday|thursday|friday|saturday|sunday|week|month)\b', t)
    if m:
        target = m.group(1)
        if target == 'week':
            dt = now + timedelta(weeks=1)
        elif target == 'month':
            # Rough: +28 days. Good enough for "next month" reminders.
            dt = now + timedelta(days=28)
        else:
            today_dow = now.weekday()
            target_dow = _DAY_NAMES[target]
            # "Next <day>" means the occurrence of that weekday in the following week.
            delta = (target_dow - today_dow) % 7
            if delta == 0:
                delta = 7
            else:
                delta += 7  # skip past this week to NEXT week's occurrence
            dt = now + timedelta(days=delta)
        clock = _parse_clock(t)
        if clock:
            dt = dt.replace(hour=clock[0], minute=clock[1], second=0, microsecond=0)
        else:
            dt = dt.replace(hour=DEFAULT_HOUR, minute=0, second=0, microsecond=0)
        return dt

    # Bare weekday: "remind me monday at 9am" -> this week's or next occurrence (strictly future)
    m = re.search(r'\b(monday|tuesday|wednesday|thursday|friday|saturday|sunday)\b', t)
    if m:
        target_dow = _DAY_NAMES[m.group(1)]
        today_dow = now.weekday()
        delta = (target_dow - today_dow) % 7
        if delta == 0:
            delta = 7  # same weekday later -> 1 week out
        dt = now + timedelta(days=delta)
        clock = _parse_clock(t)
        if clock:
            dt = dt.replace(hour=clock[0], minute=clock[1], second=0, microsecond=0)
        else:
            dt = dt.replace(hour=DEFAULT_HOUR, minute=0, second=0, microsecond=0)
        return dt

    return None


def _extract_message(text: str) -> str:
    """Pull the reminder-content phrase out of the user's sentence."""
    t = text.strip()
    # Prefer the phrase after 'to' / 'about' / 'that'
    m = re.search(
        r'\b(?:to|about|that)\b\s+(.+)$', t, re.IGNORECASE
    )
    if m:
        body = m.group(1)
    else:
        # Strip common lead-ins and use what's left
        body = re.sub(
            r'^\s*(?:hey\s+olly[,!]?\s*|olly[,!]?\s*|please\s+|can\s+you\s+)?'
            r'(?:remind\s+me|schedule\s+a\s+reminder|set\s+a\s+reminder|'
            r'send\s+me\s+a\s+reminder|ping\s+me)\b[,:]?\s*',
            '', t, flags=re.IGNORECASE,
        )
    # Strip trailing time phrases so the body reads cleanly
    body = re.sub(
        r'\s+(?:in\s+(?:\d+|a|an)\s+(?:minutes?|mins?|hours?|hrs?|days?|weeks?)|'
        r'tomorrow(?:\s+at\s+\d{1,2}(?::\d{2})?\s*(?:am|pm|a\.m\.|p\.m\.)?)?|'
        r'next\s+(?:monday|tuesday|wednesday|thursday|friday|saturday|sunday|week|month)|'
        r'at\s+\d{1,2}(?::\d{2})?\s*(?:am|pm|a\.m\.|p\.m\.)?|'
        r'on\s+(?:monday|tuesday|wednesday|thursday|friday|saturday|sunday))\b.*$',
        '', body, flags=re.IGNORECASE,
    )
    body = body.strip(' .,:;!?')
    # If the extraction collapsed to just a time phrase (or nothing), treat as empty.
    if re.fullmatch(
        r'(?:in\s+(?:\d+|a|an)\s+(?:minutes?|mins?|hours?|hrs?|days?|weeks?)|'
        r'tomorrow|today|tonight|'
        r'next\s+(?:monday|tuesday|wednesday|thursday|friday|saturday|sunday|week|month)|'
        r'(?:monday|tuesday|wednesday|thursday|friday|saturday|sunday)|'
        r'at\s+\d{1,2}(?::\d{2})?\s*(?:am|pm|a\.m\.|p\.m\.)?)',
        body or '', flags=re.IGNORECASE,
    ):
        body = ''
    return body or 'Check in'


def parse_reminder_request(text: str, now: datetime | None = None) -> dict | None:
    """Return ``{'send_at': datetime, 'message': str}`` or None if the time is unparseable.

    ``now`` defaults to the current moment in America/Chicago.
    """
    if not text:
        return None
    if now is None:
        now = datetime.now(DEFAULT_TZ)
    elif now.tzinfo is None:
        now = now.replace(tzinfo=DEFAULT_TZ)
    else:
        now = now.astimezone(DEFAULT_TZ)

    send_at = _parse_time(text, now)
    if send_at is None:
        return None
    if send_at.tzinfo is None:
        send_at = send_at.replace(tzinfo=DEFAULT_TZ)
    # Guard: don't create reminders in the past. Clamp forward 1 min.
    if send_at <= now:
        send_at = now + timedelta(minutes=1)

    return {
        'send_at': send_at,
        'message': _extract_message(text),
    }


def create_reminder(user_email: str, send_at: datetime, message: str,
                    subject: str | None = None, created_by: str = '') -> 'OllyReminder':
    """Insert a pending reminder row. Returns the saved instance."""
    from dashboard.models import OllyReminder
    html_body = f'<p>Reminder: {message}</p>'
    return OllyReminder.objects.create(
        user_email=user_email,
        send_at=send_at,
        subject=subject or (message[:80] if message else 'Reminder'),
        html_body=html_body,
        status='pending',
        created_by=created_by or 'olly',
    )
