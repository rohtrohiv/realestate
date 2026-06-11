"""Migration: add carried_over_at to DailyFocusMeeting.

Tracks whether a meeting's saved entries have been forwarded to the next
non-cancelled occurrence by _carry_over_from_cancelled(). Prevents
double-carrying the same source row.
"""
from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ('dashboard', '0058_daily_focus_phase3'),
    ]

    operations = [
        migrations.RunSQL(
            'SET ROLE web_ai_schema_admins;',
            reverse_sql='RESET ROLE;',
        ),
        migrations.AddField(
            model_name='dailyfocusmeeting',
            name='carried_over_at',
            field=models.DateTimeField(blank=True, null=True),
        ),
        migrations.RunSQL(
            'RESET ROLE;',
            reverse_sql='SET ROLE web_ai_schema_admins;',
        ),
    ]
