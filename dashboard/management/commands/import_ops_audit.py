"""
Management command: import_ops_audit

Reads all monthly sheets from an OPS Property Audit XLSM file and upserts
records into the OpsPropertyAudit table.  Safe to run repeatedly – existing
rows are updated, new rows are inserted.

Usage
-----
    python manage.py import_ops_audit
    python manage.py import_ops_audit --file "Z:/Charlotte/OPS/OPS Property Audit Q1_2026.xlsm"
    python manage.py import_ops_audit --dir  "Z:/Charlotte/OPS/"   # import all *.xlsm in folder
"""

import re
import glob
import os
from datetime import datetime

from django.core.management.base import BaseCommand, CommandError
from django.db import transaction

try:
    import openpyxl
except ImportError:
    openpyxl = None

from dashboard.models import OpsPropertyAudit

# Months that indicate a monthly data sheet
MONTH_RE = re.compile(
    r'^(January|February|March|April|May|June|July|August|September|October|November|December)\s+\d{4}$',
    re.IGNORECASE,
)

# Column header → model field mapping (normalised lowercase strip)
COL_MAP = {
    'property name':                                                'property_name',
    'yyyy-mm':                                                      'period',
    'online invoice % (goal is 90%+)':                             'online_invoice_pct',
    'paper invoice %     (goal is 10% or less)':                   'paper_invoice_pct',
    'rog approval cycle time avg                                     (goal is 2 days or less)': 'rog_approval_cycle_time_avg',
    '% of orders created after the invoice date (goal is 5% or less)': 'orders_after_invoice_pct',
    '# orders older than 30 days                                (goal is 0)': 'orders_older_30_days',
}

# Partial matches for columns that vary between months (invoice count column changes date range)
PARTIAL_MAP = [
    ('# of invoices approved',          'invoices_on_order_count'),
    ('# of orders created after',       'orders_after_invoice_count'),
]


def _normalise(s):
    return str(s).strip().lower() if s else ''


def _map_col(header):
    norm = _normalise(header)
    if norm in COL_MAP:
        return COL_MAP[norm]
    for partial, field in PARTIAL_MAP:
        if partial in norm:
            return field
    return None


def _parse_period(value):
    """Return a date object for the first of the month represented by value."""
    if isinstance(value, datetime):
        return value.date().replace(day=1)
    if isinstance(value, str):
        value = value.strip()
        for fmt in ('%Y-%m', '%Y-%m-%d', '%B %Y'):
            try:
                return datetime.strptime(value, fmt).date().replace(day=1)
            except ValueError:
                pass
    return None


def _import_sheet(ws, verbose=False):
    """Parse one monthly sheet and return list of dicts ready for upsert."""
    rows_iter = ws.iter_rows(values_only=True)

    # Find header row
    headers = None
    data_rows = []
    for row in rows_iter:
        if any(c is not None for c in row):
            if headers is None:
                headers = [_map_col(c) for c in row]
            else:
                data_rows.append(row)

    if not headers:
        return []

    records = []
    for row in data_rows:
        if not any(c is not None for c in row):
            continue
        rec = {}
        for idx, field in enumerate(headers):
            if field and idx < len(row):
                rec[field] = row[idx]

        pname = str(rec.get('property_name') or '').strip()
        period = _parse_period(rec.get('period'))

        if not pname or not period:
            continue

        records.append({
            'property_name':               pname,
            'period':                      period,
            'online_invoice_pct':          _safe_float(rec.get('online_invoice_pct')),
            'paper_invoice_pct':           _safe_float(rec.get('paper_invoice_pct')),
            'rog_approval_cycle_time_avg': _safe_float(rec.get('rog_approval_cycle_time_avg')),
            'invoices_on_order_count':     _safe_int(rec.get('invoices_on_order_count')),
            'orders_after_invoice_count':  _safe_int(rec.get('orders_after_invoice_count')),
            'orders_after_invoice_pct':    _safe_float(rec.get('orders_after_invoice_pct')),
            'orders_older_30_days':        _safe_int(rec.get('orders_older_30_days')),
        })
    return records


def _safe_float(v):
    try:
        return float(v) if v is not None else None
    except (TypeError, ValueError):
        return None


def _safe_int(v):
    try:
        return int(v) if v is not None else None
    except (TypeError, ValueError):
        return None


def _upsert_records(records, stdout=None):
    created = updated = 0
    with transaction.atomic():
        for rec in records:
            obj, was_created = OpsPropertyAudit.objects.update_or_create(
                property_name=rec['property_name'],
                period=rec['period'],
                defaults={k: v for k, v in rec.items() if k not in ('property_name', 'period')},
            )
            if was_created:
                created += 1
            else:
                updated += 1
    return created, updated


class Command(BaseCommand):
    help = 'Import OPS Property Audit data from XLSM file(s) into OpsPropertyAudit table.'

    def add_arguments(self, parser):
        parser.add_argument(
            '--file', default=None,
            help='Path to a specific XLSM file to import.',
        )
        parser.add_argument(
            '--dir', default='Z:/Charlotte/OPS/',
            help='Directory to scan for *.xlsm files (default: Z:/Charlotte/OPS/).',
        )

    def handle(self, *args, **options):
        if openpyxl is None:
            raise CommandError('openpyxl is required. Run: pip install openpyxl')

        files = []
        if options['file']:
            files = [options['file']]
        else:
            pattern = os.path.join(options['dir'], '*.xlsm')
            files = glob.glob(pattern)
            if not files:
                # Also try xlsx
                pattern2 = os.path.join(options['dir'], '*.xlsx')
                files = glob.glob(pattern2)

        if not files:
            raise CommandError(f"No XLSM/XLSX files found. Use --file or --dir.")

        total_created = total_updated = 0

        for fpath in files:
            self.stdout.write(f'Reading: {fpath}')
            try:
                wb = openpyxl.load_workbook(fpath, keep_vba=True, data_only=True)
            except Exception as e:
                self.stdout.write(self.style.WARNING(f'  Skipping (could not open): {e}'))
                continue

            for sname in wb.sheetnames:
                if not MONTH_RE.match(sname.strip()):
                    continue
                ws = wb[sname]
                if ws.max_row < 2:
                    continue

                records = _import_sheet(ws)
                if not records:
                    self.stdout.write(f'  Sheet "{sname}": no data rows – skipped')
                    continue

                c, u = _upsert_records(records)
                total_created += c
                total_updated += u
                self.stdout.write(
                    f'  Sheet "{sname}": {len(records)} rows -> '
                    f'{c} created, {u} updated'
                )

        self.stdout.write(self.style.SUCCESS(
            f'\nDone. Total: {total_created} created, {total_updated} updated.'
        ))
