"""Daily safety net: alert if any current property's occupancy feed has stalled.

The occupancy export (export_occupancy) takes each property's own latest
snapshot, so a property whose upstream feed lags no longer silently vanishes
from the CSV -- but a stalled feed is still a data problem worth knowing about
(e.g. Olympus Falcon Landing froze at 2026-06-14 while the portfolio advanced
to 2026-06-23). This checks every current, non-Livcor property in
web_ai.olympus_lease_trend_analysis and emails Charlotte if any property's
latest snapshot lags the portfolio's newest snapshot by more than --threshold-days.

To avoid daily spam while a feed stays stuck, it dedups on the *set* of lagging
properties: it re-sends only when that set changes (a property starts or stops
lagging), and clears the marker once everything is caught up.

Usage:
    python manage.py check_occupancy_feed_lag [--threshold-days 5] [--dry-run] [--force]
"""
from __future__ import annotations

import json
import os
from datetime import datetime, timezone

from django.conf import settings
from django.core.management.base import BaseCommand
from django.db import connection

from dashboard import graph_api

CHARLOTTE = 'Charlotte.Ramirez@olympusproperty.com'
TABLE = 'web_ai.olympus_lease_trend_analysis'
DEFAULT_THRESHOLD_DAYS = 5

DM_SANS = "font-family:'DM Sans','Segoe UI',Arial,sans-serif;color:#1C2C4A;line-height:1.5;"


def _state_dir() -> str:
    """Writable dir for the alert dedup marker. OS-portable (workstation share
    if present, else an untracked var/ dir that survives git-pull deploys)."""
    d = getattr(settings, 'OCCUPANCY_STATE_DIR', '') or os.environ.get('OCCUPANCY_STATE_DIR', '')
    if not d:
        z = r'Z:\Charlotte\Occupancy'
        d = z if os.path.isdir(z) else os.path.join(str(settings.BASE_DIR), 'var', 'occupancy')
    os.makedirs(d, exist_ok=True)
    return d


def _marker_path() -> str:
    return os.path.join(_state_dir(), '.feed_lag_alert.json')


def _read_marker() -> dict:
    try:
        with open(_marker_path(), encoding='utf-8') as f:
            return json.load(f)
    except (OSError, ValueError):
        return {}


def _write_marker(data: dict) -> None:
    try:
        with open(_marker_path(), 'w', encoding='utf-8') as f:
            json.dump(data, f, indent=2)
    except OSError:
        pass


