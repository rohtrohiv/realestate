r"""
Import Portfolio Excel into the analytics property stage table.

Source: Z:\Olympus Real Estate Data\Olympus Portfolio of Real Estate Owned and Managed.xlsx
Target:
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

# The portfolio Excel lives on the azure-report-storage share, mapped to Z: in
# interactive sessions. Scheduled tasks run in a session without that mapping,
# so we fall back to the UNC path (and honor an env override for the server).
# On the prod Linux app server the same share is mounted via cifs at
# /media/azure-report-storage, so that POSIX path is included for the
# server-side scheduled reconcile (see PROD_CRON_JOBS.md).
_REL = r'Olympus Real Estate Data\Olympus Portfolio of Real Estate Owned and Managed.xlsx'
_REL_POSIX = _REL.replace('\\', '/')
_SOURCE_CANDIDATES = [
    os.environ.get('PORTFOLIO_EXCEL_PATH'),
    'Z:\\' + _REL,
    r'\\10.200.155.8\azure-report-storage' + '\\' + _REL,
    '/media/azure-report-storage/' + _REL_POSIX,
]


def _resolve_source():
    for cand in _SOURCE_CANDIDATES:
        if cand and os.path.isfile(cand):
            return cand
    # Fall back to the mapped-drive path so the error message is the familiar one.
    return 'Z:\\' + _REL


SOURCE_FILE = _resolve_source()

TARGET_TABLE = 'analytics.dim_real_estate_owned_managed_property_stage'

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
    # 33: skip (Region — present in the sheet but not imported)
    # management_end_date: HYBRID field (added 2026-07-01). Column 34
    # ("Management End Date"), first column after Region — the date Olympus
    # stopped managing the property (distinct from Disposition Date / the sale).
    #   * A FILLED Excel cell OVERRIDES the DB (human wins) — see the blank-cell
    #     skip in the CHANGED loop below.
    #   * A BLANK cell leaves the DB value alone; the monthly
    #     detect_management_end_dates job auto-fills off-boards there.
    # So the workbook is the override/control layer, not the sole source — you
    # only fill a cell to correct or pre-empt the auto-detected value.
    34: 'management_end_date',
}

DB_COLS = [c for c in COLUMN_MAP.values()] + ['is_current_flag']

DATE_COLS = {'acquisition_date', 'management_date', 'disposition_date', 'management_end_date'}
INT_COLS = {'property_id', 'year_built', 'unit_count'}
NUM_COLS = {
    'purchase_price', 'price_per_unit', 'going_in_cap_rate', 'ltv',
    'initial_loan_balance', 'current_total_loan_balance', 'estimated_value',
    'est_per_unit', 'cost_basis', 'cost_basis_per_unit', 'net_equity',
    'recap_price', 'sale_price', 'sale_price_per_unit', 'em', 'irr',
}
TEXT_COLS = {
    'property_name', 'city', 'state', 'type', 'seller', 'seller_contact',
    'equity_partner', 'lender', 'recap', 'js_name', 'is_current_flag',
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


def row_key(record):
    """Composite key: (property_id, acquisition_date, management_date).

    A property can appear multiple times (sold then re-acquired, or
    ownership vs 3rd-party management), so property_id alone is not unique.
    """
    return (record['property_id'], record.get('acquisition_date'), record.get('management_date'))


def _sortable_key(key):
    """Make composite keys sortable when dates can be None."""
    return (key[0] or 0, key[1] or date.min, key[2] or date.min)


def read_excel():
    """Read all rows from the Portfolio Excel. Returns list of dicts.

    Keeps all rows — a property_id can appear multiple times when there are
    separate tenures (sold then re-acquired, ownership vs management, etc.).
    Only removes true duplicates (identical composite key).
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

    # Remove true duplicates only (identical composite key)
    seen = {}
    rows = []
    for record in all_rows:
        key = row_key(record)
        if key not in seen:
            seen[key] = True
            rows.append(record)

    if len(rows) < len(all_rows):
        print(f'  Note: {len(all_rows) - len(rows)} true duplicate rows removed')

    # Compute is_current_flag:
    #   'Y' if property_name appears once (single tenure)
    #   'Y' if multiple tenures but this row has no disposition_date (active)
    #   'N' for historical/sold rows of multi-tenure properties
    name_counts = {}
    for r in rows:
        norm = (r.get('property_name') or '').strip().lower()
        name_counts[norm] = name_counts.get(norm, 0) + 1

    for r in rows:
        norm = (r.get('property_name') or '').strip().lower()
        if name_counts[norm] == 1:
            r['is_current_flag'] = 'Y'
        elif r.get('disposition_date') is None:
            r['is_current_flag'] = 'Y'
        else:
            r['is_current_flag'] = 'N'

    return rows


def dedup_table(table_name):
    """Remove true duplicate rows (identical composite key) from a table.

    Requires DELETE privilege. On a least-privilege connection (e.g. the prod
    web-app user, which has INSERT/UPDATE but not DELETE) this step is skipped
    gracefully: the import's insert/update work still proceeds, and a
    DELETE-capable run (the workstation watcher) handles dedup instead. The
    scheduled server reconcile never creates duplicates on its own — it only
    inserts genuinely-new composite keys — so skipping this here is safe.
    """
    from django.db.utils import ProgrammingError
    try:
        with connection.cursor() as cur:
            cur.execute(f"""
                DELETE FROM {table_name}
                WHERE ctid NOT IN (
                    SELECT DISTINCT ON (property_id, acquisition_date, management_date) ctid
                    FROM {table_name}
                    WHERE property_id IS NOT NULL
                    ORDER BY property_id, acquisition_date, management_date, insert_at DESC NULLS LAST
                )
                AND property_id IS NOT NULL
            """)
            if cur.rowcount > 0:
                print(f'  Cleaned up {cur.rowcount} true duplicate rows in {table_name}')
    except ProgrammingError as e:
        if 'permission denied' in str(e).lower():
            print(f'  Note: skipping dedup of {table_name} (connection lacks DELETE '
                  f'privilege — dedup is handled by the DELETE-capable watcher run)')
            try:
                connection.rollback()
            except Exception:
                pass
        else:
            raise


