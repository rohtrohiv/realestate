"""
Import the Income Statement YoY Summary CSV into IncomeStatementSummary.

This is the consolidated portfolio-wide year-over-year P&L summary with
full-year actuals (2019-2025+) and YTD comparison columns.

Each import replaces all existing data.

Usage:
    python manage.py import_income_statement_summary "path/to/NP__IS_Summary.csv"
    python manage.py import_income_statement_summary "path/to/file.csv" --dry-run
"""

import csv
import re
from datetime import datetime, date
from decimal import Decimal, InvalidOperation
from io import StringIO

from django.core.management.base import BaseCommand, CommandError

from dashboard.models import IncomeStatementSummary


# Map account names to categories
CATEGORY_MAP = {
    'Operating Revenue': 'Income',
    'Adjustment': 'Income',
    'Total Rental Income': 'Income',
    'Other Income': 'Income',
    'Retail and Commercial Income': 'Income',
    'Total Operating Revenue': 'Income',
    'Acquisition & Placement Costs': 'Expense',
    'Payroll & Benefits': 'Expense',
    'General & Administrative': 'Expense',
    'Management Fee': 'Expense',
    'Marketing': 'Expense',
    'Contract Services': 'Expense',
    'Repair & Maintenance': 'Expense',
    'Turnover Expense': 'Expense',
    'Utility Expense': 'Expense',
    'Insurance & Taxes': 'Expense',
    'Total Operating Expense': 'Expense',
    'Net Operating Income': 'NOI',
    'Interest Expense': 'Expense',
    'Total Operating Cash Flow': 'NOI',
    'Partnership & Other Expenses': 'Expense',
    'Capital Expenditures': 'CapEx',
    'Net Income': 'NOI',
    'Mortgage Principal Reduction': 'Debt',
    'Adjusted Net Cash Flow': 'NOI',
}

# Section headers that start categories (skip as data rows)
SECTION_HEADERS = {'Income', 'Operating Expense'}


def parse_amount(val):
    if not val:
        return None
    val = val.strip().replace(',', '').replace('$', '').replace(' ', '')
    if not val or val == '-':
        return None
    if val.startswith('(') and val.endswith(')'):
        val = '-' + val[1:-1]
    try:
        return Decimal(val)
    except (InvalidOperation, ValueError):
        return None


