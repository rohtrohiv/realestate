"""Migration: Daily Focus Phase 3.

Promotes priority_level from DailyFocusSubmission down to each entry inside
``responses[topic_key]``, and adds ``entry_state`` ('draft' | 'saved') per entry.
Defensively backfills ``entry_id`` for any entry missing one (phase-2
invariant, belt-and-suspenders).

No DDL — ``responses`` is JSON. ``submission.priority_level`` column
remains on the table for reverse-migration safety; nothing in the
phase-3 code path writes to it.
"""
import uuid

from django.db import migrations


# Priority ranking used both forward (no-op — all entries inherit the same
# submission priority) and reverse (collapse strongest priority back to the
# submission row). Keep in one place to avoid drift.
PRIORITY_RANK = {
    'must_discuss':   3,
    'if_time_allows': 2,
    'fyi_only':       1,
    '':               0,
}


def forward_data_migration(apps, schema_editor):
    """Promote submission.priority_level to entry.priority_level + add entry_state."""
    Submission = apps.get_model('dashboard', 'DailyFocusSubmission')
    for sub in Submission.objects.all():
        responses = sub.responses or {}
        is_finalized = bool(sub.submitted_at or sub.auto_submitted_at)
        new_state = 'saved' if is_finalized else 'draft'
        sub_priority = sub.priority_level or ''
        changed = False

        for topic_key, entries in list(responses.items()):
            # Skip non-list values (reserved keys like __priority__) — bucketizer
            # documentation in DailyFocusSubmission says to leave them alone.
            if not isinstance(entries, list):
                continue

            for entry in entries:
                if not isinstance(entry, dict):
                    continue
                # Defensive: backfill entry_id if phase-2 missed any.
                if not entry.get('entry_id'):
                    entry['entry_id'] = uuid.uuid4().hex
                    changed = True
                if 'priority_level' not in entry:
                    entry['priority_level'] = sub_priority
                    changed = True
                if 'entry_state' not in entry:
                    entry['entry_state'] = new_state
                    changed = True

        if changed:
            sub.responses = responses
            sub.save(update_fields=['responses'])


def reverse_data_migration(apps, schema_editor):
    """Collapse entry priorities back to submission.priority_level (strongest wins)
    and strip entry-level priority/state. Leaves entry_id intact.
    """
    Submission = apps.get_model('dashboard', 'DailyFocusSubmission')
    for sub in Submission.objects.all():
        responses = sub.responses or {}
        strongest = 0
        strongest_label = ''

        for topic_key, entries in list(responses.items()):
            if not isinstance(entries, list):
                continue
            for entry in entries:
                if not isinstance(entry, dict):
                    continue
                label = entry.pop('priority_level', '')
                entry.pop('entry_state', None)
                rank = PRIORITY_RANK.get(label, 0)
                if rank > strongest:
                    strongest = rank
                    strongest_label = label

        if strongest_label:
            sub.priority_level = strongest_label
        sub.responses = responses
        sub.save(update_fields=['responses', 'priority_level'])


class Migration(migrations.Migration):

    dependencies = [
        ('dashboard', '0057_daily_focus_phase2'),
    ]

    operations = [
        migrations.RunSQL(
            'SET ROLE web_ai_schema_admins;',
            reverse_sql='RESET ROLE;',
        ),
        migrations.RunPython(forward_data_migration, reverse_data_migration),
        migrations.RunSQL(
            'RESET ROLE;',
            reverse_sql='SET ROLE web_ai_schema_admins;',
        ),
    ]
