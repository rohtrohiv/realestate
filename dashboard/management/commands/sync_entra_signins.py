"""Pull Microsoft Entra ID interactive sign-ins for the current RM/RVP/SVP
roster into web_ai.entra_signin_log.

Graph endpoint: GET /auditLogs/signIns (interactive user sign-ins).
Retention is ~30 days, so the first run backfills 30 days and subsequent runs
pull incrementally from each leader's last stored sign-in (the watermark).

Upsert key is the Graph signIn `id` (stored in EntraSignInLog.sign_in_id).

Requires the AuditLog.Read.All application permission on AZURE_CLIENT_ID
(granted + admin-consented 2026-06-17).

Usage:
    python manage.py sync_entra_signins [--since YYYY-MM-DD] [--email someone@..] [--dry-run]
"""
from __future__ import annotations

import logging
import time
import urllib.parse
from datetime import datetime, timedelta, timezone

from django.core.management.base import BaseCommand
from django.db import connection

from dashboard.graph_api import get_access_token
from dashboard.models import EntraSignInLog
from dashboard.site_visit_ip import get_tracked_leader_emails, track_run

logger = logging.getLogger(__name__)

DEFAULT_BACKFILL_DAYS = 30  # Graph retention ceiling
GRAPH_SIGNINS = "https://graph.microsoft.com/v1.0/auditLogs/signIns"


def _parse_iso(s: str):
    if not s:
        return None
    try:
        return datetime.fromisoformat(s.replace('Z', '+00:00'))
    except ValueError:
        return None


class Command(BaseCommand):
    help = "Pull Entra ID sign-ins for RM/RVP/SVP into web_ai.entra_signin_log"

    def add_arguments(self, parser):
        parser.add_argument('--since', help='Floor date YYYY-MM-DD (default: 30 days ago).')
        parser.add_argument('--email', help='Sync one leader only (testing).')
        parser.add_argument('--dry-run', action='store_true',
                            help='Fetch and report counts; do not write.')

    def handle(self, *args, **opts):
        dry = opts['dry_run']
        only_email = (opts.get('email') or '').strip().lower() or None

        if opts.get('since'):
            floor = datetime.strptime(opts['since'], '%Y-%m-%d').replace(tzinfo=timezone.utc)
        else:
            floor = datetime.now(timezone.utc) - timedelta(days=DEFAULT_BACKFILL_DAYS)

        if only_email:
            emails = [only_email]
        else:
            emails = sorted(get_tracked_leader_emails())

        watermarks = self._watermarks()
        self.stdout.write(f"Pulling sign-ins for {len(emails)} leader(s), floor={floor:%Y-%m-%d}, dry_run={dry}")

        total_fetched = 0
        total_written = 0
        with track_run('sync_entra_signins') as run:
            for email in emails:
                # Per-user watermark = max(stored, floor). gt avoids re-pulling boundary.
                since = max(watermarks.get(email, floor), floor)
                try:
                    events = self._fetch_signins(email, since)
                except Exception as exc:
                    logger.exception("sync_entra_signins failed for %s", email)
                    self.stderr.write(f"  {email}: ERROR {exc}")
                    continue
                total_fetched += len(events)
                if dry:
                    self.stdout.write(f"  [dry] {email}: would_upsert={len(events)} (since {since:%Y-%m-%d})")
                    continue
                written = self._upsert(events)
                total_written += written
                self.stdout.write(f"  {email}: upserted={written} (since {since:%Y-%m-%d})")
            run['rows'] = total_written

        self.stdout.write(self.style.SUCCESS(
            f"Done. fetched={total_fetched} written={total_written} dry_run={dry}"
        ))

    # ── watermarks ────────────────────────────────────────────────────────────

    def _watermarks(self) -> dict[str, datetime]:
        """Per-leader max(signin_datetime) already stored."""
        out: dict[str, datetime] = {}
        with connection.cursor() as c:
            c.execute(
                "SELECT lower(user_email), MAX(signin_datetime) "
                "FROM web_ai.entra_signin_log GROUP BY lower(user_email)"
            )
            for email, mx in c.fetchall():
                if email and mx:
                    out[email] = mx if mx.tzinfo else mx.replace(tzinfo=timezone.utc)
        return out

    # ── Graph fetch with pagination + 429 retry ─────────────────────────────────

    def _fetch_signins(self, email: str, since: datetime) -> list[dict]:
        import requests
        token = get_access_token()
        if not token:
            raise RuntimeError("Graph token unavailable")
        headers = {'Authorization': f'Bearer {token}', 'Accept': 'application/json'}

        filt = (f"createdDateTime gt {since.strftime('%Y-%m-%dT%H:%M:%SZ')} "
                f"and userPrincipalName eq '{email}'")
        params = {'$filter': filt, '$top': 100}

        out: list[dict] = []
        next_url = None
        backoff = 1
        while True:
            for attempt in range(3):
                try:
                    # signIns pages can be slow under $filter; 60s read timeout.
                    if next_url:
                        r = requests.get(next_url, headers=headers, timeout=60)
                    else:
                        r = requests.get(GRAPH_SIGNINS, headers=headers, params=params, timeout=60)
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

    # ── Upsert ──────────────────────────────────────────────────────────────────

    def _upsert(self, events: list[dict]) -> int:
        objs = []
        for ev in events:
            sid = ev.get('id')
            dt = _parse_iso(ev.get('createdDateTime'))
            if not sid or dt is None:
                continue
            loc = ev.get('location') or {}
            status = ev.get('status') or {}
            objs.append(EntraSignInLog(
                sign_in_id=sid,
                user_principal_name=(ev.get('userPrincipalName') or '')[:255],
                user_email=(ev.get('userPrincipalName') or '')[:255],
                user_aad_id=(ev.get('userId') or '')[:64],
                display_name=(ev.get('userDisplayName') or '')[:255],
                signin_datetime=dt,
                application=(ev.get('appDisplayName') or '')[:255],
                ip_address=(ev.get('ipAddress') or '')[:64],
                city=(loc.get('city') or '')[:128],
                state=(loc.get('state') or '')[:128],
                country=(loc.get('countryOrRegion') or '')[:128],
                status_error_code=status.get('errorCode'),
                is_interactive=ev.get('isInteractive', True),
            ))
        if not objs:
            return 0
        EntraSignInLog.objects.bulk_create(
            objs,
            update_conflicts=True,
            unique_fields=['sign_in_id'],
            update_fields=[
                'user_principal_name', 'user_email', 'user_aad_id', 'display_name',
                'signin_datetime', 'application', 'ip_address', 'city', 'state',
                'country', 'status_error_code', 'is_interactive',
            ],
        )
        return len(objs)
