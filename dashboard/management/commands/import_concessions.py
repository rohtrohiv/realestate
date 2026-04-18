"""
Import OneSite Rents Concessions XLS files into ConcessionByUnit and
ConcessionProjectionByUnit tables.

Source:  Z:\\BI_Reports\\Home Office Groups - BI Reports\\{pms_id}_{PropertyName}_Concessions.xls
Updated: Daily

Usage:
    # Import all Concessions files from the default directory
    python manage.py import_concessions

    # Import a single file
    python manage.py import_concessions --file "Z:\\BI_Reports\\...\\3184421_Odyssey Lake_Concessions.xls"

    # Dry-run (parse only, no DB writes)
    python manage.py import_concessions --dry-run

Change-tracking (ConcessionByUnit):
    Lookup by (pms_id, bldg_unit) where is_current=True.
    - If lease_start_date shifted >14 days AND move_in_date is not NULL
      → old record marked is_current=False, new record inserted.
    - Otherwise → existing record updated in place (last_update_date refreshed).
    - New unit → inserted.

Projection (ConcessionProjectionByUnit):
    Upserted by (pms_id, bldg_unit, projection_year, projection_month, is_future).
"""

import glob
import os
import re
from datetime import date, datetime, timedelta
from decimal import Decimal, InvalidOperation

import xlrd
from django.core.management.base import BaseCommand
from django.db import transaction
from django.utils import timezone

from dashboard.models import ConcessionByUnit, ConcessionProjectionByUnit

DEFAULT_DIR = r'Z:\BI_Reports\Home Office Groups - BI Reports'

# ── XLS column positions (consistent across all properties) ──────────────

# Concessions by Unit section
CU_BLDG_UNIT = 1
CU_FLOORPLAN = 5
CU_NAME      = 12
CU_MOVEIN    = 21   # Excel date serial
CU_LEASE_START = 24  # Excel date serial
CU_TOTAL_AMT = 26
CU_REMAINING = 30
CU_END_DATE  = 34   # string, may have trailing *
CU_LEASE_TERM = 38
CU_MARKET_RENT = 41
CU_LEASE_RENT = 45
CU_CURRENT_MONTH = 50

# Projection by Unit section
PU_BLDG_UNIT = 1
PU_FLOORPLAN = 2
PU_NAME      = 9     # header says col 7, data lives at 9
PU_MONTH_COLS = [18, 19, 22, 25, 27, 29, 32, 35, 38, 41, 43, 45]
PU_FUTURE    = 48

MONTH_ABBR = {
    'jan': 1, 'feb': 2, 'mar': 3, 'apr': 4, 'may': 5, 'jun': 6,
    'jul': 7, 'aug': 8, 'sep': 9, 'oct': 10, 'nov': 11, 'dec': 12,
}