class Command(BaseCommand):
    help = "Email Charlotte if any current property's occupancy feed lags the portfolio's latest snapshot."

    def add_arguments(self, parser):
        parser.add_argument('--threshold-days', type=int, default=DEFAULT_THRESHOLD_DAYS,
                            help=f'Lag (days behind portfolio latest) that triggers an alert. Default: {DEFAULT_THRESHOLD_DAYS}')
        parser.add_argument('--dry-run', action='store_true',
                            help='Decide + preview the email; send nothing and do not advance the marker.')
        parser.add_argument('--force', action='store_true',
                            help='Send even if the lagging set is unchanged since the last alert.')

    def handle(self, *args, **opts):
        threshold = opts['threshold_days']
        dry = opts['dry_run']
        force = opts['force']

        with connection.cursor() as cur:
            cur.execute(
                f"""
                SELECT DISTINCT ON (property_code)
                       property_code, community_name, snapshot_date, percentage_occupacy
                FROM {TABLE}
                WHERE COALESCE(equity_partner, '') NOT ILIKE %s
                ORDER BY property_code, snapshot_date DESC
                """,
                ['%livcor%'],
            )
            rows = cur.fetchall()

        snaps = [r[2] for r in rows if r[2] is not None]
        if not snaps:
            self.stdout.write(self.style.WARNING("No snapshots found — nothing to check."))
            return
        portfolio_latest = max(snaps)

        # (community_name, last_snapshot, days_behind, occupancy_pct, property_code)
        lagging = []
        for code, name, snap, occ in rows:
            if snap is None:
                continue
            days_behind = (portfolio_latest - snap).days
            if days_behind > threshold:
                lagging.append((name, snap, days_behind, occ, code))
        lagging.sort(key=lambda r: r[2], reverse=True)

        self.stdout.write(
            f"Portfolio latest snapshot: {portfolio_latest} | threshold: >{threshold}d | "
            f"checked {len(rows)} properties | lagging: {len(lagging)}"
        )

        codes = sorted(r[4] for r in lagging)

        if not lagging:
            if _read_marker().get('codes'):
                _write_marker({})  # caught up — reset so a future stall alerts again
                self.stdout.write("All feeds caught up — marker cleared.")
            else:
                self.stdout.write(self.style.SUCCESS("All feeds current — no alert."))
            return

        for name, snap, days_behind, occ, _ in lagging:
            self.stdout.write(self.style.WARNING(f"  {name}: last {snap} ({days_behind}d behind)"))

        if not force and _read_marker().get('codes') == codes:
            self.stdout.write("Lagging set unchanged since last alert — skipping (use --force to resend).")
            return

        n = len(lagging)
        subject = f"[Claude] Occupancy feed lag — {n} propert{'y' if n == 1 else 'ies'} behind"
        rows_html = "".join(
            f"<tr>"
            f"<td style=\"padding:6px 12px;border-bottom:1px solid #E5E7EB;\">{name}</td>"
            f"<td style=\"padding:6px 12px;border-bottom:1px solid #E5E7EB;\">{snap}</td>"
            f"<td style=\"padding:6px 12px;border-bottom:1px solid #E5E7EB;text-align:right;\">{days_behind}</td>"
            f"<td style=\"padding:6px 12px;border-bottom:1px solid #E5E7EB;text-align:right;\">"
            f"{('%.1f%%' % occ) if occ is not None else '—'}</td>"
            f"</tr>"
            for name, snap, days_behind, occ, _ in lagging
        )
        body = (
            f"<div style=\"{DM_SANS}\">"
            f"<p>The following current propert{'y has' if n == 1 else 'ies have'} stopped "
            f"reporting into the occupancy feed (<code>{TABLE}</code>). "
            f"The portfolio's latest snapshot is <strong>{portfolio_latest}</strong>; "
            f"these lag it by more than {threshold} days.</p>"
            f"<table style=\"border-collapse:collapse;font-size:14px;margin:12px 0;\">"
            f"<thead><tr style=\"background:#1C2C4A;color:#FFFFFF;\">"
            f"<th style=\"padding:6px 12px;text-align:left;\">Property</th>"
            f"<th style=\"padding:6px 12px;text-align:left;\">Last reported</th>"
            f"<th style=\"padding:6px 12px;text-align:right;\">Days behind</th>"
            f"<th style=\"padding:6px 12px;text-align:right;\">Last occ %</th>"
            f"</tr></thead><tbody>{rows_html}</tbody></table>"
            f"<p>The daily export still includes {'this property' if n == 1 else 'these'} "
            f"using {'its' if n == 1 else 'their'} most recent snapshot, so the CSV isn't missing "
            f"{'it' if n == 1 else 'them'} — but the underlying feed needs a look if the stall persists.</p>"
            f"<p style=\"color:#94A3B8;font-size:12px;\">Automated daily check · check_occupancy_feed_lag</p></div>"
        )

        if dry:
            self.stdout.write(self.style.WARNING("[dry-run] Would send:"))
            self.stdout.write(f"  -> {CHARLOTTE}: {subject}")
            self.stdout.write("[dry-run] Marker not advanced.")
            return

        ok = graph_api.send_mail(CHARLOTTE, [CHARLOTTE], subject, body)
        if not ok:
            self.stderr.write(self.style.ERROR("send_mail failed — marker not advanced; will retry next run."))
            return
        _write_marker({
            'codes': codes,
            'portfolio_latest': portfolio_latest.isoformat(),
            'alerted_at': datetime.now(timezone.utc).astimezone().isoformat(timespec='seconds'),
        })
        self.stdout.write(self.style.SUCCESS(f"Alerted {CHARLOTTE} about {n} lagging feed(s). Marker advanced."))
