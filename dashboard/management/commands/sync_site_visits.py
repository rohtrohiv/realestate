"""Pull RM Outlook calendar events into web_ai.site_visit (recurring sync).

Architecture: read-model on top of RM Outlook calendars. Runs every 15 min
via Z:\\app\\scheduler. Idempotent: upsert on outlook_event_id.

Subject must match `Site Visit - <code>` or `Site Visit - <name>`; the matcher
falls through strict-code -> alias -> fuzzy SOT name. Unmatched events go to
web_ai.site_visit_unmatched (admin tab triages).

🚨 Tombstone safety (real correctness risk):
  1. Track pagination success per RM. If any page fetch raises, abort tombstone for that RM.
  2. Tombstone only within the API's covered window [now - days, now + days].
  3. Tombstone only source='outlook_pull' rows. Manual-form rows are owned by the create API.
  4. site_visit_day cleanup: tombstone DELETEs day-children in same transaction.
"""
from __future__ import annotations

import logging
import re
import time
import urllib.parse
from datetime import datetime, timedelta, timezone
from typing import Iterable, Optional

from django.core.management.base import BaseCommand
from django.db import connection, transaction
from django.utils import timezone as dj_tz

from dashboard.graph_api import get_access_token
from dashboard.site_visit_cadence import (
    _find_email_by_full_name,
    get_president_email,
)
from dashboard.site_visit_matcher import match_property

logger = logging.getLogger(__name__)


# Match-window slack in days for the upsert path; tombstone window is identical.
DEFAULT_DAYS = 90


