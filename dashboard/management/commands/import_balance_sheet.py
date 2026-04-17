"""
Import Comparative Balance Sheet CSV into ComparativeBalanceSheet table.

Usage:
    python manage.py import_balance_sheet "path/to/file.csv"
    python manage.py import_balance_sheet "path/to/file.csv" --dry-run
"""

import csv
import io
import re
from datetime import datetime
from decimal import Decimal, InvalidOperation
from django.core.management.base import BaseCommand
from django.db import connection
from dashboard.models import ComparativeBalanceSheet


# Balance sheet categories
CATEGORY_MAP = {
    'Assets': 'Assets',
    'Current Assets': 'Assets',
    'Fixed Assets': 'Assets',
    'Other Assets': 'Assets',
    'Liabilities': 'Liabilities',
    'Current Liabilities': 'Liabilities',
    'Long-Term Liabilities': 'Liabilities',
    'Long Term Liabilities': 'Liabilities',
    'Equity': 'Equity',
    "Owner's Equity": 'Equity',
    "Partners' Equity": 'Equity',
    'Partners Equity': 'Equity',
}

SUMMARY_KEYWORDS = [
    'total', 'net income', 'net change', 'total assets',
    'total liabilities', 'total equity', 'total current',
    'total fixed', 'total other', 'total long',
]


