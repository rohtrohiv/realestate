"""
Management command: import_rental_income

Default source of truth: Budget Comparison XLSX files (Finals) from
    C:/Users/CharlotteRamirez/OneDrive - Olympus Property/Commissions/LIV/

Each property has a subfolder like "{Property} - Accounting/{year}/Finals/"
containing files like "MM.YY PropertyName Finals.xlsx", each with a
"Budget Comparison-{propnum}" sheet.

Running with no arguments (or --bc-dir) imports from Budget Comparison files
into RentalIncomeProperty. LIV Monthly Rental Income Review files can still
be imported explicitly via --file or --liv-dir, but are not the default.

Usage
-----
    # Default: import all Finals files from current year
    python manage.py import_rental_income

    # Custom BC directory
    python manage.py import_rental_income --bc-dir "C:/Users/CharlotteRamirez/OneDrive - Olympus Property/Commissions/LIV/"

    # Import a specific LIV Monthly Rental Income Review file (also imports PIVOTS)
    python manage.py import_rental_income --file "Z:/Charlotte/Monthly Rental Income Review/LIV Monthly Rental Income Review 202602.xlsx"

    # Import all LIV files in a directory
    python manage.py import_rental_income --liv-dir "Z:/Charlotte/Monthly Rental Income Review/"

    # Import both sources
    python manage.py import_rental_income --all
"""

import re
import glob
import os
from datetime import date, datetime

from django.core.management.base import BaseCommand, CommandError
from django.db import transaction

try:
    import openpyxl
except ImportError:
    openpyxl = None

from dashboard.models import RentalIncomePivot, RentalIncomeProperty
from dashboard.models import OlympusLeaseTrendAnalysis

PORTFOLIO_XLSX = os.path.join(
    os.path.dirname(os.path.abspath(__file__)),
    '..', '..', '..',
    'Olympus Portfolio of Real Estate Owned and Managed.xlsx',
)


def _build_portfolio_city_map():
    """Build a normalised asset_name -> city lookup from the Portfolio Excel."""
    path = os.path.normpath(PORTFOLIO_XLSX)
    if not os.path.isfile(path):
        return {}
    try:
        wb = openpyxl.load_workbook(path, data_only=True, read_only=True)
    except Exception:
        return {}
    city_map = {}
    ws = wb['Portfolio']
    for row in ws.iter_rows(min_row=2, values_only=True):
        asset_name = str(row[1]).strip() if row[1] else ''
        city = str(row[2]).strip() if row[2] else ''
        if asset_name and city:
            city_map[asset_name.lower()] = city

    # Manual aliases for known name mismatches between Budget Comparison
    # files and the Portfolio Excel.
    _ALIASES = {
        'fivetwo at highland':              'fivetwo at highlands',
        'harper':                           'the harper',
        'lakeline at bartram park':         'carlton at bartram',
        'mirador':                          'mirador at river city',
        'oceanside lantana':                'town lantana',
        'olympus 7th street station':       'olympus 7th street',
        'olympus boulevard':                'olympus on broadway',
        'stovall':                          'stovall at river city',
        'the point at town center':         'point at town center',
        'the residences at stadium village': 'residences at stadium village',
        'the tessera':                      'encore tessera',
        'waterford at peoria':              'waterford peoria',
    }
    for alias, canonical in _ALIASES.items():
        if alias not in city_map and canonical in city_map:
            city_map[alias] = city_map[canonical]

    return city_map


# Regex to extract YYYYMM from filename  e.g. "...202602.xlsx"
PERIOD_RE = re.compile(r'(\d{4})(\d{2})\.')

MONTH_NAMES = {
    'january':1,'february':2,'march':3,'april':4,'may':5,'june':6,
    'july':7,'august':8,'september':9,'october':10,'november':11,'december':12,
}


def _sf(v):
    try:
        return float(v) if v is not None else None
    except (TypeError, ValueError):
        return None


def _parse_period_from_filename(fpath):
    m = PERIOD_RE.search(os.path.basename(fpath))
    if m:
        return date(int(m.group(1)), int(m.group(2)), 1)
    return None


