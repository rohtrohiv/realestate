"""
Import LivCor Box Score Summary weekly reports into web_ai.livcor_weekly_report.

Usage:
    python manage.py import_livcor_weekly                          # default dir
    python manage.py import_livcor_weekly --dir "Z:/path/to/dir"  # custom dir
    python manage.py import_livcor_weekly --file "Z:/path/file.xlsx"  # single file
    python manage.py import_livcor_weekly --dry-run               # preview only

Each xlsx file has 3 sections:
  - Availability      (starts at the header row after "Availability")
  - Resident Activity (starts at the header row after "Resident Activity")
  - Conversion Ratios (starts at the header row after "Conversion Ratios")

Week dates are parsed from row 3: "Date: MM/DD/YYYY - MM/DD/YYYY"
week_start is computed as week_end - 6 days to avoid the typo in some files.
"""

import os
import re
from datetime import date, timedelta, datetime

from django.core.management.base import BaseCommand, CommandError
from django.db import connection

DEFAULT_DIR = r"Z:\Monday Reports\Sat_Fri_Report"

# Skip rows where Code looks like an entity/investor (starts with p or non-numeric)
_NUMERIC_RE = re.compile(r'^\d+$')


def _int(v, default=0):
    try:
        return int(float(v)) if v not in (None, '', ' ') else default
    except (ValueError, TypeError):
        return default


def _float(v, default=0.0):
    try:
        return float(v) if v not in (None, '', ' ') else default
    except (ValueError, TypeError):
        return default


