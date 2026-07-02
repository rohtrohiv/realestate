"""Pull the weekly System Information Report from email and load it.

RealPage (Jess Northcutt) emails the System Information Report every Monday from
``Jess.Northcutt@RealPage.com`` (To Quinton, Cc Theresa) with a single CSV
attachment. This command finds that email in the mailbox, saves the attachment
to the landing path the importer expects, and runs ``import_property_external_ips``
(which TRUNCATE+reloads ``web_ai.property_external_ip``).

It is safe to run on a schedule: a marker file records the last-imported email,
so a fresh report is loaded exactly once. (The underlying import is a full
snapshot replace, so even a duplicate run is harmless — the marker just avoids
redundant work.)

Usage:
    python manage.py import_property_external_ips_from_email [options]

Options:
    --mailbox EMAIL   Mailbox to search (default: theresa.morgan@olympusproperty.com)
    --sender EMAIL    Expected sender (default: Jess.Northcutt@RealPage.com)
    --force           Re-import even if this email was already loaded.
    --dry-run         Fetch + parse, but do not write the database.
"""
from __future__ import annotations

import base64
import json
import os
import urllib.parse
from datetime import datetime, timezone

from django.core.management import call_command
from django.core.management.base import BaseCommand, CommandError

from dashboard import graph_api
from dashboard.site_visit_ip import track_run, get_ip_state_dir

DEFAULT_MAILBOX = 'theresa.morgan@olympusproperty.com'
DEFAULT_SENDER = 'Jess.Northcutt@RealPage.com'
SUBJECT_MATCH = 'system information report'


def _marker_path() -> str:
    """Sidecar marker recording the last email we imported (in the portable
    state dir so it works on the prod app server too)."""
    return os.path.join(get_ip_state_dir(), '.last_imported_email.json')


def _csv_path() -> str:
    return os.path.join(get_ip_state_dir(), 'System Information Report_Olympus.csv')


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
        pass  # marker is best-effort; a missed marker just re-imports next run


class Command(BaseCommand):
    help = "Fetch the latest System Information Report email and load it into web_ai.property_external_ip"

    def add_arguments(self, parser):
        parser.add_argument('--mailbox', default=DEFAULT_MAILBOX)
        parser.add_argument('--sender', default=DEFAULT_SENDER)
        parser.add_argument('--force', action='store_true',
                            help='Re-import even if this email was already loaded.')
        parser.add_argument('--dry-run', action='store_true',
                            help='Fetch + parse; do not write the database.')

    def handle(self, *args, **opts):
        mailbox = opts['mailbox']
        sender = opts['sender'].lower()
        force = opts['force']
        dry = opts['dry_run']

        # Identify the report by SENDER + the CSV ATTACHMENT, not the subject.
        # RealPage sometimes varies the subject line (e.g. this arrived as
        # "Olympus - Site Detail Report" on 2026-06-29 instead of "System
        # Information Report"), which used to make us miss the email entirely and
        # falsely chase Jess. The attachment is reliably named
        # "System Information Report*.csv", so we match on that instead.
        # NOTE: this runs on a frequent poll, so it must stay cheap — we inspect
        # attachment METADATA only ($select, no contentBytes) and dedup BEFORE
        # downloading the ~445 KB payload. Bytes are pulled only for a new email.
        quoted = urllib.parse.quote(mailbox)
        candidates = graph_api.search_user_emails(mailbox, 'System Information Report', count=25)
        # From Jess (the sender), newest first. "Re:" replies carry the report as
        # a forwarded .eml, not a .csv, so the .csv check below skips them.
        candidates = [m for m in candidates if m.get('from', '').lower() == sender]
        candidates.sort(key=lambda m: m.get('received', ''), reverse=True)
        if not candidates:
            raise CommandError(
                f"No email from {opts['sender']} found in {mailbox} "
                f"(searched for 'System Information Report')."
            )

        # Pick the most recent message from the sender that carries the report
        # CSV. Prefer a .csv named like the report; fall back to any .csv.
        msg = None
        att_id = att_name = None
        att_size = '?'
        for m in candidates:
            atts = graph_api._graph(
                f"/users/{quoted}/messages/{m['id']}/attachments",
                {'$select': 'id,name,size,contentType'},
            ).get('value', [])
            csvs = [a for a in atts if (a.get('name') or '').lower().endswith('.csv')]
            named = [a for a in csvs if SUBJECT_MATCH in (a.get('name') or '').lower()]
            pick = (named or csvs)
            if pick:
                a = pick[0]
                msg, att_id, att_name, att_size = m, a['id'], a['name'], a.get('size', '?')
                break

        if msg is None:
            raise CommandError(
                "Found matching email(s) but none with a .csv attachment. "
                "Check the latest report email manually."
            )

        self.stdout.write(
            f"Latest report email: {msg['received']} from {msg['from']} "
            f"| attachment: {att_name} ({att_size} bytes)"
        )

        marker = _read_marker()
        if not force and marker.get('message_id') == msg['id']:
            self.stdout.write(self.style.WARNING(
                f"Already imported this email (received {marker.get('received')}, "
                f"loaded {marker.get('imported_at')}). Use --force to reload. Skipping."
            ))
            return

        # New report — now (and only now) pull the attachment bytes.
        att = graph_api._graph(f"/users/{quoted}/messages/{msg['id']}/attachments/{att_id}")
        data = base64.b64decode(att['contentBytes'])
        csv_path = _csv_path()
        with open(csv_path, 'wb') as f:
            f.write(data)
        self.stdout.write(f"Saved {len(data)} bytes -> {csv_path}")

        with track_run('import_property_external_ips_from_email') as run:
            import_opts = {'file': csv_path}
            if dry:
                import_opts['dry_run'] = True
            call_command('import_property_external_ips', **import_opts)
            run['rows'] = None  # the inner import command logs its own row count

        if dry:
            self.stdout.write(self.style.WARNING("[dry-run] DB not written; marker not advanced."))
            return

        _write_marker({
            'message_id': msg['id'],
            'subject': msg['subject'],
            'from': msg['from'],
            'received': msg['received'],
            'attachment': att_name,
            'imported_at': datetime.now(timezone.utc).astimezone().isoformat(timespec='seconds'),
        })
        self.stdout.write(self.style.SUCCESS("Done — report fetched, loaded, and marker advanced."))
