"""
Import Portfolio Excel into both property stage tables.

Source: Z:\Olympus Real Estate Data\Olympus Portfolio of Real Estate Owned and Managed.xlsx
Targets:
    web_ai.real_estate_owned_managed_property_stage
    analytics.dim_real_estate_owned_managed_property_stage

Usage:
    python Scripts/import_portfolio_excel.py              # Show diff only (no changes)
    python Scripts/import_portfolio_excel.py --apply      # Show diff and apply changes
"""

import os
import sys
from datetime import datetime, date
from pathlib import Path
from decimal import Decimal, InvalidOperation

# Setup Django
PROJECT_DIR = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(PROJECT_DIR))
os.environ.setdefault('DJANGO_SETTINGS_MODULE', 'olympusproperty.settings')

import django
django.setup()

import openpyxl
from django.db import connection

SOURCE_FILE = r'Z:\Olympus Real Estate Data\Olympus Portfolio of Real Estate Owned and Managed.xlsx'

WEB_AI_TABLE = 'web_ai.real_estate_owned_managed_property_stage'
ANALYTICS_TABLE = 'analytics.dim_real_estate_owned_managed_property_stage'

# Excel column index -> DB column name
COLUMN_MAP = {
    0: 'property_id',
    1: 'property_name',
    2: 'city',
    3: 'state',
    4: 'year_built',
    5: 'unit_count',
    6: 'acquisition_date',
    7: 'management_date',
    8: 'purchase_price',
    9: 'price_per_unit',
    10: 'going_in_cap_rate',
    11: 'type',
    12: 'seller',
    13: 'seller_contact',
    14: 'equity_partner',
    15: 'lender',
    16: 'ltv',
    17: 'initial_loan_balance',
    18: 'current_total_loan_balance',
    19: 'estimated_value',
    20: 'est_per_unit',
    21: 'cost_basis',
    22: 'cost_basis_per_unit',
    23: 'net_equity',
    24: 'recap',
    25: 'recap_price',
    26: 'disposition_date',
    27: 'sale_price',
    28: 'sale_price_per_unit',
    29: 'em',
    30: 'irr',
    # 31: skip (Column3)
    32: 'js_name',
}

DB_COLS = [c for c in COLUMN_MAP.values()]

DATE_COLS = {'acquisition_date', 'management_date', 'disposition_date'}
INT_COLS = {'property_id', 'year_built', 'unit_count'}
NUM_COLS = {
    'purchase_price', 'price_per_unit', 'going_in_cap_rate', 'ltv',
    'initial_loan_balance', 'current_total_loan_balance', 'estimated_value',
    'est_per_unit', 'cost_basis', 'cost_basis_per_unit', 'net_equity',
    'recap_price', 'sale_price', 'sale_price_per_unit', 'em', 'irr',
}
TEXT_COLS = {
    'property_name', 'city', 'state', 'type', 'seller', 'seller_contact',
    'equity_partner', 'lender', 'recap', 'js_name',
}


def parse_date(val):
    if val is None:
        return None
    if isinstance(val, (datetime, date)):
        return val.date() if isinstance(val, datetime) else val
    s = str(val).strip()
    if not s:
        return None
    for fmt in ('%Y-%m-%d', '%m/%d/%Y', '%m-%d-%Y', '%m/%d/%y'):
        try:
            return datetime.strptime(s, fmt).date()
        except ValueError:
            continue
    return None


def parse_num(val):
    if val is None:
        return None
    if isinstance(val, (int, float, Decimal)):
        return float(val) if val != 0 else None
    s = str(val).strip().replace(',', '').replace('$', '').replace('%', '')
    if not s or s == '-' or s == 'N/A':
        return None
    try:
        v = float(s)
        return v if v != 0 else None
    except ValueError:
        return None


def parse_int(val):
    if val is None:
        return None
    if isinstance(val, (int, float)):
        return int(val)
    s = str(val).strip().replace(',', '')
    if not s:
        return None
    try:
        return int(float(s))
    except ValueError:
        return None


def parse_text(val):
    if val is None:
        return None
    s = str(val).strip()
    return s if s else None


