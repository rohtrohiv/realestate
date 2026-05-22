"""
Import budget report CSV files into the BudgetLineItem table.

Usage:
    # Import a single year file:
    python manage.py import_budget "path/to/budget_2025.csv" --year 2025

    # Import without --year (auto-detects from column headers):
    python manage.py import_budget "path/to/budget_2025.csv"

    # Dry run (parse and report, don't write):
    python manage.py import_budget "path/to/budget_2025.csv" --dry-run

    # Clear existing data for a year before importing:
    python manage.py import_budget "path/to/budget_2025.csv" --year 2025 --replace

CSV format expected:
    - Multi-property report with property blocks separated by headers
    - Each block: Total Units / Rentable Sqft / Property: CODE--NAME / Month Ended columns
    - Account lines with 12 monthly values + annual total
"""

import csv
import re
from datetime import datetime
from decimal import Decimal, InvalidOperation
from io import StringIO

from django.core.management.base import BaseCommand, CommandError
from django.utils import timezone

from dashboard.models import BudgetLineItem


# ─── Category / subcategory mapping ─────────────────────────────────────────
# The CSV has a nested hierarchy: Income > Rental Income > Operating Revenue > accounts
# We flatten this into category + subcategory.

SECTION_CATEGORIES = {
    'Income': 'Income',
    'Operating Revenue': 'Income',
    'Rental Income': 'Income',
    'Other Income': 'Income',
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
}

# Summary/total lines we still import but flag as is_summary_line
SUMMARY_PREFIXES = (
    'Gross Income', 'Total Adjustment', 'Total Rental Income',
    'Total Other Income', 'Total Operating Revenue',
    'Total Payroll & Benefits', 'Total General & Administrative',
    'Total Management Fee', 'Total Marketing', 'Total Contract Services',
    'Total Repair & Maintenance', 'Total Turnover Expense',
    'Total Utility Expense', 'Total Insurance & Taxes',
    'Total Operating Expense', 'Net Operating Income',
    'Total Interest Expense', 'Total Operating Cash Flow',
    'Total Partnership & Other Expenses', 'Total Capital Expenditures',
    'Net Income', 'Adjusted Net Cash Flow',
)


def parse_amount(val):
    """Parse a numeric string, handling commas and parentheses for negatives."""
    if not val:
        return None
    val = val.strip().replace(',', '').replace('$', '').replace(' ', '')
    if not val or val == '-':
        return None
    # Handle accounting-style negatives: (1234)
    if val.startswith('(') and val.endswith(')'):
        val = '-' + val[1:-1]
    try:
        return Decimal(val)
    except (InvalidOperation, ValueError):
        return None


