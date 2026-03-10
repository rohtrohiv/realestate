"""
Import the consolidated Income Statement Trend CSV into IncomeStatementActual.

This is the trailing-12-month actual P&L report (portfolio-wide, not per-property).
Updated daily — each import replaces all existing data.

Usage:
    python manage.py import_income_statement "path/to/NP__Power_BI__Income_Statement_Trend.csv"
    python manage.py import_income_statement "path/to/file.csv" --dry-run
"""

import csv
import re
from datetime import datetime, date
from decimal import Decimal, InvalidOperation
from io import StringIO

from django.core.management.base import BaseCommand, CommandError

from dashboard.models import IncomeStatementActual


SECTION_CATEGORIES = {
    'Income': 'Income',
    'Operating Revenue': 'Income',
    'Rental Income': 'Income',
    'Other Income': 'Income',
    'Retail and Commercial Income': 'Income',
    'Operating Expense': 'Expense',
    'Payroll & Benefits': 'Expense',
    'General & Administrative': 'Expense',
    'Management Fee': 'Expense',
    'Marketing': 'Expense',
    'Contract Services': 'Expense',
    'Repair & Maintenance': 'Expense',
    'Turnover Expense': 'Expense',
    'Utility Expense': 'Expense',
    'Insurance & Taxes': 'Expense',
    'Interest Expense': 'Expense',
    'Partnership & Other Expenses': 'Expense',
    'Capital Expenditures': 'CapEx',
    'Mortgage Principal Reduction': 'Debt',
}