def _parse_period_from_cell(cell_value):
    """Try to parse period from a cell like 'February 2026 Rental Income'."""
    if not cell_value:
        return None
    text = str(cell_value).strip()
    for name, num in MONTH_NAMES.items():
        if name in text.lower():
            year_m = re.search(r'(\d{4})', text)
            if year_m:
                return date(int(year_m.group(1)), num, 1)
    if isinstance(cell_value, datetime):
        return cell_value.date().replace(day=1)
    return None


def _clean_asset_name(raw):
    """Strip the 'MM/YYYY - MM/YYYY ' prefix from asset names."""
    if not raw:
        return ''
    s = str(raw).strip()
    # Pattern: '02/2026 - 02/2026 Property Name'
    cleaned = re.sub(r'^\d{2}/\d{4}\s*-\s*\d{2}/\d{4}\s*', '', s).strip()
    return cleaned or s


def _import_pivots(ws, period):
    """Parse the PIVOTS sheet. Returns list of dicts keyed by market."""
    rows = list(ws.iter_rows(values_only=True))

    # Sheet layout (0-indexed rows):
    # Row 0: blank
    # Row 1: ['Gross Income', ..., 'Vacancy Loss', ...]
    # Row 2: column headers
    # Rows 3-13: data (markets) + Grand Total
    # Row 14-15: blank
    # Row 16: ['Concession', ..., 'Total Rental Income', ...]
    # Row 17: column headers
    # Rows 18-28: data + Grand Total

    market_data = {}  # market -> dict

    def _read_block(data_rows, actual_col, budget_col, delta_col, pct_col):
        block = {}
        for row in data_rows:
            label = str(row[0]).strip() if row[0] else ''
            if not label or label.lower() == 'grand total':
                continue
            block[label] = {
                'actual':    _sf(row[actual_col]),
                'budget':    _sf(row[budget_col]),
                'delta':     _sf(row[delta_col]),
                'pct_delta': _sf(row[pct_col]),
            }
        return block

    # Block 1: Gross Income (cols 0-4)
    gi = _read_block(rows[3:14], 1, 2, 3, 4)
    # Block 2: Vacancy Loss (cols 6-10)
    vl = _read_block(rows[3:14], 7, 8, 9, 10)
    # Block 3: Concession (cols 0-4, rows 18-28)
    co = _read_block(rows[18:29], 1, 2, 3, 4)
    # Block 4: Total Rental Income (cols 6-10, rows 18-28)
    tr = _read_block(rows[18:29], 7, 8, 9, 10)

    all_markets = set(gi) | set(vl) | set(co) | set(tr)
    records = []
    for market in sorted(all_markets):
        records.append({
            'period': period,
            'market': market,
            'gross_income_actual':    gi.get(market, {}).get('actual'),
            'gross_income_budget':    gi.get(market, {}).get('budget'),
            'gross_income_delta':     gi.get(market, {}).get('delta'),
            'gross_income_pct_delta': gi.get(market, {}).get('pct_delta'),
            'vacancy_actual':         vl.get(market, {}).get('actual'),
            'vacancy_budget':         vl.get(market, {}).get('budget'),
            'vacancy_delta':          vl.get(market, {}).get('delta'),
            'vacancy_pct_delta':      vl.get(market, {}).get('pct_delta'),
            'concession_actual':      co.get(market, {}).get('actual'),
            'concession_budget':      co.get(market, {}).get('budget'),
            'concession_delta':       co.get(market, {}).get('delta'),
            'concession_pct_delta':   co.get(market, {}).get('pct_delta'),
            'total_rental_actual':    tr.get(market, {}).get('actual'),
            'total_rental_budget':    tr.get(market, {}).get('budget'),
            'total_rental_delta':     tr.get(market, {}).get('delta'),
            'total_rental_pct_delta': tr.get(market, {}).get('pct_delta'),
        })
    return records


