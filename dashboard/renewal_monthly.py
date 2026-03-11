"""
Monthly Renewal Conversion parser and DB comparison.

Reads "Lease Expiration Renewal Detail - Excel Report.xls":
  - Sheet "Lease Expiration Detail": All expirations with Decision column
  - Sheet "Renewal Detail": Only renewals (cross-check)

Groups by month/year from "Lease end Date", counts by Decision:
  Renewed, Vacating, Moved out, Unknown, Month to Month (MTM)

Compares against DB: analytics.fact_lease_expiration_renewal
(same source the Property Dashboard uses for renewal conversion)
"""
import os
import re
import sys
import time
from collections import defaultdict
from datetime import date

import xlrd
from django.db import connection


REPORT_DIR = (
    r'Z:\BI_Reports\Home Office Groups - BI Reports'
    if sys.platform == 'win32'
    else '/media/azure-report-storage/BI_Reports/Home Office Groups - BI Reports'
)
DATE_PATTERN = re.compile(r'(\d{1,2})/(\d{1,2})/(\d{4})')
AS_OF_PATTERN = re.compile(r'As of (\d{1,2}/\d{1,2}/\d{4})')


def extract_renewal_as_of_date(filepath):
    """Extract 'As of' date from Renewal report Row 2."""
    try:
        wb = xlrd.open_workbook(filepath)
        sh = wb.sheet_by_index(0)
        for r in range(min(5, sh.nrows)):
            for c in range(min(5, sh.ncols)):
                v = str(sh.cell_value(r, c))
                m = AS_OF_PATTERN.search(v)
                if m:
                    return m.group(1)
    except Exception:
        pass
    return None


_REN_CACHE = {}
_REN_CACHE_TTL = 300  # 5 minutes


def _list_renewal_files():
    now = time.time()
    cached = _REN_CACHE.get(REPORT_DIR)
    if cached and now - cached[0] < _REN_CACHE_TTL:
        return cached[1]
    props = {}
    for f in os.listdir(REPORT_DIR):
        m = re.match(
            r'^(\d+)_(.+?)_Lease Expiration Renewal Detail - Excel Report\.xls$', f
        )
        if m:
            oid, pname = m.groups()
            props[(oid, pname)] = os.path.join(REPORT_DIR, f)
    _REN_CACHE[REPORT_DIR] = (time.time(), props)
    return props


def parse_renewal_monthly(filepath):
    """Parse Lease Expiration Detail sheet, group by month/year."""
    try:
        wb = xlrd.open_workbook(filepath)
    except Exception:
        return None

    detail_sheet = None
    for i in range(wb.nsheets):
        if 'lease expiration detail' in wb.sheet_names()[i].lower():
            detail_sheet = wb.sheet_by_index(i)
            break
    if detail_sheet is None:
        return None

    sh = detail_sheet
    lease_end_col = None
    decision_col = None
    header_row = 0
    for r in range(min(5, sh.nrows)):
        for c in range(sh.ncols):
            cell = str(sh.cell_value(r, c)).strip().lower()
            if 'lease end' in cell:
                lease_end_col = c
            if cell == 'decision':
                decision_col = c
        if lease_end_col is not None and decision_col is not None:
            header_row = r
            break

    if lease_end_col is None or decision_col is None:
        return None

    monthly = defaultdict(lambda: {
        'total': 0, 'renewed': 0, 'vacating': 0,
        'moved_out': 0, 'unknown': 0, 'mtm': 0,
    })

    for r in range(header_row + 1, sh.nrows):
        lease_end_raw = str(sh.cell_value(r, lease_end_col)).strip()
        decision = str(sh.cell_value(r, decision_col)).strip()
        if not lease_end_raw or lease_end_raw == 'N/A' or not decision:
            continue
        dm = DATE_PATTERN.search(lease_end_raw)
        if not dm:
            continue

        month_num = int(dm.group(1))
        year = int(dm.group(3))
        key = f'{year}-{month_num:02d}'

        monthly[key]['total'] += 1
        dec_lower = decision.lower()
        if dec_lower == 'renewed':
            monthly[key]['renewed'] += 1
        elif dec_lower == 'vacating':
            monthly[key]['vacating'] += 1
        elif dec_lower == 'moved out':
            monthly[key]['moved_out'] += 1
        elif dec_lower == 'unknown':
            monthly[key]['unknown'] += 1
        elif 'month to month' in dec_lower or dec_lower == 'mtm':
            monthly[key]['mtm'] += 1

    result = {}
    for key, counts in monthly.items():
        total = counts['total']
        renewed = counts['renewed']
        result[key] = {
            **counts,
            'conversion_rate': round(renewed / total * 100, 2) if total > 0 else 0,
        }
    return result


