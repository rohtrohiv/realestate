"""Dispatch Olly Teams reminders whose send_at has passed.

Scheduled via cron on the Django server (every ~15 min). Sweeps rows in
``web_ai.olly_reminder`` where ``status='pending'`` and ``send_at <= now()``,
sends via ``dashboard.teams_bot.send_proactive_message``, and records the
outcome on the row.
"""

from django.core.management.base import BaseCommand
from django.utils import timezone

from dashboard.models import OllyReminder
from dashboard.teams_bot import send_proactive_message


class Command(BaseCommand):
    help = 'Send any Olly Teams reminders whose send_at has passed.'

    def handle(self, *args, **opts):
        now = timezone.now()
        due = OllyReminder.objects.filter(status='pending', send_at__lte=now)
        processed = 0
        sent = 0
        failed = 0
        for r in due:
            try:
                ok = send_proactive_message(user_email=r.user_email, html=r.html_body)
                if ok:
                    r.status = 'sent'
                    r.sent_at = timezone.now()
                    r.error = None
                    sent += 1
                else:
                    r.status = 'failed'
                    r.error = 'send_proactive_message returned False'
                    failed += 1
                r.save(update_fields=['status', 'sent_at', 'error'])
            except Exception as e:
                r.status = 'failed'
                r.error = str(e)[:2000]
                r.save(update_fields=['status', 'error'])
                failed += 1
            processed += 1
        self.stdout.write(
            f'[{now.isoformat()}] reminders processed={processed} sent={sent} failed={failed}'
        )