class Command(BaseCommand):
    help = 'Import Income Statement YoY Summary CSV (annual actuals + YTD comparison)'

    def add_arguments(self, parser):
        parser.add_argument('file', help='Path to the IS Summary CSV file')
        parser.add_argument('--dry-run', action='store_true', help='Parse and report without saving')

    def handle(self, *args, **options):
        file_path = options['file']
        dry_run = options['dry_run']

        self.stdout.write(f'Reading {file_path}...')

        try:
            with open(file_path, 'r', encoding='utf-8-sig') as f:
                raw_lines = f.readlines()
        except FileNotFoundError:
            raise CommandError(f'File not found: {file_path}')

        # ── Parse header info ────────────────────────────────────────────
        as_of_date = None
        annual_years = []      # list of years for "Year Ended" columns
        ytd_prior_date = None  # (month, day, year) for prior YTD
        ytd_current_date = None  # (month, day, year) for current YTD
        date_row_cells = None

        for i, line in enumerate(raw_lines):
            stripped = line.strip()

            # As Of: 03/10/2026
            m = re.match(r'As Of:\s*(\d{2})/(\d{2})/(\d{4})', stripped)
            if m:
                as_of_date = date(int(m.group(3)), int(m.group(1)), int(m.group(2)))
                continue

            # Date row: ,12/31/2019,12/31/2020,...,03/10/2025,03/10/2026,,
            if re.match(r'^,\d{2}/\d{2}/\d{4}', stripped):
                reader = csv.reader(StringIO(stripped))
                date_row_cells = next(reader)
                continue

            # Label row: Account Name,Actual,Actual,...,Period Diff,Period % Var
            if stripped.startswith('Account Name'):
                break

        if not date_row_cells:
            raise CommandError('Could not find date row in the CSV.')

        # Parse the date row to identify columns
        col_info = []  # list of (year, period_type) or None for each column
        for idx, cell in enumerate(date_row_cells):
            if idx == 0:
                continue  # skip Account Name column
            cell = cell.strip()
            dm = re.match(r'(\d{2})/(\d{2})/(\d{4})', cell)
            if dm:
                month, day, year = int(dm.group(1)), int(dm.group(2)), int(dm.group(3))
                if month == 12 and day == 31:
                    col_info.append((year, 'annual'))
                    annual_years.append(year)
                else:
                    # YTD column — determine if prior or current
                    if ytd_prior_date is None:
                        ytd_prior_date = (month, day, year)
                        col_info.append((year, 'prior_ytd'))
                    else:
                        ytd_current_date = (month, day, year)
                        col_info.append((year, 'ytd'))
            else:
                col_info.append(None)  # empty or non-date column

        self.stdout.write(f'As of: {as_of_date}')
        self.stdout.write(f'Annual years: {annual_years}')
        if ytd_prior_date:
            self.stdout.write(f'Prior YTD: {ytd_prior_date[2]}-{ytd_prior_date[0]:02d}-{ytd_prior_date[1]:02d}')
        if ytd_current_date:
            self.stdout.write(f'Current YTD: {ytd_current_date[2]}-{ytd_current_date[0]:02d}-{ytd_current_date[1]:02d}')

        # ── Find Period Diff and Period % Var column indices ──────────
        period_diff_idx = None
        period_pct_var_idx = None
        for line in raw_lines:
            if line.strip().startswith('Account Name'):
                reader = csv.reader(StringIO(line))
                header_cells = next(reader)
                for idx, cell in enumerate(header_cells):
                    if 'Period Diff' in cell:
                        period_diff_idx = idx
                    elif 'Period % Var' in cell or 'Period %' in cell:
                        period_pct_var_idx = idx
                break

        # ── Parse account lines ──────────────────────────────────────────
        rows = []
        batch_id = f'is_summary_{datetime.now().strftime("%Y%m%d_%H%M%S")}'
        in_data = False

        for line in raw_lines:
            reader = csv.reader(StringIO(line))
            try:
                cells = next(reader)
            except StopIteration:
                continue

            if not cells:
                continue

            label = cells[0].strip()

            # Skip header lines
            if not label or label.startswith('Historic_Current') or label.startswith('Income Statement'):
                continue
            if label.startswith('Property:') or label.startswith('As Of:'):
                continue
            if label.startswith('Account Name') or 'Year Ended' in label or 'Month Ended' in label:
                in_data = True
                continue

            if not in_data:
                continue

            # Skip section headers
            if label in SECTION_HEADERS:
                continue

            # Determine category
            category = CATEGORY_MAP.get(label, 'Other')

            # Parse annual values
            for col_idx, info in enumerate(col_info):
                if info is None:
                    continue
                year, period_type = info
                cell_idx = col_idx + 1  # offset for Account Name column
                if cell_idx >= len(cells):
                    continue
                amount = parse_amount(cells[cell_idx])
                if amount is None:
                    continue

                row = {
                    'account_name': label,
                    'category': category,
                    'year': year,
                    'period_type': period_type,
                    'amount': amount,
                    'period_diff': None,
                    'period_pct_var': None,
                    'as_of_date': as_of_date,
                }

                # Add period diff/var only for current YTD rows
                if period_type == 'ytd':
                    if period_diff_idx and period_diff_idx < len(cells):
                        row['period_diff'] = parse_amount(cells[period_diff_idx])
                    if period_pct_var_idx and period_pct_var_idx < len(cells):
                        row['period_pct_var'] = parse_amount(cells[period_pct_var_idx])

                rows.append(row)

        self.stdout.write(f'Parsed {len(rows)} line items')

        if dry_run:
            self.stdout.write(self.style.WARNING('DRY RUN — no data saved'))
            for row in rows[:10]:
                self.stdout.write(
                    f'  {row["year"]} ({row["period_type"]:>9}) | '
                    f'{row["account_name"]:<35} | ${row["amount"]:>15,}'
                )
            return

        # ── Replace all existing data and insert fresh ───────────────────
        deleted, _ = IncomeStatementSummary.objects.all().delete()
        self.stdout.write(f'Cleared {deleted} existing rows')

        objs = [
            IncomeStatementSummary(
                account_name=row['account_name'],
                category=row['category'],
                year=row['year'],
                period_type=row['period_type'],
                amount=row['amount'],
                period_diff=row['period_diff'],
                period_pct_var=row['period_pct_var'],
                as_of_date=row['as_of_date'],
                import_batch=batch_id,
            )
            for row in rows
        ]

        IncomeStatementSummary.objects.bulk_create(objs, batch_size=500)

        self.stdout.write(self.style.SUCCESS(
            f'Done! Imported {len(objs)} rows '
            f'(years {annual_years[0]}-{annual_years[-1]}, as of {as_of_date}), '
            f'batch={batch_id}'
        ))