def _import_rental_income(ws, period):
    """Parse the Rental Income sheet. Returns list of property dicts."""
    rows = list(ws.iter_rows(values_only=True))
    # Row 0: title "February 2026 Rental Income"
    # Row 1: date / gain-loss header
    # Row 2: section headers (Gross Income, Concession, Vacancy Loss, Total Rental Income, ...)
    # Row 3: column headers (Asset Name, Market, Actual, Budget, ...)
    # Rows 4+: data, last row is Totals

    records = []
    for row in rows[4:]:
        asset_raw = row[0]
        if not asset_raw:
            continue
        asset_str = str(asset_raw).strip()
        if not asset_str or asset_str.lower().startswith('total'):
            continue
        # Skip rows that are clearly summary/blank
        market = str(row[1]).strip() if row[1] else ''
        if not market:
            continue

        asset_name = _clean_asset_name(asset_str)

        records.append({
            'period':     period,
            'asset_name': asset_name,
            'market':     market,
            # Gross Income cols 2-5
            'gross_income_actual':    _sf(row[2]),
            'gross_income_budget':    _sf(row[3]),
            'gross_income_delta':     _sf(row[4]),
            'gross_income_pct_delta': _sf(row[5]),
            # Concession cols 6-9
            'concession_actual':      _sf(row[6]),
            'concession_budget':      _sf(row[7]),
            'concession_delta':       _sf(row[8]),
            'concession_pct_delta':   _sf(row[9]),
            # Vacancy cols 10-13
            'vacancy_actual':         _sf(row[10]),
            'vacancy_budget':         _sf(row[11]),
            'vacancy_delta':          _sf(row[12]),
            'vacancy_pct_delta':      _sf(row[13]),
            # Last Mo col 14
            'last_mo_rental':         _sf(row[14]),
            # Total Rental cols 15-19
            'total_rental_actual':    _sf(row[15]),
            'total_rental_budget':    _sf(row[16]),
            'total_rental_delta':     _sf(row[17]),
            'total_rental_pct_delta': _sf(row[18]),
            'total_rental_delta_12':  _sf(row[19]),
            # Tradeouts cols 21-23
            'tradeout_new_leases':    _sf(row[21]),
            'tradeout_renewals':      _sf(row[22]),
            'tradeout_combined':      _sf(row[23]),
            # Occupancy col 24
            'economic_occupancy':     _sf(row[24]),
            # Department col 25, Status col 26
            'department': str(row[25]).strip()[:100] if row[25] else '',
            'status':     str(row[26]).strip()[:20]  if row[26] else '',
        })
    return records


def _upsert_pivots(records):
    created = updated = 0
    with transaction.atomic():
        for rec in records:
            _, was_created = RentalIncomePivot.objects.update_or_create(
                period=rec['period'], market=rec['market'],
                defaults={k: v for k, v in rec.items() if k not in ('period', 'market')},
            )
            if was_created:
                created += 1
            else:
                updated += 1
    return created, updated


