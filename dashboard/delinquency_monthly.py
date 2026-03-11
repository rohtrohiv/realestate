"""
Delinquency verification - compares report files vs DB.

Two report sources:
  1. Z:\\BI_Reports\\BI_Delinquent_Prepaid - current month daily snapshot
  2. Z:\\BI_Reports\\BI_delinquent_fiscal_month_end - historical month-end snapshots

DB source: web_ai.olympus_lease_kpis_trend_monthly (delinquency pct * rental_income = amount)

Comparison: total delinquent dollars from file TOTALS row vs DB amount.
"""
import os
import re
import sys
from collections import defaultdict
from datetime import date, timedelta
from concurrent.futures import ThreadPoolExecutor, as_completed

import xlrd
from django.db import connection


CURRENT_DIR = (
    r'Z:\BI_Reports\BI_Delinquent_Prepaid'
    if sys.platform == 'win32'
    else '/media/azure-report-storage/BI_Reports/BI_Delinquent_Prepaid'
)
MONTH_END_DIR = (
    r'Z:\BI_Reports\BI_delinquent_fiscal_month_end'
    if sys.platform == 'win32'
    else '/media/azure-report-storage/BI_Reports/BI_delinquent_fiscal_month_end'
)


def _parse_delinquency_file(filepath):
    """Parse delinquency XLS: extract fiscal period and TOTALS row.

    Returns dict with fiscal_period, as_of_date, total_delinquent,
    total_prepaid, net_balance, units_with_delinquency.
    Returns None on error.
    """
    try:
        wb = xlrd.open_workbook(filepath)
    except Exception:
        return None

    sh = wb.sheet_by_index(0)
    if sh.nrows < 3:
        return None

    # Parse fiscal period from row 0
    row0 = str(sh.cell_value(0, 0))
    fiscal_m = re.search(r'FISCAL PERIOD (\d{2})(\d{4})', row0)
    asof_m = re.search(r'AS OF (\d{2}/\d{2}/\d{4})', row0)
    fiscal_key = f'{fiscal_m.group(2)}-{fiscal_m.group(1)}' if fiscal_m else None
    as_of = asof_m.group(1) if asof_m else None

    # Find TOTALS row (search from bottom)
    total_deli = 0.0
    total_prepaid = 0.0
    total_net = 0.0
    for r in range(sh.nrows - 1, max(sh.nrows - 10, 0), -1):
        for c in range(min(sh.ncols, 10)):
            if str(sh.cell_value(r, c)).strip() == 'TOTALS':
                try:
                    total_prepaid = float(sh.cell_value(r, 9)) if sh.cell_value(r, 9) else 0
                except (ValueError, TypeError):
                    pass
                try:
                    total_deli = float(sh.cell_value(r, 10)) if sh.cell_value(r, 10) else 0
                except (ValueError, TypeError):
                    pass
                try:
                    total_net = float(sh.cell_value(r, 13)) if sh.cell_value(r, 13) else 0
                except (ValueError, TypeError):
                    pass
                break
        else:
            continue
        break

    # Count unique units with delinquency (col 2=unit, col 10=delinquent)
    units_with_deli = set()
    for r in range(2, sh.nrows):
        try:
            dv = float(sh.cell_value(r, 10))
            if dv > 0:
                unit = str(sh.cell_value(r, 2)).strip()
                if unit and unit != 'NONE':
                    units_with_deli.add(unit)
        except (ValueError, TypeError):
            pass

    return {
        'fiscal_period': fiscal_key,
        'as_of_date': as_of,
        'total_delinquent': round(total_deli, 2),
        'total_prepaid': round(total_prepaid, 2),
        'net_balance': round(total_net, 2),
        'units_with_delinquency': len(units_with_deli),
    }


def _list_current_files():
    """List current-month delinquency files from BI_Delinquent_Prepaid."""
    props = {}
    if not os.path.isdir(CURRENT_DIR):
        return props
    for f in os.listdir(CURRENT_DIR):
        if not f.endswith('.xls'):
            continue
        m = re.match(r'^(\d+)_(.+?)_Delinquent and Prepaid', f)
        if m:
            oid, pname = m.groups()
            props[(oid, pname)] = os.path.join(CURRENT_DIR, f)
    return props


def _list_month_end_files():
    """Group month-end files by (oid, pname) -> [filepath, ...]."""
    groups = defaultdict(list)
    if not os.path.isdir(MONTH_END_DIR):
        return groups
    for f in os.listdir(MONTH_END_DIR):
        if not f.endswith('.xls'):
            continue
        m = re.match(r'^(\d+)_(.+?)_Delinquent and Prepaid', f)
        if m:
            oid, pname = m.groups()
            groups[(oid, pname)].append(os.path.join(MONTH_END_DIR, f))
    return dict(groups)


