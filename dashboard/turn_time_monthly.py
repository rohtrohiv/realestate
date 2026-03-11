"""
Monthly Turn Time parser and DB comparison.

Reads "Unit turnover.xls":
  - Each row has Move-out date, Turnover days, Make ready days
  - Groups by month/year of Move-out date
  - Calculates avg turnover days and avg make ready days per month

Compares against DB: web_ai.olympus_lease_kpis_trend_monthly.average_turn_time
Note: DB average_turn_time actually stores avg make ready days (not turnover days).
"""
import os
import re
import sys
import time
from collections import defaultdict
from datetime import date, timedelta

import xlrd
from django.db import connection


REPORT_DIR = (
    r'Z:\BI_Reports\Home Office Groups - BI Reports'
    if sys.platform == 'win32'
    else '/media/azure-report-storage/BI_Reports/Home Office Groups - BI Reports'
)
DATE_PATTERN = re.compile(r'(\d{1,2})/(\d{1,2})/(\d{4})')


def extract_turnover_file_date(filepath):
    """Get file modification date as As of date for turnover reports."""
    try:
        mtime = os.path.getmtime(filepath)
        from datetime import date, timedeltatime
        return datetime.fromtimestamp(mtime).strftime('%m/%d/%Y')
    except Exception:
        return None


_TT_CACHE = {}
_TT_CACHE_TTL = 300  # 5 minutes


def _list_turnover_files():
    now = time.time()
    cached = _TT_CACHE.get(REPORT_DIR)
    if cached and now - cached[0] < _TT_CACHE_TTL:
        return cached[1]
    props = {}
    for f in os.listdir(REPORT_DIR):
        m = re.match(
            r'^(\d+)_(.+?)_Unit turnover\.xls$', f
        )
        if m:
            oid, pname = m.groups()
            props[(oid, pname)] = os.path.join(REPORT_DIR, f)
    _TT_CACHE[REPORT_DIR] = (time.time(), props)
    return props


def parse_turn_time_monthly(filepath):
    """Parse Unit turnover sheet, group by month/year of move-out date."""
    try:
        wb = xlrd.open_workbook(filepath)
    except Exception:
        return None

    sh = wb.sheet_by_index(0)

    moveout_col = None
    turnover_col = None
    makeready_col = None
    header_row = 0
    for r in range(min(15, sh.nrows)):
        for c in range(sh.ncols):
            cell = str(sh.cell_value(r, c)).strip().lower()
            if 'move-out date' in cell or 'move out date' in cell:
                moveout_col = c
            if 'turnover days' in cell:
                turnover_col = c
            if 'make ready' in cell and 'days' in cell:
                makeready_col = c
        if moveout_col is not None:
            header_row = r
            break

    if moveout_col is None:
        return None

    monthly = defaultdict(lambda: {
        'turnover_days': [], 'make_ready_days': [], 'count': 0,
    })

    for r in range(header_row + 1, sh.nrows):
        moveout_raw = str(sh.cell_value(r, moveout_col)).strip()
        dm = DATE_PATTERN.search(moveout_raw)
        if not dm:
            continue

        key = f'{int(dm.group(3))}-{int(dm.group(1)):02d}'
        monthly[key]['count'] += 1

        if turnover_col is not None and turnover_col < sh.ncols:
            try:
                v = float(sh.cell_value(r, turnover_col))
                monthly[key]['turnover_days'].append(v)
            except (ValueError, TypeError):
                pass

        if makeready_col is not None and makeready_col < sh.ncols:
            try:
                v = float(sh.cell_value(r, makeready_col))
                monthly[key]['make_ready_days'].append(v)
            except (ValueError, TypeError):
                pass

    result = {}
    for key, data in monthly.items():
        td = data['turnover_days']
        mr = data['make_ready_days']
        result[key] = {
            'count': data['count'],
            'avg_turnover': round(sum(td) / len(td), 2) if td else None,
            'avg_make_ready': round(sum(mr) / len(mr), 2) if mr else None,
        }
    return result


