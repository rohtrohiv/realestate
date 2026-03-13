"""
Renewal Tracking verification module.

Compares daily report files from Z drive against what Olympus AI website displays.

Report source (Z drive):
  Lease Expiration Renewal Detail - Excel Report.xls
  → Z:/BI_Reports/Home Office Groups - BI Reports
  → One file per property: {OnesiteID}_{PropertyName}_Lease Expiration Renewal Detail - Excel Report.xls
  → Contains: Lease Expiration Detail sheet with lease_end_date + decision per unit

Website source (DB):
  Unified fact_lease CASE logic — the exact same query that powers the Renewal Tracking
  drillthrough page on Olympus AI.

Checks per property per month:
  1. Total Expirations:  file total == website total?
  2. Renewed:            file renewed == website renewed?
  3. Transfers:          file transfers == website transfers?
"""
import os
import re
import sys
import time
from collections import defaultdict
from datetime import date

import xlrd
from django.db import connection

# ── Report directory ──
_BI_REPORT_DIR = (
    r'Z:\BI_Reports\Home Office Groups - BI Reports'
    if sys.platform == 'win32'
    else '/media/azure-report-storage/BI_Reports/Home Office Groups - BI Reports'
)

DATE_PATTERN = re.compile(r'(\d{1,2})/(\d{1,2})/(\d{4})')
AS_OF_PATTERN = re.compile(r'As of (\d{1,2}/\d{1,2}/\d{4})')

_FILE_CACHE = {}
_CACHE_TTL = 300


# ── File discovery ──

def _list_ler_files():
    """List Lease Expiration Renewal Detail files per property."""
    now = time.time()
    cached = _FILE_CACHE.get('ler')
    if cached and now - cached[0] < _CACHE_TTL:
        return cached[1]
    props = {}
    try:
        for f in os.listdir(_BI_REPORT_DIR):
            m = re.match(
                r'^(\d+)_(.+?)_Lease Expiration Renewal Detail - Excel Report\.xls$', f
            )
            if m:
                oid, pname = m.groups()
                props[(oid, pname)] = os.path.join(_BI_REPORT_DIR, f)
    except FileNotFoundError:
        pass
    _FILE_CACHE['ler'] = (time.time(), props)
    return props


def _extract_as_of_date(filepath):
    """Extract 'As of' date from a report file."""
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


# ── File parser ──

def parse_ler_file(filepath):
    """Parse LER file → per-month counts: total, renewed, vacating, moved_out, mtm, transferring, unknown.

    Returns dict: {month_key: {total, renewed, vacating, moved_out, mtm, transferring, unknown}}
    """
    try:
        wb = xlrd.open_workbook(filepath)
    except Exception:
        return None

    # Find the Lease Expiration Detail sheet
    detail_sheet = None
    for i in range(wb.nsheets):
        if 'lease expiration detail' in wb.sheet_names()[i].lower():
            detail_sheet = wb.sheet_by_index(i)
            break
    if detail_sheet is None:
        detail_sheet = wb.sheet_by_index(0)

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

    if lease_end_col is None:
        return None

    monthly = defaultdict(lambda: {
        'total': 0, 'renewed': 0, 'vacating': 0,
        'moved_out': 0, 'unknown': 0, 'mtm': 0, 'transferring': 0,
    })

    for r in range(header_row + 1, sh.nrows):
        lease_end_raw = str(sh.cell_value(r, lease_end_col)).strip()
        if not lease_end_raw or lease_end_raw == 'N/A':
            continue
        dm = DATE_PATTERN.search(lease_end_raw)
        if not dm:
            continue

        month_num = int(dm.group(1))
        year = int(dm.group(3))
        key = f'{year}-{month_num:02d}'

        monthly[key]['total'] += 1

        if decision_col is not None:
            decision = str(sh.cell_value(r, decision_col)).strip().lower()
            if decision == 'renewed':
                monthly[key]['renewed'] += 1
            elif decision == 'vacating':
                monthly[key]['vacating'] += 1
            elif decision == 'moved out':
                monthly[key]['moved_out'] += 1
            elif 'month to month' in decision or decision == 'mtm':
                monthly[key]['mtm'] += 1
            elif 'transfer' in decision:
                monthly[key]['transferring'] += 1
            elif decision == 'unknown' or not decision:
                monthly[key]['unknown'] += 1

    return dict(monthly)