class Command(BaseCommand):
    help = 'Import Comparative Balance Sheet CSV'

    def add_arguments(self, parser):
        parser.add_argument('file', type=str, help='Path to the CSV file')
        parser.add_argument('--dry-run', action='store_true', help='Parse only, do not save')

    def _build_name_to_code_map(self):
        """Build property name -> code lookup from dim_info_property and BudgetLineItem."""
        name_map = {}
        try:
            with connection.cursor() as cur:
                cur.execute("SELECT property_number, property_name FROM analytics.dim_info_property")
                for code, name in cur.fetchall():
                    if name:
                        name_map[name.strip()] = code
        except Exception:
            pass
        # Also from BudgetLineItem
        try:
            from dashboard.models import BudgetLineItem
            for p in BudgetLineItem.objects.values('property_code', 'property_name').distinct():
                if p['property_name'] and p['property_name'].strip() not in name_map:
                    name_map[p['property_name'].strip()] = p['property_code']
        except Exception:
            pass
        # From IncomeStatementActual
        try:
            from dashboard.models import IncomeStatementActual
            for p in IncomeStatementActual.objects.values('property_code', 'property_name').distinct():
                if p['property_name'] and p['property_name'].strip() not in name_map:
                    name_map[p['property_name'].strip()] = p['property_code']
        except Exception:
            pass
        return name_map

    def _parse_amount(self, val):
        if not val or not val.strip():
            return None
        val = val.strip().replace(',', '').replace('$', '')
        # Handle parenthetical negatives: (1234) -> -1234
        m = re.match(r'^\((.+)\)$', val)
        if m:
            val = '-' + m.group(1)
        try:
            return Decimal(val)
        except (InvalidOperation, ValueError):
            return None

    def handle(self, *args, **options):
        file_path = options['file']
        dry_run = options['dry_run']

        self.stdout.write(f'Reading {file_path}...')

        with open(file_path, 'r', encoding='utf-8-sig') as f:
            raw_lines = f.readlines()

        name_map = self._build_name_to_code_map()
        self.stdout.write(f'Loaded {len(name_map)} property name->code mappings')

        # ── Step 1: Find property blocks via "Total Units:" lines ────────────
        # RealPage exports have this structure per entity block:
        #   Total Units: NNN              <-- block START (column A)
        #   Rentable Sqft: NNN[CODE--Name fused]
        #   (blank)
        #   Comparative Balance Sheet
        #   Property: CODE--Name          <-- identifies the property
        #   As Of: MM/DD/YYYY
        #   (column headers)
        #   (data rows...)
        #   ...until the next "Total Units:" in column A starts the next block

        # Find all "Total Units:" line positions (block boundaries)
        block_starts = []
        for i, line in enumerate(raw_lines):
            col_a = line.split(',')[0].strip()
            if re.match(r'Total Units:', col_a):
                block_starts.append(i)

        self.stdout.write(f'Found {len(block_starts)} "Total Units:" block boundaries')

        blocks = []
        for bi, start_i in enumerate(block_starts):
            end_i = block_starts[bi + 1] if bi + 1 < len(block_starts) else len(raw_lines)

            # Parse Total Units from this line
            total_units = None
            um = re.search(r'Total Units:\s*(\d+)', raw_lines[start_i])
            if um:
                total_units = int(um.group(1))

            # Find "Property:" line within this block's header area
            prop_code = None
            prop_name = None
            for j in range(start_i, min(start_i + 10, end_i)):
                if 'Property:' not in raw_lines[j]:
                    continue
                raw_prop = raw_lines[j].split('Property:')[1].strip().rstrip(',')
                code_match = re.match(r'(\d+)--(.+)', raw_prop)
                if code_match:
                    prop_code = code_match.group(1).strip()
                    prop_name = code_match.group(2).strip()
                else:
                    prop_name = raw_prop.strip()
                    clean_name = re.sub(r'_\d+$', '', prop_name).strip()
                    prop_code = name_map.get(prop_name) or name_map.get(clean_name)
                break

            if not prop_code:
                continue

            # Find Rentable SqFt within the header area
            # RealPage fuses sqft digits with property code (e.g. "188,696119--Name")
            rentable_sqft = None
            for j in range(start_i, min(start_i + 5, end_i)):
                bline = raw_lines[j]
                if re.search(r'Rentable', bline, re.IGNORECASE):
                    clean = re.sub(re.escape(prop_code) + r'--.*', '', bline) if prop_code else bline
                    sm = re.search(r'Rentable\s+(?:Sq\s*[Ff]t|SF)[:\s]\s*(\d[\d,]*)', clean, re.IGNORECASE)
                    if sm:
                        rentable_sqft = int(sm.group(1).replace(',', ''))

            # Find As Of date
            as_of_date = None
            for j in range(start_i, min(start_i + 10, end_i)):
                if 'As Of:' in raw_lines[j]:
                    m = re.search(r'As Of:\s*(\d{2}/\d{2}/\d{4})', raw_lines[j])
                    if m:
                        as_of_date = datetime.strptime(m.group(1), '%m/%d/%Y').date()
                    break

            blocks.append({
                'name': prop_name,
                'code': prop_code,
                'units': total_units,
                'sqft': rentable_sqft,
                'as_of': as_of_date,
                'start_line': start_i,
                'end_line': end_i,
            })

        self.stdout.write(f'Found {len(blocks)} entity blocks')

        # ── Step 2: Dedup — keep last block per property code ─────────────
        # RealPage exports list sub-entities first, then the main property
        # entity last. When multiple blocks share the same code, the last
        # block is the one we want.
        dedup_map = {}  # code -> block index
        for bi, block in enumerate(blocks):
            dedup_map[block['code']] = bi

        keep_indices = set(dedup_map.values())
        dup_count = len(blocks) - len(keep_indices)
        if dup_count:
            self.stdout.write(f'Deduplicated: {dup_count} sub-entity blocks removed, keeping last per property code')

        # ── Step 3: Parse account lines for kept blocks ───────────────────
        items = []
        unmapped = set()

        for bi, block in enumerate(blocks):
            if bi not in keep_indices:
                continue

            prop_code = block['code']
            prop_name = block['name']
            start = block['start_line']
            end = block['end_line']

            category = ''
            subcategory = ''
            in_data = False

            for li in range(start, end):
                line = raw_lines[li].strip()
                if not line:
                    continue

                # Skip header/metadata lines. "Rentable Sqft" appears in the CSV
                # with or without a colon and in mixed case (e.g. "Total Rentable SqFt:",
                # "Rentable Sqft 308,940330--Mirador") — match case-insensitively.
                if re.match(r'^(Total\s+)?Rentable\s+Sq\s*[Ff]t', line, re.IGNORECASE):
                    continue
                if any(x in line for x in ['Total Units:', 'Comparative Balance Sheet',
                                           'Property:', 'As Of:', 'Current Month', 'Prior Month']):
                    if 'As Of:' in line or 'Current Month' in line:
                        in_data = True
                    continue

                if not in_data:
                    continue

                # Use csv.reader to handle quoted fields containing commas
                # (e.g. "1999.26 - Investment - Olympus Anatole on Briarwood, DST",...)
                parts = next(csv.reader(io.StringIO(line)), None) or []
                if len(parts) < 2:
                    continue

                label = parts[0].strip()
                if not label:
                    continue

                # Check if this is a category header (no amounts)
                amounts = [p.strip() for p in parts[1:4]]
                has_amounts = any(a and a not in ('', ' ') for a in amounts)

                if not has_amounts:
                    # Category/subcategory header
                    if label in CATEGORY_MAP:
                        category = CATEGORY_MAP[label]
                        subcategory = label
                    elif category:
                        subcategory = label
                    continue

                # Parse account line (code may contain dots, e.g. "1410.01")
                acct_match = re.match(r'^(\d+(?:\.\d+)*)\s*-\s*(.+)$', label)
                if acct_match:
                    account_code = acct_match.group(1)
                    account_name = acct_match.group(2).strip()
                else:
                    account_code = ''
                    account_name = label

                is_summary = any(kw in label.lower() for kw in SUMMARY_KEYWORDS)

                current_amt = self._parse_amount(amounts[0] if len(amounts) > 0 else '')
                prior_amt = self._parse_amount(amounts[1] if len(amounts) > 1 else '')
                net_chg = self._parse_amount(amounts[2] if len(amounts) > 2 else '')

                items.append(ComparativeBalanceSheet(
                    property_code=prop_code,
                    property_name=prop_name,
                    total_units=block['units'],
                    rentable_sqft=block['sqft'],
                    account_code=account_code,
                    account_name=account_name,
                    category=category,
                    subcategory=subcategory,
                    is_summary_line=is_summary,
                    current_month_amount=current_amt,
                    prior_month_amount=prior_amt,
                    net_change=net_chg,
                    as_of_date=block['as_of'],
                    import_batch=f'bs_{block["as_of"].strftime("%Y%m%d") if block["as_of"] else "unknown"}',
                ))

        self.stdout.write(f'Parsed {len(items)} line items from {len(keep_indices)} properties')

        if dry_run:
            self.stdout.write('DRY RUN — no data saved')
            for item in items[:10]:
                self.stdout.write(f'  {item.property_code} | {item.account_code} {item.account_name} | curr={item.current_month_amount} | prior={item.prior_month_amount} | chg={item.net_change}')
            return

        # Clear existing and insert
        old_count = ComparativeBalanceSheet.objects.count()
        ComparativeBalanceSheet.objects.all().delete()
        self.stdout.write(f'Cleared {old_count} existing rows')

        ComparativeBalanceSheet.objects.bulk_create(items, batch_size=5000)
        as_of = items[0].as_of_date if items else 'unknown'
        self.stdout.write(f'Done! Imported {len(items)} rows from {len(keep_indices)} properties (as of {as_of})')
