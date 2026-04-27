"""
Management command: import_private_rental_income

Imports Private Portfolio rental income data from two CSV files in
Z:/BI_Reports/Financial Data/:
  - Budget Report:  "0 - Budget Report {year} (Oly.ai).csv"  (budget values)
  - IS Trend:       "NP - Power BI - Income Statement Trend (Oly.ai) - 12 Month Offset.csv"  (actuals)

Usage
-----
    # Default: import current year
    python manage.py import_private_rental_income

    # Custom directory
    python manage.py import_private_rental_income --data-dir "Z:/BI_Reports/Financial Data/"

    # Specific budget year
    python manage.py import_private_rental_income --year 2025
"""

import csv
import os
import re
from datetime import date, datetime

from django.core.management.base import BaseCommand, CommandError
from django.db import transaction

from dashboard.models import PrivateRentalIncomeProperty


DATA_DIR_DEFAULT = 'Z:/BI_Reports/Financial Data/'

# Concession accounts to sum
CONCESSION_ACCOUNTS = {
    '4310', '4330', '4332', '4333', '4335',
}


def _sf(v):
    """Safe float conversion."""
    if v is None:
        return None
    try:
        s = str(v).strip().replace(',', '')
        if not s or s == '-0':
            return 0.0
        return float(s)
    except (TypeError, ValueError):
        return None


def _pct(actual, budget):
    if actual is not None and budget and budget != 0:
        return (actual - budget) / abs(budget) * 100
    return None


def _parse_month_dates(date_row):
    """Parse month-end dates from a header row like ['', '01/31/2026', '02/28/2026', ...].
    Returns list of (col_index, date_as_first_of_month) tuples."""
    months = []
    for i, cell in enumerate(date_row):
        cell = str(cell).strip()
        m = re.match(r'(\d{2})/(\d{2})/(\d{4})$', cell)
        if m:
            month, day, year = int(m.group(1)), int(m.group(2)), int(m.group(3))
            months.append((i, date(year, month, 1)))
    return months


def _parse_csv_blocks(filepath):
    """Parse a multi-property CSV into blocks.
    Returns dict of property_name -> {
        'prop_number': int or None,
        'months': [(col_index, period_date), ...],
        'rows': {label: [val_per_month]}
    }
    """
    with open(filepath, 'r', encoding='utf-8-sig') as f:
        rows = list(csv.reader(f))

    blocks = {}
    current_name = None
    current_number = None
    current_months = []
    current_rows = {}

    for row in rows:
        if not row:
            continue
        label = row[0].strip() if row[0] else ''

        # Detect property header
        prop_m = re.match(r'\s*Property:\s*(?:(\d+)--)?(.+)', label)
        if prop_m:
            # Save previous block
            if current_name and current_months:
                blocks[current_name] = {
                    'prop_number': current_number,
                    'months': current_months,
                    'rows': current_rows,
                }
            current_number = int(prop_m.group(1)) if prop_m.group(1) else None
            current_name = prop_m.group(2).strip()
            current_months = []
            current_rows = {}
            continue

        # Detect date header row
        if current_name and not current_months:
            parsed = _parse_month_dates(row)
            if len(parsed) >= 1:
                current_months = parsed
                continue

        # Data rows
        if current_name and current_months and label:
            # Extract the account prefix or subtotal label
            acct_m = re.match(r'(\d[\d.]*)\s*-\s*', label)
            key = acct_m.group(1) if acct_m else label

            vals = []
            for col_idx, _ in current_months:
                v = _sf(row[col_idx]) if col_idx < len(row) else None
                vals.append(v)
            current_rows[key] = vals

    # Save last block
    if current_name and current_months:
        blocks[current_name] = {
            'prop_number': current_number,
            'months': current_months,
            'rows': current_rows,
        }

    return blocks


def _sum_accounts(block_rows, accounts, month_idx):
    """Sum values from multiple accounts for a given month index."""
    total = None
    for acct in accounts:
        if acct in block_rows:
            v = block_rows[acct][month_idx]
            if v is not None:
                total = (total or 0) + v
    return total