# ── DB query: website values ──

def get_website_counts():
    """Get per-property per-month counts using the EXACT same unified CASE logic
    that the Olympus AI Renewal Tracking page uses.

    Returns: {prop_num: {month_key: {total, renewed, transferring, notice_given, ...}}}
    """
    from dateutil.relativedelta import relativedelta

    today = date.today()
    start_date = today.replace(day=1) - relativedelta(months=12)
    end_date = today.replace(day=1) + relativedelta(months=7)

    sql = """
    WITH categorized AS (
        SELECT DISTINCT ON (fl.site_id_property_unit_number)
            SPLIT_PART(fl.site_id_property_unit_number, '-', 2)::int AS prop_num,
            EXTRACT(YEAR FROM fl.lease_end_date)::int AS yr,
            EXTRACT(MONTH FROM fl.lease_end_date)::int AS mo,
            fl.site_id_property_unit_number,
            CASE
                WHEN fl.move_out_reason ILIKE '%%transfer%%'
                     AND fl.move_out_reason NOT ILIKE '%%employment transfer%%'
                     AND fl.move_out_reason NOT ILIKE '%%military transfer%%'
                     AND fl.move_out_reason NOT ILIKE '%%job transfer%%'
                     AND fl.move_out_reason NOT ILIKE '%%work transfer%%'
                     AND fl.move_out_reason NOT ILIKE '%%transfer for work%%'
                     AND fl.move_out_reason NOT ILIKE '%%transferring for work%%'
                     THEN 'Transferring'
                WHEN (fl.move_out_reason ILIKE '%%skip%%' OR fl.move_out_reason ILIKE '%%abandon%%')
                     AND COALESCE(fl.moved_out_date, fl.scheduled_move_out) IS NOT NULL
                     AND COALESCE(fl.moved_out_date, fl.scheduled_move_out) < fl.lease_end_date
                     THEN 'Skip'
                WHEN fl.move_out_reason ILIKE '%%evict%%' THEN 'Eviction'
                WHEN fl.notice_given_date IS NOT NULL THEN 'Notice Given'
                WHEN COALESCE(fl.moved_out_date, fl.scheduled_move_out) IS NOT NULL
                     AND DATE_TRUNC('month', COALESCE(fl.moved_out_date, fl.scheduled_move_out))
                        < DATE_TRUNC('month', fl.lease_end_date)
                     THEN 'Early Termination'
                WHEN COALESCE(fl.moved_out_date, fl.scheduled_move_out) IS NOT NULL
                     AND COALESCE(fl.moved_out_date, fl.scheduled_move_out) < fl.lease_end_date
                     THEN 'Notice Given'
                WHEN fl.moved_out_date IS NOT NULL THEN 'Notice Given'
                WHEN ler.decision = 'Renewed' THEN 'Renewed'
                WHEN ler.decision = 'Vacating' THEN 'Notice Given'
                WHEN ler.decision IN ('Transferring', 'Transfer') THEN 'Transferring'
                WHEN ler.decision = 'MTM' THEN 'MTM'
                WHEN ler.decision IS NOT NULL THEN ler.decision
                ELSE 'Unknown'
            END AS category
        FROM analytics.fact_lease fl
        LEFT JOIN analytics.fact_lease_expiration_renewal ler
            ON ler.site_id_property_unit_number = fl.site_id_property_unit_number
            AND ler.import_type = 'Current'
            AND ler.lease_end_date = fl.lease_end_date
        WHERE fl.lease_end_date >= %s
          AND fl.lease_end_date < %s
          AND fl.occupancy_status IN ('Current resident', 'Former resident')
        ORDER BY fl.site_id_property_unit_number, fl.lease_end_date DESC
    )
    SELECT prop_num, yr, mo, category, COUNT(*) AS cnt
    FROM categorized
    GROUP BY prop_num, yr, mo, category
    ORDER BY prop_num, yr, mo
    """

    results = defaultdict(lambda: defaultdict(lambda: {
        'total': 0, 'renewed': 0, 'notice_given': 0, 'transferring': 0,
        'skip': 0, 'eviction': 0, 'et': 0, 'mtm': 0, 'unknown': 0, 'other': 0,
    }))

    with connection.cursor() as cur:
        cur.execute(sql, [start_date, end_date])
        for row in cur.fetchall():
            prop_num, yr, mo, category, cnt = row
            key = f'{yr}-{mo:02d}'
            bucket = results[prop_num][key]
            bucket['total'] += cnt
            cat_lower = category.lower() if category else 'unknown'
            if cat_lower == 'renewed':
                bucket['renewed'] += cnt
            elif cat_lower == 'notice given':
                bucket['notice_given'] += cnt
            elif cat_lower == 'transferring':
                bucket['transferring'] += cnt
            elif cat_lower == 'skip':
                bucket['skip'] += cnt
            elif cat_lower == 'eviction':
                bucket['eviction'] += cnt
            elif cat_lower == 'early termination':
                bucket['et'] += cnt
            elif cat_lower == 'mtm':
                bucket['mtm'] += cnt
            elif cat_lower == 'unknown':
                bucket['unknown'] += cnt
            else:
                bucket['other'] += cnt

    return dict(results)