def get_db_turn_time_monthly():
    """Get average_turn_time per property per month from DB."""
    results = defaultdict(dict)
    try:
        with connection.cursor() as cur:
            cur.execute(
                "SELECT property_name, enddateofmonth, average_turn_time "
                "FROM web_ai.olympus_lease_kpis_trend_monthly "
                "WHERE enddateofmonth >= CURRENT_DATE - INTERVAL '15 months' "
                "ORDER BY property_name, enddateofmonth"
            )
            for row in cur.fetchall():
                prop = row[0]
                month_key = row[1].strftime('%Y-%m')
                val = round(float(row[2]), 2) if row[2] else None
                results[prop][month_key] = val
    except Exception as exc:
        print(f'DB turn time query failed: {exc}')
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


def verify_turn_time_monthly():
    """Compare monthly turn time from report files vs DB."""
    from concurrent.futures import ThreadPoolExecutor
    report_files = _list_turnover_files()
    db_data = get_db_turn_time_monthly()
    db_names = set(db_data.keys())

    today = date.today()
    current_month_key = today.strftime('%Y-%m')
    # Prior month for main summary line (current month data is incomplete)
    first_of_month = date(today.year, today.month, 1)
    last_month = first_of_month - timedelta(days=1)
    prior_month_key = last_month.strftime('%Y-%m')
    cutoff = date(today.year, today.month, 1)
    cutoff = date(cutoff.year - 1, cutoff.month, 1)
    cutoff_key = cutoff.strftime('%Y-%m')

    items = sorted(report_files.items(), key=lambda x: x[0])

    def _parse_tt(item):
        (oid, pname), filepath = item
        return oid, pname, parse_turn_time_monthly(filepath)

    parsed = {}
    with ThreadPoolExecutor(max_workers=8) as executor:
        for oid, pname, file_monthly in executor.map(_parse_tt, items):
            if file_monthly:
                parsed[(oid, pname)] = file_monthly

    results = []
    for (oid, pname), _ in items:
        file_monthly = parsed.get((oid, pname))
        if not file_monthly:
            continue

        db_matches = _match_property(pname, db_names)
        if db_matches:
            db_name = ' + '.join(db_matches) if len(db_matches) > 1 else db_matches[0]
            if len(db_matches) > 1:
                # Combine turn time as simple average across sub-properties
                db_monthly = {}
                counts = {}
                for dbm in db_matches:
                    for mk, val in db_data.get(dbm, {}).items():
                        if val is not None:
                            db_monthly[mk] = db_monthly.get(mk, 0) + val
                            counts[mk] = counts.get(mk, 0) + 1
                for mk in db_monthly:
                    db_monthly[mk] = round(db_monthly[mk] / counts[mk], 2)
            else:
                db_monthly = db_data.get(db_matches[0], {})
        else:
            db_name = None
            db_monthly = {}

        all_months = sorted(mk for mk in set(list(file_monthly.keys()) + list(db_monthly.keys())) if mk >= cutoff_key)

        months_data = []
        for mk in all_months:
            fd = file_monthly.get(mk, {})
            db_val = db_monthly.get(mk)
            file_make_ready = fd.get('avg_make_ready')
            diff = None
            match = None
            # DB average_turn_time is actually make ready days
            if file_make_ready is not None and db_val is not None:
                diff = round(file_make_ready - db_val, 2)
                match = abs(diff) < 2.0

            months_data.append({
                'month': mk,
                'is_current': mk == current_month_key,
                'file_count': fd.get('count', 0),
                'file_avg_turnover': fd.get('avg_turnover'),
                'file_avg_make_ready': file_make_ready,
                'db_avg_turn_time': db_val,
                'diff': diff,
                'match': match,
            })

        # Use prior month for main summary line (current month is incomplete)
        prior = file_monthly.get(prior_month_key, {})
        prior_db = db_monthly.get(prior_month_key)
        pri_make_ready = prior.get('avg_make_ready')
        pri_diff = None
        pri_match = None
        if pri_make_ready is not None and prior_db is not None:
            pri_diff = round(pri_make_ready - prior_db, 2)
            pri_match = abs(pri_diff) < 2.0

        results.append({
            'onesite_id': oid,
            'file_property': pname,
            'db_property': db_name,
            'current_month': prior_month_key,
            'current_count': prior.get('count', 0),
            'current_avg_turnover': prior.get('avg_turnover'),
            'current_avg_make_ready': pri_make_ready,
            'current_db_val': prior_db,
            'current_diff': pri_diff,
            'current_match': pri_match,
            'months': months_data,
        })

    return results