def get_db_delinquency_current():
    """Get current delinquency totals from drill-through view (same as dashboard).

    Returns dict: property_name -> {total_delinquent, total_prepaid, fiscal_as_of}
    """
    results = {}
    try:
        with connection.cursor() as cur:
            cur.execute("""
                WITH latest AS (
                    SELECT property_name, MAX(fiscal_as_of) as max_date
                    FROM web_ai.delinquency_drill_through
                    GROUP BY property_name
                )
                SELECT d.property_name,
                       l.max_date as fiscal_as_of,
                       SUM(d.total_delinquent::numeric) as total_deli,
                       SUM(d.total_prepaid::numeric) as total_prepaid
                FROM web_ai.delinquency_drill_through d
                JOIN latest l ON d.property_name = l.property_name
                                AND d.fiscal_as_of = l.max_date
                GROUP BY d.property_name, l.max_date
            """)
            for row in cur.fetchall():
                results[row[0]] = {
                    'fiscal_as_of': str(row[1]) if row[1] else None,
                    'total_delinquent': round(float(row[2]), 2) if row[2] else 0,
                    'total_prepaid': round(float(row[3]), 2) if row[3] else 0,
                }
    except Exception as exc:
        print(f'DB delinquency current query failed: {exc}')
    return results


def get_db_delinquency_monthly():
    """Get delinquency pct and dollar amount from KPI monthly table.

    Returns dict: property_name -> {YYYY-MM -> {pct, amount, rental_income}}
    """
    results = defaultdict(dict)
    try:
        with connection.cursor() as cur:
            cur.execute("""
                SELECT property_name, enddateofmonth, delinquency, total_rental_income
                FROM web_ai.olympus_lease_kpis_trend_monthly
                WHERE enddateofmonth >= CURRENT_DATE - INTERVAL '15 months'
                AND delinquency >= 0 AND delinquency <= 1
                ORDER BY property_name, enddateofmonth
            """)
            for row in cur.fetchall():
                prop = row[0]
                month_key = row[1].strftime('%Y-%m')
                pct = round(float(row[2]) * 100, 2) if row[2] else None
                ri = float(row[3]) if row[3] else 0
                amt = round(float(row[2]) * ri, 2) if row[2] and ri else None
                results[prop][month_key] = {
                    'pct': pct,
                    'amount': amt,
                    'rental_income': ri,
                }
    except Exception as exc:
        print(f'DB delinquency monthly query failed: {exc}')
    return dict(results)


def _normalize_name(name):
    name = name.lower().strip()
    for suffix in [' apartments', ' apartment homes', ' townhomes']:
        if name.endswith(suffix):
            name = name[:-len(suffix)]
    return name


def _match_property(file_prop_name, db_names):
    """Match file property to DB name(s). Returns a list (may have >1 for split properties).

    Prefers sub-property matches (e.g. 'Encantada - San Pedro' + 'Encantada - Santa Monica')
    over a stale combined entry (e.g. old 'Olympus Encantada').
    """
    norm_file = _normalize_name(file_prop_name)
    # First check for sub-property matches (file name is prefix of DB names)
    sub_matches = []
    for db_name in db_names:
        db_norm = _normalize_name(db_name)
        if db_norm != norm_file and norm_file in db_norm:
            sub_matches.append(db_name)
    if sub_matches:
        return sub_matches
    # Exact match
    if file_prop_name in db_names:
        return [file_prop_name]
    # Normalized exact match
    for db_name in db_names:
        if _normalize_name(db_name) == norm_file:
            return [db_name]
    # Substring match (DB name is prefix of file name)
    matches = []
    for db_name in db_names:
        db_norm = _normalize_name(db_name)
        if db_norm in norm_file:
            matches.append(db_name)
    return matches if matches else []


