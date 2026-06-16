"""
Import: Income Statement Trend (Latest File) — Standalone (no Django)

Mirrors the balance-sheet / IS-summary standalone importers so it can run on
the Z:\\app\\scheduler host (which has C:\\Python311 + psycopg2 but NOT the
Django project). Scans the source folder for the per-property trailing-12-month
Income Statement Trend CSVs, picks the most recent DATED file, parses it, and
UPSERTs into web_ai.income_statement_actual.

Why standalone (not `manage.py import_income_statement`): the scheduler host has
no Django project locally, so management commands fail there with
ModuleNotFoundError. See Z:\\app\\scheduler\\PROD_CRON_JOBS.md. The parsing logic
below is ported verbatim from dashboard/management/commands/import_income_statement.py.

UPSERT keyed on (property_code, year, month, account_code, is_mtd) — re-running
never double-counts, and older dated files can be replayed to backfill history.

Source file is pulled MANUALLY from RealPage each morning (~9:30 AM) and dropped
in the source folder as "... 12 Month Offset MM.DD.YYYY.csv".

Usage:
    python import_income_statement.py                 # newest dated file
    python import_income_statement.py --dry-run        # parse + report, no DB write
    python import_income_statement.py --file "Z:\\path\\to\\specific.csv"
    python import_income_statement.py --backfill        # replay ALL dated files, oldest->newest
"""

import csv
import os
import re
import sys
from datetime import datetime, date
from decimal import Decimal, InvalidOperation
from io import StringIO
from pathlib import Path

# psycopg2 is imported lazily inside connect()/upsert() so --dry-run works on
# machines without the driver (e.g. parsing checks off the report server).

# ── Configuration ──────────────────────────────────────────────────────
SOURCE_DIR = Path(r"Z:\BI_Reports\Financial Data\Income Statement Trend")
FILE_PREFIX = "NP - Power BI - Income Statement Trend (Oly.ai) - 12 Month Offset"
LOG_DIR = Path(r"Z:\app\scheduler\logs")
TABLE = "web_ai.income_statement_actual"

# Credentials are read from the server .env (same pattern as import_daily_jpm.py)
# so no password is hardcoded in this file.
ENV_FILE = Path(r"Z:\olympus-django-app\.env")

# A healthy export is ~1.2-1.9 MB. RealPage occasionally emits a truncated
# ~53 KB stub; never import one of those (it would blank out good months).
MIN_FILE_BYTES = 200_000
# After parsing, refuse to write unless the file looks like a full portfolio.
MIN_PROPERTIES = 50
MIN_ROWS = 1_000

# Matches the date stamp in the filename: "... 12 Month Offset 06.02.2026.csv"
DATE_IN_NAME_RE = re.compile(r"(\d{2})\.(\d{2})\.(\d{4})\.csv$", re.IGNORECASE)


def log(msg):
    ts = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    print(f"[{ts}] {msg}", flush=True)


# ── Parsing (ported verbatim from the Django command) ───────────────────
SECTION_CATEGORIES = {
    'Income': 'Income', 'Operating Revenue': 'Income', 'Rental Income': 'Income',
    'Other Income': 'Income', 'Retail and Commercial Income': 'Income',
    'Operating Expense': 'Expense', 'Payroll & Benefits': 'Expense',
    'General & Administrative': 'Expense', 'Management Fee': 'Expense',
    'Marketing': 'Expense', 'Contract Services': 'Expense',
    'Repair & Maintenance': 'Expense', 'Turnover Expense': 'Expense',
    'Utility Expense': 'Expense', 'Insurance & Taxes': 'Expense',
    'Interest Expense': 'Expense', 'Partnership & Other Expenses': 'Expense',
    'Capital Expenditures': 'CapEx', 'Mortgage Principal Reduction': 'Debt',
}

