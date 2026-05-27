"""Backfill cleanup for the organizer-only attribution rule.

Walks existing SiteVisit rows (source='outlook_pull', not yet tombstoned),
fetches each event from Graph using the row's regional_manager_email mailbox,
and tombstones rows whose organizer doesn't match — these were ingested when
the mailbox owner was just an invitee on someone else's recurring "Weekly
Site Visit Plan" event.

Companion to the gate added in `sync_site_visits._upsert_event`. Idempotent:
re-running after a clean pass should touch zero rows.

Tombstone semantics match the sync's own deletion path:
  - SiteVisitDay children DELETED (FK is on_delete=CASCADE so this is mostly
    belt-and-suspenders, but mirrors sync_site_visits._tombstone_unseen).
  - SiteVisit.deleted_in_outlook = TRUE, last_synced_at = NOW().

Backup JSON lands in Z:\\app\\backups\\invitee_site_visits_cleanup_<ts>.json
BEFORE any write. Restore path: --restore <json_path>.
"""
from __future__ import annotations

import json
import logging
import os
import sys
import time
import urllib.parse
from collections import defaultdict
from datetime import datetime
from pathlib import Path
from typing import Optional

import requests

from django.core.management.base import BaseCommand, CommandError
from django.db import connection, transaction
from django.utils import timezone as dj_tz

from dashboard.graph_api import get_access_token
from dashboard.models import SiteVisit


logger = logging.getLogger(__name__)

BACKUP_DIR = Path(r"Z:\app\backups")
THROTTLE_SLEEP_SEC = 0.1  # ~10 req/sec — well under Graph's 10K/10min app cap


