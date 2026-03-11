"""
Report-based data verification module.

Parses daily RealPage report files from Z:\\BI_Reports\\Home Office Groups - BI Reports
and compares extracted KPIs against the database for validation.

Report files follow the naming pattern: OnesiteID_PropertyName_ReportName.ext

KPIs verified:
  1. Occupancy        - from "All Units - Excel.xls" Sheet3
  2. Exposure         - from "Availability.xls" status group counts
  3. Renewal Conversion - from "Lease Expiration Renewal Detail - Excel Report.xls"
  4. AVG Turn Time    - from "Unit turnover.xls" summary row
  5. Trade Out        - from DB trade_out_drill_through (last 90 days)
"""
import os
import re
import glob
import csv
import datetime
from decimal import Decimal

import xlrd
from django.db import connection


import sys as _sys
import os as _os
import time as _time

# Azure file share report directory:
#   Windows dev:  Z:\ mapped to \\10.200.155.8\azure-report-storage
#   Linux prod:   /media/azure-report-storage
_AZURE_REPORT_DIR = (
    r'Z:\BI_Reports\Home Office Groups - BI Reports'
    if _sys.platform == 'win32'
    else '/media/azure-report-storage/BI_Reports/Home Office Groups - BI Reports'
)


def _get_report_dir():
    """Return the Azure-mounted report directory for occupancy KPI."""
    return _AZURE_REPORT_DIR



def _extract_as_of_date_occupancy(filepath):
    """Extract 'As of' date from All Units - Excel.xls Row 4."""
    try:
        wb = xlrd.open_workbook(filepath)
        sh = wb.sheet_by_index(0)
        for r in range(min(6, sh.nrows)):
            v = str(sh.cell_value(r, 0)).strip()
            if v.startswith('As of '):
                return v[6:].strip()
    except Exception:
        pass
    return None


def _extract_as_of_date_availability(filepath):
    """Extract date from Availability.xls Row 1."""
    try:
        wb = xlrd.open_workbook(filepath)
        sh = wb.sheet_by_index(0)
        if sh.nrows > 1:
            v = str(sh.cell_value(1, 0)).strip()
            if v and '/' in v:
                return v
    except Exception:
        pass
    return None

VACANT_NOT_LEASED_STATUSES = ('Vacant Not Leased Not Ready', 'Vacant Not Leased Ready')
NTV_NOT_LEASED_STATUS = 'NTV Not Leased'


_RF_CACHE = {}
_RF_CACHE_TTL = 300  # 5 minutes


def _list_report_files(report_dir=None):
    """Return dict mapping (onesite_id, prop_name) -> {report_type: filepath}.

    Results are cached for _RF_CACHE_TTL seconds to avoid repeated network dir scans.
    """
    if report_dir is None:
        report_dir = _AZURE_REPORT_DIR
    now = _time.time()
    cached = _RF_CACHE.get(report_dir)
    if cached and now - cached[0] < _RF_CACHE_TTL:
        return cached[1]
    props = {}
    for f in os.listdir(report_dir):
        m = re.match(
            r'^(\d+)_(.+?)_(All Units - Excel|Availability|Unit turnover|'
            r'Lease Expiration Renewal Detail - Excel Report|'
            r'Lease Expiration Detail|Lease Details|Contact Level Details)\.(xls|csv)$',
            f,
        )
        if m:
            oid, pname, rtype, ext = m.groups()
            key = (oid, pname)
            if key not in props:
                props[key] = {}
            props[key][rtype] = os.path.join(report_dir, f)
    _RF_CACHE[report_dir] = (_time.time(), props)
    return props


def _safe_float(val):
    """Convert cell value to float, handling strings with commas."""
    if val in ('', None):
        return None
    if isinstance(val, (int, float)):
        return float(val)
    val = str(val).replace(',', '').replace('$', '').strip()
    try:
        return float(val)
    except (ValueError, TypeError):
        return None