def normalize(val, col):
    """Normalize a value for comparison."""
    if val is None:
        return None
    if col in DATE_COLS:
        if isinstance(val, datetime):
            return val.date()
        if isinstance(val, date):
            return val
        return None
    if col in INT_COLS:
        try:
            return int(val)
        except (ValueError, TypeError):
            return None
    if col in NUM_COLS:
        try:
            return round(float(val), 4)
        except (ValueError, TypeError):
            return None
    if col in TEXT_COLS:
        s = str(val).strip() if val else None
        return s if s else None
    return val


def values_equal(db_val, excel_val, col):
    """Compare DB value to Excel value after normalization."""
    a = normalize(db_val, col)
    b = normalize(excel_val, col)
    if a is None and b is None:
        return True
    if a is None or b is None:
        return False
    if col in NUM_COLS:
        return abs(a - b) < 0.01
    return a == b


def read_excel():
    """Read all rows from the Portfolio Excel. Returns list of dicts.

    Deduplicates by property_id — when the same ID appears multiple times
    (e.g. sold then re-acquired), keeps the active row (no disposition_date).
    If all rows are sold, keeps the most recent disposition.
    """
    wb = openpyxl.load_workbook(SOURCE_FILE, read_only=True, data_only=True)
    ws = wb['Portfolio']

    all_rows = []
    for row in ws.iter_rows(min_row=2, values_only=True):
        prop_id = parse_int(row[0])
        if prop_id is None:
            continue

        record = {}
        for col_idx, db_col in COLUMN_MAP.items():
            val = row[col_idx] if col_idx < len(row) else None
            if db_col in DATE_COLS:
                record[db_col] = parse_date(val)
            elif db_col in INT_COLS:
                record[db_col] = parse_int(val)
            elif db_col in NUM_COLS:
                record[db_col] = parse_num(val)
            elif db_col in TEXT_COLS:
                record[db_col] = parse_text(val)
            else:
                record[db_col] = val
        all_rows.append(record)

    wb.close()

    # Deduplicate: prefer active (no disposition) over sold
    by_id = {}
    for record in all_rows:
        pid = record['property_id']
        if pid not in by_id:
            by_id[pid] = record
        else:
            existing = by_id[pid]
            existing_active = existing.get('disposition_date') is None
            new_active = record.get('disposition_date') is None
            if new_active and not existing_active:
                by_id[pid] = record  # prefer active row
            elif not new_active and not existing_active:
                # Both sold — keep more recent disposition
                if (record.get('disposition_date') or date.min) > (existing.get('disposition_date') or date.min):
                    by_id[pid] = record

    rows = list(by_id.values())
    if len(rows) < len(all_rows):
        print(f'  Note: {len(all_rows) - len(rows)} duplicate IDs resolved (active rows preferred)')
    return rows


def dedup_table(table_name):
    """Remove duplicate property_id rows from a table, keeping the most recent."""
    with connection.cursor() as cur:
        cur.execute(f"""
            DELETE FROM {table_name}
            WHERE ctid NOT IN (
                SELECT DISTINCT ON (property_id) ctid
                FROM {table_name}
                WHERE property_id IS NOT NULL
                ORDER BY property_id, insert_at DESC NULLS LAST
            )
            AND property_id IS NOT NULL
        """)
        if cur.rowcount > 0:
            print(f'  Cleaned up {cur.rowcount} duplicate rows in {table_name}')


def read_db(auto_dedup=True):
    """Read all rows from the stage table. Returns dict of property_id -> row dict.

    If auto_dedup is True, removes duplicate property_id rows from both tables first.
    """
    if auto_dedup:
        dedup_table(WEB_AI_TABLE)
        dedup_table(ANALYTICS_TABLE)

    cols = DB_COLS + ['insert_at']
    col_str = ', '.join(cols)
    with connection.cursor() as cur:
        cur.execute(f'SELECT {col_str} FROM {WEB_AI_TABLE} WHERE property_id IS NOT NULL')
        result = {}
        for row in cur.fetchall():
            d = dict(zip(cols, row))
            result[d['property_id']] = d
    return result


