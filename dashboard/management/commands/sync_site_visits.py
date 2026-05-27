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
from dashboard.site_visit_matcher import is_weekly_plan_subject, parse_weekly_plan


_TABLE_TAG_RE = re.compile(r'<table\b', re.IGNORECASE)
_DAY_NAME_RE = re.compile(
    r'\b(?:Monday|Tuesday|Wednesday|Thursday|Friday|Saturday|Sunday)\b',
    re.IGNORECASE,
)


def _body_has_weekly_plan_table(body_html: str) -> bool:
    """Does the body contain an HTML table that includes day-of-week names?
    Used to disambiguate "all rows were Admin Day / PTO / etc." (legit no-visit
    week — synthetic rows should be GC'd) from "body had no table at all"
    (image screenshot, plain text, etc. — log bare event for triage).

    Lenient on purpose: RMs paste tables from Word/Outlook that nest day names
    inside <div><span> blocks, so we can't require the day name directly after
    the <td> tag. Just need any <table> tag + a day-of-week token anywhere."""
    if not body_html:
        return False
    return bool(_TABLE_TAG_RE.search(body_html)) and bool(_DAY_NAME_RE.search(body_html))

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
        """RM + RVP + SVP emails to scan.
        EXCLUDED per Theresa 2026-05-07:
          - President (Lisa Clark) mailbox — do not read calendar at this time
          - Business-Manager-ONLY mailboxes — do not pull BM calendars.
            (If a person is BOTH a BM and an RM/RVP/SVP — e.g. Crystal Brown
            who manages 4 properties as RM but is also BM at one site — they
            STAY in the roster.)
        Reads the now-separate "Regional VP" and "Senior VP" columns.
        """
        out: set[str] = set()
        with connection.cursor() as c:
            c.execute(
                '''
                SELECT DISTINCT regional_area_manager, "Regional VP", "Senior VP"
                  FROM web_ai.vw_property_source_of_truth
                 WHERE is_current_flag = 'Y'
                '''
            )
            for rm, rvp, svp in c.fetchall():
                for nm in (rm, rvp, svp):
                    em = _find_email_by_full_name(nm) if nm else None
                    if em:
                        out.add(em)
        # Defensive: drop President mailbox if it leaked in via overlap.
        pres = get_president_email()
        if pres:
            out.discard(pres)
        # NOTE: previously this subtracted ALL bm_email_address values, but that
        # incorrectly dropped people who hold dual roles (RM-and-BM). The intent
        # was "skip pure-BM mailboxes", which is already enforced because pure
        # BMs aren't in `out` to begin with — we only added RM/RVP/SVP names.
        # So no further subtraction is needed.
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
            # Need full body (HTML) to parse the Weekly Site Visit Plan table.
            # bodyPreview is truncated to ~255 chars and useless for table extraction.
            '$select': 'id,subject,start,end,isAllDay,body,isOrganizer,organizer',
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

    def _upsert_event(self, mailbox_email: str, ev: dict, *, dry: bool) -> tuple[str, list[str]]:
        """Phase 4: hard cutover to Weekly Site Visit Plan format.

        Only events titled "Weekly Site Visit Plan" are ingested. The body
        contains a 5-row table; each row with a property # / name produces
        one SiteVisit row dated to that day-of-the-week.

        Returns (status, extra_event_ids).
          status:           'matched' | 'unmatched' | 'skipped'
          extra_event_ids:  synth IDs created (one per parsed row), added to
                            seen_ids to prevent tombstone false-positives.
        """
        subject = (ev.get('subject') or '').strip()
        if not subject:
            return 'skipped', []
        if not is_weekly_plan_subject(subject):
            return 'skipped', []

        # Only ingest events the mailbox owner organized. Skip events where the
        # owner is just an invitee — otherwise an event Kallie invites Lindsay
        # to gets double-attributed (once to Kallie, once to Lindsay) when the
        # sync processes Lindsay's calendar. Prefer the boolean Graph computes
        # for us; fall back to organizer.emailAddress comparison if absent.
        is_organizer = ev.get('isOrganizer')
        if is_organizer is None:
            org_addr = (((ev.get('organizer') or {}).get('emailAddress') or {})
                        .get('address') or '').strip().lower()
            is_organizer = bool(org_addr) and org_addr == mailbox_email.lower()
        if not is_organizer:
            return 'skipped', []

        event_id = ev['id']
        start_dt = self._parse_iso(ev.get('start', {}).get('dateTime'))
        end_dt = self._parse_iso(ev.get('end', {}).get('dateTime'))
        is_all_day = bool(ev.get('isAllDay'))

        # Body is dict {'contentType': 'html'|'text', 'content': '...'}
        body_obj = ev.get('body') or {}
        body_html = body_obj.get('content') or ''

        if start_dt is None:
            return 'skipped', []

        # Determine the Monday of this week (week_start). Outlook all-day events
        # start at 00:00 of the first day; week_start = start_date.
        # For non-all-day events, use start_dt.date() and walk back to Monday.
        start_date = start_dt.date()
        weekday_idx = start_date.weekday()  # Mon=0
        week_start = start_date - timedelta(days=weekday_idx)

        matched, unmatched_rows = parse_weekly_plan(subject, body_html, week_start)

        if not matched and not unmatched_rows:
            # 0 matched + 0 unmatched can mean two very different things:
            #  (a) Parser found a real table but every row was an Admin Day or
            #      otherwise skipped — that's a legitimate "no visits this week",
            #      not a parse failure. Don't log; just clear any stale entry.
            #  (b) Parser found no table at all (e.g. body is an embedded image
            #      screenshot, or the subject says "Weekly Site Visit Plan" but
            #      the body has no day-name rows). Log to unmatched for triage.
            has_parseable_table = _body_has_weekly_plan_table(body_html)
            if not dry:
                if has_parseable_table:
                    # All rows were Admin Day / PTO / Leadership — legit no-visit
                    # week. Clear both the bare event AND any stale synthetic
                    # rows from older sync runs that flagged PTO etc. as unmatched.
                    self._clear_unmatched(event_id)
                    self._gc_stale_unmatched(event_id, [])
                else:
                    self._upsert_unmatched(event_id, mailbox_email, subject, start_dt, end_dt)
            return ('matched' if has_parseable_table else 'unmatched'), []

        if dry:
            return ('matched' if matched else 'unmatched'), []

        rm_display = self._lookup_display_name(mailbox_email) or mailbox_email
        synth_ids: list[str] = []
        with transaction.atomic():
            for row in matched:
                day_idx = row['visit_date'].weekday()
                synth_id = f"{event_id}::wd{day_idx}::p{row['property_code']}"
                synth_ids.append(synth_id)
                # Per-row visit_date is the specific weekday at midnight UTC.
                vdate = datetime.combine(row['visit_date'], datetime.min.time(),
                                          tzinfo=timezone.utc)
                vend = vdate
                visit = self._upsert_site_visit(
                    synth_id, mailbox_email, rm_display,
                    row['property_code'], row['property_name'],
                    vdate, vend, True,
                    visit_type=(row.get('description') or 'Site Visit')[:30],
                )
                self._rebuild_days(visit['id'], mailbox_email,
                                   row['property_code'], vdate, vend, True)

            # Log unmatched table rows individually so admin can resolve via aliases.
            # Synth IDs include a per-day index so multi-property unmatched cells
            # (e.g. '362/703' where neither resolves) get distinct rows.
            day_seen: dict[int, int] = {}
            current_unm_ids: list[str] = []
            for u in unmatched_rows:
                d_idx = u['visit_date'].weekday()
                slot = day_seen.get(d_idx, 0)
                day_seen[d_idx] = slot + 1
                suffix = '' if slot == 0 else f'::{slot}'
                synth_unm_id = f"{event_id}::wd{d_idx}::unmatched{suffix}"
                current_unm_ids.append(synth_unm_id)
                vdate = datetime.combine(u['visit_date'], datetime.min.time(),
                                          tzinfo=timezone.utc)
                self._upsert_unmatched(
                    synth_unm_id, mailbox_email,
                    f"Weekly plan row [{u['day_name']}]: # '{u['property_token']}' name '{u['property_name_token']}' desc '{u['description']}'",
                    vdate, vdate,
                )

            # Clear the bare event_id from unmatched in case it was logged before
            # we knew how to parse the body.
            self._clear_unmatched(event_id)

            # ── Stale-row GC ─────────────────────────────────────────────────
            # Delete any pre-existing synthetic unmatched rows for THIS event
            # that weren't re-created in this run. This cleans up old rows that
            # the previous (less-smart) parser logged but the current parser
            # correctly skips (PTO, Leadership, multi-property cells resolved
            # by the splitter, etc.). Admin-marked `ignored=TRUE` rows are
            # preserved so a manual decision isn't reverted.
            self._gc_stale_unmatched(event_id, current_unm_ids)

        return ('matched' if matched else 'unmatched'), synth_ids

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

    def _upsert_site_visit(self, event_id, email, rm_display, code, name,
                            start_dt, end_dt, is_all_day, *,
                            visit_type: str = 'Routine'):
        """Returns dict with id of the upserted row.
        visit_type comes from the Description column of the weekly plan body.
        We store the *full text* in notes (TEXT, unbounded) and put a
        short tag in visit_type (CharField(30)). For arbitrary descriptions
        the visit_type stays 'Routine'; only known choice values are kept.
        """
        # Bucket the free-text description into a short visit_type
        VISIT_TYPE_CHOICES = {'Routine', 'Follow-up', 'Audit', 'Move-in Inspection', 'Other'}
        vt_short = 'Routine'
        notes = (visit_type or '').strip()
        if notes:
            for choice in VISIT_TYPE_CHOICES:
                if notes.lower() == choice.lower():
                    vt_short = choice
                    break

        with connection.cursor() as c:
            c.execute(
                """
                INSERT INTO web_ai.site_visit
                  (property_number, property_name, visit_date, visit_end_date,
                   is_all_day, visit_type, notes, regional_manager, regional_manager_email,
                   outlook_event_id, source, last_synced_at, deleted_in_outlook, created_at)
                VALUES
                  (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, 'outlook_pull', NOW(), FALSE, NOW())
                ON CONFLICT (outlook_event_id) DO UPDATE SET
                  property_number = EXCLUDED.property_number,
                  property_name   = EXCLUDED.property_name,
                  visit_date      = EXCLUDED.visit_date,
                  visit_end_date  = EXCLUDED.visit_end_date,
                  is_all_day      = EXCLUDED.is_all_day,
                  visit_type      = EXCLUDED.visit_type,
                  notes           = EXCLUDED.notes,
                  regional_manager       = EXCLUDED.regional_manager,
                  regional_manager_email = EXCLUDED.regional_manager_email,
                  source = 'outlook_pull',
                  last_synced_at = NOW(),
                  deleted_in_outlook = FALSE
                RETURNING id
                """,
                [code, name or '', start_dt, end_dt, is_all_day,
                 vt_short, notes, rm_display, email, event_id],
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
        # Include `ignored=FALSE` explicitly on INSERT. The column is NOT NULL
        # and Django's model-level default doesn't translate to a DB DEFAULT,
        # so a bare INSERT without it raises a constraint error.
        # ON CONFLICT preserves the existing `ignored` flag — admins who marked
        # a row as ignored keep it hidden after the next sync.
        with connection.cursor() as c:
            c.execute(
                """
                INSERT INTO web_ai.site_visit_unmatched
                  (outlook_event_id, regional_manager_email, raw_subject, start_dt, end_dt, last_seen_at, ignored)
                VALUES (%s, %s, %s, %s, %s, NOW(), FALSE)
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

    def _gc_stale_unmatched(self, event_id: str, keep_ids: list[str]):
        """Delete synthetic unmatched rows for `event_id` that the current parse
        didn't produce (e.g. PTO/Leadership/multi-property rows that earlier
        sync runs logged but the smarter parser now correctly skips/resolves).

        Preserves rows where ignored=TRUE so admin-marked decisions aren't
        reverted. Only touches rows for THIS event (prefix match on synth ID)."""
        prefix = f"{event_id}::"
        with connection.cursor() as c:
            if keep_ids:
                ph = ','.join(['%s'] * len(keep_ids))
                c.execute(
                    f"""DELETE FROM web_ai.site_visit_unmatched
                         WHERE outlook_event_id LIKE %s
                           AND outlook_event_id NOT IN ({ph})
                           AND ignored = FALSE""",
                    [prefix + '%', *keep_ids],
                )
            else:
                c.execute(
                    """DELETE FROM web_ai.site_visit_unmatched
                        WHERE outlook_event_id LIKE %s
                          AND ignored = FALSE""",
                    [prefix + '%'],
                )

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