# ---------------------------------------------------------------------------
# 1. OCCUPANCY  (All Units - Excel.xls, Sheet3)
# ---------------------------------------------------------------------------
def parse_occupancy(filepath):
    """Extract occupancy from 'All Units - Excel.xls' Sheet3 summary.

    Sheet3 layout (known structure):
      Row 7: Physical Occupancy | Occupied | % | Vacant | % | Total
      Row 9: Unit Count         | 213      | 91.81 | 19  | 8.19 | 232
    """
    try:
        wb = xlrd.open_workbook(filepath)
    except Exception:
        return None
    if wb.nsheets < 3:
        return None
    sh = wb.sheet_by_index(2)
    result = {}

    for r in range(sh.nrows):
        cell0 = str(sh.cell_value(r, 0)).strip()
        if cell0 == 'Unit Count':
            occupied = _safe_float(sh.cell_value(r, 1))
            occ_pct = _safe_float(sh.cell_value(r, 2))
            vacant = _safe_float(sh.cell_value(r, 3))
            total = _safe_float(sh.cell_value(r, 5))
            if occupied is not None:
                result['occupied'] = int(occupied)
            if vacant is not None:
                result['vacant'] = int(vacant)
            if total is not None:
                result['total'] = int(total)
            if occ_pct is not None:
                result['percent'] = occ_pct
        elif cell0 == 'Net Exposure to Vacancy':
            exposed = _safe_float(sh.cell_value(r, 1))
            exposed_pct = _safe_float(sh.cell_value(r, 2))
            if exposed is not None:
                result['net_exposure_units'] = int(exposed)
            if exposed_pct is not None:
                result['net_exposure_pct'] = exposed_pct

    if 'occupied' in result and 'total' in result and 'percent' not in result:
        result['percent'] = round(result['occupied'] / result['total'] * 100, 2)
    return result if result else None


def parse_occupancy_monthly(filepath):
    """Calculate monthly occupancy from Lease Details CSV using move-in/moved-out dates.

    For each unit, it is occupied on date D if move_in <= D and (moved_out is null or moved_out > D).
    Returns dict: YYYY-MM -> {occupied, vacant, total, percent}
    """
    import csv
    from datetime import datetime, date
    from calendar import monthrange
    from collections import defaultdict

    units = defaultdict(list)  # unit -> [(move_in, moved_out)]
    try:
        with open(filepath, 'r', encoding='utf-8') as f:
            reader = csv.DictReader(f)
            for row in reader:
                mi = row.get('Move-in date', '').strip()
                mo = row.get('Moved out date', '').strip()
                unit = row.get('Unit #', '').strip()
                if not mi or not unit:
                    continue
                try:
                    mi_date = datetime.strptime(mi, '%m/%d/%Y').date()
                except (ValueError, TypeError):
                    continue
                mo_date = None
                if mo:
                    try:
                        mo_date = datetime.strptime(mo, '%m/%d/%Y').date()
                    except (ValueError, TypeError):
                        pass
                units[unit].append((mi_date, mo_date))
    except Exception:
        return {}

    total_units = len(units)
    if total_units == 0:
        return {}

    results = {}
    today = date.today()
    for i in range(13):
        m = today.month - i
        y = today.year
        while m < 1:
            m += 12
            y -= 1
        if i == 0:
            check_date = today
        else:
            _, last_day = monthrange(y, m)
            check_date = date(y, m, last_day)

        occupied = 0
        for unit, leases in units.items():
            for mi, mo in leases:
                if mi <= check_date and (mo is None or mo > check_date):
                    occupied += 1
                    break

        vacant = total_units - occupied
        pct = round(occupied / total_units * 100, 2)
        mk = f'{y}-{m:02d}'
        results[mk] = {
            'occupied': occupied,
            'vacant': vacant,
            'total': total_units,
            'percent': pct,
        }

    return results


