"""Migration: Add DailyFocusMeeting and DailyFocusSubmission models."""

import django.db.models.deletion
from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ('dashboard', '0050_sitevisitunmatched_ignored'),
    ]

    operations = [
        # Switch to web_ai_schema_admins so DDL on web_ai schema succeeds.
        migrations.RunSQL(
            sql="SET ROLE web_ai_schema_admins;",
            reverse_sql="RESET ROLE;",
        ),
        migrations.CreateModel(
            name='DailyFocusMeeting',
            fields=[
                ('id', models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name='ID')),
                ('event_id', models.CharField(db_index=True, max_length=512, unique=True)),
                ('organizer_email', models.CharField(max_length=255)),
                ('meeting_date', models.DateField(db_index=True)),
                ('start_dt', models.DateTimeField()),
                ('end_dt', models.DateTimeField()),
                ('subject', models.CharField(max_length=255)),
                ('is_cancelled', models.BooleanField(default=False)),
                ('original_body_html', models.TextField(blank=True, default='')),
                ('intake_sent_at', models.DateTimeField(blank=True, null=True)),
                ('agenda_compiled_at', models.DateTimeField(blank=True, null=True)),
                ('agenda_html', models.TextField(blank=True, default='')),
                ('agenda_patched_at', models.DateTimeField(blank=True, null=True)),
                ('last_error', models.TextField(blank=True, default='')),
                ('created_at', models.DateTimeField(auto_now_add=True)),
                ('updated_at', models.DateTimeField(auto_now=True)),
            ],
            options={
                'db_table': '"web_ai"."daily_focus_meeting"',
            },
        ),
        migrations.CreateModel(
            name='DailyFocusSubmission',
            fields=[
                ('id', models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name='ID')),
                ('meeting', models.ForeignKey(
                    on_delete=django.db.models.deletion.CASCADE,
                    related_name='submissions',
                    to='dashboard.dailyfocusmeeting',
                )),
                ('attendee_email', models.CharField(max_length=255)),
                ('attendee_name', models.CharField(blank=True, max_length=255)),
                ('attendee_role', models.CharField(
                    choices=[('organizer', 'organizer'), ('required', 'required'), ('optional', 'optional')],
                    max_length=20,
                )),
                ('token', models.CharField(db_index=True, max_length=64, unique=True)),
                ('submitted_at', models.DateTimeField(blank=True, null=True)),
                ('email_opened_at', models.DateTimeField(blank=True, null=True)),
                ('selected_topics', models.JSONField(default=list)),
                ('responses', models.JSONField(default=dict)),
                ('priority_level', models.CharField(blank=True, max_length=20)),
                ('additional_notes', models.TextField(blank=True, default='')),
            ],
            options={
                'db_table': '"web_ai"."daily_focus_submission"',
            },
        ),
        migrations.AddIndex(
            model_name='dailyfocusmeeting',
            index=models.Index(fields=['meeting_date'], name='daily_focus_meeting_08060b_idx'),
        ),
        migrations.AddIndex(
            model_name='dailyfocusmeeting',
            index=models.Index(fields=['organizer_email', 'meeting_date'], name='daily_focus_organiz_9f9d7d_idx'),
        ),
        migrations.AlterUniqueTogether(
            name='dailyfocussubmission',
            unique_together={('meeting', 'attendee_email')},
        ),
        migrations.RunSQL(
            sql="""
            GRANT SELECT, INSERT, UPDATE ON
              web_ai.daily_focus_meeting,
              web_ai.daily_focus_submission
            TO developers;

            GRANT USAGE, SELECT ON
              web_ai.daily_focus_meeting_id_seq,
              web_ai.daily_focus_submission_id_seq
            TO developers;
            """,
            reverse_sql="""
            REVOKE SELECT, INSERT, UPDATE ON
              web_ai.daily_focus_meeting,
              web_ai.daily_focus_submission
            FROM developers;
            """,
        ),
        migrations.RunSQL(
            sql="RESET ROLE;",
            reverse_sql="SET ROLE web_ai_schema_admins;",
        ),
    ]