def _import_budget_comparison(fpath, market_cache, city_map=None):
    """
    Parse a Budget Comparison XLSX (single 'Report1' sheet).
    Returns a property record dict suitable for _upsert_properties, or None on failure.
    market_cache: dict of normalized asset_name -> market string (mutated in place).
    city_map: dict of normalized asset_name -> city from Portfolio Excel.
    """
    if city_map is None:
        city_map = {}
    try:
        wb = openpyxl.load_workbook(fpath, data_only=True, read_only=True)
    except Exception:
        return None

    # Sheet may be named 'Report1' (old format) or 'Budget Comparison-{propnum}' (Finals)
    bc_sheet = None
    if 'Report1' in wb.sheetnames:
        bc_sheet = 'Report1'
    else:
        for sn in wb.sheetnames:
            if sn.startswith('Budget Comparison'):
                bc_sheet = sn
                break
    if bc_sheet is None:
        return None

    ws = wb[bc_sheet]
    rows = list(ws.iter_rows(values_only=True))

    if len(rows) < 5:
        return None

    # Row index 1: "Property = Name (number)"
    # Row index 2: "Period = MM/YYYY - MM/YYYY"
    prop_raw   = str(rows[1][0] or '').strip() if rows[1] else ''
    period_raw = str(rows[2][0] or '').strip() if rows[2] else ''

    prop_m = re.match(r'Property\s*=\s*(.+?)\s*\((\d+)\)\s*$', prop_raw)
    if not prop_m:
        return None
    asset_name = prop_m.group(1).strip()
    prop_number = int(prop_m.group(2))

    # "Period = 02/2026 - 02/2026" — use the end month/year
    period_m = re.search(r'(\d{2})/(\d{4})\s*-\s*(\d{2})/(\d{4})', period_raw)
    if not period_m:
        return None
    period = date(int(period_m.group(4)), int(period_m.group(3)), 1)

    # Market lookup: Portfolio Excel city is authoritative
    norm_name = asset_name.strip().lower()
    if norm_name not in market_cache:
        if norm_name in city_map:
            market_cache[norm_name] = city_map[norm_name]
        else:
            market_cache[norm_name] = ''
    market = market_cache.get(norm_name, '')

    # Scan rows for key account codes (PTD cols: actual=2, budget=3, delta=4)
    TARGET = {'403011-00', '403501-00', '403505-00', '403513-00', '404011-09'}
    accounts = {}
    for row in rows[5:]:
        if not row or not row[0]:
            continue
        code = str(row[0]).strip()
        if code in TARGET:
            accounts[code] = (
                _sf(row[2]) if len(row) > 2 else None,
                _sf(row[3]) if len(row) > 3 else None,
                _sf(row[4]) if len(row) > 4 else None,
            )

    def _sum_nn(*vals):
        nums = [v for v in vals if v is not None]
        return sum(nums) if nums else None

    def _pct(actual, budget):
        if actual is not None and budget:
            return (actual - budget) / abs(budget)
        return None

    gi = accounts.get('403011-00', (None, None, None))
    vl = accounts.get('403501-00', (None, None, None))
    c1 = accounts.get('403505-00', (None, None, None))
    c2 = accounts.get('403513-00', (None, None, None))
    tr = accounts.get('404011-09', (None, None, None))

    co_actual = _sum_nn(c1[0], c2[0])
    co_budget = _sum_nn(c1[1], c2[1])
    co_delta  = _sum_nn(c1[2], c2[2])

    return {
        'period':                 period,
        'asset_name':             asset_name,
        'market':                 market,
        'gross_income_actual':    gi[0],
        'gross_income_budget':    gi[1],
        'gross_income_delta':     gi[2],
        'gross_income_pct_delta': _pct(gi[0], gi[1]),
        'vacancy_actual':         vl[0],
        'vacancy_budget':         vl[1],
        'vacancy_delta':          vl[2],
        'vacancy_pct_delta':      _pct(vl[0], vl[1]),
        'concession_actual':      co_actual,
        'concession_budget':      co_budget,
        'concession_delta':       co_delta,
        'concession_pct_delta':   _pct(co_actual, co_budget),
        'total_rental_actual':    tr[0],
        'total_rental_budget':    tr[1],
        'total_rental_delta':     tr[2],
        'total_rental_pct_delta': _pct(tr[0], tr[1]),
        'last_mo_rental':         None,
        'total_rental_delta_12':  None,
        'tradeout_new_leases':    None,
        'tradeout_renewals':      None,
        'tradeout_combined':      None,
        'economic_occupancy':     None,
        'department':             '',
        'status':                 '',
    }


def _build_prop_state_map(wb):
    """
    Build a property_number -> market (state) lookup from the 'NOI Var YTD'
    sheet of a LIV Financial Variances workbook.
    Layout: row 1 = headers, row 2+ = data
      col 0 – period + property name
      col 1 – State (market)
      col 2 – Prop No
    Returns {} if sheet not present.
    """
    if 'NOI Var YTD' not in wb.sheetnames:
        return {}
    prop_state = {}
    for row in list(wb['NOI Var YTD'].iter_rows(values_only=True))[2:]:
        if not row or not row[2] or not row[1]:
            continue
        try:
            pnum = int(row[2])
        except (TypeError, ValueError):
            continue
        state = str(row[1]).strip()
        if state and state.lower() != 'state':
            prop_state[pnum] = state
    return prop_state


