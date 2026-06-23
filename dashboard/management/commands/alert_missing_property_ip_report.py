"""Weekly safety net: alert if RealPage's System Information Report didn't arrive.

RealPage (Jess Northcutt) emails the report — the property external-IP feed for
site-visit detection — every Monday. `import_property_external_ips_from_email`
loads it automatically and stamps a marker. If, by the threshold weekday
(Tuesday by default), no report *received in the current week* has loaded, this:

  * emails Theresa a heads-up, AND
  * emails Jess (Cc Quinton) a follow-up reminder.

Fires at most once per ISO week (a sidecar marker tracks the last alerted week),
so running it daily is safe — it self-gates on weekday, freshness, and the
once-per-week stamp. Rides the workstation in-process tick (daily).

Usage:
    python manage.py alert_missing_property_ip_report [--dry-run] [--force] [--test-missing]
"""
from __future__ import annotations

import json
import os
from datetime import datetime, timezone, date, timedelta

from django.core.management.base import BaseCommand

from dashboard import graph_api
from dashboard.email_signature import send_signed_mail
from dashboard.management.commands.import_property_external_ips import DEFAULT_FILE
from dashboard.management.commands.import_property_external_ips_from_email import _read_marker

THERESA = 'theresa.morgan@olympusproperty.com'
JESS = 'Jess.Northcutt@RealPage.com'
QUINTON = 'quinton.hollis@olympusproperty.com'

# weekday(): Mon=0 .. Sun=6. Don't alert before this weekday (Tue=1), giving
# Jess a one-day grace if she runs a day late.
THRESHOLD_WEEKDAY = 1

ALERT_MARKER = os.path.join(os.path.dirname(DEFAULT_FILE), '.missing_report_alert.json')

DM_SANS = "font-family:'DM Sans','Segoe UI',Arial,sans-serif;color:#1C2C4A;line-height:1.5;"


def _read_alert_marker() -> dict:
    try:
        with open(ALERT_MARKER, encoding='utf-8') as f:
            return json.load(f)
    except (OSError, ValueError):
        return {}


def _write_alert_marker(data: dict) -> None:
    try:
        os.makedirs(os.path.dirname(ALERT_MARKER), exist_ok=True)
        with open(ALERT_MARKER, 'w', encoding='utf-8') as f:
            json.dump(data, f, indent=2)
    except OSError:
        pass


def _report_date_from_marker() -> date | None:
    """Date the last-imported report email was received ('YYYY-MM-DD ...')."""
    raw = (_read_marker().get('received') or '')[:10]
    try:
        return datetime.strptime(raw, '%Y-%m-%d').date()
    except ValueError:
        return None


class Command(BaseCommand):
    help = "Alert (Theresa + follow-up to Jess) if this week's System Information Report has not loaded"

    def add_arguments(self, parser):
        parser.add_argument('--dry-run', action='store_true',
                            help='Decide + preview the emails; send nothing.')
        parser.add_argument('--force', action='store_true',
                            help='Ignore the weekday grace and once-per-week dedup.')
        parser.add_argument('--test-missing', action='store_true',
                            help='(dry-run only) Pretend no report arrived, to preview the alert.')

    def handle(self, *args, **opts):
        dry = opts['dry_run']
        force = opts['force']
        test_missing = opts['test_missing'] and dry

        today = datetime.now(timezone.utc).astimezone().date()
        week_monday = today - timedelta(days=today.weekday())
        iso = today.isocalendar()
        week_key = f"{iso[0]}-W{iso[1]:02d}"

        report_date = _report_date_from_marker()
        fresh = (report_date is not None and report_date >= week_monday) and not test_missing

        self.stdout.write(
            f"today={today} ({today.strftime('%A')}) | week starts {week_monday} | "
            f"last report received {report_date} | fresh_this_week={fresh}"
        )

        if fresh:
            self.stdout.write(self.style.SUCCESS("This week's report is present — no alert."))
            return

        if today.weekday() < THRESHOLD_WEEKDAY and not force:
            self.stdout.write(
                f"Before threshold weekday ({THRESHOLD_WEEKDAY}=Tue) — grace period, no alert yet."
            )
            return

        already = _read_alert_marker().get('week') == week_key
        if already and not force:
            self.stdout.write("Already alerted this week — skipping.")
            return

        # ── Compose ──────────────────────────────────────────────────────────
        # (build day strings without %-d — not supported by Windows strftime)
        checked_str = today.strftime('%A, %B ') + str(today.day)
        monday_str = week_monday.strftime('%B ') + str(week_monday.day)
        theresa_subject = "[Claude] Weekly IP report not received — chasing RealPage"
        theresa_body = (
            f"<div style=\"{DM_SANS}\">"
            f"<p>Heads up — RealPage's weekly <strong>System Information Report</strong> "
            f"(the property public-IP feed for site-visit detection) hasn't arrived or "
            f"loaded yet this week (checked {checked_str}; no report dated on or after "
            f"Monday {monday_str}).</p>"
            f"<p>I've emailed Jess Northcutt a follow-up reminder (Cc Quinton) asking for "
            f"this week's export. It will load automatically within ~15 minutes of arriving — "
            f"no action needed from you unless it's still missing in a day or two.</p>"
            f"<p style=\"color:#94A3B8;font-size:12px;\">Automated weekly check · "
            f"Ticket #1149432 · property_external_ip</p></div>"
        )

        jess_subject = "Following up: weekly System Information Report (Ticket #1149432)"
        jess_body = (
            "<p>Hi Jess,</p>"
            "<p>Just following up on this week's System Information Report — we haven't "
            "received it yet on our end. When you have a moment, could you send over the "
            "latest export? Thank you so much!</p>"
        )

        if dry:
            self.stdout.write(self.style.WARNING("[dry-run] Would send:"))
            self.stdout.write(f"  -> Theresa ({THERESA}): {theresa_subject}")
            self.stdout.write(f"  -> Jess ({JESS}, Cc {QUINTON}): {jess_subject}")
            self.stdout.write("[dry-run] Marker not advanced.")
            return

        # ── Send ─────────────────────────────────────────────────────────────
        graph_api.send_mail(THERESA, [THERESA], theresa_subject, theresa_body)
        send_signed_mail(THERESA, [JESS], jess_subject, jess_body, cc_emails=[QUINTON])
        _write_alert_marker({
            'week': week_key,
            'alerted_at': datetime.now(timezone.utc).astimezone().isoformat(timespec='seconds'),
            'last_report_received': report_date.isoformat() if report_date else None,
        })
        self.stdout.write(self.style.SUCCESS(
            f"Alerted Theresa + emailed Jess for {week_key}. Marker advanced."
        ))