def parse_renewal_detail_crosscheck(filepath):
    """Parse Renewal Detail sheet as cross-check for renewed counts per month."""
    try:
        wb = xlrd.open_workbook(filepath)
    except Exception:
        return None

    renewal_sheet = None
    for i in range(wb.nsheets):
        name = wb.sheet_names()[i].lower()
        if 'renewal detail' in name and 'expiration' not in name:
            renewal_sheet = wb.sheet_by_index(i)
            break
    if renewal_sheet is None:
        return None

    sh = renewal_sheet
    lease_end_col = None
    header_row = 0
    for r in range(min(5, sh.nrows)):
        for c in range(sh.ncols):
            if 'lease end' in str(sh.cell_value(r, c)).strip().lower():
                lease_end_col = c
                header_row = r
                break
        if lease_end_col is not None:
            break
    if lease_end_col is None:
        return None

    monthly_renewals = defaultdict(int)
    for r in range(header_row + 1, sh.nrows):
        lease_end_raw = str(sh.cell_value(r, lease_end_col)).strip()
        if not lease_end_raw or lease_end_raw == 'N/A':
            continue
        dm = DATE_PATTERN.search(lease_end_raw)
        if dm:
            key = f'{int(dm.group(3))}-{int(dm.group(1)):02d}'
            monthly_renewals[key] += 1
    return dict(monthly_renewals)


def get_db_renewal_monthly():
    """Get renewal conversion per property per month from DB.

    Uses analytics.fact_lease_expiration_renewal — the same source the
    Property Dashboard uses — so verification numbers match the dashboard.
    """
    results = defaultdict(dict)
    try:
        with connection.cursor() as cur:
            cur.execute("""
                WITH prop_map AS (
                    SELECT DISTINCT property_number, property_name
                    FROM web_ai.olympus_lease_trend_analysis
                    WHERE snapshot_date = (
                        SELECT MAX(snapshot_date)
                        FROM web_ai.olympus_lease_trend_analysis
                    )
                )
                SELECT pm.property_name,
                       TO_CHAR(r.lease_end_date, 'YYYY-MM') AS month,
                       COUNT(*) AS total,
                       COUNT(*) FILTER (WHERE r.decision = 'Renewed') AS renewed
                FROM analytics.fact_lease_expiration_renewal r
                JOIN prop_map pm
                  ON pm.property_number = SPLIT_PART(r.site_id_property_unit_number, '-', 2)::int
                WHERE r.import_type = 'Current'
                AND r.lease_end_date >= CURRENT_DATE - INTERVAL '15 months'
                GROUP BY pm.property_name, TO_CHAR(r.lease_end_date, 'YYYY-MM')
                ORDER BY pm.property_name, month
            """)
            for row in cur.fetchall():
                prop = row[0]
                month_key = row[1]
                total = row[2]
                renewed = row[3]
                rate = round(renewed / total * 100, 2) if total > 0 else 0
                results[prop][month_key] = {'rate': rate, 'total': total, 'renewed': renewed}
    except Exception as exc:
        print(f'DB renewal query failed: {exc}')
    return dict(results)


def _normalize_name(name):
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