# ---------------------------------------------------------------------------
# 2. EXPOSURE  (Availability.xls)
# ---------------------------------------------------------------------------
def parse_exposure(filepath):
    """Parse Availability.xls SUMMARY table for exposure counts.

    The summary table near the bottom has two header rows:
      Group row:  "Vacant Not Leased" | "Vacant Leased" | "NTV" | "NTV" | "Total" | "Total"
      Sub row:    "Floor Plan" | "Ready" | "Not Ready" | "Ready" | "Not Ready" | "Not Leased" | "Leased" | ...
    Then a "Totals" row with the counts.

    Column positions vary per property so we parse headers dynamically.
    """
    try:
        wb = xlrd.open_workbook(filepath)
    except Exception:
        return None
    sh = wb.sheet_by_index(0)

    # Find "SUMMARY" marker and then "Floor Plan" header row
    summary_start = None
    header_row = None
    group_row = None
    for r in range(sh.nrows):
        for c in range(sh.ncols):
            cell = str(sh.cell_value(r, c)).strip().upper()
            if 'SUMMARY' in cell and summary_start is None:
                summary_start = r
            if summary_start is not None and str(sh.cell_value(r, c)).strip() == 'Floor Plan':
                header_row = r
                group_row = r - 1
                break
        if header_row is not None:
            break

    if header_row is None:
        return None

    # Build column mapping from group + sub headers
    # Group row has: "Vacant Not Leased", "Vacant Leased", "NTV", "NTV", "Total", "Total"
    # Sub row has: "Ready", "Not Ready", "Ready", "Not Ready", "Not Leased", "Leased", etc.
    group_labels = {}
    for c in range(sh.ncols):
        v = str(sh.cell_value(group_row, c)).strip()
        if v:
            group_labels[c] = v

    # Propagate group labels rightward to sub-header columns
    col_map = {}  # col_index -> (group, sub)
    current_group = ''
    for c in range(sh.ncols):
        if c in group_labels:
            current_group = group_labels[c]
        sub = str(sh.cell_value(header_row, c)).strip()
        if sub and sub != 'Floor Plan':
            col_map[c] = (current_group, sub)

    # Identify key columns
    vnl_ready_col = None
    vnl_not_ready_col = None
    ntv_not_leased_col = None
    ntv_leased_col = None
    total_col = None

    for c, (group, sub) in col_map.items():
        gl = group.lower()
        sl = sub.lower()
        if 'vacant not leased' in gl and sl == 'ready':
            vnl_ready_col = c
        elif 'vacant not leased' in gl and sl == 'not ready':
            vnl_not_ready_col = c
        elif 'ntv' in gl and sl == 'not leased':
            ntv_not_leased_col = c
        elif 'ntv' in gl and sl == 'leased':
            ntv_leased_col = c
        elif gl == 'Total' and sl == 'Not Leased':
            pass  # total not leased
        # Last "Total" column (grand total)
        if group == '' and sl == 'total':
            total_col = c
    # Find the standalone Total column (last one labeled just "Total" in sub-headers)
    for c, (group, sub) in col_map.items():
        if sub == 'Total' and group not in ('Vacant Not Leased', 'Vacant Leased', 'NTV'):
            total_col = c

    # Find Totals row
    totals_row = None
    for r in range(header_row + 1, sh.nrows):
        cell = str(sh.cell_value(r, 1)).strip()
        if cell == 'Totals':
            totals_row = r
            break

    if totals_row is None:
        return None

    def _int_cell(r, c):
        if c is None:
            return 0
        v = _safe_float(sh.cell_value(r, c))
        return int(v) if v is not None else 0

    vnl_ready = _int_cell(totals_row, vnl_ready_col)
    vnl_not_ready = _int_cell(totals_row, vnl_not_ready_col)
    ntv_not_leased = _int_cell(totals_row, ntv_not_leased_col)
    ntv_leased = _int_cell(totals_row, ntv_leased_col)
    vacant_not_leased = vnl_ready + vnl_not_ready

    exposed = vacant_not_leased + ntv_not_leased

    status_counts = {
        'Vacant Not Leased Ready': vnl_ready,
        'Vacant Not Leased Not Ready': vnl_not_ready,
        'NTV Not Leased': ntv_not_leased,
        'NTV Leased': ntv_leased,
    }

    return {
        'status_counts': status_counts,
        'vacant_not_leased': vacant_not_leased,
        'ntv_not_leased': ntv_not_leased,
        'exposed_units': exposed,
    }


