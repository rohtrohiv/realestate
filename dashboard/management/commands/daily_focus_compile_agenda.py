"""Management command: daily_focus_compile_agenda.

Compiles today's Daily Focus Meeting agenda into the DB so the admin preview is
fresh. It does NOT email anyone and does NOT patch the Outlook body — the
agenda is delivered once, at the END of the intake window (the submission
cutoff, ~5 min before the meeting), by daily_focus_finalize.

Run manually: python manage.py daily_focus_compile_agenda
"""
from datetime import date

from django.core.management.base import BaseCommand
from django.utils import timezone

from dashboard.models import DailyFocusMeeting
from dashboard import daily_focus


class Command(BaseCommand):
    help = "Compile today's Daily Focus agenda into the DB preview (no email, no Outlook patch)."

    def handle(self, *args, **opts):
        m = DailyFocusMeeting.objects.filter(meeting_date=date.today()).first()
        if not m:
            self.stdout.write('no meeting today, skipped')
            return
        m.agenda_html = daily_focus.compile_agenda(m)
        m.agenda_compiled_at = timezone.now()
        m.save(update_fields=['agenda_html', 'agenda_compiled_at'])
        self.stdout.write(self.style.SUCCESS('compiled preview (no send)'))