def parse_file(path):
    """Parse one Box Score Summary xlsx. Returns (week_start, week_end, list[dict])."""
    try:
        import openpyxl
    except ImportError:
        raise CommandError("openpyxl is required: pip install openpyxl")

    wb = openpyxl.load_workbook(path, read_only=True, data_only=True)
    ws = wb.active
    rows = [list(r) for r in ws.iter_rows(values_only=True)]

    # ── Parse week dates from row 3 ──
    date_str = rows[2][0] or ''
    m = re.search(r'(\d{1,2}/\d{1,2}/\d{4})\s*-\s*(\d{1,2}/\d{1,2}/\d{4})', str(date_str))
    if not m:
        raise CommandError(f"Cannot parse date from: {date_str!r}")
    week_end = datetime.strptime(m.group(2), '%m/%d/%Y').date()
    week_start = week_end - timedelta(days=6)

    # ── Find section start rows ──
    def find_section(label):
        for i, row in enumerate(rows):
            if row[0] and str(row[0]).strip().lower() == label.lower():
                # Next row is the header, data starts after that
                return i + 2   # i+1 = header, i+2 = first data row
        return None

    avail_start  = find_section('Availability')
    resact_start = find_section('Resident Activity')
    conv_start   = find_section('Conversion Ratios')

    if not all([avail_start, resact_start, conv_start]):
        raise CommandError(f"Could not find all sections in {path}")

    # ── Parse a section into dict keyed by entrata_code ──
    def parse_section(start, end, col_names):
        result = {}
        for row in rows[start:end]:
            code = str(row[0]).strip() if row[0] else ''
            if not _NUMERIC_RE.match(code):
                continue
            d = {'entrata_code': code, 'property_name': str(row[1] or '').strip()}
            for i, col in enumerate(col_names, start=2):
                if col and i < len(row):
                    d[col] = row[i]
            result[code] = d
        return result

    # Availability columns (indices 2-17)
    avail_cols = [
        'units', 'avg_sqft', 'avg_rent',
        'occupied_no_notice', 'vacant_rented', 'vacant_unrented',
        'notice_rented', 'notice_unrented', 'available',
        'model', 'down', 'admin',
        'occupied_pct', 'occupied_w_nonrev_pct', 'leased_pct', 'trend_pct',
    ]
    avail = parse_section(avail_start, resact_start - 2, avail_cols)

    # Resident Activity columns (indices 2-17)
    resact_cols = [
        'units_ra', 'move_ins', 'reverse_move_ins', 'move_outs', 'cancel_move_out',
        'notice_skip_early_term', 'cancel_notice', 'rented',
        'canceled_application', 'denied_application', 'unit_transfer',
        'month_to_month', 'renewals', 'cancel_move_in', 'evict', 'cancel_eviction',
    ]
    resact = parse_section(resact_start, conv_start - 2, resact_cols)

    # Conversion Ratio columns (indices 2-19)
    conv_cols = [
        'calls', 'walk_in', 'email', 'other', 'text', 'web', 'chat',
        'unique_first_contact', 'shows', 'applied', 'approved',
        'gross_conv_ratio', 'unique_shows', 'qual_conv_ratio',
        'denied', 'cancels', 're_apply', 'net_conv_ratio',
    ]
    conv = parse_section(conv_start, len(rows), conv_cols)

    # ── Merge all 3 sections by entrata_code ──
    records = []
    all_codes = set(avail) | set(resact) | set(conv)
    for code in all_codes:
        a = avail.get(code, {})
        r = resact.get(code, {})
        c = conv.get(code, {})
        name = a.get('property_name') or r.get('property_name') or c.get('property_name') or ''
        records.append({
            'entrata_code':        code,
            'property_name':       name,
            'week_start':          week_start,
            'week_end':            week_end,
            # Availability
            'units':               _int(a.get('units')),
            'occupied_no_notice':  _int(a.get('occupied_no_notice')),
            'vacant_rented':       _int(a.get('vacant_rented')),
            'vacant_unrented':     _int(a.get('vacant_unrented')),
            'notice_rented':       _int(a.get('notice_rented')),
            'notice_unrented':     _int(a.get('notice_unrented')),
            'available':           _int(a.get('available')),
            'down':                _int(a.get('down')),
            'occupied_pct':        _float(a.get('occupied_pct')),
            'leased_pct':          _float(a.get('leased_pct')),
            # Resident Activity
            'move_ins':            _int(r.get('move_ins')),
            'move_outs':           _int(r.get('move_outs')),
            'rented':              _int(r.get('rented')),
            'canceled_application':_int(r.get('canceled_application')),
            'denied_application':  _int(r.get('denied_application')),
            'month_to_month':      _int(r.get('month_to_month')),
            'renewals':            _int(r.get('renewals')),
            # Conversion Ratios
            'shows':               _int(c.get('shows')),
            'applied':             _int(c.get('applied')),
            'approved':            _int(c.get('approved')),
            'gross_conv_ratio':    _float(c.get('gross_conv_ratio')),
            'denied':              _int(c.get('denied')),
            'cancels':             _int(c.get('cancels')),
            'net_conv_ratio':      _float(c.get('net_conv_ratio')),
        })

    return week_start, week_end, records


