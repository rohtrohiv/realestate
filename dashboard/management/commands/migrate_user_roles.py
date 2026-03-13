"""
Management command: migrate_user_roles

Copies every row from the read-only web_ai.user_roles view into the writable
dashboard_userpropertymapping table, so property assignments can be managed
through the /dev/access/ UI instead of requiring direct DB access.

Usage:
    python manage.py migrate_user_roles            # dry-run (no writes)
    python manage.py migrate_user_roles --commit   # write to DB
    python manage.py migrate_user_roles --commit --overwrite  # re-create all
"""
from django.core.management.base import BaseCommand


class Command(BaseCommand):
    help = 'Migrate web_ai.user_roles (read-only) → UserPropertyMapping (writable).'

    def add_arguments(self, parser):
        parser.add_argument(
            '--commit',
            action='store_true',
            help='Actually write records (default is dry-run).',
        )
        parser.add_argument(
            '--overwrite',
            action='store_true',
            help='Delete existing UserPropertyMapping rows before migrating.',
        )

    def handle(self, *args, **options):
        from dashboard.models import UserRoles, UserPropertyMapping

        dry_run = not options['commit']
        overwrite = options['overwrite']

        if dry_run:
            self.stdout.write(self.style.WARNING(
                'DRY-RUN mode — pass --commit to write changes.'
            ))

        source_rows = list(UserRoles.objects.values('email', 'entity_id'))
        self.stdout.write(f'Found {len(source_rows)} rows in web_ai.user_roles.')

        if not source_rows:
            self.stdout.write(self.style.WARNING('Nothing to migrate.'))
            return

        if overwrite and not dry_run:
            deleted, _ = UserPropertyMapping.objects.all().delete()
            self.stdout.write(self.style.WARNING(
                f'Deleted {deleted} existing UserPropertyMapping rows (--overwrite).'
            ))

        created_count = 0
        skipped_count = 0

        for row in source_rows:
            email = (row.get('email') or '').strip().lower()
            entity_id = row.get('entity_id')
            if not email or entity_id is None:
                skipped_count += 1
                continue

            if dry_run:
                exists = UserPropertyMapping.objects.filter(
                    email__iexact=email, entity_id=entity_id
                ).exists()
                if exists:
                    skipped_count += 1
                else:
                    created_count += 1
            else:
                _, created = UserPropertyMapping.objects.get_or_create(
                    email=email,
                    entity_id=entity_id,
                    defaults={'property_name': ''},
                )
                if created:
                    created_count += 1
                else:
                    skipped_count += 1

        verb = 'Would create' if dry_run else 'Created'
        self.stdout.write(self.style.SUCCESS(
            f'{verb} {created_count} UserPropertyMapping records, '
            f'{skipped_count} already existed / skipped.'
        ))
        if dry_run:
            self.stdout.write(
                'Re-run with --commit to apply. Add --overwrite to replace all.'
            )