SUMMARY_PREFIXES = (
    'Gross Income', 'Total Adjustment', 'Total Rental Income',
    'Total Other Income', 'Total Retail and Commercial Income',
    'Total Operating Revenue',
    'Total Payroll & Benefits', 'Total General & Administrative',
    'Total Management Fee', 'Total Marketing', 'Total Contract Services',
    'Total Repair & Maintenance', 'Total Turnover Expense',
    'Total Utility Expense', 'Total Insurance & Taxes',
    'Total Operating Expense', 'Net Operating Income',
    'Total Interest Expense', 'Total Operating Cash Flow',
    'Total Partnership & Other Expenses', 'Total Capital Expenditures',
    'Net Income', 'Adjusted Net Cash Flow', 'Mortgage Principal Reduction',
)

NAME_OVERRIDES = {'Avion Apartments': '804'}


def parse_amount(val):
    if not val:
        return None
    val = val.strip().replace(',', '').replace('$', '').replace(' ', '')
    if not val or val == '-':
        return None
    if val.startswith('(') and val.endswith(')'):
        val = '-' + val[1:-1]
    try:
        return Decimal(val)
    except (InvalidOperation, ValueError):
        return None


def build_name_to_code_map(conn):
    """Property name -> code lookup from source of truth + financial tables."""
    name_map = {}
    with conn.cursor() as cur:
        # 1. Source of truth (canonical — highest priority)
        try:
            cur.execute(
                "SELECT property_code, community_name FROM web_ai.vw_property_source_of_truth "
                "WHERE property_code IS NOT NULL AND community_name IS NOT NULL"
            )
            for code, name in cur.fetchall():
                name_map[name.strip()] = str(int(float(code)))
        except Exception as e:
            log(f"  WARN: source-of-truth lookup failed: {e}")
        # 2. budget_line_item (fills gaps)
        try:
            cur.execute("SELECT DISTINCT property_code, property_name FROM web_ai.budget_line_item")
            for code, name in cur.fetchall():
                if name and name.strip() not in name_map:
                    name_map[name.strip()] = str(code)
        except Exception as e:
            log(f"  WARN: budget_line_item lookup failed: {e}")
        # 3. income_statement_summary (fills more gaps)
        try:
            cur.execute("SELECT DISTINCT property_code, property_name FROM web_ai.income_statement_summary")
            for code, name in cur.fetchall():
                if name and name.strip() not in name_map:
                    name_map[name.strip()] = str(code)
        except Exception as e:
            log(f"  WARN: income_statement_summary lookup failed: {e}")
    name_map.update(NAME_OVERRIDES)
    return name_map


def split_into_blocks(lines):
    """Split raw lines into per-property blocks using 'Property:' markers."""
    blocks, current_block, pre_buffer = [], [], []
    for line in lines:
        stripped = line.strip()
        if re.match(r'\s*Property:', stripped):
            if current_block:
                blocks.append(current_block)
            current_block = list(pre_buffer) + [line]
            pre_buffer = []
        elif not current_block:
            pre_buffer.append(line)
            if len(pre_buffer) > 6:
                pre_buffer.pop(0)
        else:
            current_block.append(line)
            if re.match(r'^Total Units', stripped) or re.match(r'^(?:Total )?Rentable', stripped):
                pre_buffer.append(line)
                if len(pre_buffer) > 6:
                    pre_buffer.pop(0)
            elif stripped.startswith('Income Statement'):
                pre_buffer.append(line)
                if len(pre_buffer) > 6:
                    pre_buffer.pop(0)
            else:
                pre_buffer = []
    if current_block:
        blocks.append(current_block)
    return blocks


