"""
Daily import of Management Fee Summary .xls files into management_fee_collected.

Reads all .xls files in a given folder, parses per-property totals, maps
OneSite IDs to Olympus property_codes via the SOT view, and upserts.

Usage:
    python manage.py import_management_fee "Z:/path/to/folder"
    python manage.py import_management_fee "Z:/path/to/folder" --dry-run
"""

import os
import re
from datetime import datetime
from decimal import Decimal, InvalidOperation

import xlrd
from django.core.management.base import BaseCommand, CommandError
from django.db import connection


class Command(BaseCommand):
    help = 'Import Management Fee Summary .xls files from a folder'

    def add_arguments(self, parser):
        parser.add_argument('folder', help='Path to folder containing .xls files')
        parser.add_argument('--dry-run', action='store_true',
                            help='Parse and report without writing to DB')

    def handle(self, *args, **options):
        folder = options['folder']
        dry_run = options['dry_run']

        if not os.path.isdir(folder):
            raise CommandError(f'Folder does not exist: {folder}')

        xls_files = sorted(f for f in os.listdir(folder) if f.lower().endswith('.xls'))
        if not xls_files:
            raise CommandError(f'No .xls files found in: {folder}')

        self.stdout.write(f'Found {len(xls_files)} .xls files in {folder}')

        # Build SOT lookup
        self.stdout.write('Loading SOT property mappings...')
        self._build_sot_maps()
        self.stdout.write(f'  {len(self.pms_to_codes)} OneSite IDs, '
                          f'{len(self.name_to_code)} names')

        imported = 0
        updated = 0
        skipped = 0
        errored = 0
        skip_details = []
        error_details = []

        for filename in xls_files:
            filepath = os.path.join(folder, filename)
            result = self._process_file(filepath, filename, dry_run)

            if result['status'] == 'imported':
                imported += 1
                self.stdout.write(
                    f'  [{"DRY" if dry_run else "NEW"}] {filename}  '
                    f'code={result["property_code"]} name={result["property_name"]} '
                    f'fp={result["fiscal_period"]} date={result["report_date"]} '
                    f'collected=${result["collected_amount"]:,.2f}'
                )
            elif result['status'] == 'updated':
                updated += 1
                self.stdout.write(
                    f'  [{"DRY" if dry_run else "UPD"}] {filename}  '
                    f'code={result["property_code"]} name={result["property_name"]} '
                    f'fp={result["fiscal_period"]} date={result["report_date"]} '
                    f'collected=${result["collected_amount"]:,.2f}'
                )
            elif result['status'] == 'skipped':
                skipped += 1
                skip_details.append(f'{filename}: {result["reason"]}')
                self.stdout.write(f'  [SKIP] {filename}  {result["reason"]}')
            elif result['status'] == 'error':
                errored += 1
                error_details.append(f'{filename}: {result["reason"]}')
                self.stderr.write(f'  [ERR]  {filename}  {result["reason"]}')

        # Summary
        self.stdout.write(f'\n{"=" * 60}')
        self.stdout.write(f'IMPORT COMPLETE {"(DRY RUN)" if dry_run else ""}')
        self.stdout.write(f'  New inserts:  {imported}')
        self.stdout.write(f'  Updates:      {updated}')
        self.stdout.write(f'  Skipped:      {skipped}')
        self.stdout.write(f'  Errors:       {errored}')

        if skip_details:
            self.stdout.write(f'\n--- SKIPPED ({len(skip_details)}) ---')
            for d in skip_details:
                self.stdout.write(f'  {d}')

        if error_details:
            self.stdout.write(f'\n--- ERRORS ({len(error_details)}) ---')
            for d in error_details:
                self.stderr.write(f'  {d}')

    def _build_sot_maps(self):
        """Build OneSite ID -> property_code lookup maps from SOT."""
        from collections import defaultdict

        with connection.cursor() as c:
            c.execute('''SELECT pms_id, property_code, community_name, is_current_flag
                       FROM web_ai.vw_property_source_of_truth
                       WHERE pms_id IS NOT NULL
                       ORDER BY is_current_flag DESC, property_code''')
            rows = c.fetchall()

        self.pms_to_codes = defaultdict(list)
        for pms_id, code, name, flag in rows:
            self.pms_to_codes[str(pms_id)].append({
                'code': int(code),
                'name': name,
                'current': flag == 'Y',
            })

        self.name_to_code = {}
        with connection.cursor() as c:
            c.execute('''SELECT property_code, community_name, pms_id
                       FROM web_ai.vw_property_source_of_truth
                       WHERE is_current_flag = 'Y'
                       ORDER BY property_code''')
            for code, name, pms_id in c.fetchall():
                self.name_to_code[name.strip().lower()] = {
                    'code': int(code),
                    'pms_id': str(pms_id) if pms_id else None,
                    'name': name,
                }

    def _process_file(self, filepath, filename, dry_run):
        """Parse one .xls file and upsert. Returns a result dict."""
        try:
            wb = xlrd.open_workbook(filepath)
        except Exception as e:
            return {'status': 'error', 'reason': f'Cannot open file: {e}'}

        ws = wb.sheet_by_index(0)
        if ws.nrows < 10:
            return {'status': 'error', 'reason': f'Too few rows ({ws.nrows})'}

        # --- Parse OneSite ID from filename ---
        onesite_id = self._parse_onesite_from_filename(filename)

        # --- Parse fiscal_period from row 4 col 17 ---
        fiscal_period = self._safe_cell(ws, 4, 17)
        if not fiscal_period or not re.match(r'^\d{5,6}$', str(fiscal_period).strip()):
            return {'status': 'error',
                    'reason': f'Malformed fiscal_period at R4C17: [{fiscal_period}]'}
        fiscal_period = str(fiscal_period).strip().zfill(6)

        # --- Parse report_date from row 2 col 0 ---
        report_date = self._parse_report_date(ws)
        if not report_date:
            return {'status': 'error',
                    'reason': f'Cannot parse report date from R2C0: [{self._safe_cell(ws, 2, 0)}]'}

        # --- Parse property name from header (row 1 col 8) ---
        header = self._safe_cell(ws, 1, 8)
        if not header or ' - ' not in str(header):
            return {'status': 'error',
                    'reason': f'Malformed header at R1C8: [{header}]'}
        prop_name_from_header = str(header).split(' - ')[-1].strip()

        # --- Parse Parameters line for sub-property detection (row 5 col 0) ---
        params_line = self._safe_cell(ws, 5, 0) or ''
        sub_prop_name, sub_prop_code = self._parse_sub_property(str(params_line))

        # --- Find TOTALS row ---
        collected_amount, gross_fee_amount = self._parse_totals(ws)
        if collected_amount is None:
            return {'status': 'skipped',
                    'reason': 'No TOTALS row found or collected_amount missing'}

        # --- Resolve property_code ---
        code, resolved_name, reason = self._resolve_property(
            onesite_id, prop_name_from_header, sub_prop_name, sub_prop_code
        )
        if code is None:
            return {'status': 'skipped', 'reason': reason}

        # --- Upsert ---
        was_update = False
        if not dry_run:
            with connection.cursor() as c:
                # Check if row exists
                c.execute('''SELECT id FROM web_ai.management_fee_collected
                           WHERE property_code = %s AND fiscal_period = %s AND report_date = %s''',
                          [code, fiscal_period, report_date])
                existing = c.fetchone()
                was_update = existing is not None

                c.execute('''
                    INSERT INTO web_ai.management_fee_collected
                        (property_code, onesite_id, property_name, fiscal_period,
                         report_date, collected_amount, gross_fee_amount)
                    VALUES (%s, %s, %s, %s, %s, %s, %s)
                    ON CONFLICT (property_code, fiscal_period, report_date)
                    DO UPDATE SET
                        collected_amount = EXCLUDED.collected_amount,
                        gross_fee_amount = EXCLUDED.gross_fee_amount,
                        property_name = EXCLUDED.property_name,
                        onesite_id = EXCLUDED.onesite_id
                ''', [
                    code, str(onesite_id) if onesite_id else '',
                    resolved_name, fiscal_period, report_date,
                    collected_amount, gross_fee_amount,
                ])

        return {
            'status': 'updated' if was_update else 'imported',
            'property_code': code,
            'property_name': resolved_name,
            'onesite_id': onesite_id,
            'fiscal_period': fiscal_period,
            'report_date': report_date,
            'collected_amount': float(collected_amount),
            'gross_fee_amount': float(gross_fee_amount) if gross_fee_amount else None,
        }

    def _parse_onesite_from_filename(self, filename):
        """Extract OneSite ID from filename like '5591489_1818 Church_...'."""
        m = re.match(r'^(\d+)_', filename)
        return m.group(1) if m else None

    def _parse_report_date(self, ws):
        """Parse date from row 2 col 0 timestamp string."""
        raw = self._safe_cell(ws, 2, 0)
        if not raw:
            return None
        raw = str(raw).strip()
        # Try common formats: "03/25/2026   5:21:50PM", "03/25/2026  12:26:13PM"
        for fmt in ('%m/%d/%Y %I:%M:%S%p', '%m/%d/%Y  %I:%M:%S%p',
                    '%m/%d/%Y   %I:%M:%S%p', '%m/%d/%Y    %I:%M:%S%p'):
            try:
                dt = datetime.strptime(raw.replace('   ', '  ').replace('  ', ' ').strip(), fmt)
                return dt.date()
            except ValueError:
                continue
        # Fallback: just parse the date portion
        m = re.match(r'(\d{2}/\d{2}/\d{4})', raw)
        if m:
            try:
                return datetime.strptime(m.group(1), '%m/%d/%Y').date()
            except ValueError:
                pass
        return None

    def _parse_sub_property(self, params_line):
        """
        Parse sub-property from the Parameters line.
        Returns (sub_property_name, olympus_code_from_name) or (None, None).

        Examples:
          "Parameters: ... Property Name: ALL"        -> (None, None)
          "Parameters: ... Property Name: 302 Santa Monica" -> ("302 Santa Monica", 302)
          "Parameters: ... Property Name: 354 Olympus Alameda" -> ("354 Olympus Alameda", 354)
        """
        m = re.search(r'Property Name:\s*(.+?)$', params_line.strip())
        if not m:
            return None, None
        prop_name = m.group(1).strip()
        if prop_name.upper() == 'ALL' or not prop_name:
            return None, None

        # Check if it starts with a numeric code
        code_m = re.match(r'^(\d+)\s+', prop_name)
        if code_m:
            return prop_name, int(code_m.group(1))
        return prop_name, None

    def _parse_totals(self, ws):
        """Find TOTALS row and extract collected_amount and gross_fee_amount."""
        totals_row = None
        for row in range(ws.nrows - 1, max(ws.nrows - 15, 0), -1):
            if str(ws.cell_value(row, 0)).strip() == 'TOTALS':
                totals_row = row
                break

        if totals_row is None:
            return None, None

        # Values are in the row AFTER TOTALS
        data_row = totals_row + 1
        if data_row >= ws.nrows:
            return None, None

        collected = self._parse_numeric(ws.cell_value(data_row, 11))
        gross = self._parse_numeric(ws.cell_value(data_row, 7))

        return collected, gross

    def _parse_numeric(self, val):
        """Parse a numeric value, returning Decimal or None."""
        if val is None or str(val).strip() == '':
            return None
        try:
            cleaned = str(val).replace(',', '').replace('$', '').strip()
            return Decimal(cleaned)
        except (InvalidOperation, ValueError):
            return None

    def _resolve_property(self, onesite_id, header_name, sub_prop_name, sub_prop_code):
        """
        Resolve to (property_code, display_name, None) or (None, None, reason).

        For sub-properties, sub_prop_code (parsed from Parameters line) is the
        Olympus property_code directly — use it if it validates against SOT.
        """
        # --- Sub-property: code embedded in Parameters line ---
        if sub_prop_code is not None:
            # Validate that this code exists in SOT for this OneSite ID
            if onesite_id and onesite_id in self.pms_to_codes:
                for m in self.pms_to_codes[onesite_id]:
                    if m['code'] == sub_prop_code:
                        return m['code'], m['name'], None
            # Code exists in SOT but maybe without OneSite ID match
            for key, m in self.name_to_code.items():
                if m['code'] == sub_prop_code:
                    return m['code'], m['name'], None

            return None, None, (
                f'Sub-property code {sub_prop_code} from Parameters line '
                f'not found in SOT (onesite={onesite_id}, header={header_name})'
            )

        # --- Normal property: single OneSite ID ---
        if not onesite_id:
            return None, None, (
                f'No OneSite ID parseable from filename and no sub-property code '
                f'(header={header_name})'
            )

        if onesite_id not in self.pms_to_codes:
            # Fallback: SOT may have the property but no pms_id linked yet
            # (e.g. new acquisitions).  Match by header property_name.
            if header_name:
                _hn = header_name.strip().lower()
                if _hn in self.name_to_code:
                    m = self.name_to_code[_hn]
                    return m['code'], m['name'], None
            return None, None, (
                f'OneSite ID {onesite_id} not found in SOT and header name '
                f'[{header_name}] did not match any current SOT property'
            )

        mappings = self.pms_to_codes[onesite_id]
        current = [m for m in mappings if m['current']]

        if len(current) == 1:
            m = current[0]
            return m['code'], m['name'], None

        if len(current) > 1:
            # Ambiguous: multiple current codes for this OneSite ID
            # This should only happen for true sub-properties, and those should
            # have been caught by the sub_prop_code branch above.
            # If we reach here, the Parameters line said "ALL" but the OneSite ID
            # maps to multiple sub-properties — this is an error in the source data.
            codes = [m['code'] for m in current]
            return None, None, (
                f'AMBIGUOUS: OneSite {onesite_id} maps to multiple current codes {codes} '
                f'but Parameters line says ALL/no sub-property '
                f'(header={header_name}). Cannot choose — skipping.'
            )

        # Only historical codes
        if mappings:
            m = max(mappings, key=lambda x: x['code'])
            return m['code'], m['name'], None

        return None, None, f'OneSite {onesite_id} has no mappings in SOT'

    def _safe_cell(self, ws, row, col):
        """Safely read a cell value, returning None if out of bounds."""
        if row >= ws.nrows or col >= ws.ncols:
            return None
        v = ws.cell_value(row, col)
        return v if v != '' else None