class Command(BaseCommand):
    help = "Pull RM Outlook calendar events and upsert into web_ai.site_visit"

    def add_arguments(self, parser):
        parser.add_argument('--rm-email', help='Sync one mailbox only (testing).')
        parser.add_argument('--days', type=int, default=DEFAULT_DAYS,
                            help='Days to scan backward AND forward from today (default 90).')
        parser.add_argument('--dry-run', action='store_true',
                            help='Print would-write actions, do not commit.')

    def handle(self, *args, **opts):
        days = opts['days']
        dry = opts['dry_run']
        only_email = (opts.get('rm_email') or '').strip().lower() or None

        if only_email:
            emails = [only_email]
        else:
            emails = sorted(self._get_sync_emails())
        self.stdout.write(f"Syncing {len(emails)} mailboxes, ±{days} days, dry_run={dry}")

        for email in emails:
            try:
                self._sync_one(email, days=days, dry=dry)
            except Exception as exc:
                logger.exception("sync_site_visits failed for %s", email)
                if not dry:
                    self._record_sync_state(email, error=str(exc)[:500])

    # ── Email roster ────────────────────────────────────────────────────────

    def _get_sync_emails(self) -> set[str]:
        """RM and RVP/SVP emails to scan.
        EXCLUDED per Theresa 2026-05-07:
          - President (Lisa Clark) mailbox — do not read calendar at this time
          - Business Manager mailboxes — do not pull BM calendars
        Only RM and RVP/SVP calendars are scanned.
        """
        out: set[str] = set()
        with connection.cursor() as c:
            c.execute(
                """
                SELECT DISTINCT regional_area_manager, regional_vp_sr_vp
                  FROM web_ai.vw_property_source_of_truth
                 WHERE is_current_flag = 'Y'
                """
            )
            for rm, rvp in c.fetchall():
                for nm in (rm, rvp):
                    em = _find_email_by_full_name(nm) if nm else None
                    if em:
                        out.add(em)
        # Defensive: drop any BM/President emails that somehow leaked via name overlap
        pres = get_president_email()
        if pres:
            out.discard(pres)
        with connection.cursor() as c:
            c.execute(
                """SELECT DISTINCT lower(bm_email_address) FROM web_ai.vw_property_source_of_truth
                   WHERE is_current_flag = 'Y' AND bm_email_address IS NOT NULL"""
            )
            bm_emails = {r[0] for r in c.fetchall() if r[0]}
        out -= bm_emails
        return out

    # ── Per-mailbox sync ────────────────────────────────────────────────────

    def _sync_one(self, email: str, *, days: int, dry: bool):
        now = datetime.now(timezone.utc)
        win_start = now - timedelta(days=days)
        win_end = now + timedelta(days=days)

        events = self._fetch_calendar_view(email, win_start, win_end)
        # Pagination succeeded — safe to tombstone within this window.

        seen_ids: set[str] = set()
        ingested = 0
        unmatched = 0
        for ev in events:
            event_id = ev.get('id')
            if not event_id:
                continue
            seen_ids.add(event_id)
            res, extra_ids = self._upsert_event(email, ev, dry=dry)
            seen_ids.update(extra_ids or [])
            if res == 'matched':
                ingested += 1
            elif res == 'unmatched':
                unmatched += 1
            # 'skipped' silently — non-Site-Visit subjects are normal noise

        # Tombstone outlook_pull rows in window not seen in this scan
        if not dry:
            tomb = self._tombstone_unseen(email, seen_ids, win_start, win_end)
            self._record_sync_state(email, ingested=ingested, error=None)
            self.stdout.write(
                f"  {email}: ingested={ingested} unmatched={unmatched} tombstoned={tomb}"
            )
        else:
            self.stdout.write(
                f"  [dry] {email}: would_ingest={ingested} would_unmatched={unmatched}"
            )

    # ── Graph calendarView with pagination + retry ──────────────────────────

    def _fetch_calendar_view(self, email: str, win_start: datetime, win_end: datetime) -> list[dict]:
        """Returns list of calendar events. Raises on persistent error so the
        caller skips tombstoning for this RM."""
        import requests
        token = get_access_token()
        if not token:
            raise RuntimeError("Graph token unavailable")

        url = (
            f"https://graph.microsoft.com/v1.0/users/"
            f"{urllib.parse.quote(email)}/calendarView"
        )
        params = {
            'startDateTime': win_start.strftime('%Y-%m-%dT%H:%M:%SZ'),
            'endDateTime': win_end.strftime('%Y-%m-%dT%H:%M:%SZ'),
            '$top': 100,
            '$select': 'id,subject,start,end,isAllDay,bodyPreview',
            '$orderby': 'start/dateTime',
        }
        headers = {'Authorization': f'Bearer {token}', 'Prefer': 'outlook.timezone="UTC"'}

        out: list[dict] = []
        next_url: Optional[str] = None
        backoff = 1
        while True:
            for attempt in range(3):
                try:
                    if next_url:
                        r = requests.get(next_url, headers=headers, timeout=30)
                    else:
                        r = requests.get(url, headers=headers, params=params, timeout=30)
                    if r.status_code == 429:
                        retry_after = int(r.headers.get('Retry-After', backoff))
                        time.sleep(min(retry_after, 30))
                        backoff = min(backoff * 2, 30)
                        continue
                    r.raise_for_status()
                    body = r.json()
                    out.extend(body.get('value', []) or [])
                    next_url = body.get('@odata.nextLink')
                    backoff = 1
                    break
                except requests.exceptions.RequestException:
                    if attempt == 2:
                        raise
                    time.sleep(min((2 ** attempt) * 5, 30))
            if not next_url:
                break
        return out

    # ── Upsert one event ────────────────────────────────────────────────────

    # Subjects that mention "site visit" but aren't actual visits — admin
    # reminders, planning rituals, status meetings, etc.
    _NOT_A_VISIT_PATTERNS = [
        re.compile(r"^\s*(reminder|fyi|note)[\s:]+", re.IGNORECASE),
        re.compile(r"weekly\s+site\s+visit\s+plan", re.IGNORECASE),
        re.compile(r"site\s+visit\s+(plan|recap|debrief|review|report|summary|notes?)\b", re.IGNORECASE),
        re.compile(r"site\s+visit\s+(prep|preparation|template|form|checklist)\b", re.IGNORECASE),
        re.compile(r"\bsubmit\s+.*site\s+visit", re.IGNORECASE),
    ]

    def _upsert_event(self, mailbox_email: str, ev: dict, *, dry: bool) -> tuple[str, list[str]]:
        """Returns (status, extra_event_ids).
        status: 'matched' | 'unmatched' | 'skipped'
        extra_event_ids: synthesized IDs created for multi-property visits
        (must be added to seen_ids to avoid spurious tombstones).
        """
        subject = (ev.get('subject') or '').strip()
        if not subject:
            return 'skipped', []
        # Skip events that don't even claim to be a site visit
        if 'site visit' not in subject.lower():
            return 'skipped', []
        # Skip admin / planning / reminder events
        for pat in self._NOT_A_VISIT_PATTERNS:
            if pat.search(subject):
                return 'skipped', []

        property_code, property_name, debug = match_property(subject)
        event_id = ev['id']
        start_dt = self._parse_iso(ev.get('start', {}).get('dateTime'))
        end_dt = self._parse_iso(ev.get('end', {}).get('dateTime'))
        is_all_day = bool(ev.get('isAllDay'))

        # ── Multi-property fallback ─────────────────────────────────────────
        # If single match failed AND the subject looks like a multi-property
        # event ("X, Y and Z Site Visits"), try resolving against the RM's
        # portfolio. Each matched property becomes its own SiteVisit row.
        if property_code is None:
            from dashboard.site_visit_matcher import match_multi_properties
            multi = match_multi_properties(subject, mailbox_email)
            if multi:
                if dry:
                    return 'matched', []  # report 1 even if multi resolves to N
                rm_display = self._lookup_display_name(mailbox_email) or mailbox_email
                synth_ids: list[str] = []
                with transaction.atomic():
                    for code, name, _info in multi:
                        synth_id = f"{event_id}::p{code}"
                        synth_ids.append(synth_id)
                        v = self._upsert_site_visit(
                            synth_id, mailbox_email, rm_display,
                            code, name, start_dt, end_dt, is_all_day,
                        )
                        self._rebuild_days(v['id'], mailbox_email, code,
                                           start_dt, end_dt, is_all_day)
                    self._clear_unmatched(event_id)
                return 'matched', synth_ids
            # Genuinely unmatched
            if not dry:
                self._upsert_unmatched(event_id, mailbox_email, subject, start_dt, end_dt)
            return 'unmatched', []

        if dry:
            return 'matched', []

        # Single-property match
        rm_display = self._lookup_display_name(mailbox_email) or mailbox_email
        with transaction.atomic():
            visit = self._upsert_site_visit(
                event_id, mailbox_email, rm_display,
                property_code, property_name,
                start_dt, end_dt, is_all_day,
            )
            self._rebuild_days(visit['id'], mailbox_email, property_code, start_dt, end_dt, is_all_day)
            self._clear_unmatched(event_id)
        return 'matched', []

    @staticmethod
    def _parse_iso(s: Optional[str]) -> Optional[datetime]:
        if not s:
            return None
        # Graph returns e.g. '2026-04-23T14:00:00.0000000' (no zone) under Prefer outlook.timezone="UTC"
        s2 = s.replace('Z', '').split('.')[0]
        try:
            dt = datetime.fromisoformat(s2)
            return dt.replace(tzinfo=timezone.utc) if dt.tzinfo is None else dt
        except ValueError:
            return None

    def _lookup_display_name(self, email: str) -> Optional[str]:
        """Try OllyEmployee for a display name; prefer Active employees.
        OllyEmployee has duplicate-email rows for terminated employees (e.g.
        tracey.lohman@... has 6 records, 5 terminated). Without the Active
        filter, .first() picks a terminated employee's name and that wrong
        name shows up next to the RM email in the UI.
        """
        from dashboard.models import OllyEmployee
        qs = OllyEmployee.objects.filter(email__iexact=email)
        e = qs.filter(employment_status__iexact='Active').first() or qs.first()
        if e:
            return f"{e.first_name} {e.last_name}".strip()
        return None

    def _upsert_site_visit(self, event_id, email, rm_display, code, name, start_dt, end_dt, is_all_day):
        """Returns dict with id of the upserted row."""
        with connection.cursor() as c:
            c.execute(
                """
                INSERT INTO web_ai.site_visit
                  (property_number, property_name, visit_date, visit_end_date,
                   is_all_day, visit_type, notes, regional_manager, regional_manager_email,
                   outlook_event_id, source, last_synced_at, deleted_in_outlook, created_at)
                VALUES
                  (%s, %s, %s, %s, %s, 'Routine', '', %s, %s, %s, 'outlook_pull', NOW(), FALSE, NOW())
                ON CONFLICT (outlook_event_id) DO UPDATE SET
                  property_number = EXCLUDED.property_number,
                  property_name   = EXCLUDED.property_name,
                  visit_date      = EXCLUDED.visit_date,
                  visit_end_date  = EXCLUDED.visit_end_date,
                  is_all_day      = EXCLUDED.is_all_day,
                  regional_manager       = EXCLUDED.regional_manager,
                  regional_manager_email = EXCLUDED.regional_manager_email,
                  source = 'outlook_pull',
                  last_synced_at = NOW(),
                  deleted_in_outlook = FALSE
                RETURNING id
                """,
                [code, name or '', start_dt, end_dt, is_all_day, rm_display, email, event_id],
            )
            row_id = c.fetchone()[0]
        return {'id': row_id}

    def _rebuild_days(self, visit_id: int, email: str, code: int,
                      start_dt: Optional[datetime], end_dt: Optional[datetime], is_all_day: bool):
        """Rebuild site_visit_day rows for this visit. DELETE + INSERT idempotent."""
        if not start_dt:
            return
        # End-exclusive for all-day Outlook events; end-inclusive otherwise
        d0 = start_dt.date()
        if end_dt:
            d1 = end_dt.date()
            if is_all_day and d1 > d0:
                d1 = d1 - timedelta(days=1)
        else:
            d1 = d0
        with connection.cursor() as c:
            c.execute("DELETE FROM web_ai.site_visit_day WHERE visit_id = %s", [visit_id])
            d = d0
            while d <= d1:
                c.execute(
                    """
                    INSERT INTO web_ai.site_visit_day
                      (visit_id, regional_manager_email, property_code, visit_date_only)
                    VALUES (%s, %s, %s, %s)
                    ON CONFLICT (regional_manager_email, property_code, visit_date_only) DO NOTHING
                    """,
                    [visit_id, email.lower(), code, d],
                )
                d = d + timedelta(days=1)

    def _upsert_unmatched(self, event_id, email, subject, start_dt, end_dt):
        with connection.cursor() as c:
            c.execute(
                """
                INSERT INTO web_ai.site_visit_unmatched
                  (outlook_event_id, regional_manager_email, raw_subject, start_dt, end_dt, last_seen_at)
                VALUES (%s, %s, %s, %s, %s, NOW())
                ON CONFLICT (outlook_event_id) DO UPDATE SET
                  raw_subject = EXCLUDED.raw_subject,
                  start_dt = EXCLUDED.start_dt,
                  end_dt = EXCLUDED.end_dt,
                  last_seen_at = NOW()
                """,
                [event_id, email, subject, start_dt, end_dt],
            )

    def _clear_unmatched(self, event_id):
        with connection.cursor() as c:
            c.execute("DELETE FROM web_ai.site_visit_unmatched WHERE outlook_event_id = %s", [event_id])

    def _tombstone_unseen(self, email: str, seen_ids: set[str],
                          win_start: datetime, win_end: datetime) -> int:
        """Mark outlook_pull rows in [win_start, win_end] for this RM as deleted
        if their event_id wasn't in this scan. Cascade-deletes site_visit_day."""
        if not seen_ids:
            seen_list = ['__sentinel__']
        else:
            seen_list = list(seen_ids)
        with connection.cursor() as c:
            # Find rows to tombstone
            c.execute(
                """
                SELECT id, outlook_event_id FROM web_ai.site_visit
                 WHERE source = 'outlook_pull'
                   AND lower(regional_manager_email) = %s
                   AND visit_date >= %s
                   AND visit_date <= %s
                   AND deleted_in_outlook = FALSE
                   AND outlook_event_id <> ALL(%s::text[])
                """,
                [email.lower(), win_start, win_end, seen_list],
            )
            to_kill = c.fetchall()
            if not to_kill:
                return 0
            visit_ids = [r[0] for r in to_kill]
            c.execute(
                "DELETE FROM web_ai.site_visit_day WHERE visit_id = ANY(%s)",
                [visit_ids],
            )
            c.execute(
                """
                UPDATE web_ai.site_visit
                   SET deleted_in_outlook = TRUE, last_synced_at = NOW()
                 WHERE id = ANY(%s)
                """,
                [visit_ids],
            )
        return len(to_kill)

    def _record_sync_state(self, email: str, *, ingested: int = 0, error: Optional[str] = None):
        with connection.cursor() as c:
            if error is None:
                c.execute(
                    """
                    INSERT INTO web_ai.site_visit_sync_state
                      (regional_manager_email, last_sync_at, events_ingested, last_error)
                    VALUES (%s, NOW(), %s, NULL)
                    ON CONFLICT (regional_manager_email) DO UPDATE SET
                      last_sync_at = NOW(),
                      events_ingested = web_ai.site_visit_sync_state.events_ingested + EXCLUDED.events_ingested,
                      last_error = NULL
                    """,
                    [email, ingested],
                )
            else:
                c.execute(
                    """
                    INSERT INTO web_ai.site_visit_sync_state
                      (regional_manager_email, last_sync_at, events_ingested, last_error)
                    VALUES (%s, NOW(), 0, %s)
                    ON CONFLICT (regional_manager_email) DO UPDATE SET
                      last_sync_at = NOW(),
                      last_error = EXCLUDED.last_error
                    """,
                    [email, error],
                )