class Command(BaseCommand):
    help = (
        "Tombstone SiteVisit rows where the mailbox owner was an invitee on "
        "someone else's Weekly Site Visit Plan event (organizer mismatch). "
        "Run after deploying the organizer-only gate in sync_site_visits."
    )

    def add_arguments(self, parser):
        parser.add_argument(
            '--dry-run', action='store_true',
            help='Look up every event in Graph and print what would be tombstoned. '
                 'No DB writes, no backup JSON.',
        )
        parser.add_argument(
            '--limit', type=int, default=None,
            help='Process at most N unique raw event_ids. Useful for staged rollout '
                 '(start with --limit 100).',
        )
        parser.add_argument(
            '--restore', metavar='JSON_PATH', default=None,
            help='Rollback path: read a previously-emitted backup JSON and flip '
                 'deleted_in_outlook=False on the listed SiteVisit IDs.',
        )

    # ── Entry ───────────────────────────────────────────────────────────────

    def handle(self, *args, **opts):
        if opts.get('restore'):
            return self._restore(opts['restore'])

        dry = opts['dry_run']
        limit = opts.get('limit')

        token = get_access_token()
        if not token:
            raise CommandError("Graph token unavailable; aborting.")

        # Build the work plan: raw_event_id -> list of SiteVisit row dicts.
        groups = self._group_rows_by_raw_event_id()
        self.stdout.write(
            f"Loaded {sum(len(v) for v in groups.values())} candidate rows "
            f"across {len(groups)} unique raw event_ids."
        )
        if limit is not None:
            keys = list(groups.keys())[:limit]
            groups = {k: groups[k] for k in keys}
            self.stdout.write(f"--limit applied: processing {len(groups)} raw event_ids.")

        ts = datetime.now().strftime('%Y%m%d_%H%M%S')
        log_5xx = BACKUP_DIR / f"cleanup_5xx_errors_{ts}.txt"
        log_throttled = BACKUP_DIR / f"cleanup_throttled_{ts}.txt"
        log_malformed = BACKUP_DIR / f"cleanup_skipped_malformed_{ts}.txt"
        backup_path = BACKUP_DIR / f"invitee_site_visits_cleanup_{ts}.json"
        BACKUP_DIR.mkdir(parents=True, exist_ok=True)

        to_tombstone: list[dict] = []
        scanned = 0
        matched_ok = 0  # organizer matches — keep
        missing_404 = 0
        server_errors = 0

        # Pre-flatten so we can iterate predictably and apply --limit cleanly.
        for raw_id, rows in groups.items():
            scanned += 1
            # Mailbox to ask Graph through: use the first row's RM email. All
            # rows in this group share the same synthetic-id family AND the
            # same regional_manager_email by construction (the sync writes
            # synth_ids only into its owner's mailbox rows).
            mailbox_email = rows[0]['regional_manager_email']

            verdict = self._fetch_event_organizer(
                token, mailbox_email, raw_id,
                throttled_log=log_throttled,
                server_error_log=log_5xx,
            )
            time.sleep(THROTTLE_SLEEP_SEC)

            if verdict is None:
                # Either throttled-out, 5xx (logged), or hard 4xx already raised.
                server_errors += 1
                continue

            status, organizer_email = verdict
            if status == 'ok':
                if organizer_email.lower() == mailbox_email.lower():
                    matched_ok += 1
                    continue
                # Mismatch: tombstone the synthetic-id family.
                for row in rows:
                    to_tombstone.append({
                        'id': row['id'],
                        'regional_manager_email': mailbox_email,
                        'organizer_email': organizer_email,
                        'outlook_event_id': row['outlook_event_id'],
                        'reason': 'mismatch',
                    })
            elif status == 'deleted':
                missing_404 += 1
                for row in rows:
                    to_tombstone.append({
                        'id': row['id'],
                        'regional_manager_email': mailbox_email,
                        'organizer_email': '__deleted__',
                        'outlook_event_id': row['outlook_event_id'],
                        'reason': 'deleted_404',
                    })

        self.stdout.write(
            f"Scan complete: scanned={scanned} matched_ok={matched_ok} "
            f"missing_404={missing_404} server_errors={server_errors} "
            f"to_tombstone={len(to_tombstone)}"
        )

        if dry:
            self.stdout.write("[dry-run] no writes. Sample of rows that would be tombstoned:")
            for row in to_tombstone[:20]:
                self.stdout.write(
                    f"  id={row['id']} rm={row['regional_manager_email']} "
                    f"organizer={row['organizer_email']} reason={row['reason']}"
                )
            if len(to_tombstone) > 20:
                self.stdout.write(f"  ... +{len(to_tombstone) - 20} more")
            return

        if not to_tombstone:
            self.stdout.write("Nothing to tombstone. Done.")
            return

        # Write backup BEFORE updating.
        backup_path.write_text(
            json.dumps({
                'generated_at': dj_tz.now().isoformat(),
                'rows': to_tombstone,
            }, indent=2),
            encoding='utf-8',
        )
        self.stdout.write(f"Backup written: {backup_path}")

        # Apply tombstones in a single transaction.
        visit_ids = [row['id'] for row in to_tombstone]
        with transaction.atomic():
            with connection.cursor() as c:
                c.execute(
                    "DELETE FROM web_ai.site_visit_day WHERE visit_id = ANY(%s)",
                    [visit_ids],
                )
                c.execute(
                    """
                    UPDATE web_ai.site_visit
                       SET deleted_in_outlook = TRUE, last_synced_at = NOW()
                     WHERE id = ANY(%s)
                       AND deleted_in_outlook = FALSE
                    """,
                    [visit_ids],
                )
        self.stdout.write(f"Tombstoned {len(visit_ids)} SiteVisit rows.")

    # ── Restore path ────────────────────────────────────────────────────────

    def _restore(self, json_path: str) -> None:
        p = Path(json_path)
        if not p.exists():
            raise CommandError(f"Backup not found: {json_path}")
        payload = json.loads(p.read_text(encoding='utf-8'))
        rows = payload.get('rows') or []
        ids = [r['id'] for r in rows if r.get('id') is not None]
        if not ids:
            self.stdout.write("No IDs in backup. Nothing to restore.")
            return
        with connection.cursor() as c:
            c.execute(
                """
                UPDATE web_ai.site_visit
                   SET deleted_in_outlook = FALSE
                 WHERE id = ANY(%s)
                """,
                [ids],
            )
        self.stdout.write(f"Restored deleted_in_outlook=FALSE on {len(ids)} rows.")

    # ── Grouping ────────────────────────────────────────────────────────────

    def _group_rows_by_raw_event_id(self) -> dict[str, list[dict]]:
        """Return raw_event_id -> [row, ...] for un-tombstoned outlook_pull rows.

        Synthetic IDs follow `<event_id>::wd<N>::p<code>`. Defensive parse: a row
        whose outlook_event_id is malformed (no `::wd`) is logged and skipped —
        not crashed on. Legacy rows from pre-phase-2 sync may use a different
        format and shouldn't take down the whole run.
        """
        ts = datetime.now().strftime('%Y%m%d_%H%M%S')
        malformed_log_path = BACKUP_DIR / f"cleanup_skipped_malformed_{ts}.txt"
        BACKUP_DIR.mkdir(parents=True, exist_ok=True)

        out: dict[str, list[dict]] = defaultdict(list)
        malformed: list[str] = []

        qs = SiteVisit.objects.filter(
            source='outlook_pull',
            deleted_in_outlook=False,
        ).exclude(outlook_event_id__isnull=True).exclude(outlook_event_id='').values(
            'id', 'outlook_event_id', 'regional_manager_email',
        )

        for row in qs.iterator():
            synth_id = row['outlook_event_id'] or ''
            raw_id = synth_id.split('::wd', 1)[0]
            if not raw_id or (raw_id == synth_id and '::' not in synth_id):
                # Looks malformed — skip rather than crash.
                malformed.append(f"id={row['id']} outlook_event_id={synth_id!r}")
                continue
            out[raw_id].append(row)

        if malformed:
            malformed_log_path.write_text("\n".join(malformed), encoding='utf-8')
            self.stdout.write(
                f"Skipped {len(malformed)} rows with malformed event IDs "
                f"(see {malformed_log_path})."
            )
        return out

    # ── Graph fetch ─────────────────────────────────────────────────────────

    def _fetch_event_organizer(
        self,
        token: str,
        mailbox_email: str,
        event_id: str,
        *,
        throttled_log: Path,
        server_error_log: Path,
    ) -> Optional[tuple[str, str]]:
        """Return ('ok', organizer_email) | ('deleted', '') | None.

        None means we couldn't get a verdict (throttled-out or 5xx); caller
        should leave the rows alone. A hard 4xx other than 404/410 raises.
        """
        url = (
            f"https://graph.microsoft.com/v1.0/users/"
            f"{urllib.parse.quote(mailbox_email)}/events/"
            f"{urllib.parse.quote(event_id, safe='')}"
        )
        headers = {'Authorization': f'Bearer {token}'}
        params = {'$select': 'organizer,isOrganizer'}

        backoff = 1
        for attempt in range(4):
            try:
                r = requests.get(url, headers=headers, params=params, timeout=30)
            except requests.exceptions.RequestException as exc:
                if attempt == 3:
                    with server_error_log.open('a', encoding='utf-8') as f:
                        f.write(f"{event_id}\tnetwork_error\t{exc}\n")
                    return None
                time.sleep(min((2 ** attempt), 4))
                continue

            if r.status_code == 200:
                body = r.json()
                org_addr = (((body.get('organizer') or {}).get('emailAddress') or {})
                            .get('address') or '').strip()
                return ('ok', org_addr)
            if r.status_code in (404, 410):
                return ('deleted', '')
            if r.status_code == 429:
                retry_after = r.headers.get('Retry-After')
                try:
                    sleep_for = int(retry_after) if retry_after is not None else backoff
                except (TypeError, ValueError):
                    sleep_for = backoff
                time.sleep(min(sleep_for, 30))
                backoff = min(backoff * 2, 4)
                continue
            if 500 <= r.status_code < 600:
                with server_error_log.open('a', encoding='utf-8') as f:
                    f.write(f"{event_id}\t{r.status_code}\t{r.text[:200]}\n")
                return None
            # Other 4xx (401/403/etc.) — auth or permission problem.
            raise CommandError(
                f"Hard {r.status_code} from Graph for mailbox={mailbox_email} "
                f"event={event_id}: {r.text[:300]}"
            )

        # Exhausted 4 attempts on 429.
        with throttled_log.open('a', encoding='utf-8') as f:
            f.write(f"{event_id}\n")
        return None
