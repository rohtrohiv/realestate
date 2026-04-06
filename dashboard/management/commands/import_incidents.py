"""Import critical incident data from Leonardo Excel report.

Usage:
    python manage.py import_incidents "path/to/report.xlsx"
    python manage.py import_incidents "path/to/report.xlsx" --header-row 8
    python manage.py import_incidents "path/to/report.xlsx" --source leonardo
    python manage.py import_incidents "path/to/report.xlsx" --source master

Sources:
    leonardo - Weekly email attachment (headers row 8, data row 9+, dates as strings)
    master   - The existing master workbook's "Data Import" tab (headers row 1, dates as datetime)
"""
import re
from datetime import datetime, date

from django.core.management.base import BaseCommand
from django.utils import timezone

import openpyxl
from dashboard.models import CriticalIncident


# Column mapping: Excel column index (1-based) -> model field name
COLUMN_MAP = {
    1: 'portfolio',
    2: 'property_name',
    3: 'property_address',
    4: 'incident_datetime',
    5: 'reported_datetime',
    6: 'critical_issue_type',
    7: 'is_critical_user',
    8: 'elevator_desc',
    9: 'plumbing_desc',
    10: 'roof_desc',
    11: 'gates_desc',
    12: 'pool_desc',
    13: 'fire_desc',
    14: 'safety_desc',
    15: 'actions_taken',
    16: 'next_steps_raw',
    17: 'point_of_contact',
    18: 'description',
    19: 'other_services',
    20: 'person_completing',
    21: 'incident_status',
    22: 'parts_arrival',
    23: 'insurance_claim',
    24: 'resolution_details',
    25: 'date_resolved',
}

STATE_RE = re.compile(r',\s*([A-Z]{2}),\s*\d{5}')


def parse_state(address):
    """Extract 2-letter state from address like '9100 San Mateo, ALBUQUERQUE, NM, 87113, USA'."""
    if not address:
        return ''
    m = STATE_RE.search(address)
    return m.group(1) if m else ''


def parse_datetime_str(val):
    """Parse date string from Leonardo format 'MM/DD/YYYY HH:MM:SS' or datetime object."""
    if val is None:
        return None
    if isinstance(val, datetime):
        if timezone.is_naive(val):
            return timezone.make_aware(val)
        return val
    if isinstance(val, date):
        return timezone.make_aware(datetime.combine(val, datetime.min.time()))
    s = str(val).strip()
    if not s or s == ' ':
        return None
    for fmt in ('%m/%d/%Y %H:%M:%S', '%m/%d/%Y', '%Y-%m-%d %H:%M:%S', '%Y-%m-%d'):
        try:
            dt = datetime.strptime(s, fmt)
            return timezone.make_aware(dt)
        except ValueError:
            continue
    return None


def parse_date_str(val):
    """Parse a date-only value (for date_resolved)."""
    if val is None:
        return None
    if isinstance(val, datetime):
        return val.date()
    if isinstance(val, date):
        return val
    s = str(val).strip()
    if not s or s == ' ':
        return None
    for fmt in ('%m/%d/%Y', '%Y-%m-%d', '%m/%d/%Y %H:%M:%S'):
        try:
            return datetime.strptime(s, fmt).date()
        except ValueError:
            continue
    return None


def clean_text(val):
    """Clean cell value to a stripped string."""
    if val is None:
        return ''
    s = str(val).strip()
    return '' if s == ' ' else s


class Command(BaseCommand):
    help = 'Import critical incidents from Leonardo Excel report'

    def add_arguments(self, parser):
        parser.add_argument('file', help='Path to the Excel file')
        parser.add_argument('--source', default='leonardo', choices=['leonardo', 'master'],
                            help='Source format: leonardo (email attachment) or master (Data Import tab)')
        parser.add_argument('--header-row', type=int, default=None,
                            help='Row number with headers (default: 8 for leonardo, 1 for master)')
        parser.add_argument('--sheet', default=None,
                            help='Sheet name to read (default: first sheet for leonardo, "Data Import" for master)')
        parser.add_argument('--dry-run', action='store_true',
                            help='Parse and report without saving to database')

    def handle(self, *args, **options):
        file_path = options['file']
        source = options['source']
        dry_run = options['dry_run']

        # Defaults based on source
        if source == 'leonardo':
            header_row = options['header_row'] or 8
            sheet_name = options['sheet']  # None = first sheet
        else:
            header_row = options['header_row'] or 1
            sheet_name = options['sheet'] or 'Data Import'

        self.stdout.write(f'Loading {file_path} (source={source}, header_row={header_row})...')

        wb = openpyxl.load_workbook(file_path, read_only=True, data_only=True)

        if sheet_name:
            if sheet_name not in wb.sheetnames:
                self.stderr.write(f'Sheet "{sheet_name}" not found. Available: {wb.sheetnames}')
                return
            ws = wb[sheet_name]
        else:
            ws = wb.worksheets[0]

        self.stdout.write(f'Reading sheet: {ws.title}')

        data_start = header_row + 1
        batch_id = date.today().isoformat()

        created = 0
        updated = 0
        skipped = 0
        errors = 0

        rows = list(ws.iter_rows(min_row=data_start, max_col=25, values_only=True))
        total = len(rows)
        self.stdout.write(f'Found {total} data rows')

        for i, row in enumerate(rows):
            if not row or not any(row):
                skipped += 1
                continue

            try:
                fields = {}
                for col_idx, field_name in COLUMN_MAP.items():
                    val = row[col_idx - 1] if col_idx <= len(row) else None

                    if field_name == 'incident_datetime':
                        fields[field_name] = parse_datetime_str(val)
                    elif field_name == 'reported_datetime':
                        fields[field_name] = parse_datetime_str(val)
                    elif field_name == 'date_resolved':
                        fields[field_name] = parse_date_str(val)
                    else:
                        fields[field_name] = clean_text(val)

                # Skip rows with no property or incident date
                if not fields.get('property_name') or not fields.get('incident_datetime'):
                    skipped += 1
                    continue

                # Compute derived fields
                fields['is_resolved'] = fields['date_resolved'] is not None
                fields['state'] = parse_state(fields.get('property_address', ''))
                fields['combined_details'] = '; '.join(filter(None, [
                    fields.get('description', ''),
                    fields.get('other_services', ''),
                    fields.get('resolution_details', ''),
                ]))
                user_crit = fields.get('is_critical_user', '').strip().lower() == 'yes'
                fields['is_critical_final'] = user_crit
                fields['import_batch'] = batch_id

                if dry_run:
                    created += 1
                    continue

                # Upsert: match on property_address + incident_datetime + issue type
                lookup = {
                    'property_address': fields['property_address'],
                    'incident_datetime': fields['incident_datetime'],
                    'critical_issue_type': fields.get('critical_issue_type', ''),
                }
                # Fields to update on match
                update_fields = {k: v for k, v in fields.items()
                                 if k not in ('property_address', 'incident_datetime', 'description')}

                obj, was_created = CriticalIncident.objects.update_or_create(
                    defaults=update_fields,
                    **lookup,
                )
                if was_created:
                    created += 1
                else:
                    updated += 1

            except Exception as e:
                errors += 1
                if errors <= 10:
                    self.stderr.write(f'Row {data_start + i}: {e}')

            if (i + 1) % 500 == 0:
                self.stdout.write(f'  Processed {i + 1}/{total}...')

        wb.close()

        prefix = '[DRY RUN] ' if dry_run else ''
        self.stdout.write(self.style.SUCCESS(
            f'{prefix}Done: {created} created, {updated} updated, {skipped} skipped, {errors} errors'
        ))