def verify_delinquency():
    """Compare current-month delinquency from report files vs DB.

    Parses all current files (~73) in parallel using threads.
    Month-end files are parsed on demand via verify_delinquency_months().
    """
    current_files = _list_current_files()
    db_current = get_db_delinquency_current()
    db_names = set(db_current.keys())

    today = date.today()
    current_month_key = today.strftime('%Y-%m')

    # Parse all current files in parallel
    parsed = {}
    with ThreadPoolExecutor(max_workers=12) as pool:
        futures = {}
        for key, fp in current_files.items():
            futures[pool.submit(_parse_delinquency_file, fp)] = key
        for fut in as_completed(futures):
            key = futures[fut]
            data = fut.result()
            if data:
                parsed[key] = data

    results = []
    for (oid, pname) in sorted(parsed.keys()):
        current_data = parsed[(oid, pname)]

        db_matches = _match_property(pname, db_names)

        # Combine DB data from all matched properties (handles split like Encantada)
        if db_matches:
            # Filter out stale matches: if some have recent data and others are old, drop old ones
            dated = [(dbm, db_current.get(dbm)) for dbm in db_matches if db_current.get(dbm)]
            if len(dated) > 1:
                dates = [dp['fiscal_as_of'] for _, dp in dated if dp['fiscal_as_of']]
                if dates:
                    max_date = max(dates)
                    # Keep only matches within 30 days of the newest
                    dated = [(dbm, dp) for dbm, dp in dated
                             if dp['fiscal_as_of'] and dp['fiscal_as_of'] >= max_date[:7]]
                    db_matches = [dbm for dbm, _ in dated]

            db_deli = 0.0
            db_prepaid = 0.0
            db_as_of_dates = []
            for dbm in db_matches:
                dp = db_current.get(dbm)
                if dp:
                    db_deli += dp['total_delinquent']
                    db_prepaid += dp['total_prepaid']
                    if dp['fiscal_as_of']:
                        db_as_of_dates.append(dp['fiscal_as_of'])
            db_deli = round(db_deli, 2)
            db_prepaid = round(db_prepaid, 2)
            db_as_of = max(db_as_of_dates) if db_as_of_dates else None
            db_name = ' + '.join(db_matches) if len(db_matches) > 1 else db_matches[0]
        else:
            db_deli = None
            db_prepaid = None
            db_as_of = None
            db_name = None

        # Current month: compare file total_delinquent vs DB drill-through total
        file_deli = current_data['total_delinquent']
        file_prepaid = current_data['total_prepaid']

        cur_diff = None
        cur_match = None
        if file_deli is not None and db_deli is not None:
            cur_diff = round(file_deli - db_deli, 2)
            threshold = max(500, 0.1 * max(abs(file_deli), abs(db_deli), 1))
            cur_match = abs(cur_diff) <= threshold

        results.append({
            'onesite_id': oid,
            'file_property': pname,
            'db_property': db_name,
            'current_month': current_month_key,
            'current_as_of': current_data['as_of_date'],
            'db_as_of': db_as_of,
            'current_file_delinquent': file_deli,
            'current_file_prepaid': file_prepaid,
            'current_file_net': current_data['net_balance'],
            'current_units_delinquent': current_data['units_with_delinquency'],
            'current_db_delinquent': db_deli,
            'current_db_prepaid': db_prepaid,
            'current_diff': cur_diff,
            'current_match': cur_match,
        })

    return results


def verify_delinquency_months(onesite_id):
    """Parse month-end files for a single property and compare vs DB.

    Called on demand when user expands a property row.
    Returns list of month dicts.
    """
    month_end_files = _list_month_end_files()
    db_monthly = get_db_delinquency_monthly()
    db_names = set(db_monthly.keys())

    today = date.today()
    cutoff_key = date(today.year - 1, today.month, 1).strftime('%Y-%m')

    # Find the property
    target_key = None
    for (oid, pname) in month_end_files:
        if oid == onesite_id:
            target_key = (oid, pname)
            break

    if not target_key:
        return []

    oid, pname = target_key
    file_list = month_end_files[target_key]

    # Parse month-end files with parallelism
    monthly_data = {}
    with ThreadPoolExecutor(max_workers=8) as pool:
        futures = {pool.submit(_parse_delinquency_file, fp): fp for fp in file_list}
        for fut in as_completed(futures):
            data = fut.result()
            if data and data['fiscal_period']:
                monthly_data[data['fiscal_period']] = data

    db_matches = _match_property(pname, db_names)
    # Combine monthly data from all matched DB properties
    db_prop = {}
    if db_matches:
        for dbm in db_matches:
            for mk, vals in db_monthly.get(dbm, {}).items():
                if mk not in db_prop:
                    db_prop[mk] = {'pct': 0, 'amount': 0, 'rental_income': 0}
                if vals['pct'] is not None:
                    db_prop[mk]['pct'] = (db_prop[mk]['pct'] or 0) + vals['pct']
                if vals['amount'] is not None:
                    db_prop[mk]['amount'] = (db_prop[mk]['amount'] or 0) + vals['amount']
                db_prop[mk]['rental_income'] += vals['rental_income']

    all_months = sorted(set(list(monthly_data.keys()) + list(db_prop.keys())))
    all_months = [mk for mk in all_months if mk >= cutoff_key]

    months_display = []
    for mk in all_months:
        fd = monthly_data.get(mk)
        db_d = db_prop.get(mk)
        file_deli = fd['total_delinquent'] if fd else None
        file_prepaid = fd['total_prepaid'] if fd else None
        db_pct = db_d['pct'] if db_d else None
        db_amt = db_d['amount'] if db_d else None
        diff = None
        match = None
        if file_deli is not None and db_amt is not None:
            diff = round(file_deli - db_amt, 2)
            threshold = max(500, 0.1 * max(abs(file_deli), abs(db_amt), 1))
            match = abs(diff) <= threshold

        months_display.append({
            'month': mk,
            'is_current': mk == today.strftime('%Y-%m'),
            'file_total_delinquent': file_deli,
            'file_total_prepaid': file_prepaid,
            'db_delinquency_pct': db_pct,
            'db_delinquency_amt': db_amt,
            'diff': diff,
            'match': match,
        })

    return months_display