def parse_block(block_lines, name_to_code):
    """Parse a single property block. Returns (prop_code, prop_name, rows) or None."""
    prop_code = prop_name = total_units = rentable_sqft = as_of_date = None
    month_columns = []
    current_category = current_subcategory = ''
    rows = []

    for line in block_lines:
        try:
            cells = next(csv.reader(StringIO(line)))
        except StopIteration:
            continue
        if not cells:
            continue
        label = cells[0].strip()

        m = re.match(r'^Total Units:?\s+(\d+)', label)
        if m:
            total_units = int(m.group(1)); continue
        m = re.match(r'^(?:Total )?Rentable\s*(?:Sq\s*[Ff]t|SqFt):?\s+([\d,]+)', label)
        if m:
            rentable_sqft = int(m.group(1).replace(',', '')); continue
        m = re.match(r'Property:\s*(\d+)--(.+?)$', label)
        if m:
            prop_code = m.group(1).strip(); prop_name = m.group(2).strip(); continue
        m = re.match(r'Property:\s*(.+?)$', label)
        if m:
            prop_name = m.group(1).strip(); prop_code = name_to_code.get(prop_name); continue
        m = re.match(r'As Of:\s*(\d{2})/(\d{2})/(\d{4})', label)
        if m:
            as_of_date = date(int(m.group(3)), int(m.group(1)), int(m.group(2))); continue
        if label.startswith('Income Statement'):
            continue

        if not label:
            raw = line.strip()
            if re.match(r'^,\d{2}/\d{2}/\d{4}', raw):
                month_columns = []
                for cell in cells[1:]:
                    dm = re.match(r'(\d{2})/\d{2}/(\d{4})', cell.strip())
                    if dm:
                        month_columns.append((int(dm.group(1)), int(dm.group(2)), False))
            continue

        if 'Month To Date' in line and month_columns:
            m_val, y_val, _ = month_columns[-1]
            month_columns[-1] = (m_val, y_val, True); continue
        if label.startswith(',') and 'Actual' in label:
            continue
        if re.match(r'^\d{4}$', label):
            continue
        if 'Month End' in label or 'Actual' in label:
            continue
        if label in SECTION_CATEGORIES:
            current_category = SECTION_CATEGORIES[label]; current_subcategory = label; continue
        if label == 'Adjustment':
            current_subcategory = 'Adjustment'; continue
        if not month_columns:
            continue
        if any(label.startswith(x) for x in ['Historic_Current', 'Budget Report']):
            continue

        is_summary = label.startswith(SUMMARY_PREFIXES)
        acct_match = re.match(r'^(\d[\d.]+)\s*-\s*(.+)$', label)
        if acct_match:
            account_code = acct_match.group(1).strip()
            account_name = acct_match.group(2).strip()
        elif is_summary:
            account_code = label.replace(' ', '_').upper()
            account_name = label
            if label == 'Mortgage Principal Reduction' and current_subcategory == 'Mortgage Principal Reduction':
                account_code = 'TOTAL_MORTGAGE_PRINCIPAL_REDUCTION'
        else:
            continue

        # account_code column is varchar(30). Generated summary codes (e.g.
        # "TOTAL_PARTNERSHIP_&_OTHER_EXPENSES" = 34) overflow; truncate to 30 to
        # fit AND to match the already-stored values so the UPSERT keys line up.
        account_code = account_code[:30]

        if is_summary:
            if 'Income' in label or 'Revenue' in label:
                cat = 'Income'
            elif 'Net Operating Income' in label:
                cat = 'NOI'
            elif 'Net Income' in label or 'Cash Flow' in label:
                cat = 'NOI'
            elif 'Capital' in label:
                cat = 'CapEx'
            elif 'Mortgage' in label:
                cat = 'Debt'
            else:
                cat = current_category or 'Expense'
            subcat = label
        else:
            cat = current_category
            subcat = current_subcategory

        values = cells[1:len(month_columns) + 1]
        for idx, val in enumerate(values):
            if idx >= len(month_columns):
                break
            month_num, col_year, is_mtd = month_columns[idx]
            amount = parse_amount(val)
            if amount is None:
                continue
            rows.append({
                'property_code': prop_code, 'property_name': prop_name,
                'total_units': total_units, 'rentable_sqft': rentable_sqft,
                'year': col_year, 'month': month_num, 'is_mtd': is_mtd,
                'account_code': account_code, 'account_name': account_name,
                'category': cat, 'subcategory': subcat,
                'is_summary_line': is_summary, 'amount': amount,
                'as_of_date': as_of_date,
            })

    if not rows:
        return None
    return prop_code, prop_name, rows


def parse_file(path, name_to_code):
    """Parse one CSV into (all_rows, properties_imported, unmatched_names, as_of_date)."""
    with open(path, 'r', encoding='utf-8-sig') as f:
        raw_lines = f.readlines()
    blocks = split_into_blocks(raw_lines)
    all_rows, properties, unmatched = [], [], []
    as_of_date = None
    for block in blocks:
        result = parse_block(block, name_to_code)
        if result is None:
            continue
        prop_code, prop_name, rows = result
        if not rows:
            continue
        if not prop_code:
            unmatched.append(prop_name)
        if as_of_date is None and rows[0].get('as_of_date'):
            as_of_date = rows[0]['as_of_date']
        all_rows.extend(rows)
        properties.append(prop_code or f'???--{prop_name}')
    return all_rows, properties, unmatched, as_of_date


