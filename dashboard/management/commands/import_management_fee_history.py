"""
Historical backfill of management fee / collections data from Charlotte's EOM workbooks.

Parses the monthly tabs in each EOM workbook to extract per-property collected amounts.
Maps OneSite IDs to Olympus property_codes via the SOT view.

Usage:
    python manage.py import_management_fee_history
    python manage.py import_management_fee_history --dry-run
"""

import calendar
import re
from datetime import date
from decimal import Decimal, InvalidOperation

import openpyxl
from django.core.management.base import BaseCommand
from django.db import connection


# ─── Workbook definitions ────────────────────────────────────────────────────
# Each entry: (path, tab_name_pattern, year_source)
#   tab_name_pattern: 'with_year' means tabs like "March 2021", 'no_year' means "March"
#   year_source: how to determine the year for tabs without year in name
WORKBOOKS = [
    {
        'path': 'Z:/Charlotte/EOM/Archive/OP_EOM_202110.xlsx',
        'tab_style': 'with_year',
        'label': 'EOM 2021 (Jan-Oct)',
    },
    {
        'path': 'Z:/Charlotte/EOM/Archive/COPY OP_EOM_2022.xlsx',
        'tab_style': 'with_year',
        'label': 'EOM 2022 (Jan-Jun)',
    },
    {
        'path': 'Z:/Charlotte/EOM/Archive/OP_EOM_2023.xlsx',
        'tab_style': 'with_year',
        'label': 'EOM 2023',
    },
    {
        'path': 'Z:/Charlotte/EOM/Archive/OP_EOM_2024.xlsx',
        'tab_style': 'no_year',
        'year': 2024,
        'label': 'EOM 2024',
    },
    {
        'path': 'Z:/Charlotte/EOM/OP_EOM_2025.xlsx',
        'tab_style': 'no_year',
        'year': 2025,
        'label': 'EOM 2025',
    },
    {
        'path': 'Z:/Charlotte/EOM/OP_EOM_2026.xlsx',
        'tab_style': 'no_year',
        'year': 2026,
        'label': 'EOM 2026',
    },
]

MONTH_NAMES = {
    'january': 1, 'february': 2, 'march': 3, 'april': 4,
    'may': 5, 'june': 6, 'july': 7, 'august': 8,
    'september': 9, 'october': 10, 'november': 11, 'december': 12,
}

# ─── Name normalization for SOT matching ─────────────────────────────────────

# EOM tab name -> SOT community_name  (only where they differ)
NAME_OVERRIDES = {
    'olympus alameda phase i': ('354', 'Olympus Alameda - Phase l'),
    'olympus alameda phase ii': ('357', 'Olympus Alameda - Phase ll'),
    'olympus encantada san pedro': ('306', 'Olympus Encantada - San Pedro'),
    'olympus encantada santa monica': ('302', 'Olympus Encantada - Santa Monica'),
    # Older names that appeared in historical tabs
    'olympus alameda - phase l': ('354', 'Olympus Alameda - Phase l'),
    'olympus alameda - phase ll': ('357', 'Olympus Alameda - Phase ll'),
    'olympus encantada - san pedro': ('306', 'Olympus Encantada - San Pedro'),
    'olympus encantada - santa monica': ('302', 'Olympus Encantada - Santa Monica'),
}


def _normalize_name(name):
    """Lowercase, strip, collapse whitespace."""
    return re.sub(r'\s+', ' ', str(name).strip().lower())


