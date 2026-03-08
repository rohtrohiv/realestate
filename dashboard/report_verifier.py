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


import os as _os
REPORT_DIR = _os.path.join(_os.path.dirname(_os.path.dirname(_os.path.abspath(__file__))), 'Home Office Groups - BI Reports')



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


def _list_report_files():
    """Return dict mapping (onesite_id, prop_name) -> {report_type: filepath}."""
    props = {}
    for f in os.listdir(REPORT_DIR):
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
            props[key][rtype] = os.path.join(REPORT_DIR, f)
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
# 3. RENEWAL CONVERSION  (Lease Expiration Renewal Detail)
# ---------------------------------------------------------------------------
def parse_renewal_conversion(filepath):
    """Parse 'Lease Expiration Renewal Detail - Excel Report.xls'.

    Looks for summary sheet with a "Total" row containing
    Total Possible, Renewed, Vacating, Unknown, Month to Month.
    """
    try:
        wb = xlrd.open_workbook(filepath)
    except Exception:
        return None

    target_sheet = None
    for i in range(wb.nsheets):
        name = wb.sheet_names()[i].strip().lower()
        if 'summary' in name:
            target_sheet = wb.sheet_by_index(i)
            break
    if target_sheet is None and wb.nsheets > 1:
        target_sheet = wb.sheet_by_index(1)
    if target_sheet is None:
        target_sheet = wb.sheet_by_index(0)

    sh = target_sheet
    header_row = None
    headers = {}
    for r in range(sh.nrows):
        vals = [str(sh.cell_value(r, c)).strip().lower() for c in range(sh.ncols)]
        for c, v in enumerate(vals):
            if 'total poss' in v or 'renewed' in v:
                header_row = r
                break
        if header_row is not None:
            for c, v in enumerate(vals):
                if 'total poss' in v:
                    headers['total_possible'] = c
                elif v == 'renewed':
                    headers['renewed'] = c
                elif 'vacating' in v:
                    headers['vacating'] = c
                elif 'unknown' in v:
                    headers['unknown'] = c
                elif 'month to month' in v or v == 'mtm':
                    headers['mtm'] = c
            break

    if not headers:
        return None

    result = {}
    for r in range(header_row + 1, sh.nrows):
        first_cell = str(sh.cell_value(r, 0)).strip().lower()
        if first_cell in ('total', 'totals'):
            for key, col in headers.items():
                try:
                    v = sh.cell_value(r, col)
                    result[key] = int(float(v)) if v else 0
                except (ValueError, TypeError):
                    result[key] = 0
            break

    if 'total_possible' in result and 'renewed' in result and result['total_possible'] > 0:
        result['conversion_rate'] = round(result['renewed'] / result['total_possible'] * 100, 2)
    return result if result else None


# ---------------------------------------------------------------------------
# 4. AVG TURN TIME  (Unit turnover.xls)
# ---------------------------------------------------------------------------
def parse_avg_turn_time(filepath):
    """Parse 'Unit turnover.xls' for average turnover summary.

    Layout: summary rows near bottom with label in one cell and value in
    the next. E.g. cell(r,6)="Average turnover", cell(r,7)=43.6
    """
    try:
        wb = xlrd.open_workbook(filepath)
    except Exception:
        return None
    sh = wb.sheet_by_index(0)
    result = {}

    for r in range(sh.nrows - 1, -1, -1):
        for c in range(sh.ncols):
            cell = str(sh.cell_value(r, c)).strip().lower()
            if cell == 'average turnover':
                v = _safe_float(sh.cell_value(r, c + 1)) if c + 1 < sh.ncols else None
                if v is not None and 'avg_turnover_days' not in result:
                    result['avg_turnover_days'] = round(v, 2)
            elif cell == 'average make ready':
                v = _safe_float(sh.cell_value(r, c + 1)) if c + 1 < sh.ncols else None
                if v is not None and 'avg_make_ready_days' not in result:
                    result['avg_make_ready_days'] = round(v, 2)
            elif cell == 'total turnovers':
                v = _safe_float(sh.cell_value(r, c + 1)) if c + 1 < sh.ncols else None
                if v is not None and 'total_turnovers' not in result:
                    result['total_turnovers'] = int(v)

    return result if result else None


# ---------------------------------------------------------------------------
# 5. TRADE OUT  (DB trade_out_drill_through)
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
    """Get latest occupancy from olympus_lease_trend_analysis per property."""
    results = {}
    try:
        with connection.cursor() as cur:
            cur.execute('''
                SELECT property_name, total_units, occupied_units, percentage_occupacy
                FROM web_ai.olympus_lease_trend_analysis
                WHERE snapshot_date = (
                    SELECT MAX(snapshot_date) FROM web_ai.olympus_lease_trend_analysis
                )
                AND percentage_occupacy > 0
                ORDER BY property_name
            ''')
            for row in cur.fetchall():
                results[row[0]] = {
                    'total_units': int(row[1]) if row[1] else 0,
                    'occupied_units': int(row[2]) if row[2] else 0,
                    'percent': float(row[3]) if row[3] else 0,
                }
    except Exception as exc:
        print(f'DB occupancy query failed: {exc}')
    return results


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