# ---------------------------------------------------------------------------
# 3. TRADE OUT  (DB trade_out_drill_through)
# ---------------------------------------------------------------------------
def get_trade_out_from_db():
    """Get trade-out data from trade_out_drill_through view (last 90 days)."""
    results = []
    try:
        with connection.cursor() as cur:
            cur.execute("""
                SELECT attname FROM pg_attribute
                WHERE attrelid = 'web_ai.trade_out_drill_through'::regclass
                  AND attnum > 0 AND NOT attisdropped
                ORDER BY attnum
            """)
            all_cols = [r[0] for r in cur.fetchall()]

            trade_dollar_col = trade_pct_col = prop_col = lease_start_col = None
            for col in all_cols:
                cl = col.lower()
                if 'trade out' in cl and '$' in cl:
                    trade_dollar_col = col
                elif 'trade out' in cl and '%' in cl:
                    trade_pct_col = col
                elif cl == 'property_name':
                    prop_col = col
                elif 'current lease start' in cl:
                    lease_start_col = col

            if not all([trade_dollar_col, trade_pct_col, prop_col]):
                return []

            where = ""
            if lease_start_col:
                where = f'WHERE "{lease_start_col}" >= CURRENT_DATE - INTERVAL \'90 days\''

            sql = f'''
                SELECT "{prop_col}",
                       COUNT(*) as cnt,
                       AVG("{trade_dollar_col}") as avg_dollar,
                       AVG("{trade_pct_col}") as avg_pct
                FROM web_ai.trade_out_drill_through
                {where}
                GROUP BY "{prop_col}"
                ORDER BY "{prop_col}"
            '''
            cur.execute(sql)
            for row in cur.fetchall():
                results.append({
                    'property_name': row[0],
                    'count': row[1],
                    'avg_trade_out_dollar': round(float(row[2]), 2) if row[2] else None,
                    'avg_trade_out_pct': round(float(row[3]) * 100, 2) if row[3] else None,
                })
    except Exception as exc:
        print(f'Trade-out DB query failed: {exc}')
    return results


# ---------------------------------------------------------------------------
# DB Comparison Queries
# ---------------------------------------------------------------------------
def get_db_occupancy():
    """Get latest occupancy from olympus_lease_trend_analysis per property.

    Uses the most recent snapshot_date (prior day or same day).
    Returns (results_dict, snapshot_date_str).
    """
    results = {}
    snap_date = None
    try:
        with connection.cursor() as cur:
            cur.execute("SELECT MAX(snapshot_date) FROM web_ai.olympus_lease_trend_analysis")
            snap_date = cur.fetchone()[0]
            if not snap_date:
                return results, None

            cur.execute('''
                SELECT property_name, total_units, occupied_units, percentage_occupacy
                FROM web_ai.olympus_lease_trend_analysis
                WHERE snapshot_date = %s
                AND percentage_occupacy > 0
                ORDER BY property_name
            ''', [snap_date])
            for row in cur.fetchall():
                results[row[0]] = {
                    'total_units': int(row[1]) if row[1] else 0,
                    'occupied_units': int(row[2]) if row[2] else 0,
                    'percent': float(row[3]) if row[3] else 0,
                }
    except Exception as exc:
        print(f'DB occupancy query failed: {exc}')
    return results, str(snap_date) if snap_date else None


