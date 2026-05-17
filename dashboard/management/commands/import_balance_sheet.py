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

        # ── Step 1: Find property blocks via "Property: NNN--Name" lines ────
        # RealPage emits three header variants before each property block:
        #   1. "Total Units: NNN" + Rentable + Comparative Balance Sheet + Property:
        #   2. "Total Units NNN"  (no colon, rollup format)
        #   3. (none — entity blocks with no unit count, e.g. holding LLCs)
        # The only canonical per-block marker is the "Property: CODE--Name" line
        # itself (185 occurrences in a typical export). Anchor on that and scan
        # backward for the optional Total Units / Rentable Sqft headers.

        property_line_re = re.compile(r'Property:\s*\d+--')

        # Find each Property: line — these define block START.
        prop_line_indices = [
            i for i, line in enumerate(raw_lines) if property_line_re.search(line)
        ]
        self.stdout.write(f'Found {len(prop_line_indices)} "Property: NNN--" headers')

        blocks = []
        for bi, prop_i in enumerate(prop_line_indices):
            # Block ranges from a few lines before the Property: line (to capture
            # the Total Units / Rentable Sqft headers) up to the next Property: line.
            # Metadata lines of the next block (Total Units / Rentable Sqft /
            # Comparative Balance Sheet / Property:) are filtered by the
            # account-row skip rules below, so we don't need a buffer.
            header_start = max(0, prop_i - 5)
            end_i = prop_line_indices[bi + 1] if bi + 1 < len(prop_line_indices) else len(raw_lines)
            # Header scan must not reach back into the prior block's data.
            if bi > 0:
                header_start = max(header_start, prop_line_indices[bi - 1] + 1)

            # Parse Property: line for code and name
            raw_prop = raw_lines[prop_i].split('Property:')[1].strip().rstrip(',')
            code_match = re.match(r'(\d+)--(.+)', raw_prop)
            if code_match:
                prop_code = code_match.group(1).strip()
                prop_name = code_match.group(2).strip()
            else:
                prop_name = raw_prop.strip()
                clean_name = re.sub(r'_\d+$', '', prop_name).strip()
                prop_code = name_map.get(prop_name) or name_map.get(clean_name)

            if not prop_code:
                continue

            # Scan the header area (lines before Property:) for Total Units
            total_units = None
            for j in range(header_start, prop_i):
                um = re.search(r'Total Units\s*:?\s*(\d+)', raw_lines[j])
                if um:
                    total_units = int(um.group(1))
                    break

            # Find Rentable SqFt within the header area
            # RealPage fuses sqft digits with property code (e.g. "188,696119--Name")
            rentable_sqft = None
            for j in range(header_start, prop_i):
                bline = raw_lines[j]
                if re.search(r'Rentable', bline, re.IGNORECASE):
                    clean = re.sub(re.escape(prop_code) + r'--.*', '', bline)
                    sm = re.search(r'Rentable\s+(?:Sq\s*[Ff]t|SF)[:\s]\s*(\d[\d,]*)', clean, re.IGNORECASE)
                    if sm:
                        rentable_sqft = int(sm.group(1).replace(',', ''))

            # Find As Of date (appears just after Property:)
            as_of_date = None
            for j in range(prop_i, min(prop_i + 5, end_i)):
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
                'start_line': prop_i,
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
                if any(x in line for x in ['Total Units', 'Comparative Balance Sheet',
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
