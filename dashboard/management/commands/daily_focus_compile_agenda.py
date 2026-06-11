"""Management command: daily_focus_compile_agenda.

Compiles today's Daily Focus Meeting agenda and PATCHes it into
the Outlook event body.
Run manually: python manage.py daily_focus_compile_agenda
"""
from datetime import date

from django.core.management.base import BaseCommand

from dashboard.models import DailyFocusMeeting
from dashboard import daily_focus


class Command(BaseCommand):
    help = "Compile today's Daily Focus agenda and PATCH it into the Outlook meeting body."

    def handle(self, *args, **opts):
        m = DailyFocusMeeting.objects.filter(meeting_date=date.today()).first()
        if not m:
            self.stdout.write('no meeting today, skipped')
            return
        ok = daily_focus.compile_and_patch_meeting(m)
        if ok:
            self.stdout.write(self.style.SUCCESS('patched=True'))
        else:
            self.stdout.write(self.style.ERROR(f'patched=False  last_error={m.last_error!r}'))