class Command(BaseCommand):
    help = 'Backfill management_fee_collected from Charlotte EOM workbooks'

    def add_arguments(self, parser):
        parser.add_argument('--dry-run', action='store_true',
                            help='Parse and report without writing to DB')

    def handle(self, *args, **options):
        dry_run = options['dry_run']

        # Build SOT lookup maps
        self.stdout.write('Loading SOT property mappings...')
        self._build_sot_maps()
        self.stdout.write(f'  {len(self.pms_to_codes)} OneSite IDs mapped, '
                          f'{len(self.name_to_code)} names mapped')

        total_inserted = 0
        total_skipped = 0
        all_skipped_details = []

        for wb_def in WORKBOOKS:
            self.stdout.write(f'\n{"=" * 70}')
            self.stdout.write(f'Processing: {wb_def["label"]}')
            self.stdout.write(f'  File: {wb_def["path"]}')

            try:
                wb = openpyxl.load_workbook(wb_def['path'], data_only=True, read_only=True)
            except Exception as e:
                self.stderr.write(f'  ERROR: Cannot open workbook: {e}')
                continue

            monthly_tabs = self._find_monthly_tabs(wb, wb_def)
            self.stdout.write(f'  Found {len(monthly_tabs)} monthly tabs')

            for tab_name, month_num, year_num in monthly_tabs:
                inserted, skipped, skip_details = self._process_tab(
                    wb, tab_name, month_num, year_num, wb_def, dry_run
                )
                total_inserted += inserted
                total_skipped += skipped
                all_skipped_details.extend(skip_details)

            wb.close()

        # Summary
        self.stdout.write(f'\n{"=" * 70}')
        self.stdout.write(f'BACKFILL COMPLETE {"(DRY RUN)" if dry_run else ""}')
        self.stdout.write(f'  Rows inserted/upserted: {total_inserted}')
        self.stdout.write(f'  Rows skipped: {total_skipped}')

        if all_skipped_details:
            self.stdout.write(f'\n--- SKIPPED ROWS ({len(all_skipped_details)}) ---')
            for detail in all_skipped_details:
                self.stdout.write(f'  {detail}')

    def _build_sot_maps(self):
        """Build lookup maps from SOT view."""
        with connection.cursor() as c:
            c.execute('''SELECT pms_id, property_code, community_name, is_current_flag
                       FROM web_ai.vw_property_source_of_truth
                       WHERE pms_id IS NOT NULL
                       ORDER BY is_current_flag DESC, property_code''')
            rows = c.fetchall()

        # pms_id -> list of (code, name, is_current)
        from collections import defaultdict
        self.pms_to_codes = defaultdict(list)
        for pms_id, code, name, flag in rows:
            self.pms_to_codes[str(pms_id)].append({
                'code': int(code),
                'name': name,
                'current': flag == 'Y',
            })

        # name (normalized) -> (code, pms_id) for current properties
        self.name_to_code = {}
        with connection.cursor() as c:
            c.execute('''SELECT property_code, community_name, pms_id
                       FROM web_ai.vw_property_source_of_truth
                       WHERE is_current_flag = 'Y'
                       ORDER BY property_code''')
            for code, name, pms_id in c.fetchall():
                key = _normalize_name(name)
                self.name_to_code[key] = {
                    'code': int(code),
                    'pms_id': str(pms_id) if pms_id else None,
                    'name': name,
                }

    def _find_monthly_tabs(self, wb, wb_def):
        """Find and return monthly tabs as (tab_name, month_num, year_num) tuples."""
        tabs = []
        for sheet_name in wb.sheetnames:
            name_lower = sheet_name.strip().lower()

            if wb_def['tab_style'] == 'with_year':
                # "March 2021", "January 2023", etc.
                for mname, mnum in MONTH_NAMES.items():
                    if name_lower.startswith(mname):
                        # Extract year from tab name
                        parts = name_lower.split()
                        if len(parts) >= 2:
                            try:
                                year = int(parts[-1])
                                tabs.append((sheet_name, mnum, year))
                            except ValueError:
                                pass
                        break
            else:
                # "March", "January", etc.
                for mname, mnum in MONTH_NAMES.items():
                    if name_lower == mname:
                        tabs.append((sheet_name, mnum, wb_def['year']))
                        break

        # Sort by year, month
        tabs.sort(key=lambda t: (t[2], t[1]))
        return tabs

    def _resolve_property(self, prop_name, onesite_id_raw, wb_label, tab_name):
        """
        Resolve a property to (property_code, onesite_id, display_name) or None.

        Strategy:
        1. Check NAME_OVERRIDES for known sub-property name mappings
        2. If onesite_id is valid and maps to exactly one current code, use it
        3. If onesite_id maps to multiple codes (re-coded), use the current one
        4. Fall back to name-based lookup in SOT
        """
        norm_name = _normalize_name(prop_name)
        skip_reason = None

        # 1. Check name overrides (sub-properties with naming mismatches)
        if norm_name in NAME_OVERRIDES:
            code_str, display = NAME_OVERRIDES[norm_name]
            code = int(code_str)
            # Get the pms_id for this code
            pms_id = None
            for k, v in self.name_to_code.items():
                if v['code'] == code:
                    pms_id = v['pms_id']
                    break
            return code, pms_id or '', display

        # 2. Try OneSite ID lookup
        onesite_id = None
        if onesite_id_raw and str(onesite_id_raw) not in ('#N/A', 'None', '', '#REF!'):
            try:
                onesite_id = str(int(float(str(onesite_id_raw))))
            except (ValueError, TypeError):
                pass

        if onesite_id and onesite_id in self.pms_to_codes:
            mappings = self.pms_to_codes[onesite_id]
            current = [m for m in mappings if m['current']]
            if len(current) == 1:
                m = current[0]
                return m['code'], onesite_id, m['name']
            elif len(current) > 1:
                # Multiple current codes for same OneSite ID = true sub-properties
                # Try name matching among the candidates
                for m in current:
                    if _normalize_name(m['name']) == norm_name:
                        return m['code'], onesite_id, m['name']
                # Fuzzy: check if name contains a distinguishing keyword
                for m in current:
                    m_norm = _normalize_name(m['name'])
                    if any(w in norm_name for w in m_norm.split() if len(w) > 3):
                        if any(w in m_norm for w in norm_name.split() if len(w) > 3):
                            return m['code'], onesite_id, m['name']
                skip_reason = (f'OneSite {onesite_id} maps to multiple current codes '
                               f'{[m["code"] for m in current]}, name [{prop_name}] ambiguous')
            elif not current and mappings:
                # Only old/historical codes — use the one with highest code (most recent)
                m = max(mappings, key=lambda x: x['code'])
                return m['code'], onesite_id, m['name']

        # 3. Fall back to name-based lookup
        if norm_name in self.name_to_code:
            m = self.name_to_code[norm_name]
            return m['code'], m['pms_id'] or '', m['name']

        # 4. Not found
        if not skip_reason:
            skip_reason = f'No SOT match for name [{prop_name}] onesite=[{onesite_id_raw}]'

        return None, None, skip_reason

    def _process_tab(self, wb, tab_name, month_num, year_num, wb_def, dry_run):
        """Process one monthly tab. Returns (inserted_count, skipped_count, skip_details)."""
        ws = wb[tab_name]
        fiscal_period = f'{month_num:02d}{year_num}'
        last_day = calendar.monthrange(year_num, month_num)[1]
        report_date = date(year_num, month_num, last_day)

        inserted = 0
        skipped = 0
        skip_details = []
        rows_to_upsert = []

        # Walk columns from B onward
        col = 2
        while True:
            prop_name = ws.cell(row=3, column=col).value
            if not prop_name:
                # Check next column too (sometimes gaps)
                next_name = ws.cell(row=3, column=col + 1).value
                if not next_name:
                    break
                col += 1
                continue

            prop_name = str(prop_name).strip()
            if prop_name.lower() in ('portfolio occupancy', ''):
                col += 1
                continue

            onesite_id_raw = ws.cell(row=6, column=col).value
            collections_raw = ws.cell(row=8, column=col).value

            # Parse collected amount
            collected_amount = None
            if collections_raw is not None and str(collections_raw).strip():
                try:
                    val = str(collections_raw).replace(',', '').replace('$', '').strip()
                    if val and val not in ('#N/A', '#REF!', 'None'):
                        collected_amount = Decimal(val)
                except (InvalidOperation, ValueError):
                    pass

            if collected_amount is None:
                detail = (f'SKIP [{wb_def["label"]}] [{tab_name}] '
                          f'property=[{prop_name}] onesite=[{onesite_id_raw}] '
                          f'reason=No valid collected_amount (raw=[{collections_raw}])')
                skip_details.append(detail)
                skipped += 1
                col += 1
                continue

            # Resolve property
            code, onesite_id, resolved_name_or_reason = self._resolve_property(
                prop_name, onesite_id_raw, wb_def['label'], tab_name
            )

            if code is None:
                detail = (f'SKIP [{wb_def["label"]}] [{tab_name}] fp={fiscal_period} '
                          f'property=[{prop_name}] onesite=[{onesite_id_raw}] '
                          f'collected={collected_amount} reason={resolved_name_or_reason}')
                skip_details.append(detail)
                skipped += 1
                col += 1
                continue

            rows_to_upsert.append({
                'property_code': code,
                'onesite_id': str(onesite_id) if onesite_id else '',
                'property_name': resolved_name_or_reason,  # This is the display name
                'fiscal_period': fiscal_period,
                'report_date': report_date,
                'collected_amount': collected_amount,
                'gross_fee_amount': None,
            })

            col += 1

        # Upsert
        if rows_to_upsert and not dry_run:
            with connection.cursor() as c:
                for row in rows_to_upsert:
                    c.execute('''
                        INSERT INTO web_ai.management_fee_collected
                            (property_code, onesite_id, property_name, fiscal_period,
                             report_date, collected_amount, gross_fee_amount)
                        VALUES (%s, %s, %s, %s, %s, %s, %s)
                        ON CONFLICT (property_code, fiscal_period, report_date)
                        DO UPDATE SET
                            collected_amount = EXCLUDED.collected_amount,
                            property_name = EXCLUDED.property_name,
                            onesite_id = EXCLUDED.onesite_id
                    ''', [
                        row['property_code'], row['onesite_id'], row['property_name'],
                        row['fiscal_period'], row['report_date'],
                        row['collected_amount'], row['gross_fee_amount'],
                    ])
            inserted = len(rows_to_upsert)
        elif rows_to_upsert:
            inserted = len(rows_to_upsert)

        status = 'DRY' if dry_run else 'OK'
        self.stdout.write(
            f'  [{status}] {tab_name:20s} fp={fiscal_period} '
            f'inserted={inserted} skipped={skipped}'
        )
        return inserted, skipped, skip_details
