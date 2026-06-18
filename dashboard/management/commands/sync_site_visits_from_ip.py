"""Infer site visits from Entra sign-ins: join web_ai.entra_signin_log against
the unambiguous external-IP → property map and upsert source='ip_match' rows
into web_ai.site_visit (+ web_ai.site_visit_day).

Strict rule: only successful, interactive sign-ins whose external IP maps to
EXACTLY ONE property become visits. One visit per (leader, property, day).

Idempotent and additive: keyed on a synthetic outlook_event_id
`ip:{email}:{code}:{date}`; re-running re-derives the same rows from the
immutable sign-in log. Never touches source='outlook_pull' / 'manual_form'.

Usage:
    python manage.py sync_site_visits_from_ip [--since YYYY-MM-DD] [--email ..] [--dry-run]
"""
from __future__ import annotations

import logging
from datetime import datetime, timedelta, timezone

from django.core.management.base import BaseCommand
from django.db import connection, transaction

from dashboard.site_visit_ip import build_unambiguous_ip_map, track_run

logger = logging.getLogger(__name__)

DEFAULT_BACKFILL_DAYS = 30

# Co-located properties that share one leasing office (and its egress IP). A
# sign-in attributed to any member is recorded against ALL members so neither
# false-flags. Each property maps to the full group it belongs to.
CO_SITED = {
    451: [451, 452],   # Cedar Park + Canyon Falls (Twin Falls, shared CPACFT office)
    452: [451, 452],
    354: [354, 357],   # Olympus Alameda Phase I + Phase II (shared Alameda office)
    357: [354, 357],
}


