"""Management command: daily_focus_finalize.

Runs every 5 min during 06:00-23:00. For any meeting whose start_dt is within
the next 5 minutes (or has just passed in the last 30 min as a retry window),
stamps auto_submitted_at on every open submission then compiles + PATCHes the
agenda. Idempotent via meeting.agenda_patched_at.

Replaces the v1 daily_focus_compile_agenda command (deleted).
"""
from datetime import timedelta

from django.core.management.base import BaseCommand
from django.utils import timezone as tz

from dashboard.models import DailyFocusMeeting
from dashboard import daily_focus


class Command(BaseCommand):
    help = "Finalize drafts + compile/PATCH agenda for any meeting starting in next 5 min."

    def handle(self, *args, **opts):
        now = tz.now()
        # Selection window: from 5 min before start until 30 min after.
        # The 30-min trailing edge lets a failed compile retry on subsequent ticks
        # even after start_dt has passed; idempotency via agenda_patched_at keeps
        # successful compiles from being redone.
        cutoff_window_start = now + timedelta(
            minutes=-30
        )
        cutoff_window_end = now + timedelta(minutes=5)

        qs = DailyFocusMeeting.objects.filter(
            agenda_patched_at__isnull=True,
            is_cancelled=False,
            start_dt__gte=cutoff_window_start,
            start_dt__lte=cutoff_window_end,
        )
        any_processed = False
        for meeting in qs:
            any_processed = True
            updated = meeting.submissions.filter(auto_submitted_at__isnull=True).update(
                auto_submitted_at=now
            )
            ok = daily_focus.compile_and_patch_meeting(meeting)
            self.stdout.write(
                f'meeting={meeting.id} date={meeting.meeting_date} '
                f'auto_submitted={updated} patched={ok}'
            )
        if not any_processed:
            self.stdout.write('no meetings in finalize window')