def dedupe(rows):
    """Collapse rows sharing the unique key (last wins) so a single batch can't
    'affect row a second time' in ON CONFLICT (defensive — e.g. unmatched '' codes)."""
    seen = {}
    for r in rows:
        key = (r['property_code'] or '', r['year'], r['month'], r['account_code'], r['is_mtd'])
        seen[key] = r
    return list(seen.values())


# ── File selection ───────────────────────────────────────────────────
def file_date(path):
    m = DATE_IN_NAME_RE.search(path.name)
    if not m:
        return None
    return date(int(m.group(3)), int(m.group(1)), int(m.group(2)))


def dated_files():
    out = []
    for f in SOURCE_DIR.iterdir():
        if f.is_file() and f.suffix.lower() == '.csv' and f.name.startswith(FILE_PREFIX):
            d = file_date(f)
            if d:
                out.append((d, f))
    out.sort(key=lambda t: t[0])
    return out


# ── DB write ─────────────────────────────────────────────────────────
def load_env():
    if not ENV_FILE.exists():
        log(f"ERROR: .env not found at {ENV_FILE}"); sys.exit(1)
    env = {}
    for line in ENV_FILE.read_text(encoding='utf-8').splitlines():
        line = line.strip()
        if line and not line.startswith('#') and '=' in line:
            k, v = line.split('=', 1)
            env[k.strip()] = v.strip().strip('"').strip("'")
    return env


def connect(env):
    import psycopg2
    return psycopg2.connect(
        host=env['DB_HOST'], port=int(env.get('DB_PORT', 5432)),
        dbname=env['DB_NAME'], user=env['DB_USER'], password=env['DB_PASSWORD'],
    )


UPSERT_COLS = ['property_code', 'property_name', 'total_units', 'rentable_sqft',
               'year', 'month', 'is_mtd', 'account_code', 'account_name',
               'category', 'subcategory', 'is_summary_line', 'amount',
               'as_of_date', 'import_batch', 'imported_at']

UPSERT_SQL = f"""
INSERT INTO {TABLE} ({', '.join(UPSERT_COLS)}) VALUES %s
ON CONFLICT (property_code, year, month, account_code, is_mtd) DO UPDATE SET
    property_name   = EXCLUDED.property_name,
    total_units     = EXCLUDED.total_units,
    rentable_sqft   = EXCLUDED.rentable_sqft,
    account_name    = EXCLUDED.account_name,
    category        = EXCLUDED.category,
    subcategory     = EXCLUDED.subcategory,
    is_summary_line = EXCLUDED.is_summary_line,
    amount          = EXCLUDED.amount,
    as_of_date      = EXCLUDED.as_of_date,
    import_batch    = EXCLUDED.import_batch,
    imported_at     = EXCLUDED.imported_at
"""


def upsert(conn, rows, batch_id):
    import psycopg2.extras
    now = datetime.now()
    tuples = [(
        r['property_code'] or '', r['property_name'], r['total_units'], r['rentable_sqft'],
        r['year'], r['month'], r['is_mtd'], r['account_code'], r['account_name'],
        r['category'], r['subcategory'], r['is_summary_line'], r['amount'],
        r['as_of_date'], batch_id, now,
    ) for r in rows]
    with conn.cursor() as cur:
        psycopg2.extras.execute_values(cur, UPSERT_SQL, tuples, page_size=1000)