class Command(BaseCommand):
    help = 'Import OneSite Rents Concessions XLS files'

    def add_arguments(self, parser):
        parser.add_argument('--file', type=str, default=None,
                            help='Path to a single Concessions XLS file')
        parser.add_argument('--dry-run', action='store_true',
                            help='Parse and report only; no DB writes')

    # ── helpers ───────────────────────────────────────────────────────────

    @staticmethod
    def _parse_filename(filepath):
        """Extract pms_id and property_name from filename like
        3184421_Odyssey Lake_Concessions.xls."""
        base = os.path.basename(filepath)
        m = re.match(r'^(\d+)_(.+?)_Concessions\.xls$', base, re.IGNORECASE)
        if not m:
            return None, None
        return m.group(1), m.group(2)

    @staticmethod
    def _excel_date(value, datemode):
        """Convert Excel serial number to a Python date, or None."""
        if not value:
            return None
        try:
            serial = float(value)
        except (ValueError, TypeError):
            return None
        if serial <= 0:
            return None
        try:
            tup = xlrd.xldate_as_tuple(serial, datemode)
            return date(tup[0], tup[1], tup[2])
        except Exception:
            return None

    @staticmethod
    def _parse_conc_end_date(raw):
        """Parse conc end-date string like '04/01/2026' or '12/31/2099*'.
        Returns (date_or_None, is_extended_bool)."""
        if not raw or not str(raw).strip():
            return None, False
        s = str(raw).strip()
        extended = s.endswith('*')
        s = s.rstrip('*').strip()
        try:
            dt = datetime.strptime(s, '%m/%d/%Y')
            return dt.date(), extended
        except ValueError:
            return None, extended

    @staticmethod
    def _dec(value):
        """Safely convert a numeric cell value to Decimal, or None."""
        if value == '' or value is None:
            return None
        try:
            return Decimal(str(value)).quantize(Decimal('0.01'))
        except (InvalidOperation, ValueError):
            return None

    @staticmethod
    def _parse_month_header(header_str):
        """Parse 'Apr 26' → (2026, 4).  Returns (year, month) or None."""
        if not header_str or not str(header_str).strip():
            return None
        parts = str(header_str).strip().split()
        if len(parts) != 2:
            return None
        abbr = parts[0].lower()[:3]
        month = MONTH_ABBR.get(abbr)
        if not month:
            return None
        try:
            yr = int(parts[1])
            yr = yr + 2000 if yr < 100 else yr
        except ValueError:
            return None
        return (yr, month)

    # ── XLS parsing ──────────────────────────────────────────────────────

    def _parse_xls(self, filepath):
        """Parse one Concessions XLS.
        Returns (report_date, concession_rows, projection_rows)."""
        wb = xlrd.open_workbook(filepath)
        ws = wb.sheet_by_index(0)
        datemode = wb.datemode

        # Report date from row 3, col 13 (e.g. '04/16/2026')
        report_date = None
        raw_date = str(ws.cell_value(3, 13)).strip()
        if raw_date:
            try:
                report_date = datetime.strptime(raw_date, '%m/%d/%Y').date()
            except ValueError:
                pass

        conc_rows = []
        proj_rows = []

        # We need the projection month headers (they're dynamic)
        proj_month_map = {}   # col_index → (year, month)

        section = None  # 'conc' or 'proj'

        for r in range(ws.nrows):
            marker = str(ws.cell_value(r, 1)).strip()

            # Section detection
            if 'Concessions by Unit' in marker:
                section = 'conc'
                continue
            if marker.startswith('Projection by Unit'):
                section = 'proj'
                continue
            if 'Concessions by Floorplan' in marker or 'Projection by Floorplan' in marker:
                section = None
                continue
            if 'Totals:' in marker:
                continue

            if section == 'proj' and not proj_month_map:
                # Look for the header row with month labels
                for ci in PU_MONTH_COLS:
                    if ci < ws.ncols:
                        hv = ws.cell_value(r, ci)
                        parsed = self._parse_month_header(hv)
                        if parsed:
                            proj_month_map[ci] = parsed
                # Also check if this row IS the header row (has 'Bldg/Unit' or month labels)
                if proj_month_map:
                    continue
                # Could be a "- continued -" page repeating headers
                v1 = str(ws.cell_value(r, 1)).strip()
                if v1 in ('Bldg/Unit', 'Unit') or '- continued -' in str(ws.cell_value(r, 6)):
                    continue

            if section == 'conc':
                # Skip header/blank rows
                bldg_unit = str(ws.cell_value(r, CU_BLDG_UNIT)).strip()
                if not bldg_unit or bldg_unit in ('Bldg/Unit', 'Unit', ''):
                    continue
                # Skip header-like rows
                name = str(ws.cell_value(r, CU_NAME)).strip()
                if not name:
                    continue

                move_in = self._excel_date(ws.cell_value(r, CU_MOVEIN), datemode)
                lease_start = self._excel_date(ws.cell_value(r, CU_LEASE_START), datemode)
                end_raw = ws.cell_value(r, CU_END_DATE) if CU_END_DATE < ws.ncols else ''
                conc_end, extended = self._parse_conc_end_date(end_raw)

                conc_rows.append({
                    'bldg_unit': bldg_unit,
                    'floorplan': str(ws.cell_value(r, CU_FLOORPLAN)).strip(),
                    'resident_name': name,
                    'move_in_date': move_in,
                    'lease_start_date': lease_start,
                    'total_conc_amount': self._dec(ws.cell_value(r, CU_TOTAL_AMT)),
                    'total_conc_remaining': self._dec(ws.cell_value(r, CU_REMAINING)),
                    'conc_end_date': conc_end,
                    'conc_end_date_extended': extended,
                    'lease_term': int(ws.cell_value(r, CU_LEASE_TERM)) if ws.cell_value(r, CU_LEASE_TERM) else None,
                    'market_rent': self._dec(ws.cell_value(r, CU_MARKET_RENT)),
                    'lease_rent': self._dec(ws.cell_value(r, CU_LEASE_RENT)),
                    'current_month_conc': self._dec(ws.cell_value(r, CU_CURRENT_MONTH)),
                })

            elif section == 'proj' and proj_month_map:
                bldg_unit = str(ws.cell_value(r, PU_BLDG_UNIT)).strip()
                if not bldg_unit or bldg_unit in ('Bldg/Unit', 'Unit', ''):
                    continue
                # Check for valid data (skip sub-headers on continuation pages)
                floorplan = str(ws.cell_value(r, PU_FLOORPLAN)).strip()
                # Try name at col 9 first (where data actually lives), fall back to col 7
                name = str(ws.cell_value(r, PU_NAME)).strip()
                if not name and PU_NAME != 7:
                    name = str(ws.cell_value(r, 7)).strip()

                # Monthly amounts
                for ci, (yr, mo) in proj_month_map.items():
                    val = self._dec(ws.cell_value(r, ci))
                    if val and val != 0:
                        proj_rows.append({
                            'bldg_unit': bldg_unit,
                            'floorplan': floorplan,
                            'resident_name': name,
                            'projection_year': yr,
                            'projection_month': mo,
                            'amount': val,
                            'is_future': False,
                        })

                # Future column
                if PU_FUTURE < ws.ncols:
                    future_val = self._dec(ws.cell_value(r, PU_FUTURE))
                    if future_val and future_val != 0:
                        proj_rows.append({
                            'bldg_unit': bldg_unit,
                            'floorplan': floorplan,
                            'resident_name': name,
                            'projection_year': 9999,
                            'projection_month': 1,
                            'amount': future_val,
                            'is_future': True,
                        })

        return report_date, conc_rows, proj_rows

    # ── change-tracking upsert ───────────────────────────────────────────

    def _upsert_concessions(self, pms_id, property_name, report_date, rows):
        """Apply change-tracking logic for ConcessionByUnit rows."""
        now = timezone.now()
        inserted = 0
        updated = 0
        versioned = 0

        # Pre-fetch all current records for this property
        current_qs = ConcessionByUnit.objects.filter(
            pms_id=pms_id, is_current=True
        )
        current_map = {}  # bldg_unit → model instance
        for obj in current_qs:
            current_map[obj.bldg_unit] = obj

        # Track which units we saw in this import (to leave untouched ones alone)
        seen_units = set()

        for row in rows:
            bu = row['bldg_unit']
            seen_units.add(bu)
            existing = current_map.get(bu)

            if existing:
                # Check the 14-day lease-start shift rule
                new_ls = row['lease_start_date']
                old_ls = existing.lease_start_date
                create_new = False

                if new_ls and old_ls and row['move_in_date'] is not None:
                    delta = abs((new_ls - old_ls).days)
                    if delta > 14:
                        create_new = True

                if create_new:
                    # Mark old as superseded
                    existing.is_current = False
                    existing.last_update_date = now
                    existing.save(update_fields=['is_current', 'last_update_date'])
                    versioned += 1
                    # Fall through to insert below
                else:
                    # Update in place
                    for field, val in row.items():
                        setattr(existing, field, val)
                    existing.property_name = property_name
                    existing.report_date = report_date
                    existing.last_update_date = now
                    existing.save()
                    updated += 1
                    continue

            # Insert new record
            ConcessionByUnit.objects.create(
                pms_id=pms_id,
                property_name=property_name,
                site_id_property_unit_number=f'{pms_id}_{bu}',
                report_date=report_date,
                is_current=True,
                **row,
            )
            inserted += 1

        return inserted, updated, versioned

    def _upsert_projections(self, pms_id, property_name, report_date, rows):
        """Bulk upsert ConcessionProjectionByUnit rows."""
        # Deduplicate: keep last occurrence for each (bldg_unit, year, month, is_future)
        deduped = {}
        for row in rows:
            key = (row['bldg_unit'], row['projection_year'],
                   row['projection_month'], row['is_future'])
            deduped[key] = row
        rows = list(deduped.values())

        objs = []
        for row in rows:
            objs.append(ConcessionProjectionByUnit(
                pms_id=pms_id,
                property_name=property_name,
                bldg_unit=row['bldg_unit'],
                site_id_property_unit_number=f"{pms_id}_{row['bldg_unit']}",
                floorplan=row['floorplan'],
                resident_name=row['resident_name'],
                projection_year=row['projection_year'],
                projection_month=row['projection_month'],
                amount=row['amount'],
                is_future=row['is_future'],
                report_date=report_date,
            ))

        if not objs:
            return 0

        batch_size = 500
        total = 0
        for i in range(0, len(objs), batch_size):
            chunk = objs[i:i + batch_size]
            ConcessionProjectionByUnit.objects.bulk_create(
                chunk,
                update_conflicts=True,
                unique_fields=['pms_id', 'bldg_unit', 'projection_year',
                               'projection_month', 'is_future'],
                update_fields=['property_name', 'floorplan', 'resident_name',
                               'amount', 'report_date', 'last_update_date',
                               'site_id_property_unit_number'],
            )
            total += len(chunk)
        return total

    # ── main handle ──────────────────────────────────────────────────────

    def handle(self, *args, **options):
        dry_run = options['dry_run']
        single_file = options.get('file')

        if single_file:
            files = [single_file]
        else:
            pattern = os.path.join(DEFAULT_DIR, '*_Concessions.xls')
            files = sorted(glob.glob(pattern))

        if not files:
            self.stderr.write('No Concessions XLS files found.')
            return

        self.stdout.write(f'Found {len(files)} file(s) to process.')

        total_conc_ins = total_conc_upd = total_conc_ver = 0
        total_proj = 0
        errors = []

        for filepath in files:
            pms_id, prop_name = self._parse_filename(filepath)
            if not pms_id:
                errors.append(f'  SKIP  Cannot parse filename: {os.path.basename(filepath)}')
                continue

            try:
                report_date, conc_rows, proj_rows = self._parse_xls(filepath)
            except Exception as e:
                errors.append(f'  ERROR  {pms_id} {prop_name}: {e}')
                continue

            if not report_date:
                errors.append(f'  SKIP  No report date in {pms_id} {prop_name}')
                continue

            label = f'{pms_id} {prop_name}'

            if dry_run:
                self.stdout.write(
                    f'  [DRY] {label}: {len(conc_rows)} concessions, '
                    f'{len(proj_rows)} projection rows (report {report_date})')
                total_conc_ins += len(conc_rows)
                total_proj += len(proj_rows)
                continue

            try:
                with transaction.atomic():
                    ins, upd, ver = self._upsert_concessions(
                        pms_id, prop_name, report_date, conc_rows)
                    proj_ct = self._upsert_projections(
                        pms_id, prop_name, report_date, proj_rows)
            except Exception as e:
                errors.append(f'  ERROR  {label}: {e}')
                continue

            self.stdout.write(
                f'  {label}: conc +{ins} ~{upd} v{ver} | proj {proj_ct}')
            total_conc_ins += ins
            total_conc_upd += upd
            total_conc_ver += ver
            total_proj += proj_ct

        self.stdout.write('')
        if dry_run:
            self.stdout.write(
                f'DRY RUN totals: {total_conc_ins} concession rows, '
                f'{total_proj} projection rows')
        else:
            self.stdout.write(
                f'Totals: concessions +{total_conc_ins} new, ~{total_conc_upd} updated, '
                f'v{total_conc_ver} versioned | projections {total_proj}')

        if errors:
            self.stdout.write('')
            for e in errors:
                self.stderr.write(e)