def get_db_kpis():
    """Get latest KPIs from olympus_lease_kpis_trend_monthly per property."""
    results = {}
    try:
        with connection.cursor() as cur:
            cur.execute('''
                SELECT MAX(enddateofmonth)
                FROM web_ai.olympus_lease_kpis_trend_monthly
                WHERE total_rental_income IS NOT NULL
            ''')
            latest_month = cur.fetchone()[0]
            if not latest_month:
                return results

            cur.execute('''
                SELECT property_name, average_turn_time, renewel_conversion, exposure
                FROM web_ai.olympus_lease_kpis_trend_monthly
                WHERE enddateofmonth = %s
            ''', [latest_month])
            for row in cur.fetchall():
                results[row[0]] = {
                    'month': str(latest_month),
                    'avg_turn_time': round(float(row[1]), 2) if row[1] else None,
                    'renewal_conversion': round(float(row[2]) * 100, 2) if row[2] else None,
                    'exposure': round(float(row[3]) * 100, 2) if row[3] else None,
                }
    except Exception as exc:
        print(f'DB KPIs query failed: {exc}')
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
    """Find best DB property name match for a file property name."""
    norm_file = _normalize_name(file_prop_name)
    if file_prop_name in db_names:
        return file_prop_name
    for db_name in db_names:
        if _normalize_name(db_name) == norm_file:
            return db_name
    for db_name in db_names:
        db_norm = _normalize_name(db_name)
        if norm_file in db_norm or db_norm in norm_file:
            return db_name
    return None


# ---------------------------------------------------------------------------
# Main Verification Functions
# ---------------------------------------------------------------------------
def verify_occupancy():
    """Compare occupancy from report files vs DB for all properties."""
    report_files = _list_report_files()
    db_occ = get_db_occupancy()
    db_names = set(db_occ.keys())
    results = []

    for (oid, pname), reports in sorted(report_files.items(), key=lambda x: x[0]):
        if 'All Units - Excel' not in reports:
            continue
        file_data = parse_occupancy(reports['All Units - Excel'])
        if not file_data:
            continue

        db_name = _match_property(pname, db_names)
        db_data = db_occ.get(db_name) if db_name else None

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

    return results


def verify_exposure():
    """Compare exposure from Availability reports vs DB."""
    report_files = _list_report_files()
    db_exp = get_db_exposure()
    db_names = set(db_exp.keys())
    results = []

    for (oid, pname), reports in sorted(report_files.items(), key=lambda x: x[0]):
        if 'Availability' not in reports:
            continue
        file_data = parse_exposure(reports['Availability'])
        if not file_data:
            continue

        # Get total units from All Units report for % calc
        total_units = None
        if 'All Units - Excel' in reports:
            occ_data = parse_occupancy(reports['All Units - Excel'])
            if occ_data:
                total_units = occ_data.get('total')

        db_name = _match_property(pname, db_names)
        db_data = db_exp.get(db_name) if db_name else None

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


def verify_renewal_conversion():
    """Compare renewal conversion from reports vs DB."""
    report_files = _list_report_files()
    db_kpis = get_db_kpis()
    db_names = set(db_kpis.keys())
    results = []

    for (oid, pname), reports in sorted(report_files.items(), key=lambda x: x[0]):
        rtype = 'Lease Expiration Renewal Detail - Excel Report'
        if rtype not in reports:
            continue
        file_data = parse_renewal_conversion(reports[rtype])
        if not file_data:
            continue

        db_name = _match_property(pname, db_names)
        db_data = db_kpis.get(db_name) if db_name else None

        row = {
            'onesite_id': oid,
            'file_property': pname,
            'db_property': db_name,
            'file_total_possible': file_data.get('total_possible'),
            'file_renewed': file_data.get('renewed'),
            'file_vacating': file_data.get('vacating'),
            'file_unknown': file_data.get('unknown'),
            'file_mtm': file_data.get('mtm'),
            'file_conversion_rate': file_data.get('conversion_rate'),
            'db_conversion_rate': db_data['renewal_conversion'] if db_data else None,
            'db_month': db_data['month'] if db_data else None,
            'match': None,
            'diff': None,
        }
        if row['file_conversion_rate'] is not None and row['db_conversion_rate'] is not None:
            row['diff'] = round(row['file_conversion_rate'] - row['db_conversion_rate'], 2)
            row['match'] = abs(row['diff']) < 5.0
        results.append(row)

    return results


def verify_avg_turn_time():
    """Compare avg turn time from reports vs DB."""
    report_files = _list_report_files()
    db_kpis = get_db_kpis()
    db_names = set(db_kpis.keys())
    results = []

    for (oid, pname), reports in sorted(report_files.items(), key=lambda x: x[0]):
        if 'Unit turnover' not in reports:
            continue
        file_data = parse_avg_turn_time(reports['Unit turnover'])
        if not file_data:
            continue

        db_name = _match_property(pname, db_names)
        db_data = db_kpis.get(db_name) if db_name else None

        row = {
            'onesite_id': oid,
            'file_property': pname,
            'db_property': db_name,
            'file_avg_turnover': file_data.get('avg_turnover_days'),
            'file_avg_make_ready': file_data.get('avg_make_ready_days'),
            'file_total_turnovers': file_data.get('total_turnovers'),
            'db_avg_turn_time': db_data['avg_turn_time'] if db_data else None,
            'db_month': db_data['month'] if db_data else None,
            'match': None,
            'diff': None,
        }
        if row['file_avg_turnover'] is not None and row['db_avg_turn_time'] is not None:
            row['diff'] = round(row['file_avg_turnover'] - row['db_avg_turn_time'], 2)
            row['match'] = abs(row['diff']) < 3.0
        results.append(row)

    return results


def verify_trade_out():
    """Get trade-out data from DB per property (last 90 days)."""
    return get_trade_out_from_db()