def _import_financial_variances_sheet(ws, market_cache, prop_state=None, city_map=None):
    """
    Parse a flat 'Financial Variances' sheet (e.g. Jan/Feb tabs in
    Copy of LIV Financial Variances.xlsx).

    Layout (0-indexed):
      Row 0-1: header rows (skip)
      Row 2+:  data rows
        col 0 – " MM/YYYY - MM/YYYY Property Name"
        col 1 – property number
        col 2 – account code  (or 'ACCOUNT' → property sub-header row, skip)
        col 3 – description
        col 4 – PTD Actual
        col 5 – PTD Budget

    city_map: dict of normalized asset_name -> city from Portfolio Excel (authoritative).
    prop_state: fallback dict of property_number -> market string from NOI Var YTD.

    Returns list of property dicts ready for _upsert_properties.
    """
    TARGET = {'403011-00', '403501-00', '403505-00', '403513-00', '404011-09'}
    if prop_state is None:
        prop_state = {}
    if city_map is None:
        city_map = {}

    # Accumulate per property: key = (period_str_raw, prop_num)
    prop_accounts = {}   # key -> {account_code: (actual, budget)}
    prop_meta     = {}   # key -> (asset_name, prop_number, period)

    rows = list(ws.iter_rows(values_only=True))
    for row in rows[2:]:
        if not row or not row[0]:
            continue
        raw_name = str(row[0]).strip()
        if not raw_name:
            continue
        code = str(row[2]).strip() if row[2] else ''
        if code == 'ACCOUNT' or code == '':
            continue   # sub-header row
        if code not in TARGET:
            continue

        prop_num_raw = row[1]
        try:
            prop_num = int(prop_num_raw)
        except (TypeError, ValueError):
            prop_num = 0

        key = (raw_name, prop_num)

        if key not in prop_meta:
            asset_name = _clean_asset_name(raw_name)
            # Parse period from the MM/YYYY - MM/YYYY prefix
            pm = re.search(r'(\d{2})/(\d{4})\s*-\s*(\d{2})/(\d{4})', raw_name)
            if not pm:
                continue
            period = date(int(pm.group(4)), int(pm.group(3)), 1)

            # Market lookup: Portfolio Excel city is authoritative
            norm = asset_name.strip().lower()
            if norm not in market_cache:
                if norm in city_map:
                    market_cache[norm] = city_map[norm]
                elif prop_num in prop_state:
                    market_cache[norm] = prop_state[prop_num]
                else:
                    market_cache[norm] = ''
            market = market_cache.get(norm, '')

            prop_meta[key]     = (asset_name, prop_num, period, market)
            prop_accounts[key] = {}

        prop_accounts[key][code] = (_sf(row[4]), _sf(row[5]))

    def _pct(actual, budget):
        if actual is not None and budget:
            return (actual - budget) / abs(budget)
        return None

    records = []
    for key, accounts in prop_accounts.items():
        asset_name, prop_num, period, market = prop_meta[key]

        gi = accounts.get('403011-00', (None, None))
        vl = accounts.get('403501-00', (None, None))
        c1 = accounts.get('403505-00', (None, None))
        c2 = accounts.get('403513-00', (None, None))
        tr = accounts.get('404011-09', (None, None))

        def _nn(*vals):
            nums = [v for v in vals if v is not None]
            return sum(nums) if nums else None

        co_actual = _nn(c1[0], c2[0])
        co_budget = _nn(c1[1], c2[1])

        records.append({
            'period':                 period,
            'asset_name':             asset_name,
            'market':                 market,
            'gross_income_actual':    gi[0],
            'gross_income_budget':    gi[1],
            'gross_income_delta':     _nn(gi[0], -gi[1]) if gi[0] is not None and gi[1] is not None else None,
            'gross_income_pct_delta': _pct(gi[0], gi[1]),
            'vacancy_actual':         vl[0],
            'vacancy_budget':         vl[1],
            'vacancy_delta':          _nn(vl[0], -vl[1]) if vl[0] is not None and vl[1] is not None else None,
            'vacancy_pct_delta':      _pct(vl[0], vl[1]),
            'concession_actual':      co_actual,
            'concession_budget':      co_budget,
            'concession_delta':       _nn(co_actual, -co_budget) if co_actual is not None and co_budget is not None else None,
            'concession_pct_delta':   _pct(co_actual, co_budget),
            'total_rental_actual':    tr[0],
            'total_rental_budget':    tr[1],
            'total_rental_delta':     _nn(tr[0], -tr[1]) if tr[0] is not None and tr[1] is not None else None,
            'total_rental_pct_delta': _pct(tr[0], tr[1]),
            'last_mo_rental':         None,
            'total_rental_delta_12':  None,
            'tradeout_new_leases':    None,
            'tradeout_renewals':      None,
            'tradeout_combined':      None,
            'economic_occupancy':     None,
            'department':             '',
            'status':                 '',
        })
    return records