def upsert_records(records, dry_run=False):
    """Upsert records into web_ai.livcor_weekly_report. Returns (inserted, updated)."""
    if not records:
        return 0, 0

    sql = '''
        INSERT INTO web_ai.livcor_weekly_report (
            entrata_code, property_name, week_start, week_end,
            units, occupied_no_notice, vacant_rented, vacant_unrented,
            notice_rented, notice_unrented, available, down,
            occupied_pct, leased_pct,
            move_ins, move_outs, rented, canceled_application, denied_application,
            month_to_month, renewals,
            shows, applied, approved, gross_conv_ratio, denied, cancels, net_conv_ratio,
            imported_at
        ) VALUES (
            %s, %s, %s, %s,
            %s, %s, %s, %s,
            %s, %s, %s, %s,
            %s, %s,
            %s, %s, %s, %s, %s,
            %s, %s,
            %s, %s, %s, %s, %s, %s, %s,
            NOW()
        )
        ON CONFLICT (entrata_code, week_end) DO UPDATE SET
            property_name       = EXCLUDED.property_name,
            week_start          = EXCLUDED.week_start,
            units               = EXCLUDED.units,
            occupied_no_notice  = EXCLUDED.occupied_no_notice,
            vacant_rented       = EXCLUDED.vacant_rented,
            vacant_unrented     = EXCLUDED.vacant_unrented,
            notice_rented       = EXCLUDED.notice_rented,
            notice_unrented     = EXCLUDED.notice_unrented,
            available           = EXCLUDED.available,
            down                = EXCLUDED.down,
            occupied_pct        = EXCLUDED.occupied_pct,
            leased_pct          = EXCLUDED.leased_pct,
            move_ins            = EXCLUDED.move_ins,
            move_outs           = EXCLUDED.move_outs,
            rented              = EXCLUDED.rented,
            canceled_application= EXCLUDED.canceled_application,
            denied_application  = EXCLUDED.denied_application,
            month_to_month      = EXCLUDED.month_to_month,
            renewals            = EXCLUDED.renewals,
            shows               = EXCLUDED.shows,
            applied             = EXCLUDED.applied,
            approved            = EXCLUDED.approved,
            gross_conv_ratio    = EXCLUDED.gross_conv_ratio,
            denied              = EXCLUDED.denied,
            cancels             = EXCLUDED.cancels,
            net_conv_ratio      = EXCLUDED.net_conv_ratio,
            imported_at         = NOW()
    '''

    if dry_run:
        return len(records), 0

    with connection.cursor() as cursor:
        params = [
            (
                rec['entrata_code'], rec['property_name'],
                rec['week_start'], rec['week_end'],
                rec['units'], rec['occupied_no_notice'],
                rec['vacant_rented'], rec['vacant_unrented'],
                rec['notice_rented'], rec['notice_unrented'],
                rec['available'], rec['down'],
                rec['occupied_pct'], rec['leased_pct'],
                rec['move_ins'], rec['move_outs'], rec['rented'],
                rec['canceled_application'], rec['denied_application'],
                rec['month_to_month'], rec['renewals'],
                rec['shows'], rec['applied'], rec['approved'],
                rec['gross_conv_ratio'], rec['denied'],
                rec['cancels'], rec['net_conv_ratio'],
            )
            for rec in records
        ]
        cursor.executemany(sql, params)

    return len(records), 0


class Command(BaseCommand):
    help = 'Import LivCor Box Score Summary xlsx files into web_ai.livcor_weekly_report'

    def add_arguments(self, parser):
        parser.add_argument('--dir',  default=DEFAULT_DIR, help='Directory containing xlsx files')
        parser.add_argument('--file', default=None,        help='Import a single file')
        parser.add_argument('--dry-run', action='store_true', help='Parse only, do not write to DB')

    def handle(self, *args, **options):
        dry_run = options['dry_run']
        single  = options['file']

        if single:
            files = [single]
        else:
            d = options['dir']
            if not os.path.isdir(d):
                raise CommandError(f"Directory not found: {d}")
            files = [
                os.path.join(d, f) for f in sorted(os.listdir(d))
                if f.lower().endswith('.xlsx') and 'box_score' in f.lower()
            ]

        if not files:
            self.stdout.write(self.style.WARNING("No Box Score xlsx files found."))
            return

        total_rows = 0
        for path in files:
            fname = os.path.basename(path)
            try:
                week_start, week_end, records = parse_file(path)
                n, _ = upsert_records(records, dry_run=dry_run)
                total_rows += n
                status = 'DRY RUN' if dry_run else 'imported'
                self.stdout.write(
                    self.style.SUCCESS(
                        f"  {fname}: {week_start} - {week_end}  =>  {n} properties {status}"
                    )
                )
            except Exception as e:
                self.stdout.write(self.style.ERROR(f"  {fname}: ERROR — {e}"))

        verb = 'Would import' if dry_run else 'Imported'
        self.stdout.write(self.style.SUCCESS(f"\n{verb} {total_rows} total property-week rows."))