def get_db_occupancy_monthly():
    """Get month-end and monthly average occupancy going back 12 months.

    For each property+month: EOM snapshot (last day of month or closest) and monthly average.
    Returns dict: property_name -> {YYYY-MM -> {eom_total, eom_occ, eom_pct, avg_pct}}
    """
    from datetime import date
    results = {}
    try:
        with connection.cursor() as cur:
            today = date.today()
            cutoff = date(today.year - 1, today.month, 1)
            cur.execute('''
                WITH monthly AS (
                    SELECT property_name,
                           TO_CHAR(snapshot_date, 'YYYY-MM') as month,
                           snapshot_date,
                           total_units,
                           occupied_units,
                           percentage_occupacy,
                           ROW_NUMBER() OVER (
                               PARTITION BY property_name, TO_CHAR(snapshot_date, 'YYYY-MM')
                               ORDER BY snapshot_date DESC
                           ) as rn
                    FROM web_ai.olympus_lease_trend_analysis
                    WHERE snapshot_date >= %s
                    AND percentage_occupacy > 0
                ),
                eom AS (
                    SELECT property_name, month, snapshot_date as eom_date,
                           total_units as eom_total, occupied_units as eom_occ,
                           percentage_occupacy as eom_pct
                    FROM monthly WHERE rn = 1
                ),
                avg_monthly AS (
                    SELECT property_name,
                           TO_CHAR(snapshot_date, 'YYYY-MM') as month,
                           ROUND(AVG(percentage_occupacy)::numeric, 2) as avg_pct
                    FROM web_ai.olympus_lease_trend_analysis
                    WHERE snapshot_date >= %s
                    AND percentage_occupacy > 0
                    GROUP BY property_name, TO_CHAR(snapshot_date, 'YYYY-MM')
                )
                SELECT e.property_name, e.month, e.eom_date,
                       e.eom_total, e.eom_occ, e.eom_pct,
                       a.avg_pct
                FROM eom e
                LEFT JOIN avg_monthly a ON e.property_name = a.property_name AND e.month = a.month
                ORDER BY e.property_name, e.month
            ''', [cutoff, cutoff])
            for row in cur.fetchall():
                prop = row[0]
                mk = row[1]
                if prop not in results:
                    results[prop] = {}
                results[prop][mk] = {
                    'eom_date': str(row[2]) if row[2] else None,
                    'eom_total': int(row[3]) if row[3] else 0,
                    'eom_occ': int(row[4]) if row[4] else 0,
                    'eom_pct': round(float(row[5]), 2) if row[5] else 0,
                    'avg_pct': round(float(row[6]), 2) if row[6] else 0,
                }
    except Exception as exc:
        print(f'DB occupancy monthly query failed: {exc}')
    return results



def verify_occupancy_months(onesite_id):
    """Get monthly occupancy comparing file (Lease Details) vs DB (EOM snapshot).

    File occupancy is calculated from Lease Details CSV using move-in/moved-out dates.
    For split properties, combines sub-property DB data by summing units.
    Returns list of month dicts sorted newest first.
    """
    from datetime import date
    # Find property name and file monthly data from Lease Details
    report_files = _list_report_files(report_dir=_get_report_dir())
    pname = None
    file_monthly = {}
    for (oid, name), reports in report_files.items():
        if str(oid) == str(onesite_id):
            pname = name
            if 'Lease Details' in reports:
                file_monthly = parse_occupancy_monthly(reports['Lease Details'])
            break
    if not pname:
        return []

    db_monthly = get_db_occupancy_monthly()
    db_names = set(db_monthly.keys())
    db_matches = _match_property(pname, db_names)

    # Collect all months from both file and DB
    all_months = set(file_monthly.keys())
    for dbm in db_matches:
        all_months.update(db_monthly.get(dbm, {}).keys())

    today = date.today()
    current_month = today.strftime('%Y-%m')

    months = []
    for mk in sorted(all_months, reverse=True):
        # File data from Lease Details
        fd = file_monthly.get(mk)

        # DB EOM data (combined for split properties)
        eom_total = 0
        eom_occ = 0
        for dbm in db_matches:
            d = db_monthly.get(dbm, {}).get(mk)
            if d:
                eom_total += d['eom_total']
                eom_occ += d['eom_occ']
        eom_pct = round(eom_occ / eom_total * 100, 2) if eom_total > 0 else 0

        row = {
            'month': mk,
            'file_occ': fd['occupied'] if fd else None,
            'file_vacant': fd['vacant'] if fd else None,
            'file_total': fd['total'] if fd else None,
            'file_pct': fd['percent'] if fd else None,
            'eom_occ': eom_occ if eom_total > 0 else None,
            'eom_total': eom_total if eom_total > 0 else None,
            'eom_pct': eom_pct if eom_total > 0 else None,
            'diff': None,
            'match': None,
            'is_current': mk == current_month,
        }

        if fd and eom_total > 0:
            row['diff'] = round(fd['percent'] - eom_pct, 2)
            row['match'] = abs(row['diff']) < 1.0

        months.append(row)

    return months

