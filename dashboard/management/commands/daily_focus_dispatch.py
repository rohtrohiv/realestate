"""Management command: daily_focus_dispatch.

Dispatches Daily Focus Meeting intake emails for the NEXT business day's
occurrence (v2 timing inversion — fires from the 10:35 cron after today's
10:00 meeting ends).

Run manually: python manage.py daily_focus_dispatch [--force]
"""
from django.core.management.base import BaseCommand
from dashboard import daily_focus


class Command(BaseCommand):
    help = "Dispatch Daily Focus Meeting intake emails for tomorrow's occurrence."

    def add_arguments(self, parser):
        parser.add_argument(
            '--force',
            action='store_true',
            help='Re-dispatch even if intake_sent_at is already set',
        )

    def handle(self, *args, force=False, **opts):
        meeting = daily_focus.get_or_create_meeting_for_tomorrow()
        if not meeting:
            self.stdout.write('no meeting tomorrow, skipped')
            return
        if meeting.is_cancelled:
            self.stdout.write(
                f'meeting cancelled, skipped (event_id={meeting.event_id[:32]})'
            )
            return
        if meeting.intake_sent_at and not force:
            self.stdout.write(
                f'intake already sent at {meeting.intake_sent_at}, skipped '
                f'(use --force to re-dispatch)'
            )
            return
        result = daily_focus.dispatch_intake_emails(meeting)
        self.stdout.write(self.style.SUCCESS(f'dispatched: {result}'))
