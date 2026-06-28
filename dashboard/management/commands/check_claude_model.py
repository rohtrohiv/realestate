"""Canary: verify the configured Claude model still answers, alert Theresa if not.

Background: every AI feature in the app (Olly chat, voice greeting, image
analysis, web-search assistant, and the critical-incident email summaries) calls
Claude using the single model id in ``settings.ANTHROPIC_MODEL``. Anthropic
retires dated model versions on a published schedule. When that happens the call
starts returning a 404, and because the AI call sites swallow errors and fall
back to plain text, the breakage is silent — a feature just quietly stops
producing AI output (this is exactly how ``claude-sonnet-4-20250514`` went dead
unnoticed in June 2026).

This command makes one tiny live call to the configured model. If it fails, it
emails Theresa a heads-up so the model id can be bumped in settings (or the
``ANTHROPIC_MODEL`` env var) — turning a weeks-long silent failure into a
same-day alert. It self-gates to at most one alert per day, so running it daily
is safe. It must run on a host that has the project + the ANTHROPIC_API_KEY
(prod-server cron or the workstation tick), NOT the Z:\\app scheduler host.

Usage:
    python manage.py check_claude_model [--dry-run] [--force] [--simulate-failure]
"""
from __future__ import annotations

import json
import os
from datetime import datetime, timezone, date

from django.conf import settings
from django.core.management.base import BaseCommand

from dashboard import graph_api

THERESA = 'theresa.morgan@olympusproperty.com'
DM_SANS = "font-family:'DM Sans','Segoe UI',Arial,sans-serif;color:#1C2C4A;line-height:1.5;"


def _marker_path() -> str:
    return os.path.join(str(settings.BASE_DIR), '.claude_model_canary.json')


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
    help = "Ping settings.ANTHROPIC_MODEL; email Theresa if it no longer responds."

    def add_arguments(self, parser):
        parser.add_argument('--dry-run', action='store_true',
                            help='Run the check and preview the alert; send no email.')
        parser.add_argument('--force', action='store_true',
                            help='Ignore the once-per-day alert dedup.')
        parser.add_argument('--simulate-failure', action='store_true',
                            help='Pretend the model call failed, to preview the alert path.')

    def handle(self, *args, **opts):
        dry = opts['dry_run']
        force = opts['force']
        model = settings.ANTHROPIC_MODEL
        today = datetime.now(timezone.utc).astimezone().date()

        # ── The live check ───────────────────────────────────────────────────
        ok = False
        err = ''
        if opts['simulate_failure']:
            err = "simulated failure (--simulate-failure)"
        elif not settings.ANTHROPIC_API_KEY:
            err = "ANTHROPIC_API_KEY is not set"
        else:
            try:
                import anthropic
                client = anthropic.Anthropic(api_key=settings.ANTHROPIC_API_KEY)
                resp = client.messages.create(
                    model=model,
                    max_tokens=16,
                    messages=[{'role': 'user', 'content': 'Reply with the single word: OK'}],
                )
                text = next((b.text for b in resp.content if getattr(b, 'type', '') == 'text'), '')
                ok = 'ok' in text.lower()
                if not ok:
                    err = f"unexpected reply: {text!r}"
            except Exception as e:  # noqa: BLE001 - any failure is an alert condition
                err = f"{type(e).__name__}: {e}"

        if ok:
            self.stdout.write(self.style.SUCCESS(f"OK — model '{model}' responded."))
            # Clear any prior failure stamp so the next break re-alerts immediately.
            if _read_marker().get('last_alert_date'):
                _write_marker({'last_ok': today.isoformat()})
            return

        self.stderr.write(self.style.ERROR(f"FAIL — model '{model}': {err}"))

        # ── Once-per-day dedup ───────────────────────────────────────────────
        already = _read_marker().get('last_alert_date') == today.isoformat()
        if already and not force:
            self.stdout.write("Already alerted today — skipping email (use --force to resend).")
            return

        subject = f"[Claude] AI model '{model}' is not responding — action needed"
        body = (
            f"<div style=\"{DM_SANS}\">"
            f"<p>Heads up — the dashboard's AI model <strong>{model}</strong> failed a "
            f"health check just now and is not responding.</p>"
            f"<p>While it's down, every AI feature degrades silently: Olly chat, the voice "
            f"greeting, image analysis, the web-search assistant, and the "
            f"<strong>“Still needed” lines in the critical-incident emails</strong> "
            f"all stop producing AI output (they fall back to plain text with no error).</p>"
            f"<p>Most likely cause: Anthropic retired this model version. The fix is a one-line "
            f"change — update <code>ANTHROPIC_MODEL</code> (in settings or the .env) to the "
            f"current model, then have Claude run <code>/claude-api migrate</code> to confirm "
            f"nothing else needs adjusting.</p>"
            f"<p style=\"color:#94A3B8;font-size:12px;\">Error: {err}<br>"
            f"Automated daily check · check_claude_model</p></div>"
        )

        if dry:
            self.stdout.write(self.style.WARNING("[dry-run] Would email:"))
            self.stdout.write(f"  -> {THERESA}: {subject}")
            self.stdout.write("[dry-run] Marker not advanced.")
            return

        graph_api.send_mail(THERESA, [THERESA], subject, body)
        _write_marker({
            'last_alert_date': today.isoformat(),
            'alerted_at': datetime.now(timezone.utc).astimezone().isoformat(timespec='seconds'),
            'model': model,
            'error': err,
        })
        self.stdout.write(self.style.SUCCESS(f"Alerted {THERESA}. Marker advanced."))
