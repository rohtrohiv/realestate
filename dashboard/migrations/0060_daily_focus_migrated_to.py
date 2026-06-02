"""Migration: Add DailyFocusSubmission.migrated_to + migrated_at.

Adds the rebind back-pointer + audit timestamp.  Both fields are nullable and
additive, so the migration is fully reversible without data loss.

Pattern follows 0051_daily_focus.py:
  - SET ROLE web_ai_schema_admins for DDL.
  - GRANT happens at the column level via the existing table grant (no new
    table created, so no additional GRANT block needed).
  - RESET ROLE at the end.
"""

import django.db.models.deletion
from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ('dashboard', '0059_daily_focus_carry_over'),
    ]

    operations = [
        # Switch to web_ai_schema_admins so DDL on web_ai schema succeeds.
        migrations.RunSQL(
            sql="SET ROLE web_ai_schema_admins;",
            reverse_sql="RESET ROLE;",
        ),
        migrations.AddField(
            model_name='dailyfocussubmission',
            name='migrated_to',
            field=models.ForeignKey(
                blank=True,
                null=True,
                on_delete=django.db.models.deletion.SET_NULL,
                related_name='migrated_from',
                to='dashboard.dailyfocussubmission',
            ),
        ),
        migrations.AddField(
            model_name='dailyfocussubmission',
            name='migrated_at',
            field=models.DateTimeField(blank=True, null=True),
        ),
        migrations.RunSQL(
            sql="RESET ROLE;",
            reverse_sql="SET ROLE web_ai_schema_admins;",
        ),
    ]