class Command(BaseCommand):
    help = 'Import budget report CSV into BudgetLineItem table'

    def add_arguments(self, parser):
        parser.add_argument('file', help='Path to the budget CSV file')
        parser.add_argument('--year', type=int, help='Budget year (auto-detected if omitted)')
        parser.add_argument('--dry-run', action='store_true', help='Parse and report without saving')
        parser.add_argument('--replace', action='store_true',
                            help='Delete existing data for this year before importing')

    def handle(self, *args, **options):
        file_path = options['file']
        forced_year = options.get('year')
        dry_run = options['dry_run']
        replace = options['replace']

        self.stdout.write(f'Reading {file_path}...')

        try:
            with open(file_path, 'r', encoding='utf-8-sig') as f:
                raw_lines = f.readlines()
        except FileNotFoundError:
            raise CommandError(f'File not found: {file_path}')

        # ── Parse property blocks ────────────────────────────────────────
        blocks = self._split_into_blocks(raw_lines)
        self.stdout.write(f'Found {len(blocks)} property blocks')

        batch_id = f'budget_{datetime.now().strftime("%Y%m%d_%H%M%S")}'
        all_rows = []
        skipped_empty = 0
        properties_imported = []

        for block in blocks:
            result = self._parse_block(block, forced_year, batch_id)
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
        self.stdout.write(f'Skipped {skipped_empty} empty properties')

        if dry_run:
            self.stdout.write(self.style.WARNING('DRY RUN — no data saved'))
            # Show sample
            for row in all_rows[:5]:
                self.stdout.write(f'  {row["property_code"]} | {row["year"]}-{row["month"]:02d} | '
                                  f'{row["account_code"]} | {row["account_name"][:40]} | ${row["amount"]}')
            return

        # ── Detect year for replace ──────────────────────────────────────
        if all_rows:
            detected_year = all_rows[0]['year']
        else:
            self.stdout.write(self.style.WARNING('No data to import'))
            return

        if replace:
            year_to_clear = forced_year or detected_year
            deleted, _ = BudgetLineItem.objects.filter(year=year_to_clear).delete()
            self.stdout.write(f'Cleared {deleted} existing rows for year {year_to_clear}')

        # ── Bulk upsert ──────────────────────────────────────────────────
        created = 0
        updated = 0
        batch_size = 500
        for i in range(0, len(all_rows), batch_size):
            chunk = all_rows[i:i + batch_size]
            objs = []
            for row in chunk:
                objs.append(BudgetLineItem(
                    property_code=row['property_code'],
                    property_name=row['property_name'],
                    total_units=row['total_units'],
                    rentable_sqft=row['rentable_sqft'],
                    year=row['year'],
                    month=row['month'],
                    account_code=row['account_code'],
                    account_name=row['account_name'],
                    category=row['category'],
                    subcategory=row['subcategory'],
                    is_summary_line=row['is_summary_line'],
                    amount=row['amount'],
                    import_batch=batch_id,
                ))

            result = BudgetLineItem.objects.bulk_create(
                objs,
                update_conflicts=True,
                unique_fields=['property_code', 'year', 'month', 'account_code'],
                update_fields=[
                    'property_name', 'total_units', 'rentable_sqft',
                    'account_name', 'category', 'subcategory',
                    'is_summary_line', 'amount', 'import_batch',
                ],
            )
            created += len(result)

        self.stdout.write(self.style.SUCCESS(
            f'Done! Upserted {created} rows for {len(properties_imported)} properties '
            f'(year {forced_year or detected_year}), batch={batch_id}'
        ))

    # ─── Internal parsing methods ────────────────────────────────────────

    def _split_into_blocks(self, lines):
        """Split raw lines into per-property blocks using 'Property:' markers."""
        blocks = []
        current_block = []
        # Include a few lines before each Property: line (Total Units, Rentable Sqft)
        pre_buffer = []

        for line in lines:
            stripped = line.strip()
            if re.match(r'\s*Property:', stripped):
                # Start a new block — include the pre-buffer
                if current_block:
                    blocks.append(current_block)
                current_block = list(pre_buffer) + [line]
                pre_buffer = []
            elif not current_block:
                # Lines before first property — keep as pre-buffer
                pre_buffer.append(line)
                if len(pre_buffer) > 6:
                    pre_buffer.pop(0)
            else:
                current_block.append(line)
                # Check if this is a pre-buffer line for next property
                if re.match(r'^Total Units', stripped) or re.match(r'^(Total )?Rentable', stripped):
                    pre_buffer.append(line)
                    if len(pre_buffer) > 6:
                        pre_buffer.pop(0)
                elif stripped.startswith('Budget Report'):
                    pre_buffer.append(line)
                    if len(pre_buffer) > 6:
                        pre_buffer.pop(0)
                else:
                    pre_buffer = []

        if current_block:
            blocks.append(current_block)

        return blocks

    def _parse_block(self, block_lines, forced_year, batch_id):
        """Parse a single property block into row dicts. Returns None if empty."""
        prop_code = None
        prop_name = None
        total_units = None
        rentable_sqft = None
        month_columns = []  # list of (month, year) tuples
        detected_year = None

        # Track hierarchy
        current_category = ''
        current_subcategory = ''

        rows = []

        for line in block_lines:
            # Parse every line through csv reader for consistency
            reader = csv.reader(StringIO(line))
            try:
                cells = next(reader)
            except StopIteration:
                continue

            if not cells:
                continue

            label = cells[0].strip()
            if not label:
                # Could be a date row starting with comma: ,01/31/2025,...
                raw = line.strip()
                if re.match(r'^,\d{1,2}/\d{1,2}/\d{4}', raw):
                    month_columns = []
                    for cell in cells[1:]:
                        cell = cell.strip()
                        m2 = re.match(r'(\d{1,2})/\d{1,2}/(\d{4})', cell)
                        if m2:
                            month_columns.append((int(m2.group(1)), int(m2.group(2))))
                    if month_columns:
                        detected_year = month_columns[0][1]
                continue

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

            if label.startswith('Budget Report') or label.startswith('As Of:'):
                continue
            if 'Month Ended' in label:
                continue
            if re.match(r'^\d{4}$', label):  # Year label row
                continue

            # ── Section headers (no account code) ──
            if label in SECTION_CATEGORIES:
                current_category = SECTION_CATEGORIES[label]
                current_subcategory = label
                continue

            if label == 'Adjustment':
                current_subcategory = 'Adjustment'
                continue

            # Skip if no month columns parsed yet
            if not month_columns:
                continue

            # Determine if this is a summary line
            is_summary = label.startswith(SUMMARY_PREFIXES)

            # Extract account code and name
            acct_match = re.match(r'^(\d[\d.]+)\s*-\s*(.+)$', label)
            if acct_match:
                account_code = acct_match.group(1).strip()
                account_name = acct_match.group(2).strip()
            elif is_summary:
                account_code = label.replace(' ', '_').upper()
                account_name = label
            else:
                continue

            # Determine category for summary lines
            if is_summary:
                if 'Income' in label or 'Revenue' in label:
                    cat = 'Income'
                elif 'Net Operating Income' in label:
                    cat = 'NOI'
                elif 'Net Income' in label or 'Cash Flow' in label:
                    cat = 'NOI'
                elif 'Capital' in label:
                    cat = 'CapEx'
                else:
                    cat = current_category or 'Expense'
                subcat = label
            else:
                cat = current_category
                subcat = current_subcategory

            year = forced_year or detected_year
            if not year:
                continue

            # Parse monthly values (columns 1-12)
            values = cells[1:13] if len(cells) > 12 else cells[1:]
            for idx, val in enumerate(values):
                if idx >= len(month_columns):
                    break
                month_num, col_year = month_columns[idx]
                amount = parse_amount(val)
                if amount is None:
                    continue

                rows.append({
                    'property_code': prop_code,
                    'property_name': prop_name,
                    'total_units': total_units,
                    'rentable_sqft': rentable_sqft,
                    'year': col_year,
                    'month': month_num,
                    'account_code': account_code,
                    'account_name': account_name,
                    'category': cat,
                    'subcategory': subcat,
                    'is_summary_line': is_summary,
                    'amount': amount,
                })

        if not rows:
            return None

        return prop_code, prop_name, rows
