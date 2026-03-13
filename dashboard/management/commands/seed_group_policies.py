"""
Management command: seed_group_policies
Usage: python manage.py seed_group_policies [--reset]

Seeds default GroupAccessPolicy rows for the four SP groups.
Safe to re-run; existing rows are updated (not duplicated).
Pass --reset to delete all existing policies before seeding.

Page definitions are imported from dashboard/page_registry.py —
that file is the single source of truth for all managed pages.
"""
from django.core.management.base import BaseCommand
from dashboard.models import GroupAccessPolicy
from dashboard.page_registry import get_all_pages, FULL_ACCESS_GROUPS, DEFAULT_TRUE_GROUPS, ALL_GROUPS


class Command(BaseCommand):
    help = 'Seed default GroupAccessPolicy rows for all SP groups.'

    def add_arguments(self, parser):
        parser.add_argument(
            '--reset',
            action='store_true',
            help='Delete all existing policies before seeding.',
        )

    def handle(self, *args, **options):
        if options['reset']:
            count = GroupAccessPolicy.objects.all().delete()[0]
            self.stdout.write(self.style.WARNING(f'Deleted {count} existing policies.'))

        created = updated = 0
        for page_slug, page_label, page_url_prefix, bm_allowed in get_all_pages():
            for group_name in ALL_GROUPS:
                if group_name in FULL_ACCESS_GROUPS or group_name in DEFAULT_TRUE_GROUPS:
                    is_allowed = True
                else:
                    is_allowed = bm_allowed
                obj, was_created = GroupAccessPolicy.objects.update_or_create(
                    group_name=group_name,
                    page_slug=page_slug,
                    defaults={
                        'page_label': page_label,
                        'page_url_prefix': page_url_prefix,
                        'is_allowed': is_allowed,
                    },
                )
                if was_created:
                    created += 1
                else:
                    updated += 1

        self.stdout.write(
            self.style.SUCCESS(
                f'Done — {created} created, {updated} updated across {len(ALL_GROUPS)} groups.'
            )
        )
