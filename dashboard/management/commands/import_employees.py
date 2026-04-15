"""
Import employee data from Z:\\BI_Employees\\EmployeeListing.csv into OllyEmployee table.

Usage:
    python manage.py import_employees                    # uses default path
    python manage.py import_employees "path/to/file.csv" # custom path
    python manage.py import_employees --active-only      # only import active employees
"""
import csv
from datetime import datetime
from django.core.management.base import BaseCommand
from dashboard.models import OllyEmployee


DEFAULT_PATH = r'Z:\BI_Employees\EmployeeListing.csv'


def _parse_date(val):
    """Parse date string like '2010-04-07 00:00:00' to date or None."""
    if not val or not val.strip():
        return None
    try:
        return datetime.strptime(val.strip()[:10], '%Y-%m-%d').date()
    except (ValueError, TypeError):
        return None


def _parse_float(val):
    if not val or not val.strip():
        return None
    try:
        return float(val.strip())
    except (ValueError, TypeError):
        return None


class Command(BaseCommand):
    help = 'Import employee directory from CSV into OllyEmployee table'

    def add_arguments(self, parser):
        parser.add_argument('file', nargs='?', default=DEFAULT_PATH, help='Path to CSV file')
        parser.add_argument('--active-only', action='store_true', help='Only import Active employees')
        parser.add_argument('--dry-run', action='store_true', help='Preview without saving')

    def handle(self, *args, **options):
        filepath = options['file']
        active_only = options['active_only']
        dry_run = options['dry_run']

        self.stdout.write(f'Reading: {filepath}')

        with open(filepath, 'r', encoding='utf-8-sig') as f:
            reader = csv.DictReader(f)
            rows = list(reader)

        self.stdout.write(f'Total rows: {len(rows)}')

        if active_only:
            rows = [r for r in rows if (r.get('Employment Status') or '').strip() == 'Active']
            self.stdout.write(f'Active only: {len(rows)}')

        if dry_run:
            for r in rows[:10]:
                self.stdout.write(f"  {r.get('First Name')} {r.get('Last Name')} - {r.get('Job')} at {r.get('Org Level 4')}")
            self.stdout.write(f'... and {len(rows) - 10} more (DRY RUN)')
            return

        created = 0
        updated = 0
        for r in rows:
            emp_num = (r.get('Employee Number') or '').strip()
            if not emp_num:
                continue

            defaults = {
                'first_name': (r.get('First Name') or '').strip(),
                'last_name': (r.get('Last Name') or '').strip(),
                'preferred_name': (r.get('Preferred First Name') or '').strip(),
                'email': (r.get('Employee Email') or '').strip(),
                'job_title': (r.get('Job') or '').strip(),
                'employment_status': (r.get('Employment Status') or '').strip(),
                'supervisor_name': (r.get('Supervisor Name (First MI Last Suffix)') or '').strip(),
                'property_code': (r.get('Org Level 4 Code') or '').strip(),
                'property_name': (r.get('Org Level 4') or '').strip(),
                'hire_date': _parse_date(r.get('Last Hire Date')),
                'original_hire_date': _parse_date(r.get('Original Hire')),
                'termination_date': _parse_date(r.get('Termination Date')),
                'tenure_years': _parse_float(r.get('Last Hire Years')),
                'birth_date': _parse_date(r.get('Birth Date')),
            }

            _, is_new = OllyEmployee.objects.update_or_create(
                employee_number=emp_num, defaults=defaults
            )
            if is_new:
                created += 1
            else:
                updated += 1

        self.stdout.write(self.style.SUCCESS(
            f'Done! Created: {created}, Updated: {updated}, Total: {OllyEmployee.objects.count()}'
        ))