def get_db_exposure():
    """Get exposure per property from total_unit_occupancy_drill_through.

    DB view uses "Vacant Status" (Ready/Not Ready/On Notice/None) and
    "Leased/Not Leased" columns. Mapping to report statuses:
      Ready + Not Leased     = Vacant Not Leased Ready
      Not Ready + Not Leased = Vacant Not Leased Not Ready
      On Notice + Not Leased = NTV Not Leased
    """
    results = {}
    try:
        with connection.cursor() as cur:
            sql = '''
                SELECT property_name,
                       COUNT(*) as total_units,
                       SUM(CASE WHEN "Vacant Status" IN ('Ready', 'Not Ready')
                                 AND "Leased/Not Leased" = 'Not Leased'
                            THEN 1 ELSE 0 END) as vacant_not_leased,
                       SUM(CASE WHEN "Vacant Status" = 'On Notice'
                                 AND "Leased/Not Leased" = 'Not Leased'
                            THEN 1 ELSE 0 END) as ntv_not_leased
                FROM web_ai.total_unit_occupancy_drill_through
                GROUP BY property_name
                ORDER BY property_name
            '''
            cur.execute(sql)
            for row in cur.fetchall():
                total = int(row[1])
                vnl = int(row[2])
                ntv = int(row[3])
                exposed = vnl + ntv
                results[row[0]] = {
                    'total_units': total,
                    'vacant_not_leased': vnl,
                    'ntv_not_leased': ntv,
                    'exposed_units': exposed,
                    'exposure_pct': round(exposed / total * 100, 2) if total > 0 else 0,
                }
    except Exception as exc:
        print(f'DB exposure query failed: {exc}')
    return results


# ---------------------------------------------------------------------------
# Property Name Matching
# ---------------------------------------------------------------------------
def _normalize_name(name):
    """Normalize property name for fuzzy matching."""
    name = name.lower().strip()
    for suffix in [' apartments', ' apartment homes', ' townhomes']:
        if name.endswith(suffix):
            name = name[:-len(suffix)]
    return name


def _match_property(file_prop_name, db_names):
    """Match file property to DB name(s). Returns list for split properties."""
    norm_file = _normalize_name(file_prop_name)
    sub_matches = []
    for db_name in db_names:
        db_norm = _normalize_name(db_name)
        if db_norm != norm_file and norm_file in db_norm:
            sub_matches.append(db_name)
    if sub_matches:
        return sub_matches
    if file_prop_name in db_names:
        return [file_prop_name]
    for db_name in db_names:
        if _normalize_name(db_name) == norm_file:
            return [db_name]
    matches = []
    for db_name in db_names:
        db_norm = _normalize_name(db_name)
        if db_norm in norm_file:
            matches.append(db_name)
    return matches if matches else []


# ---------------------------------------------------------------------------
# Main Verification Functions
# ---------------------------------------------------------------------------

def _resolve_match(db_matches):
    """Convert list of matches to display name."""
    if not db_matches:
        return None
    return ' + '.join(db_matches) if len(db_matches) > 1 else db_matches[0]


def _combine_occ(db_occ, db_matches):
    """Combine occupancy data from multiple DB properties."""
    if not db_matches:
        return None
    if len(db_matches) == 1:
        return db_occ.get(db_matches[0])
    total_units = 0
    occupied = 0
    for m in db_matches:
        d = db_occ.get(m)
        if d:
            total_units += d['total_units']
            occupied += d['occupied_units']
    if total_units == 0:
        return None
    return {
        'total_units': total_units,
        'occupied_units': occupied,
        'percent': round(occupied / total_units * 100, 2),
    }


def _combine_exp(db_exp, db_matches):
    """Combine exposure data from multiple DB properties."""
    if not db_matches:
        return None
    if len(db_matches) == 1:
        return db_exp.get(db_matches[0])
    total = 0
    vnl = 0
    ntv = 0
    for m in db_matches:
        d = db_exp.get(m)
        if d:
            total += d['total_units']
            vnl += d['vacant_not_leased']
            ntv += d['ntv_not_leased']
    if total == 0:
        return None
    exposed = vnl + ntv
    return {
        'total_units': total,
        'vacant_not_leased': vnl,
        'ntv_not_leased': ntv,
        'exposed_units': exposed,
        'exposure_pct': round(exposed / total * 100, 2),
    }


