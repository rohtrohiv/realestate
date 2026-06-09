"""
Import the per-property Income Statement Trend CSV into IncomeStatementActual.

Per-property actual P&L. Each CSV typically covers a trailing 12 months from
its "As Of" date. The import is an UPSERT keyed on
(property_code, year, month, account_code, is_mtd) — running it does NOT
delete prior data, so older CSVs can be replayed to backfill historical
months without disturbing the current data already loaded.

Usage:
    # Daily refresh (today's trailing-12 CSV):
    python manage.py import_income_statement "path/to/NP - Power BI - Income Statement Trend.csv"

    # Dry-run a parse without writing to the DB:
    python manage.py import_income_statement "path/to/file.csv" --dry-run

    # Historical backfill — replay older trailing-12 CSVs in any order; each
    # adds the months it covers (gaps from the current data) and harmlessly
    # re-asserts overlapping months via UPSERT:
    python manage.py import_income_statement "path/to/2025-Q1-trend.csv"
    python manage.py import_income_statement "path/to/2024-Q4-trend.csv"
"""

import csv
import re
from datetime import datetime, date
from decimal import Decimal, InvalidOperation
from io import StringIO

from django.core.management.base import BaseCommand, CommandError

from dashboard.models import IncomeStatementActual, BudgetLineItem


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
    help = 'Import per-property Income Statement Trend CSV (actuals, trailing 12 months)'

    def add_arguments(self, parser):
        parser.add_argument('file', help='Path to the Income Statement CSV file')
        parser.add_argument('--dry-run', action='store_true', help='Parse and report without saving')

    # Manual name overrides for CSV names that don't match the source of truth
    NAME_OVERRIDES = {
        'Avion Apartments': '804',
    }

    def _build_name_to_code_map(self):
        """Build property name → code lookup from source of truth + financial tables."""
        name_map = {}
        # 1. Source of truth (canonical — highest priority)
        try:
            from django.db import connection
            with connection.cursor() as cursor:
                cursor.execute(
                    "SELECT property_code, community_name "
                    "FROM web_ai.vw_property_source_of_truth "
                    "WHERE property_code IS NOT NULL AND community_name IS NOT NULL"
                )
                for code, name in cursor.fetchall():
                    name_map[name.strip()] = str(int(float(code)))
        except Exception:
            pass
        # 2. BudgetLineItem (fills gaps)
        pairs = BudgetLineItem.objects.values('property_code', 'property_name').distinct()
        for p in pairs:
            if p['property_name'] not in name_map:
                name_map[p['property_name']] = p['property_code']
        # 3. IncomeStatementSummary (fills more gaps)
        try:
            from dashboard.models import IncomeStatementSummary
            for p in IncomeStatementSummary.objects.values('property_code', 'property_name').distinct():
                if p['property_name'] not in name_map:
                    name_map[p['property_name']] = p['property_code']
        except Exception:
            pass
        # 4. Manual overrides (catches known mismatches)
        name_map.update(self.NAME_OVERRIDES)
        return name_map

    def handle(self, *args, **options):
        file_path = options['file']
        dry_run = options['dry_run']

        self.stdout.write(f'Reading {file_path}...')

        try:
            with open(file_path, 'r', encoding='utf-8-sig') as f:
                raw_lines = f.readlines()
        except FileNotFoundError:
            raise CommandError(f'File not found: {file_path}')

        # Build name → code map
        name_to_code = self._build_name_to_code_map()
        self.stdout.write(f'Loaded {len(name_to_code)} property name->code mappings')

        # ── Split into property blocks ──────────────────────────────────
        blocks = self._split_into_blocks(raw_lines)
        self.stdout.write(f'Found {len(blocks)} property blocks')

        batch_id = f'actuals_{datetime.now().strftime("%Y%m%d_%H%M%S")}'
        all_rows = []
        properties_imported = []
        skipped_empty = 0
        unmatched_names = []

        for block in blocks:
            result = self._parse_block(block, batch_id, name_to_code)
            if result is None:
                skipped_empty += 1
                continue
            prop_code, prop_name, rows = result
            if not rows:
                skipped_empty += 1
                continue
            if not prop_code:
                unmatched_names.append(prop_name)
            all_rows.extend(rows)
            properties_imported.append(f'{prop_code or "???"}--{prop_name}')

        self.stdout.write(f'Parsed {len(all_rows)} line items from {len(properties_imported)} properties')
        self.stdout.write(f'Skipped {skipped_empty} empty blocks')
        if unmatched_names:
            self.stdout.write(self.style.WARNING(
                f'Could not find codes for {len(unmatched_names)} properties: '
                + ', '.join(unmatched_names[:10])
            ))

        if dry_run:
            self.stdout.write(self.style.WARNING('DRY RUN — no data saved'))
            for row in all_rows[:10]:
                mtd = ' MTD' if row['is_mtd'] else ''
                self.stdout.write(
                    f'  {row["property_code"] or "???"} | {row["year"]}-{row["month"]:02d}{mtd} | '
                    f'{row["account_code"]} | {row["account_name"][:40]} | ${row["amount"]}'
                )
            return

        # ── Upsert: insert new rows, update existing (no full delete) ────
        # Unique key: (property_code, year, month, account_code, is_mtd)
        # Prior year imports won't conflict with current year data.

        objs = [
            IncomeStatementActual(
                property_code=row['property_code'] or '',
                property_name=row['property_name'],
                total_units=row['total_units'],
                rentable_sqft=row['rentable_sqft'],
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
            )
            for row in all_rows
        ]

        batch_size = 500
        created = 0
        for i in range(0, len(objs), batch_size):
            chunk = objs[i:i + batch_size]
            IncomeStatementActual.objects.bulk_create(
                chunk,
                update_conflicts=True,
                unique_fields=['property_code', 'year', 'month', 'account_code', 'is_mtd'],
                update_fields=['property_name', 'total_units', 'rentable_sqft',
                               'account_name', 'category', 'subcategory',
                               'is_summary_line', 'amount', 'as_of_date', 'import_batch'],
            )
            created += len(chunk)

        self.stdout.write(self.style.SUCCESS(
            f'Done! Imported {created} rows from {len(properties_imported)} properties '
            f'(as of {all_rows[0]["as_of_date"] if all_rows else "?"}), batch={batch_id}'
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
                elif stripped.startswith('Income Statement'):
                    pre_buffer.append(line)
                    if len(pre_buffer) > 6:
                        pre_buffer.pop(0)
                else:
                    pre_buffer = []

        if current_block:
            blocks.append(current_block)

        return blocks

    def _parse_block(self, block_lines, batch_id, name_to_code):
        """Parse a single property block. Returns (prop_code, prop_name, rows) or None."""
        prop_code = None
        prop_name = None
        total_units = None
        rentable_sqft = None
        as_of_date = None
        month_columns = []  # list of (month, year, is_mtd)

        current_category = ''
        current_subcategory = ''
        rows = []
        in_data = False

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

            # Property line — may have code (119--Name) or just name
            m = re.match(r'Property:\s*(\d+)--(.+?)$', label)
            if m:
                prop_code = m.group(1).strip()
                prop_name = m.group(2).strip()
                continue
            m = re.match(r'Property:\s*(.+?)$', label)
            if m:
                prop_name = m.group(1).strip()
                prop_code = name_to_code.get(prop_name)
                continue

            # As Of date
            m = re.match(r'As Of:\s*(\d{2})/(\d{2})/(\d{4})', label)
            if m:
                as_of_date = date(int(m.group(3)), int(m.group(1)), int(m.group(2)))
                continue

            if label.startswith('Income Statement'):
                continue

            # Date row
            if not label:
                raw = line.strip()
                if re.match(r'^,\d{2}/\d{2}/\d{4}', raw):
                    month_columns = []
                    for cell in cells[1:]:
                        cell = cell.strip()
                        dm = re.match(r'(\d{2})/\d{2}/(\d{4})', cell)
                        if dm:
                            month_columns.append((int(dm.group(1)), int(dm.group(2)), False))
                continue

            # MTD detection from header row
            if 'Month To Date' in line and month_columns:
                m_val, y_val, _ = month_columns[-1]
                month_columns[-1] = (m_val, y_val, True)
                continue

            # Actual/Summary label row
            if label.startswith(',') and 'Actual' in label:
                continue

            if re.match(r'^\d{4}$', label):
                continue

            if 'Month End' in label or 'Actual' in label:
                in_data = True
                continue

            # Section headers
            if label in SECTION_CATEGORIES:
                current_category = SECTION_CATEGORIES[label]
                current_subcategory = label
                in_data = True
                continue

            if label == 'Adjustment':
                current_subcategory = 'Adjustment'
                continue

            if not month_columns:
                continue

            # Skip non-account header lines
            if any(label.startswith(x) for x in [
                'Historic_Current', 'Budget Report'
            ]):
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
                if label == 'Mortgage Principal Reduction' and current_subcategory == 'Mortgage Principal Reduction':
                    account_code = 'TOTAL_MORTGAGE_PRINCIPAL_REDUCTION'
            else:
                continue

            # account_code column is varchar(30). Generated summary codes (e.g.
            # "TOTAL_PARTNERSHIP_&_OTHER_EXPENSES" = 34) overflow the column and
            # error on insert. Truncate to 30 to fit AND to match the values
            # already stored / keyed on downstream (financial_data_builder.py).
            account_code = account_code[:30]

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
                    'property_code': prop_code,
                    'property_name': prop_name,
                    'total_units': total_units,
                    'rentable_sqft': rentable_sqft,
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

        if not rows:
            return None

        return prop_code, prop_name, rows