# ── Main ─────────────────────────────────────────────────────────────
def main():
    dry_run = '--dry-run' in sys.argv
    backfill = '--backfill' in sys.argv
    explicit = None
    if '--file' in sys.argv:
        i = sys.argv.index('--file')
        if i + 1 < len(sys.argv):
            explicit = Path(sys.argv[i + 1])

    LOG_DIR.mkdir(parents=True, exist_ok=True)
    log("=" * 60)
    log("IMPORT: Income Statement Trend (standalone)")
    log(f"Source dir: {SOURCE_DIR}")
    if dry_run:
        log("MODE: DRY RUN (no DB write)")
    log("=" * 60)

    # Decide which file(s) to process
    if explicit:
        if not explicit.exists():
            log(f"ERROR: --file not found: {explicit}"); sys.exit(1)
        targets = [explicit]
    elif backfill:
        targets = [f for _, f in dated_files()]
        if not targets:
            log(f"ERROR: no dated files in {SOURCE_DIR}"); sys.exit(1)
        log(f"BACKFILL: replaying {len(targets)} dated files oldest->newest")
    else:
        files = dated_files()
        if not files:
            log(f"ERROR: no dated files matching '{FILE_PREFIX} MM.DD.YYYY.csv' in {SOURCE_DIR}")
            sys.exit(1)
        targets = [files[-1][1]]

    env = None if dry_run else load_env()
    conn = None if dry_run else connect(env)
    # Name->code map needs the DB; in dry-run skip it (inline codes still resolve).
    name_to_code = build_name_to_code_map(conn) if conn else {}
    if conn:
        log(f"Loaded {len(name_to_code)} property name->code mappings")

    exit_code = 0
    try:
        for path in targets:
            size = path.stat().st_size
            log("-" * 60)
            log(f"File: {path.name}  ({size:,} bytes)")

            # Dud-file guard (size)
            if size < MIN_FILE_BYTES:
                log(f"  SKIP: file is {size:,} bytes (< {MIN_FILE_BYTES:,}) — looks truncated/dud")
                exit_code = max(exit_code, 2)
                continue

            rows, props, unmatched, as_of = parse_file(path, name_to_code)
            log(f"  Parsed {len(rows)} line items from {len(props)} properties (as of {as_of})")
            if unmatched:
                log(f"  WARNING: no code for {len(unmatched)} properties: {', '.join(unmatched[:10])}")

            # Dud-file guard (content)
            if len(props) < MIN_PROPERTIES or len(rows) < MIN_ROWS:
                log(f"  SKIP: only {len(props)} properties / {len(rows)} rows "
                    f"(need >= {MIN_PROPERTIES} props, {MIN_ROWS} rows) — incomplete export")
                exit_code = max(exit_code, 2)
                continue

            rows = dedupe(rows)

            if dry_run:
                log(f"  DRY RUN -- would upsert {len(rows)} rows")
                for r in rows[:5]:
                    mtd = ' MTD' if r['is_mtd'] else ''
                    log(f"    {r['property_code'] or '???'} | {r['year']}-{r['month']:02d}{mtd} | "
                        f"{r['account_code']} | {r['account_name'][:36]} | ${r['amount']}")
                continue

            batch_id = f'actuals_{datetime.now().strftime("%Y%m%d_%H%M%S")}'
            upsert(conn, rows, batch_id)
            conn.commit()
            log(f"  DONE: upserted {len(rows)} rows (as of {as_of}), batch={batch_id}")

        if conn:
            with conn.cursor() as cur:
                cur.execute(f"SELECT COUNT(*), MAX(as_of_date) FROM {TABLE}")
                total, max_as_of = cur.fetchone()
            log("-" * 60)
            log(f"Table now: {total:,} rows, latest as_of_date={max_as_of}")
    except Exception:
        if conn:
            conn.rollback()
        log("FAILED — rolled back current file.")
        raise
    finally:
        if conn:
            conn.close()

    if exit_code:
        log("Completed with skips (dud/incomplete file). See above.")
    else:
        log("SUCCESS.")
    sys.exit(exit_code)


if __name__ == '__main__':
    # Dry-runs aren't tracked (no DB writes, exploratory only). Real runs are
    # wrapped so the ETL monitor's Daily Processes section sees this job's outcome.
    # Tracking is best-effort and never alters the import logic or its exit code.
    if '--dry-run' in sys.argv:
        main()
    else:
        try:
            from process_tracker import track_process
            with track_process('import_income_statement', group='Finance', env_file=str(ENV_FILE)):
                main()
        except ImportError:
            main()   # tracker helper unavailable -> run exactly as before