def read_db(auto_dedup=True):
    """Read all rows from the stage table. Returns dict of composite key -> row dict.

    Composite key: (property_id, acquisition_date, management_date).
    """
    if auto_dedup:
        dedup_table(TARGET_TABLE)

    cols = DB_COLS + ['insert_at']
    col_str = ', '.join(cols)
    with connection.cursor() as cur:
        cur.execute(f'SELECT {col_str} FROM {TARGET_TABLE} WHERE property_id IS NOT NULL')
        result = {}
        for row in cur.fetchall():
            d = dict(zip(cols, row))
            key = (d['property_id'], d.get('acquisition_date'), d.get('management_date'))
            result[key] = d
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
    print(f'Excel: {len(excel_rows)} rows')
    print(f'DB:    {len(db_rows)} rows\n')

    excel_by_key = {row_key(r): r for r in excel_rows}

    # ── NEW: in Excel but not in DB ──
    new_keys = sorted(set(excel_by_key.keys()) - set(db_rows.keys()), key=_sortable_key)
    if new_keys:
        print(f'=== NEW ({len(new_keys)} rows) ===')
        for key in new_keys:
            r = excel_by_key[key]
            pid = r['property_id']
            print(f'  {pid:>5}  {r.get("property_name",""):35s}  acq={r.get("acquisition_date")}  mgmt={r.get("management_date")}  disp={r.get("disposition_date")}')
        print()

    # ── CHANGED: in both, but values differ ──
    changed = []
    for key in sorted(set(excel_by_key.keys()) & set(db_rows.keys()), key=_sortable_key):
        excel_r = excel_by_key[key]
        db_r = db_rows[key]
        diffs = []
        for col in DB_COLS:
            if col in ('property_id', 'acquisition_date', 'management_date'):
                continue  # part of the key
            # management_end_date is a HYBRID field (Excel override wins, else
            # auto-detection fills). A FILLED Excel cell overwrites the DB; a
            # BLANK cell means "no human opinion" — leave the DB value, which
            # the monthly detect_management_end_dates job maintains. So never
            # treat a blank cell as a change for this column (prevents the
            # import from clearing auto-detected or previously-set dates).
            if col == 'management_end_date' and excel_r.get(col) is None:
                continue
            if not values_equal(db_r.get(col), excel_r.get(col), col):
                diffs.append((col, db_r.get(col), excel_r.get(col)))
        if diffs:
            changed.append((key, excel_r.get('property_name', ''), diffs))

    if changed:
        print(f'=== CHANGED ({len(changed)} rows) ===')
        for key, name, diffs in changed:
            pid = key[0]
            print(f'  {pid:>5}  {name}')
            for col, old, new in diffs:
                print(f'         {col}: {old} -> {new}')
        print()

    # ── DB ONLY: in DB but not in Excel (report only, never delete) ──
    db_only = sorted(set(db_rows.keys()) - set(excel_by_key.keys()), key=_sortable_key)
    if db_only:
        print(f'=== IN DB BUT NOT IN EXCEL ({len(db_only)} — kept, not deleted) ===')
        for key in db_only:
            r = db_rows[key]
            pid = r['property_id']
            print(f'  {pid:>5}  {r.get("property_name",""):35s}  acq={r.get("acquisition_date")}  mgmt={r.get("management_date")}')
        print()

    # ── Summary ──
    no_changes = not new_keys and not changed
    if no_changes:
        print('No changes detected. DB matches Excel.')
        return

    print(f'Summary: {len(new_keys)} new, {len(changed)} changed, {len(db_only)} DB-only (kept)')

    if not apply:
        print('\nRun with --apply to write these changes to the database.')
        return

    # ── Apply changes ──
    print('\nApplying...')
    with connection.cursor() as cur:
        # Insert new rows
        for key in new_keys:
            record = excel_by_key[key]
            cols = DB_COLS + ['insert_at']
            vals = [record.get(c) for c in DB_COLS] + [datetime.now()]
            placeholders = ', '.join(['%s'] * len(cols))
            cur.execute(
                f'INSERT INTO {TARGET_TABLE} ({", ".join(cols)}) VALUES ({placeholders})',
                vals
            )

        # Update changed rows — match on composite key
        for key, name, diffs in changed:
            record = excel_by_key[key]
            set_parts = []
            params = []
            for col, old, new in diffs:
                set_parts.append(f'{col} = %s')
                params.append(record.get(col))
            set_parts.append('insert_at = %s')
            params.append(datetime.now())

            where = 'property_id = %s'
            params.append(key[0])
            if key[1] is not None:
                where += ' AND acquisition_date = %s'
                params.append(key[1])
            else:
                where += ' AND acquisition_date IS NULL'
            if key[2] is not None:
                where += ' AND management_date = %s'
                params.append(key[2])
            else:
                where += ' AND management_date IS NULL'

            cur.execute(
                f'UPDATE {TARGET_TABLE} SET {", ".join(set_parts)} WHERE {where}',
                params
            )

        print(f'  {TARGET_TABLE}: {len(new_keys)} inserted, {len(changed)} updated')

    print('Done.')


if __name__ == '__main__':
    main()
