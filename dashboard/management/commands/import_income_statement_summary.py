"""
Import the Income Statement YoY Summary CSV into IncomeStatementSummary.

Per-property year-over-year P&L summary with annual actuals (variable years
per property) and YTD comparison columns.

Each import replaces all existing data.

Usage:
    python manage.py import_income_statement_summary "path/to/NP - IS Summary.csv"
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
    help = 'Import Income Statement YoY Summary CSV (per-property, annual actuals + YTD comparison)'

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

        # ── Split into property blocks ──────────────────────────────────
        blocks = self._split_into_blocks(raw_lines)
        self.stdout.write(f'Found {len(blocks)} property blocks')

        batch_id = f'is_summary_{datetime.now().strftime("%Y%m%d_%H%M%S")}'
        all_rows = []
        properties_imported = []
        skipped_empty = 0

        for block in blocks:
            result = self._parse_block(block, batch_id)
            if result is None:
                skipped_empty += 1
                continue
            prop_code, prop_name, rows = result
            if not rows:
                skipped_empty += 1
                continue
            all_rows.extend(rows)
            properties_imported.append(f'{prop_code}--{prop_name}')

        self.stdout.write(f'Parsed {len(all_rows)} line items from {len(properties_imported)} properties')
        self.stdout.write(f'Skipped {skipped_empty} empty blocks')

        if dry_run:
            self.stdout.write(self.style.WARNING('DRY RUN — no data saved'))
            for row in all_rows[:10]:
                self.stdout.write(
                    f'  {row["property_code"]} | {row["year"]} ({row["period_type"]:>9}) | '
                    f'{row["account_name"]:<35} | ${row["amount"]:>15,}'
                )
            return

        # ── Replace all existing data and insert fresh ───────────────────
        deleted, _ = IncomeStatementSummary.objects.all().delete()
        self.stdout.write(f'Cleared {deleted} existing rows')

        objs = [
            IncomeStatementSummary(
                property_code=row['property_code'],
                property_name=row['property_name'],
                total_units=row['total_units'],
                rentable_sqft=row['rentable_sqft'],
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
            for row in all_rows
        ]

        IncomeStatementSummary.objects.bulk_create(objs, batch_size=500)

        self.stdout.write(self.style.SUCCESS(
            f'Done! Imported {len(objs)} rows from {len(properties_imported)} properties, '
            f'batch={batch_id}'
        ))

    # ─── Internal parsing methods ────────────────────────────────────────

    def _split_into_blocks(self, lines):
        """Split raw lines into per-property blocks using 'Property:' markers."""
        blocks = []
        current_block = []
        pre_buffer = []

        for line in lines:
            stripped = line.strip()
            if re.match(r'\s*Property:', stripped):
                if current_block:
                    blocks.append(current_block)
                current_block = list(pre_buffer) + [line]
                pre_buffer = []
            elif not current_block:
                pre_buffer.append(line)
                if len(pre_buffer) > 6:
                    pre_buffer.pop(0)
            else:
                current_block.append(line)
                if re.match(r'^Total Units', stripped) or re.match(r'^(?:Total )?Rentable', stripped):
                    pre_buffer.append(line)
                    if len(pre_buffer) > 6:
                        pre_buffer.pop(0)
                else:
                    pre_buffer = []

        if current_block:
            blocks.append(current_block)

        return blocks

    def _parse_block(self, block_lines, batch_id):
        """Parse a single property block. Returns (prop_code, prop_name, rows) or None."""
        prop_code = None
        prop_name = None
        total_units = None
        rentable_sqft = None
        as_of_date = None
        col_info = []  # list of (year, period_type) or None
        period_diff_idx = None
        period_pct_var_idx = None
        date_row_found = False
        in_data = False

        rows = []

        for line in block_lines:
            reader = csv.reader(StringIO(line))
            try:
                cells = next(reader)
            except StopIteration:
                continue

            if not cells:
                continue

            label = cells[0].strip()

            # ── Header lines ──
            m = re.match(r'^Total Units:?\s+(\d+)', label)
            if m:
                total_units = int(m.group(1))
                continue

            m = re.match(r'^(?:Total )?Rentable\s*(?:Sq\s*[Ff]t|SqFt):?\s+([\d,]+)', label)
            if m:
                rentable_sqft = int(m.group(1).replace(',', ''))
                continue

            m = re.match(r'Property:\s*(\d+)--(.+?)$', label)
            if m:
                prop_code = m.group(1).strip()
                prop_name = m.group(2).strip()
                continue

            # As Of date
            m = re.match(r'As Of:\s*(\d{2})/(\d{2})/(\d{4})', label)
            if m:
                as_of_date = date(int(m.group(3)), int(m.group(1)), int(m.group(2)))
                continue

            if label.startswith('Income Statement'):
                continue

            # Date row: starts with comma followed by dates
            if not label:
                raw = line.strip()
                if re.match(r'^,\d{2}/\d{2}/\d{4}', raw):
                    col_info = []
                    for idx, cell in enumerate(cells):
                        if idx == 0:
                            continue
                        cell = cell.strip()
                        dm = re.match(r'(\d{2})/(\d{2})/(\d{4})', cell)
                        if dm:
                            month, day, year = int(dm.group(1)), int(dm.group(2)), int(dm.group(3))
                            if month == 12 and day == 31:
                                col_info.append((year, 'annual'))
                            else:
                                # Determine prior vs current YTD by order
                                has_prior = any(pt == 'prior_ytd' for item in col_info if item for _, pt in [item])
                                if not has_prior:
                                    col_info.append((year, 'prior_ytd'))
                                else:
                                    col_info.append((year, 'ytd'))
                        else:
                            col_info.append(None)
                    date_row_found = True
                continue

            # Account Name header row — find Period Diff / Period % Var columns
            if label.startswith('Account Name'):
                for idx, cell in enumerate(cells):
                    if 'Period Diff' in cell:
                        period_diff_idx = idx
                    elif 'Period % Var' in cell or 'Period %' in cell:
                        period_pct_var_idx = idx
                in_data = True
                continue

            if not in_data or not date_row_found:
                continue

            # Skip section headers
            if label in SECTION_HEADERS:
                continue

            # Skip non-account lines
            if any(label.startswith(x) for x in [
                'Historic_Current', 'Budget Report', 'Year Ended', 'Month Ended'
            ]):
                continue
            if re.match(r'^\d{4}$', label):
                continue

            # Determine category
            category = CATEGORY_MAP.get(label, 'Other')

            # Parse values for each date column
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
                    'property_code': prop_code,
                    'property_name': prop_name,
                    'total_units': total_units,
                    'rentable_sqft': rentable_sqft,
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

        if not rows:
            return None

        return prop_code, prop_name, rows