def verify_renewal_monthly():
    """Compare monthly renewal conversion from report files vs DB."""
    from concurrent.futures import ThreadPoolExecutor
    report_files = _list_renewal_files()
    db_renewals = get_db_renewal_monthly()
    db_names = set(db_renewals.keys())

    today = date.today()
    current_month_key = today.strftime('%Y-%m')
    cutoff = date(today.year, today.month, 1)
    cutoff = date(cutoff.year - 1, cutoff.month, 1)
    cutoff_key = cutoff.strftime('%Y-%m')

    items = sorted(report_files.items(), key=lambda x: x[0])

    def _parse_renewal(item):
        (oid, pname), filepath = item
        file_monthly = parse_renewal_monthly(filepath)
        crosscheck = parse_renewal_detail_crosscheck(filepath) if file_monthly else None
        return oid, pname, file_monthly, crosscheck

    parsed = {}
    with ThreadPoolExecutor(max_workers=8) as executor:
        for oid, pname, file_monthly, crosscheck in executor.map(_parse_renewal, items):
            if file_monthly:
                parsed[(oid, pname)] = (file_monthly, crosscheck)

    results = []
    for (oid, pname), _ in items:
        pair = parsed.get((oid, pname))
        if not pair:
            continue
        file_monthly, renewal_crosscheck = pair
        db_matches = _match_property(pname, db_names)
        if db_matches:
            db_name = ' + '.join(db_matches) if len(db_matches) > 1 else db_matches[0]
            if len(db_matches) > 1:
                # Combine rates as weighted average using total counts
                db_monthly = {}
                for dbm in db_matches:
                    for mk, vals in db_renewals.get(dbm, {}).items():
                        if mk not in db_monthly:
                            db_monthly[mk] = {'total': 0, 'renewed': 0}
                        db_monthly[mk]['total'] += vals['total']
                        db_monthly[mk]['renewed'] += vals['renewed']
                for mk in db_monthly:
                    t = db_monthly[mk]['total']
                    r = db_monthly[mk]['renewed']
                    db_monthly[mk] = {'rate': round(r / t * 100, 2) if t > 0 else 0, 'total': t, 'renewed': r}
            else:
                db_monthly = db_renewals.get(db_matches[0], {})
        else:
            db_name = None
            db_monthly = {}

        all_months = sorted(mk for mk in set(list(file_monthly.keys()) + list(db_monthly.keys())) if mk >= cutoff_key)

        months_data = []
        for mk in all_months:
            file_data = file_monthly.get(mk, {})
            db_rate_d = db_monthly.get(mk)
            db_rate = db_rate_d['rate'] if isinstance(db_rate_d, dict) else db_rate_d
            file_rate = file_data.get('conversion_rate')
            diff = None
            match = None
            if file_rate is not None and db_rate is not None:
                diff = round(file_rate - db_rate, 2)
                match = abs(diff) < 5.0

            crosscheck_renewed = None
            if renewal_crosscheck:
                crosscheck_renewed = renewal_crosscheck.get(mk, 0)

            months_data.append({
                'month': mk,
                'is_current': mk == current_month_key,
                'file_total': file_data.get('total', 0),
                'file_renewed': file_data.get('renewed', 0),
                'file_vacating': file_data.get('vacating', 0),
                'file_moved_out': file_data.get('moved_out', 0),
                'file_unknown': file_data.get('unknown', 0),
                'file_mtm': file_data.get('mtm', 0),
                'file_rate': file_rate,
                'crosscheck_renewed': crosscheck_renewed,
                'db_rate': db_rate,
                'diff': diff,
                'match': match,
            })

        current = file_monthly.get(current_month_key, {})
        current_db_d = db_monthly.get(current_month_key)
        current_db = current_db_d['rate'] if isinstance(current_db_d, dict) else current_db_d

        results.append({
            'onesite_id': oid,
            'file_property': pname,
            'db_property': db_name,
            'current_month': current_month_key,
            'current_total': current.get('total', 0),
            'current_renewed': current.get('renewed', 0),
            'current_vacating': current.get('vacating', 0),
            'current_moved_out': current.get('moved_out', 0),
            'current_unknown': current.get('unknown', 0),
            'current_mtm': current.get('mtm', 0),
            'current_file_rate': current.get('conversion_rate'),
            'current_db_rate': current_db,
            'months': months_data,
        })

    return results