class Command(BaseCommand):
    help = 'Import Private Portfolio rental income from Z:/BI_Reports/Financial Data/'

    def add_arguments(self, parser):
        parser.add_argument(
            '--data-dir', default=DATA_DIR_DEFAULT,
            help='Directory containing the CSV files.',
        )
        parser.add_argument(
            '--year', type=int, default=None,
            help='Budget year to import (default: current year).',
        )

    def handle(self, *args, **options):
        data_dir = options['data_dir']
        year = options['year'] or date.today().year

        # Budget file: try the Budget Reports subfolder, then the data_dir root.
        budget_candidates = [
            os.path.join(data_dir, 'Budget Reports', f'0 - Budget Report {year} (Oly.ai).csv'),
            os.path.join(data_dir, f'0 - Budget Report {year} (Oly.ai).csv'),
        ]
        budget_file = next((p for p in budget_candidates if os.path.isfile(p)), None)

        # Trend file: prefer the newest dated file in Income Statement Trend/,
        # fall back to the un-dated legacy filename.
        import glob
        trend_dir = os.path.join(data_dir, 'Income Statement Trend')
        trend_file = None
        if os.path.isdir(trend_dir):
            trend_files = sorted(glob.glob(os.path.join(trend_dir, '*.csv')), reverse=True)
            if trend_files:
                trend_file = trend_files[0]
        if trend_file is None:
            legacy = os.path.join(data_dir, 'NP - Power BI - Income Statement Trend (Oly.ai) - 12 Month Offset.csv')
            if os.path.isfile(legacy):
                trend_file = legacy

        if budget_file is None:
            raise CommandError(f'Budget file not found in any of: {budget_candidates}')
        if trend_file is None:
            raise CommandError(f'IS Trend file not found in {trend_dir} or data_dir root')

        self.stdout.write(f'Parsing budget file: {budget_file}')
        budget_blocks = _parse_csv_blocks(budget_file)
        self.stdout.write(f'  {len(budget_blocks)} properties found in budget')

        self.stdout.write(f'Parsing IS Trend file: {trend_file}')
        trend_blocks = _parse_csv_blocks(trend_file)
        self.stdout.write(f'  {len(trend_blocks)} properties found in IS Trend')

        # Build records: merge budget + actuals by property name and month
        records = []
        all_properties = set(budget_blocks.keys()) | set(trend_blocks.keys())

        for prop_name in sorted(all_properties):
            budget = budget_blocks.get(prop_name)
            trend = trend_blocks.get(prop_name)
            prop_number = (budget or trend or {}).get('prop_number')

            # Collect all monthly periods from both sources
            budget_by_period = {}
            if budget:
                for idx, (_, period) in enumerate(budget['months']):
                    budget_by_period[period] = idx

            trend_by_period = {}
            if trend:
                for idx, (_, period) in enumerate(trend['months']):
                    trend_by_period[period] = idx

            all_periods = sorted(set(budget_by_period.keys()) | set(trend_by_period.keys()))

            for period in all_periods:
                # Budget values
                b_gross = b_vacancy = b_concession = b_total = None
                if budget and period in budget_by_period:
                    bi = budget_by_period[period]
                    br = budget['rows']
                    b_gross = br.get('Gross Income', [None]*20)[bi] if 'Gross Income' in br else None
                    b_vacancy = br.get('4301', [None]*20)[bi] if '4301' in br else None
                    b_concession = _sum_accounts(br, CONCESSION_ACCOUNTS, bi)
                    b_total = br.get('Total Rental Income', [None]*20)[bi] if 'Total Rental Income' in br else None

                # Actual values
                a_gross = a_vacancy = a_concession = a_total = None
                if trend and period in trend_by_period:
                    ti = trend_by_period[period]
                    tr = trend['rows']
                    a_gross = tr.get('Gross Income', [None]*20)[ti] if 'Gross Income' in tr else None
                    a_vacancy = tr.get('4301', [None]*20)[ti] if '4301' in tr else None
                    a_concession = _sum_accounts(tr, CONCESSION_ACCOUNTS, ti)
                    a_total = tr.get('Total Rental Income', [None]*20)[ti] if 'Total Rental Income' in tr else None

                # Skip if no data at all
                if all(v is None for v in [a_gross, b_gross, a_total, b_total]):
                    continue

                gi_delta = (a_gross - b_gross) if a_gross is not None and b_gross is not None else None
                vl_delta = (a_vacancy - b_vacancy) if a_vacancy is not None and b_vacancy is not None else None
                co_delta = (a_concession - b_concession) if a_concession is not None and b_concession is not None else None
                tr_delta = (a_total - b_total) if a_total is not None and b_total is not None else None

                records.append({
                    'period': period,
                    'asset_name': prop_name,
                    'property_number': prop_number,
                    'gross_income_actual': a_gross,
                    'gross_income_budget': b_gross,
                    'gross_income_delta': gi_delta,
                    'gross_income_pct_delta': _pct(a_gross, b_gross),
                    'vacancy_actual': a_vacancy,
                    'vacancy_budget': b_vacancy,
                    'vacancy_delta': vl_delta,
                    'vacancy_pct_delta': _pct(a_vacancy, b_vacancy),
                    'concession_actual': a_concession,
                    'concession_budget': b_concession,
                    'concession_delta': co_delta,
                    'concession_pct_delta': _pct(a_concession, b_concession),
                    'total_rental_actual': a_total,
                    'total_rental_budget': b_total,
                    'total_rental_delta': tr_delta,
                    'total_rental_pct_delta': _pct(a_total, b_total),
                })

        if not records:
            self.stdout.write(self.style.WARNING('No records to import.'))
            return

        periods_seen = sorted({r['period'] for r in records})
        period_strs = ', '.join(p.strftime('%B %Y') for p in periods_seen)
        self.stdout.write(f'Periods: {period_strs}')

        created = updated = 0
        with transaction.atomic():
            for rec in records:
                _, was_created = PrivateRentalIncomeProperty.objects.update_or_create(
                    period=rec['period'], asset_name=rec['asset_name'],
                    defaults={k: v for k, v in rec.items() if k not in ('period', 'asset_name')},
                )
                if was_created:
                    created += 1
                else:
                    updated += 1

        self.stdout.write(self.style.SUCCESS(
            f'Done. {len(records)} records -> {created} created, {updated} updated'
        ))