def verify_occupancy():
    """Compare occupancy from report files vs DB for all properties."""
    from concurrent.futures import ThreadPoolExecutor
    report_files = _list_report_files(report_dir=_get_report_dir())
    db_occ, db_snap_date = get_db_occupancy()
    db_names = set(db_occ.keys())

    items = [
        (oid, pname, reports['All Units - Excel'])
        for (oid, pname), reports in sorted(report_files.items())
        if 'All Units - Excel' in reports
    ]

    def _parse_occ(item):
        oid, pname, fp = item
        return oid, pname, parse_occupancy(fp)

    parsed = {}
    with ThreadPoolExecutor(max_workers=8) as executor:
        for oid, pname, file_data in executor.map(_parse_occ, items):
            if file_data:
                parsed[(oid, pname)] = file_data

    results = []
    for oid, pname, _ in items:
        file_data = parsed.get((oid, pname))
        if not file_data:
            continue

        db_matches = _match_property(pname, db_names)
        db_name = _resolve_match(db_matches)
        db_data = _combine_occ(db_occ, db_matches)

        row = {
            'onesite_id': oid,
            'file_property': pname,
            'db_property': db_name,
            'file_occupied': file_data.get('occupied'),
            'file_vacant': file_data.get('vacant'),
            'file_total': file_data.get('total'),
            'file_percent': file_data.get('percent'),
            'db_occupied': db_data['occupied_units'] if db_data else None,
            'db_total': db_data['total_units'] if db_data else None,
            'db_percent': db_data['percent'] if db_data else None,
            'match': None,
            'diff': None,
        }
        if row['file_percent'] is not None and row['db_percent'] is not None:
            row['diff'] = round(row['file_percent'] - row['db_percent'], 2)
            row['match'] = abs(row['diff']) < 1.0
        results.append(row)

    return results, db_snap_date


def verify_exposure():
    """Compare exposure from Availability reports vs DB."""
    from concurrent.futures import ThreadPoolExecutor
    report_files = _list_report_files(report_dir=_get_report_dir())
    db_exp = get_db_exposure()
    db_names = set(db_exp.keys())

    items = [
        (oid, pname, reports.get('Availability'), reports.get('All Units - Excel'))
        for (oid, pname), reports in sorted(report_files.items())
        if 'Availability' in reports
    ]

    def _parse_exp(item):
        oid, pname, avail_fp, units_fp = item
        exp_data = parse_exposure(avail_fp)
        # Reuse occupancy parse to get total_units — both files are opened in parallel
        occ_data = parse_occupancy(units_fp) if units_fp else None
        return oid, pname, exp_data, occ_data

    parsed = {}
    with ThreadPoolExecutor(max_workers=8) as executor:
        for oid, pname, exp_data, occ_data in executor.map(_parse_exp, items):
            if exp_data:
                parsed[(oid, pname)] = (exp_data, occ_data)

    results = []
    for oid, pname, _, __ in items:
        pair = parsed.get((oid, pname))
        if not pair:
            continue
        file_data, occ_data = pair
        total_units = occ_data.get('total') if occ_data else None

        db_matches = _match_property(pname, db_names)
        db_name = _resolve_match(db_matches)
        db_data = _combine_exp(db_exp, db_matches)

        file_pct = None
        if total_units and total_units > 0:
            file_pct = round(file_data['exposed_units'] / total_units * 100, 2)

        row = {
            'onesite_id': oid,
            'file_property': pname,
            'db_property': db_name,
            'file_total_units': total_units,
            'file_vacant_not_leased': file_data['vacant_not_leased'],
            'file_ntv_not_leased': file_data['ntv_not_leased'],
            'file_exposed': file_data['exposed_units'],
            'file_exposure_pct': file_pct,
            'file_status_counts': file_data['status_counts'],
            'db_total_units': db_data['total_units'] if db_data else None,
            'db_vacant_not_leased': db_data['vacant_not_leased'] if db_data else None,
            'db_ntv_not_leased': db_data['ntv_not_leased'] if db_data else None,
            'db_exposed': db_data['exposed_units'] if db_data else None,
            'db_exposure_pct': db_data['exposure_pct'] if db_data else None,
            'match': None,
            'diff': None,
        }
        if file_pct is not None and row['db_exposure_pct'] is not None:
            row['diff'] = round(file_pct - row['db_exposure_pct'], 2)
            row['match'] = abs(row['diff']) < 2.0
        results.append(row)

    return results


def verify_trade_out():
    """Get trade-out data from DB per property (last 90 days)."""
    return get_trade_out_from_db()
