"""Migration: Daily Focus Phase 2.

Adds:
  - DailyFocusSubmission.auto_submitted_at, .version
  - DailyFocusAttachment model
  - responses JSON schema migration: dict[topic, dict] -> dict[topic, list[entry]]
    with each entry getting an entry_id uuid hex

Notes:
  - DailyFocusMeeting.is_cancelled already exists from migration 0051
    (v1 shipped with it). Not re-added here.
  - All DDL wrapped in SET ROLE web_ai_schema_admins / RESET ROLE per memory
    rule feedback_db_create_table_role.
"""

import uuid

import django.db.models.deletion
from django.db import migrations, models


_RESERVED_TOP_LEVEL_KEYS = {'__priority__'}


def forward_data_migration(apps, schema_editor):
    """Walk every DailyFocusSubmission and convert each responses[topic] from
    dict (v1) to [dict] (v2). Adds entry_id to each entry. Idempotent: if a
    topic value is already a list, leaves it alone."""
    Submission = apps.get_model('dashboard', 'DailyFocusSubmission')
    for sub in Submission.objects.all():
        responses = sub.responses or {}
        if not isinstance(responses, dict):
            continue
        changed = False
        new_responses = {}
        for key, val in responses.items():
            if key in _RESERVED_TOP_LEVEL_KEYS:
                # Reserved keys pass through unchanged
                new_responses[key] = val
                continue
            if isinstance(val, list):
                # Already v2 schema; ensure every entry has an entry_id
                new_list = []
                for entry in val:
                    if isinstance(entry, dict):
                        if not entry.get('entry_id'):
                            entry = {**entry, 'entry_id': uuid.uuid4().hex}
                            changed = True
                        new_list.append(entry)
                    else:
                        new_list.append({'_text': str(entry), 'entry_id': uuid.uuid4().hex})
                        changed = True
                new_responses[key] = new_list
            elif isinstance(val, dict):
                new_responses[key] = [{**val, 'entry_id': uuid.uuid4().hex}]
                changed = True
            elif isinstance(val, str):
                new_responses[key] = [{'_text': val, 'entry_id': uuid.uuid4().hex}]
                changed = True
            else:
                new_responses[key] = []
                changed = True
        if changed:
            sub.responses = new_responses
            sub.save(update_fields=['responses'])


def reverse_data_migration(apps, schema_editor):
    """Flatten each responses[topic] from [entry, ...] back to entry (the first
    one). Entries 2..N are dropped — documented data loss in the rollback plan."""
    Submission = apps.get_model('dashboard', 'DailyFocusSubmission')
    for sub in Submission.objects.all():
        responses = sub.responses or {}
        if not isinstance(responses, dict):
            continue
        new_responses = {}
        for key, val in responses.items():
            if key in _RESERVED_TOP_LEVEL_KEYS:
                new_responses[key] = val
                continue
            if isinstance(val, list) and val:
                first = val[0]
                if isinstance(first, dict):
                    flat = {k: v for k, v in first.items() if k != 'entry_id'}
                    if list(flat.keys()) == ['_text']:
                        new_responses[key] = flat['_text']
                    else:
                        new_responses[key] = flat
                else:
                    new_responses[key] = str(first)
            else:
                new_responses[key] = {}
        sub.responses = new_responses
        sub.save(update_fields=['responses'])


class Migration(migrations.Migration):

    dependencies = [
        ('dashboard', '0056_merge_0055_renewal_workbook_row_0055_merge_daily_focus'),
    ]

    operations = [
        # Switch to web_ai_schema_admins so DDL on web_ai schema succeeds.
        migrations.RunSQL(
            sql="SET ROLE web_ai_schema_admins;",
            reverse_sql="RESET ROLE;",
        ),
        migrations.AddField(
            model_name='dailyfocussubmission',
            name='auto_submitted_at',
            field=models.DateTimeField(blank=True, null=True),
        ),
        migrations.AddField(
            model_name='dailyfocussubmission',
            name='version',
            field=models.IntegerField(default=0),
        ),
        migrations.CreateModel(
            name='DailyFocusAttachment',
            fields=[
                ('id', models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name='ID')),
                ('submission', models.ForeignKey(
                    on_delete=django.db.models.deletion.CASCADE,
                    related_name='attachments',
                    to='dashboard.dailyfocussubmission',
                )),
                ('entry_id', models.CharField(db_index=True, max_length=32)),
                ('topic_key', models.CharField(max_length=32)),
                ('filename', models.CharField(max_length=255)),
                ('content_type', models.CharField(max_length=64)),
                ('size_bytes', models.IntegerField()),
                ('storage_path', models.CharField(max_length=512)),
                ('uploaded_at', models.DateTimeField(auto_now_add=True)),
            ],
            options={
                'db_table': '"web_ai"."daily_focus_attachment"',
            },
        ),
        migrations.RunPython(forward_data_migration, reverse_data_migration),
        migrations.RunSQL(
            sql='''
            GRANT SELECT, INSERT, UPDATE, DELETE ON web_ai.daily_focus_attachment TO developers;
            GRANT USAGE, SELECT ON web_ai.daily_focus_attachment_id_seq TO developers;
            ''',
            reverse_sql='''
            REVOKE SELECT, INSERT, UPDATE, DELETE ON web_ai.daily_focus_attachment FROM developers;
            REVOKE USAGE, SELECT ON web_ai.daily_focus_attachment_id_seq FROM developers;
            ''',
        ),
        migrations.RunSQL(
            sql="RESET ROLE;",
            reverse_sql="SET ROLE web_ai_schema_admins;",
        ),
    ]