SUMMARY_PREFIXES = (
    'Gross Income', 'Total Adjustment', 'Total Rental Income',
    'Total Other Income', 'Total Retail and Commercial Income',
    'Total Operating Revenue',
    'Total Payroll & Benefits', 'Total General & Administrative',
    'Total Management Fee', 'Total Marketing', 'Total Contract Services',
    'Total Repair & Maintenance', 'Total Turnover Expense',
    'Total Utility Expense', 'Total Insurance & Taxes',
    'Total Operating Expense', 'Net Operating Income',
    'Total Interest Expense', 'Total Operating Cash Flow',
    'Total Partnership & Other Expenses', 'Total Capital Expenditures',
    'Net Income', 'Adjusted Net Cash Flow',
    'Mortgage Principal Reduction',
)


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
    help = 'Import consolidated Income Statement Trend CSV (actuals, trailing 12 months)'

    def add_arguments(self, parser):
        parser.add_argument('file', help='Path to the Income Statement CSV file')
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
        month_columns = []  # list of (month, year, is_mtd) tuples

        # Parse the "As Of" date and column headers
        for i, line in enumerate(raw_lines):
            stripped = line.strip()

            # As Of: 03/10/2026
            m = re.match(r'As Of:\s*(\d{2})/(\d{2})/(\d{4})', stripped)
            if m:
                as_of_date = date(int(m.group(3)), int(m.group(1)), int(m.group(2)))
                continue

            # Date row: ,04/30/2025,05/31/2025,...
            if re.match(r'^,\d{2}/\d{2}/\d{4}', stripped):
                reader = csv.reader(StringIO(stripped))
                cells = next(reader)
                for cell in cells[1:]:
                    cell = cell.strip()
                    dm = re.match(r'(\d{2})/(\d{2})/(\d{4})', cell)
                    if dm:
                        month_columns.append((int(dm.group(1)), int(dm.group(3)), False))
                continue

            # Label row: ,Actual,Actual,...,Actual,12 Month
            if stripped.startswith(',') and 'Actual' in stripped:
                pass  # We'll detect MTD from the header row below
                continue

        # Re-scan for MTD detection from the header row
        for line in raw_lines:
            if 'Month To Date' in line:
                # The last date column is MTD
                if month_columns:
                    m, y, _ = month_columns[-1]
                    month_columns[-1] = (m, y, True)
                break

        if not month_columns:
            raise CommandError('Could not parse date columns from the file.')

        self.stdout.write(f'As of: {as_of_date}')
        self.stdout.write(f'Columns: {len(month_columns)} months')
        for m, y, mtd in month_columns:
            tag = ' (MTD)' if mtd else ''
            self.stdout.write(f'  {y}-{m:02d}{tag}')

        # ── Parse account lines ──────────────────────────────────────────
        current_category = ''
        current_subcategory = ''
        rows = []
        batch_id = f'actuals_{datetime.now().strftime("%Y%m%d_%H%M%S")}'

        for line in raw_lines:
            reader = csv.reader(StringIO(line))
            try:
                cells = next(reader)
            except StopIteration:
                continue

            if not cells:
                continue

            label = cells[0].strip()
            if not label:
                continue

            # Skip header lines
            if any(label.startswith(x) for x in [
                'Historic_Current', 'Income Statement', 'Property:', 'As Of:',
                'Budget Report', 'Total Units', 'Rentable'
            ]):
                continue
            if 'Month End' in label or 'Actual' in label:
                continue
            if re.match(r'^\d{4}$', label):
                continue

            # Section headers
            if label in SECTION_CATEGORIES:
                current_category = SECTION_CATEGORIES[label]
                current_subcategory = label
                continue

            if label == 'Adjustment':
                current_subcategory = 'Adjustment'
                continue

            # Summary or account line
            is_summary = label.startswith(SUMMARY_PREFIXES)

            acct_match = re.match(r'^(\d[\d.]+)\s*-\s*(.+)$', label)
            if acct_match:
                account_code = acct_match.group(1).strip()
                account_name = acct_match.group(2).strip()
            elif is_summary:
                account_code = label.replace(' ', '_').upper()
                account_name = label
                # Handle the duplicate "Mortgage Principal Reduction" summary
                if label == 'Mortgage Principal Reduction' and current_subcategory == 'Mortgage Principal Reduction':
                    account_code = 'TOTAL_MORTGAGE_PRINCIPAL_REDUCTION'
            else:
                continue

            if is_summary:
                if 'Income' in label or 'Revenue' in label:
                    cat = 'Income'
                elif 'Net Operating Income' in label:
                    cat = 'NOI'
                elif 'Net Income' in label or 'Cash Flow' in label:
                    cat = 'NOI'
                elif 'Capital' in label:
                    cat = 'CapEx'
                elif 'Mortgage' in label:
                    cat = 'Debt'
                else:
                    cat = current_category or 'Expense'
                subcat = label
            else:
                cat = current_category
                subcat = current_subcategory

            # Parse monthly values (skip the last "12 Month" / "Summary" column)
            values = cells[1:len(month_columns) + 1]
            for idx, val in enumerate(values):
                if idx >= len(month_columns):
                    break
                month_num, col_year, is_mtd = month_columns[idx]
                amount = parse_amount(val)
                if amount is None:
                    continue

                rows.append({
                    'year': col_year,
                    'month': month_num,
                    'is_mtd': is_mtd,
                    'account_code': account_code,
                    'account_name': account_name,
                    'category': cat,
                    'subcategory': subcat,
                    'is_summary_line': is_summary,
                    'amount': amount,
                    'as_of_date': as_of_date,
                })

        self.stdout.write(f'Parsed {len(rows)} line items')

        if dry_run:
            self.stdout.write(self.style.WARNING('DRY RUN - no data saved'))
            for row in rows[:5]:
                mtd = ' MTD' if row['is_mtd'] else ''
                self.stdout.write(
                    f'  {row["year"]}-{row["month"]:02d}{mtd} | '
                    f'{row["account_code"]} | {row["account_name"][:40]} | ${row["amount"]}'
                )
            return

        # ── Replace all existing data and insert fresh ───────────────────
        deleted, _ = IncomeStatementActual.objects.all().delete()
        self.stdout.write(f'Cleared {deleted} existing rows')

        objs = []
        for row in rows:
            objs.append(IncomeStatementActual(
                year=row['year'],
                month=row['month'],
                is_mtd=row['is_mtd'],
                account_code=row['account_code'],
                account_name=row['account_name'],
                category=row['category'],
                subcategory=row['subcategory'],
                is_summary_line=row['is_summary_line'],
                amount=row['amount'],
                as_of_date=row['as_of_date'],
                import_batch=batch_id,
            ))

        batch_size = 500
        created = 0
        for i in range(0, len(objs), batch_size):
            chunk = objs[i:i + batch_size]
            IncomeStatementActual.objects.bulk_create(chunk)
            created += len(chunk)

        self.stdout.write(self.style.SUCCESS(
            f'Done! Imported {created} rows (as of {as_of_date}), batch={batch_id}'
        ))
