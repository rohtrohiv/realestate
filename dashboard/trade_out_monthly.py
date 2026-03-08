"""
Monthly Trade Out parser and DB comparison.

Reads LeaseTradeoutReport.csv from Z:\Reports\PowerBIReportsFile\Reports\LeaseTradeOut
Groups by property and month/year of "Current Lease | Lease Start"
Compares against DB: web_ai.trade_out_drill_through

CSV Trade Out % is already percentage (e.g. 3.65)
DB Trade Out % is decimal fraction (e.g. 0.049 = 4.9%) -- multiply by 100
"""
import csv
import os
import re
from collections import defaultdict
from datetime import date

from django.db import connection


CSV_PATH = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), 'LeaseTradeOut', 'LeaseTradeoutReport.csv')
DATE_PATTERN = re.compile(r'(\d{1,2})/(\d{1,2})/(\d{2,4})')


def parse_trade_out_monthly():
    """Parse LeaseTradeoutReport.csv, group by property + month."""
    results = defaultdict(lambda: defaultdict(lambda: {
        'count': 0, 'dollar': [], 'pct': [],
    }))

    with open(CSV_PATH, 'r', encoding='utf-8-sig') as f:
        reader = csv.DictReader(f)
        for row in reader:
            prop = row.get('Property Name', '').strip()
            if not prop:
                continue
            lease_start = row.get('Current Lease | Lease Start', '')
            dm = DATE_PATTERN.search(lease_start)
            if not dm:
                continue

            month = int(dm.group(1))
            year = int(dm.group(3))
            if year < 100:
                year += 2000
            key = f'{year}-{month:02d}'

            try:
                dollar = float(row.get('Trade Out $', '').replace(',', ''))
            except (ValueError, TypeError):
                dollar = None
            try:
                pct = float(row.get('Trade Out %', '').replace(',', ''))
            except (ValueError, TypeError):
                pct = None

            results[prop][key]['count'] += 1
            if dollar is not None:
                results[prop][key]['dollar'].append(dollar)
            if pct is not None:
                results[prop][key]['pct'].append(pct)

    # Compute averages
    parsed = {}
    for prop, months in results.items():
        parsed[prop] = {}
        for mk, data in months.items():
            parsed[prop][mk] = {
                'count': data['count'],
                'avg_dollar': round(sum(data['dollar']) / len(data['dollar']), 2) if data['dollar'] else None,
                'avg_pct': round(sum(data['pct']) / len(data['pct']), 2) if data['pct'] else None,
            }
    return parsed


def get_db_trade_out_monthly():
    """Get trade out from DB drill-through, grouped by property + month."""
    results = defaultdict(lambda: defaultdict(lambda: {
        'count': 0, 'dollar': [], 'pct': [],
    }))
    try:
        with connection.cursor() as cur:
            cur.execute("""
                SELECT property_name,
                       "Current Lease Start Date",
                       "Trade Out $",
                       "Trade Out %"
                FROM web_ai.trade_out_drill_through
                WHERE "Current Lease Start Date" >= CURRENT_DATE - INTERVAL '15 months'
            """)
            for row in cur.fetchall():
                prop = row[0]
                start_date = row[1]
                if not prop or not start_date:
                    continue
                mk = start_date.strftime('%Y-%m')
                dollar = float(row[2]) if row[2] is not None else None
                pct = float(row[3]) * 100 if row[3] is not None else None  # decimal -> %

                results[prop][mk]['count'] += 1
                if dollar is not None:
                    results[prop][mk]['dollar'].append(dollar)
                if pct is not None:
                    results[prop][mk]['pct'].append(pct)
    except Exception as exc:
        print(f'DB trade out query failed: {exc}')
        return {}

    parsed = {}
    for prop, months in results.items():
        parsed[prop] = {}
        for mk, data in months.items():
            parsed[prop][mk] = {
                'count': data['count'],
                'avg_dollar': round(sum(data['dollar']) / len(data['dollar']), 2) if data['dollar'] else None,
                'avg_pct': round(sum(data['pct']) / len(data['pct']), 2) if data['pct'] else None,
            }
    return parsed


def _normalize_name(name):
    if not name:
        return ''
    name = name.lower().strip()
    for suffix in [' apartments', ' apartment homes', ' townhomes']:
        if name.endswith(suffix):
            name = name[:-len(suffix)]
    return name


def _match_property(file_prop_name, db_names):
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


def verify_trade_out_monthly():
    """Compare monthly trade out from CSV file vs DB."""
    file_data = parse_trade_out_monthly()
    db_data = get_db_trade_out_monthly()
    db_names = set(db_data.keys())

    today = date.today()
    current_month_key = today.strftime('%Y-%m')
    cutoff = date(today.year, today.month, 1)
    cutoff = date(cutoff.year - 1, cutoff.month, 1)
    cutoff_key = cutoff.strftime('%Y-%m')

    results = []
    for prop in sorted(file_data.keys()):
        file_monthly = file_data[prop]
        db_name = _match_property(prop, db_names)
        db_monthly = db_data.get(db_name, {}) if db_name else {}

        all_months = sorted(mk for mk in set(list(file_monthly.keys()) + list(db_monthly.keys())) if mk >= cutoff_key)

        months_data = []
        for mk in all_months:
            fd = file_monthly.get(mk, {})
            dd = db_monthly.get(mk, {})
            file_avg_dollar = fd.get('avg_dollar')
            db_avg_dollar = dd.get('avg_dollar')
            file_avg_pct = fd.get('avg_pct')
            db_avg_pct = dd.get('avg_pct')

            diff_dollar = None
            diff_pct = None
            match = None
            if file_avg_dollar is not None and db_avg_dollar is not None:
                diff_dollar = round(file_avg_dollar - db_avg_dollar, 2)
                diff_pct = round(file_avg_pct - db_avg_pct, 2) if file_avg_pct is not None and db_avg_pct is not None else None
                match = abs(diff_dollar) < 10.0

            months_data.append({
                'month': mk,
                'is_current': mk == current_month_key,
                'file_count': fd.get('count', 0),
                'file_avg_dollar': file_avg_dollar,
                'file_avg_pct': file_avg_pct,
                'db_count': dd.get('count', 0),
                'db_avg_dollar': db_avg_dollar,
                'db_avg_pct': db_avg_pct,
                'diff_dollar': diff_dollar,
                'diff_pct': diff_pct,
                'match': match,
            })

        current_file = file_monthly.get(current_month_key, {})
        current_db = db_monthly.get(current_month_key, {})
        cur_diff = None
        cur_match = None
        if current_file.get('avg_dollar') is not None and current_db.get('avg_dollar') is not None:
            cur_diff = round(current_file['avg_dollar'] - current_db['avg_dollar'], 2)
            cur_match = abs(cur_diff) < 10.0

        results.append({
            'file_property': prop,
            'db_property': db_name,
            'current_month': current_month_key,
            'current_file_count': current_file.get('count', 0),
            'current_file_avg_dollar': current_file.get('avg_dollar'),
            'current_file_avg_pct': current_file.get('avg_pct'),
            'current_db_count': current_db.get('count', 0),
            'current_db_avg_dollar': current_db.get('avg_dollar'),
            'current_db_avg_pct': current_db.get('avg_pct'),
            'current_diff': cur_diff,
            'current_match': cur_match,
            'months': months_data,
        })

    return results