def _upsert_properties(records):
    created = updated = 0
    with transaction.atomic():
        for rec in records:
            _, was_created = RentalIncomeProperty.objects.update_or_create(
                period=rec['period'], asset_name=rec['asset_name'],
                defaults={k: v for k, v in rec.items() if k not in ('period', 'asset_name')},
            )
            if was_created:
                created += 1
            else:
                updated += 1
    return created, updated


class Command(BaseCommand):
    help = 'Import LIV Monthly Rental Income Review XLSX into rental_income tables.'

    def add_arguments(self, parser):
        parser.add_argument(
            '--bc-dir', default='C:/Users/CharlotteRamirez/OneDrive - Olympus Property/Commissions/LIV/',
            help='Base LIV directory to scan for Finals XLSX files (default source).',
        )
        parser.add_argument(
            '--file', default=None,
            help='Path to a specific LIV Monthly Rental Income XLSX file.',
        )
        parser.add_argument(
            '--liv-dir', default=None,
            help='Directory to scan for LIV Monthly Rental Income XLSX files.',
        )
        parser.add_argument(
            '--all', action='store_true', default=False,
            help='Run both Budget Comparison and LIV Monthly Rental Income imports.',
        )
        parser.add_argument(
            '--fv-file', default=None,
            help='Path to a LIV Financial Variances XLSX (e.g. Copy of LIV Financial Variances.xlsx).',
        )
        parser.add_argument(
            '--fv-sheet', default=None,
            help='Sheet name(s) to import from --fv-file, comma-separated (e.g. "Jan,Feb"). Defaults to all non-pivot sheets.',
        )

    def handle(self, *args, **options):
        if openpyxl is None:
            raise CommandError('openpyxl is required. Run: pip install openpyxl')

        run_liv = options['all'] or options['file'] or options['liv_dir']
        run_bc  = options['all'] or not (options['file'] or options['liv_dir'])

        # Build city lookup from Portfolio Excel (used as market for all paths)
        city_map = _build_portfolio_city_map()
        if city_map:
            self.stdout.write(f'Portfolio city map: {len(city_map)} properties')
        else:
            self.stdout.write(self.style.WARNING('Could not load Portfolio Excel — market will be blank'))

        # --- Budget Comparison files (default source) ---
        if run_bc:
            bc_dir = options['bc_dir']
            # New structure: {Property} - Accounting/{year}/Finals/*.xlsx
            current_year = str(date.today().year)
            bc_pattern = os.path.join(bc_dir, '* - Accounting', current_year, 'Finals', '*Finals*.xlsx')
            bc_files = glob.glob(bc_pattern)

            if not bc_files:
                self.stdout.write(self.style.WARNING(f'No Budget Comparison files found in: {bc_dir}'))
            else:
                self.stdout.write(f'Found {len(bc_files)} Budget Comparison files in {bc_dir}')
                market_cache = {}
                bc_recs = []
                periods_seen = set()
                for fpath in sorted(bc_files):
                    rec = _import_budget_comparison(fpath, market_cache, city_map)
                    if rec is None:
                        self.stdout.write(self.style.WARNING(f'  Skipped (parse failed): {os.path.basename(fpath)}'))
                        continue
                    periods_seen.add(rec['period'])
                    bc_recs.append(rec)

                if bc_recs:
                    period_strs = ', '.join(sorted(p.strftime('%B %Y') for p in periods_seen))
                    self.stdout.write(f'  Periods detected from file content: {period_strs}')
                    rc, ru = _upsert_properties(bc_recs)
                    self.stdout.write(f'  Budget Comparison: {len(bc_recs)} properties -> {rc} created, {ru} updated')

        # --- LIV Monthly Rental Income files (explicit opt-in only) ---
        if run_liv:
            liv_files = []
            if options['file']:
                liv_files = [options['file']]
            elif options['liv_dir']:
                liv_files = glob.glob(os.path.join(options['liv_dir'], '*.xlsx'))

            if not liv_files:
                self.stdout.write(self.style.WARNING('No LIV XLSX files found.'))
            else:
                for fpath in sorted(liv_files):
                    self.stdout.write(f'Reading LIV file: {fpath}')

                    period = _parse_period_from_filename(fpath)
                    if not period:
                        self.stdout.write(self.style.WARNING('  Could not determine period from filename - skipping'))
                        continue

                    try:
                        wb = openpyxl.load_workbook(fpath, data_only=True, read_only=True)
                    except Exception as e:
                        self.stdout.write(self.style.WARNING(f'  Could not open: {e}'))
                        continue

                    if 'PIVOTS' in wb.sheetnames:
                        pivot_recs = _import_pivots(wb['PIVOTS'], period)
                        pc, pu = _upsert_pivots(pivot_recs)
                        self.stdout.write(f'  PIVOTS: {len(pivot_recs)} markets -> {pc} created, {pu} updated')
                    else:
                        self.stdout.write(self.style.WARNING('  No PIVOTS sheet found'))

                    if 'Rental Income' in wb.sheetnames:
                        prop_recs = _import_rental_income(wb['Rental Income'], period)
                        rc, ru = _upsert_properties(prop_recs)
                        self.stdout.write(f'  Rental Income: {len(prop_recs)} properties -> {rc} created, {ru} updated')
                    else:
                        self.stdout.write(self.style.WARNING('  No Rental Income sheet found'))

        # --- LIV Financial Variances file (explicit opt-in) ---
        if options.get('fv_file'):
            fv_path = options['fv_file']
            try:
                wb = openpyxl.load_workbook(fv_path, data_only=True, read_only=True)
            except Exception as e:
                raise CommandError(f'Could not open --fv-file: {e}')

            if options.get('fv_sheet'):
                sheet_names = [s.strip() for s in options['fv_sheet'].split(',')]
            else:
                # Default: import all sheets except known non-data sheets
                SKIP = {'LIV', 'Props', 'Pivot', 'NOI Var YTD'}
                sheet_names = [s for s in wb.sheetnames if s not in SKIP]

            # Build authoritative property_number -> market from NOI Var YTD tab
            prop_state = _build_prop_state_map(wb)
            if prop_state:
                self.stdout.write(f'  NOI Var YTD market map: {len(prop_state)} properties')
            else:
                self.stdout.write(self.style.WARNING('  NOI Var YTD sheet not found — market will fall back to DB lookup'))

            market_cache = {}
            for sheet_name in sheet_names:
                if sheet_name not in wb.sheetnames:
                    self.stdout.write(self.style.WARNING(f'  Sheet "{sheet_name}" not found in {fv_path}'))
                    continue
                self.stdout.write(f'  Importing sheet: {sheet_name}')
                fv_recs = _import_financial_variances_sheet(wb[sheet_name], market_cache, prop_state, city_map)
                if not fv_recs:
                    self.stdout.write(self.style.WARNING(f'    No records parsed from sheet "{sheet_name}"'))
                    continue
                periods = sorted({r['period'] for r in fv_recs})
                period_strs = ', '.join(p.strftime('%B %Y') for p in periods)
                self.stdout.write(f'    Periods detected: {period_strs}')
                rc, ru = _upsert_properties(fv_recs)
                self.stdout.write(f'    {len(fv_recs)} properties -> {rc} created, {ru} updated')

        self.stdout.write(self.style.SUCCESS('Done.'))