class Command(BaseCommand):
    help = "Infer source='ip_match' site visits from Entra sign-in IPs"

    def add_arguments(self, parser):
        parser.add_argument('--since', help='Only process sign-ins on/after YYYY-MM-DD (default 30 days ago).')
        parser.add_argument('--email', help='One leader only (testing).')
        parser.add_argument('--dry-run', action='store_true',
                            help='Report would-write visits; do not write.')

    def handle(self, *args, **opts):
        dry = opts['dry_run']
        only_email = (opts.get('email') or '').strip().lower() or None
        if opts.get('since'):
            since = datetime.strptime(opts['since'], '%Y-%m-%d').replace(tzinfo=timezone.utc)
        else:
            since = datetime.now(timezone.utc) - timedelta(days=DEFAULT_BACKFILL_DAYS)

        ip_map = build_unambiguous_ip_map()
        if not ip_map:
            self.stdout.write(self.style.WARNING(
                "No unambiguous external IPs available — has the System Information "
                "Report been imported? (run import_property_external_ips). Nothing to do."
            ))
            return
        code_to_name = self._code_to_name()

        # One inferred visit per (email, property_code, date).
        signins = self._fetch_matchable_signins(set(ip_map.keys()), since, only_email)
        visits: dict = {}
        for email, display, ip, dt in signins:
            code = ip_map.get(ip)
            if code is None:
                continue
            d = dt.date()
            # Co-located properties share one leasing office/egress IP — a single
            # sign-in counts as a visit to EACH of them (e.g. Cedar Park 451 +
            # Canyon Falls 452 at the Twin Falls CPACFT office).
            for tcode in CO_SITED.get(code, [code]):
                key = (email.lower(), tcode, d)
                if key not in visits:
                    visits[key] = {
                        'email': email.lower(),
                        'display': display or email,
                        'code': tcode,
                        'name': code_to_name.get(tcode, ''),
                        'date': d,
                        'ip': ip,
                    }

        self.stdout.write(
            f"Unambiguous IPs={len(ip_map)} | matchable sign-ins={len(signins)} | "
            f"distinct inferred visits={len(visits)} (since {since:%Y-%m-%d})"
        )
        if dry:
            for v in sorted(visits.values(), key=lambda x: (x['date'], x['email'])):
                self.stdout.write(
                    f"  [dry] {v['date']} {v['email']} -> {v['code']} {v['name']} (IP {v['ip']})"
                )
            return

        written = 0
        with track_run('sync_site_visits_from_ip') as run:
            for v in visits.values():
                self._upsert_visit(v)
                written += 1
            run['rows'] = written
        self.stdout.write(self.style.SUCCESS(f"Upserted {written} ip_match visit(s)."))

    # ── helpers ─────────────────────────────────────────────────────────────────

    def _code_to_name(self) -> dict[int, str]:
        out: dict[int, str] = {}
        with connection.cursor() as c:
            c.execute(
                "SELECT DISTINCT property_code, community_name "
                "FROM web_ai.vw_property_source_of_truth WHERE is_current_flag='Y'"
            )
            for code, name in c.fetchall():
                if code is not None:
                    out[int(code)] = name or ''
        return out

    def _fetch_matchable_signins(self, ips: set[str], since: datetime, only_email):
        sql = (
            "SELECT user_email, display_name, ip_address, signin_datetime "
            "  FROM web_ai.entra_signin_log "
            " WHERE COALESCE(status_error_code, 0) = 0 "
            "   AND is_interactive = TRUE "
            "   AND signin_datetime >= %s "
            "   AND ip_address = ANY(%s::text[]) "
        )
        params = [since, list(ips)]
        if only_email:
            sql += " AND lower(user_email) = %s "
            params.append(only_email)
        with connection.cursor() as c:
            c.execute(sql, params)
            return c.fetchall()

    def _upsert_visit(self, v: dict):
        """Upsert one source='ip_match' SiteVisit + its single day row.
        Mirrors sync_site_visits._upsert_site_visit (raw SQL ON CONFLICT)."""
        synth_id = f"ip:{v['email']}:{v['code']}:{v['date'].isoformat()}"
        vdate = datetime.combine(v['date'], datetime.min.time(), tzinfo=timezone.utc)
        notes = f"Inferred from Entra sign-in IP match (IP {v['ip']})."
        with transaction.atomic():
            with connection.cursor() as c:
                c.execute(
                    """
                    INSERT INTO web_ai.site_visit
                      (property_number, property_name, visit_date, visit_end_date,
                       is_all_day, visit_type, notes, regional_manager, regional_manager_email,
                       outlook_event_id, source, last_synced_at, deleted_in_outlook, created_at)
                    VALUES
                      (%s, %s, %s, %s, FALSE, 'Routine', %s, %s, %s, %s, 'ip_match', NOW(), FALSE, NOW())
                    ON CONFLICT (outlook_event_id) DO UPDATE SET
                      property_number = EXCLUDED.property_number,
                      property_name   = EXCLUDED.property_name,
                      visit_date      = EXCLUDED.visit_date,
                      visit_end_date  = EXCLUDED.visit_end_date,
                      notes           = EXCLUDED.notes,
                      regional_manager       = EXCLUDED.regional_manager,
                      regional_manager_email = EXCLUDED.regional_manager_email,
                      source = 'ip_match',
                      last_synced_at = NOW(),
                      deleted_in_outlook = FALSE
                    RETURNING id
                    """,
                    [v['code'], v['name'] or '', vdate, vdate, notes,
                     v['display'], v['email'], synth_id],
                )
                visit_id = c.fetchone()[0]
                # Single-day fact row (idempotent).
                c.execute("DELETE FROM web_ai.site_visit_day WHERE visit_id = %s", [visit_id])
                c.execute(
                    """
                    INSERT INTO web_ai.site_visit_day
                      (visit_id, regional_manager_email, property_code, visit_date_only)
                    VALUES (%s, %s, %s, %s)
                    ON CONFLICT (regional_manager_email, property_code, visit_date_only) DO NOTHING
                    """,
                    [visit_id, v['email'], v['code'], v['date']],
                )
