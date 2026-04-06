"""
Import Comparative Balance Sheet CSV into ComparativeBalanceSheet table.

Usage:
    python manage.py import_balance_sheet "path/to/file.csv"
    python manage.py import_balance_sheet "path/to/file.csv" --dry-run
"""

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

        # Parse property blocks
        blocks = []
        i = 0
        while i < len(raw_lines):
            line = raw_lines[i]
            if re.search(r'Total Units[:\s]\s*\d+', line):
                # Start of a property block
                units_match = re.search(r'Total Units[:\s]\s*(\d+)', line)
                total_units = int(units_match.group(1)) if units_match else None

                sqft_line = raw_lines[i + 1] if i + 1 < len(raw_lines) else ''
                # Handle malformed sqft lines where comma in number merges with next field
                # e.g. "Rentable Sqft 223,171403--Fusion" -> sqft=223171
                sqft_match = re.search(r'Rentable Sqft[:\s]\s*([\d,]+)', sqft_line)
                rentable_sqft = int(sqft_match.group(1).replace(',', '')) if sqft_match else None

                # Find property name and code
                prop_name = None
                prop_code_from_csv = None
                as_of_date = None
                j = i
                while j < min(i + 10, len(raw_lines)):
                    if 'Property:' in raw_lines[j]:
                        raw_prop = raw_lines[j].split('Property:')[1].strip().rstrip(',')
                        # Handle ###--Name format (e.g. "119--Olympus Waterford")
                        code_match = re.match(r'(\d+)--(.+)', raw_prop)
                        if code_match:
                            prop_code_from_csv = code_match.group(1).strip()
                            prop_name = code_match.group(2).strip()
                        else:
                            prop_name = raw_prop
                    if 'As Of:' in raw_lines[j]:
                        m = re.search(r'As Of:\s*(\d{2}/\d{2}/\d{4})', raw_lines[j])
                        if m:
                            as_of_date = datetime.strptime(m.group(1), '%m/%d/%Y').date()
                    j += 1

                if prop_name:
                    blocks.append({
                        'name': prop_name,
                        'code': prop_code_from_csv,
                        'units': total_units,
                        'sqft': rentable_sqft,
                        'as_of': as_of_date,
                        'start_line': i,
                    })
            i += 1

        self.stdout.write(f'Found {len(blocks)} property blocks')

        # Parse account lines for each block
        items = []
        unmapped = set()

        for bi, block in enumerate(blocks):
            prop_name = block['name']
            # Use code from CSV if available (###--Name format), otherwise fall back to name lookup
            prop_code = block.get('code')
            if not prop_code:
                # Handle "_NNN" suffix (e.g. "Sundance Creek_131")
                clean_name = re.sub(r'_\d+$', '', prop_name).strip()
                prop_code = name_map.get(prop_name) or name_map.get(clean_name)
            if not prop_code:
                unmapped.add(prop_name)
                continue

            # Find the data lines (after the header rows)
            start = block['start_line']
            end = blocks[bi + 1]['start_line'] if bi + 1 < len(blocks) else len(raw_lines)

            category = ''
            subcategory = ''
            in_data = False

            for li in range(start, end):
                line = raw_lines[li].strip()
                if not line:
                    continue

                # Skip header lines
                if any(x in line for x in ['Total Units:', 'Rentable Sqft:', 'Comparative Balance Sheet',
                                           'Property:', 'As Of:', 'Current Month', 'Prior Month']):
                    if 'As Of:' in line or 'Current Month' in line:
                        in_data = True
                    continue

                if not in_data:
                    continue

                parts = line.split(',')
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

                # Parse account line
                acct_match = re.match(r'^(\d+)\s*-\s*(.+)$', label)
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

        self.stdout.write(f'Parsed {len(items)} line items from {len(blocks) - len(unmapped)} properties')
        if unmapped:
            self.stdout.write(f'Could not find codes for {len(unmapped)} properties: {", ".join(sorted(unmapped))}')

        # Deduplicate: when multiple entity blocks map to the same property code,
        # keep only the LAST block's data (accounting exports list sub-entities
        # first, then the consolidated entity last).
        from collections import OrderedDict
        items_by_prop = OrderedDict()
        for item in items:
            items_by_prop[item.property_code] = items_by_prop.get(item.property_code, [])
        # Re-walk items to find block boundaries per property code
        prop_blocks = {}  # property_code -> list of lists (each list = one block)
        current_block = {}  # property_code -> current block list
        prev_code = None
        for item in items:
            code = item.property_code
            if code not in prop_blocks:
                prop_blocks[code] = []
                current_block[code] = []
            # Detect new block: if we see this code again after seeing a different code,
            # or if this is a header-level item that restarts a block
            if prev_code != code and current_block.get(code):
                prop_blocks[code].append(current_block[code])
                current_block[code] = []
            current_block[code].append(item)
            prev_code = code
        # Flush remaining blocks
        for code, block in current_block.items():
            if block:
                prop_blocks[code].append(block)

        # Keep only the first block per property (the consolidated property BS;
        # subsequent blocks are sub-entities/funds that would double-count)
        deduped = []
        dup_count = 0
        for code, block_list in prop_blocks.items():
            if len(block_list) > 1:
                dup_count += 1
                self.stdout.write(f'  {code}: {len(block_list)} entity blocks found — keeping first block ({len(block_list[0])} rows)')
            deduped.extend(block_list[0])

        if dup_count:
            self.stdout.write(f'Deduplicated {dup_count} properties with multiple entity blocks')
        self.stdout.write(f'Final: {len(deduped)} rows from {len(prop_blocks)} properties')

        if dry_run:
            self.stdout.write('DRY RUN — no data saved')
            for item in deduped[:10]:
                self.stdout.write(f'  {item.property_code} | {item.account_code} {item.account_name} | curr={item.current_month_amount} | prior={item.prior_month_amount} | chg={item.net_change}')
            return

        # Clear existing and insert
        old_count = ComparativeBalanceSheet.objects.count()
        ComparativeBalanceSheet.objects.all().delete()
        self.stdout.write(f'Cleared {old_count} existing rows')

        ComparativeBalanceSheet.objects.bulk_create(deduped, batch_size=5000)
        as_of = deduped[0].as_of_date if deduped else 'unknown'
        self.stdout.write(f'Done! Imported {len(deduped)} rows from {len(prop_blocks)} properties (as of {as_of})')