def get_property_map():
    """Get property_number -> property_name mapping."""
    sql = """
    SELECT DISTINCT ON (property_number) property_number, property_name
    FROM analytics.dim_info_property
    WHERE property_number IS NOT NULL
    ORDER BY property_number, modified_date DESC NULLS LAST
    """
    with connection.cursor() as cur:
        cur.execute(sql)
        return {r[0]: r[1] for r in cur.fetchall()}


# ── Main verification ──

def verify_renewal_tracking():
    """Compare LER report files (Z drive) against Olympus AI website data.

    Per property per month, checks:
      - Total Expirations match?
      - Renewed count match?
      - Transfers count match?

    Returns structured data for the verification page.
    """
    from concurrent.futures import ThreadPoolExecutor
    from dateutil.relativedelta import relativedelta

    ler_files = _list_ler_files()
    prop_map = get_property_map()
    website = get_website_counts()

    today = date.today()
    current_month = today.strftime('%Y-%m')

    # Parse LER files in parallel
    def _parse(item):
        (oid, pname), filepath = item
        data = parse_ler_file(filepath)
        as_of = _extract_as_of_date(filepath)
        return oid, pname, data, as_of

    ler_parsed = {}
    ler_as_of = None
    if ler_files:
        items = sorted(ler_files.items(), key=lambda x: x[0])
        with ThreadPoolExecutor(max_workers=8) as executor:
            for oid, pname, data, as_of in executor.map(_parse, items):
                if data:
                    ler_parsed[(oid, pname)] = data
                if as_of and not ler_as_of:
                    ler_as_of = as_of

    # Build OID -> prop_num mapping (batch lookup)
    oid_to_propnum = {}
    all_oids = set(oid for (oid, _) in ler_parsed.keys())
    if all_oids:
        placeholders = ','.join(['%s'] * len(all_oids))
        with connection.cursor() as cur:
            cur.execute(f"""
                SELECT DISTINCT
                    SPLIT_PART(site_id_property_unit_number, '-', 1) AS oid,
                    SPLIT_PART(site_id_property_unit_number, '-', 2)::int AS prop_num
                FROM analytics.fact_lease
                WHERE SPLIT_PART(site_id_property_unit_number, '-', 1) IN ({placeholders})
                LIMIT 500
            """, list(all_oids))
            for row in cur.fetchall():
                oid_to_propnum[row[0]] = row[1]

    # Reverse map
    propnum_to_file = {}
    for (oid, pname), data in ler_parsed.items():
        pnum = oid_to_propnum.get(oid)
        if pnum:
            propnum_to_file[pnum] = {'data': data, 'oid': oid, 'file_name': pname}

    # Build month range: 12 months back + current + 6 months forward
    start = today.replace(day=1) - relativedelta(months=12)
    end = today.replace(day=1) + relativedelta(months=7)
    months = []
    d = start
    while d < end:
        months.append(f'{d.year}-{d.month:02d}')
        d += relativedelta(months=1)

    # All property numbers (union of file + website)
    all_prop_nums = sorted(set(list(website.keys()) + list(propnum_to_file.keys())))

    results = []
    total_ok = 0
    total_mismatch = 0
    total_no_file = 0

    for pnum in all_prop_nums:
        pname = prop_map.get(pnum, f'Property {pnum}')
        file_info = propnum_to_file.get(pnum)
        has_file = file_info is not None
        file_data = file_info['data'] if file_info else {}
        oid = file_info['oid'] if file_info else ''

        month_details = []
        for mk in months:
            f = file_data.get(mk, {})
            w = website.get(pnum, {}).get(mk, {})

            file_total = f.get('total', 0)
            file_renewed = f.get('renewed', 0)
            file_transfer = f.get('transferring', 0)
            file_vacating = f.get('vacating', 0)
            file_moved_out = f.get('moved_out', 0)
            file_mtm = f.get('mtm', 0)
            file_unknown = f.get('unknown', 0)

            web_total = w.get('total', 0)
            web_renewed = w.get('renewed', 0)
            web_transfer = w.get('transferring', 0)
            web_notice = w.get('notice_given', 0)
            web_skip = w.get('skip', 0)
            web_eviction = w.get('eviction', 0)
            web_et = w.get('et', 0)
            web_mtm = w.get('mtm', 0)
            web_unknown = w.get('unknown', 0)

            has_data = file_total > 0 or web_total > 0
            if not has_data:
                continue

            # Checks: file vs website
            total_match = (file_total == web_total) if has_file else None
            renewed_match = (file_renewed == web_renewed) if has_file else None
            transfer_match = (file_transfer == web_transfer) if has_file else None

            total_diff = file_total - web_total if has_file else None
            renewed_diff = file_renewed - web_renewed if has_file else None
            transfer_diff = file_transfer - web_transfer if has_file else None

            month_details.append({
                'month': mk,
                'is_current': mk == current_month,
                # File (LER Report)
                'file_total': file_total,
                'file_renewed': file_renewed,
                'file_transfer': file_transfer,
                'file_vacating': file_vacating,
                'file_moved_out': file_moved_out,
                'file_mtm': file_mtm,
                'file_unknown': file_unknown,
                # Website (Olympus AI)
                'web_total': web_total,
                'web_renewed': web_renewed,
                'web_transfer': web_transfer,
                'web_notice': web_notice,
                'web_skip': web_skip,
                'web_eviction': web_eviction,
                'web_et': web_et,
                'web_mtm': web_mtm,
                'web_unknown': web_unknown,
                # Checks
                'total_match': total_match,
                'renewed_match': renewed_match,
                'transfer_match': transfer_match,
                'total_diff': total_diff,
                'renewed_diff': renewed_diff,
                'transfer_diff': transfer_diff,
            })

        # Current month summary for the top-level row
        cur_mo = next((m for m in month_details if m['is_current']), None)
        if not cur_mo and month_details:
            cur_mo = month_details[-1]  # fallback to latest month with data

        if cur_mo:
            if not has_file:
                total_no_file += 1
            elif cur_mo['total_match'] and cur_mo['renewed_match'] and cur_mo['transfer_match']:
                total_ok += 1
            else:
                total_mismatch += 1

        results.append({
            'property': pname,
            'prop_num': pnum,
            'onesite_id': oid,
            'has_file': has_file,
            'current_month': current_month,
            # Current month file
            'cur_file_total': cur_mo['file_total'] if cur_mo and has_file else None,
            'cur_file_renewed': cur_mo['file_renewed'] if cur_mo and has_file else None,
            'cur_file_transfer': cur_mo['file_transfer'] if cur_mo and has_file else None,
            # Current month website
            'cur_web_total': cur_mo['web_total'] if cur_mo else 0,
            'cur_web_renewed': cur_mo['web_renewed'] if cur_mo else 0,
            'cur_web_transfer': cur_mo['web_transfer'] if cur_mo else 0,
            # Checks
            'total_match': cur_mo['total_match'] if cur_mo else None,
            'renewed_match': cur_mo['renewed_match'] if cur_mo else None,
            'transfer_match': cur_mo['transfer_match'] if cur_mo else None,
            'months': month_details,
        })

    return {
        'rows': results,
        'summary': {
            'total': len(results),
            'matched': total_ok,
            'mismatched': total_mismatch,
            'no_file': total_no_file,
        },
        'report_name': 'Lease Expiration Renewal Detail (Z drive)',
        'ler_as_of': ler_as_of,
    }