def main():
    apply = '--apply' in sys.argv
    ts = datetime.now().strftime('%Y-%m-%d %H:%M:%S')

    print(f'[{ts}] Portfolio Excel Import {"(APPLYING CHANGES)" if apply else "(DIFF ONLY)"}')
    print(f'Source: {SOURCE_FILE}\n')

    if not os.path.isfile(SOURCE_FILE):
        print(f'ERROR: File not found: {SOURCE_FILE}')
        sys.exit(1)

    excel_rows = read_excel()
    db_rows = read_db()
    print(f'Excel: {len(excel_rows)} rows (with IDs)')
    print(f'DB:    {len(db_rows)} rows (with IDs)\n')

    excel_by_id = {r['property_id']: r for r in excel_rows}

    # ── NEW: in Excel but not in DB ──
    new_ids = sorted(set(excel_by_id.keys()) - set(db_rows.keys()))
    if new_ids:
        print(f'=== NEW ({len(new_ids)} properties) ===')
        for pid in new_ids:
            r = excel_by_id[pid]
            print(f'  {pid:>5}  {r.get("property_name",""):35s}  {r.get("unit_count",0):>5} units  {r.get("type",""):15s}  {r.get("equity_partner","") or ""}')
        print()

    # ── CHANGED: in both, but values differ ──
    changed = []
    for pid in sorted(set(excel_by_id.keys()) & set(db_rows.keys())):
        excel_r = excel_by_id[pid]
        db_r = db_rows[pid]
        diffs = []
        for col in DB_COLS:
            if col == 'property_id':
                continue
            if not values_equal(db_r.get(col), excel_r.get(col), col):
                diffs.append((col, db_r.get(col), excel_r.get(col)))
        if diffs:
            changed.append((pid, excel_r.get('property_name', ''), diffs))

    if changed:
        print(f'=== CHANGED ({len(changed)} properties) ===')
        for pid, name, diffs in changed:
            print(f'  {pid:>5}  {name}')
            for col, old, new in diffs:
                print(f'         {col}: {old} -> {new}')
        print()

    # ── DB ONLY: in DB but not in Excel (report only, never delete) ──
    db_only = sorted(set(db_rows.keys()) - set(excel_by_id.keys()))
    if db_only:
        print(f'=== IN DB BUT NOT IN EXCEL ({len(db_only)} — kept, not deleted) ===')
        for pid in db_only:
            r = db_rows[pid]
            print(f'  {pid:>5}  {r.get("property_name",""):35s}  {r.get("unit_count",0) or 0:>5} units')
        print()

    # ── Summary ──
    no_changes = not new_ids and not changed
    if no_changes:
        print('No changes detected. DB matches Excel.')
        return

    print(f'Summary: {len(new_ids)} new, {len(changed)} changed, {len(db_only)} DB-only (kept)')

    if not apply:
        print('\nRun with --apply to write these changes to the database.')
        return

    # ── Apply changes to both tables ──
    print('\nApplying...')
    tables = [WEB_AI_TABLE, ANALYTICS_TABLE]
    with connection.cursor() as cur:
        for table in tables:
            # Insert new rows
            for pid in new_ids:
                record = excel_by_id[pid]
                cols = DB_COLS + ['insert_at']
                vals = [record.get(c) for c in DB_COLS] + [datetime.now()]
                placeholders = ', '.join(['%s'] * len(cols))
                cur.execute(
                    f'INSERT INTO {table} ({", ".join(cols)}) VALUES ({placeholders})',
                    vals
                )

            # Update changed rows
            for pid, name, diffs in changed:
                record = excel_by_id[pid]
                set_parts = []
                params = []
                for col, old, new in diffs:
                    set_parts.append(f'{col} = %s')
                    params.append(record.get(col))
                set_parts.append('insert_at = %s')
                params.append(datetime.now())
                params.append(pid)
                cur.execute(
                    f'UPDATE {table} SET {", ".join(set_parts)} WHERE property_id = %s',
                    params
                )

            print(f'  {table}: {len(new_ids)} inserted, {len(changed)} updated')

    print('Done.')


if __name__ == '__main__':
    main()
