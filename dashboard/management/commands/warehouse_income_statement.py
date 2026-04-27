"""
warehouse_income_statement — warehouse-fed loader for 5 summary P&L lines.

Reads from analytics.fact_income_statement and writes summary-line rows to
web_ai.income_statement_actual. Removes the dependency on trailing-12-month
CSV imports for these five summary lines:

    Total Rental Income, Total Other Income, Total Operating Revenue,
    Total Operating Expense, Net Operating Income.

Net Income is NOT loaded by this command. The CSV's "Net Income" includes
Partnership & Other Expenses (e.g. partnership recoveries / capital events)
which the warehouse's "Total Net Income" (category_id 1028) does not roll
up the same way. Until finance validates a category mapping, Net Income
keeps coming from the CSV importer (import_income_statement).

Default mode is "fill" — INSERT ... ON CONFLICT DO NOTHING. Months that
already have a CSV-derived row are left untouched, so this command is safe
to schedule alongside the existing CSV import. Use --mode replace to force
warehouse values over CSV-derived rows once finance has reconciled.

Usage:
    # Load every month currently in the warehouse, gap-fill only:
    python manage.py warehouse_income_statement

    # Backfill the missing window:
    python manage.py warehouse_income_statement --start 2024-10 --end 2025-04

    # Force warehouse to overwrite CSV-derived values:
    python manage.py warehouse_income_statement --mode replace

    # Preview without writing:
    python manage.py warehouse_income_statement --dry-run
"""

from datetime import datetime

from django.core.management.base import BaseCommand
from django.db import connection, transaction


# Page summary-line account_name → fact_income_statement category_id
# (Net Income deliberately omitted — see module docstring.)
SUMMARY_LINE_TO_FACT = {
    'Total Rental Income':     1036,
    'Total Other Income':      1033,
    'Total Operating Revenue': 1031,
    'Total Operating Expense': 1030,
    'Net Operating Income':    1003,
}

# Match the existing CSV-derived convention in income_statement_actual:
#   account_code = account_name.replace(' ', '_').upper()
#   category     = 'Income' for revenue/NOI lines, 'Expense' for expense
#   subcategory  = account_name
ACCOUNT_CODES = {n: n.replace(' ', '_').upper() for n in SUMMARY_LINE_TO_FACT}
CATEGORIES = {
    'Total Rental Income':     'Income',
    'Total Other Income':      'Income',
    'Total Operating Revenue': 'Income',
    'Total Operating Expense': 'Expense',
    'Net Operating Income':    'Income',
}


class Command(BaseCommand):
    help = (
        'Warehouse-fed loader: 5 summary lines from analytics.fact_income_statement '
        '→ web_ai.income_statement_actual. Default fills gaps only.'
    )

    def add_arguments(self, parser):
        parser.add_argument('--start', help='Earliest month YYYY-MM (default: earliest in fact_income_statement)')
        parser.add_argument('--end',   help='Latest month YYYY-MM (default: latest in fact_income_statement)')
        parser.add_argument(
            '--mode', choices=['fill', 'replace'], default='fill',
            help='fill (default): INSERT ... ON CONFLICT DO NOTHING — gap-fill only, never overwrites. '
                 'replace: upsert — warehouse wins over CSV-derived rows.'
        )
        parser.add_argument('--dry-run', action='store_true',
                            help='Report source-side row counts without writing.')

    def handle(self, *args, **opts):
        mode = opts['mode']
        dry = opts['dry_run']
        batch = f'warehouse_{datetime.now().strftime("%Y%m%d_%H%M%S")}'

        # ── Resolve start/end window from the warehouse if not given ──
        with connection.cursor() as cur:
            cur.execute("""
                SELECT MIN(month_end_date)::date, MAX(month_end_date)::date
                FROM analytics.fact_income_statement
            """)
            min_dt, max_dt = cur.fetchone()
        if not min_dt or not max_dt:
            self.stdout.write(self.style.ERROR('No data in analytics.fact_income_statement.'))
            return

        def parse_first_of_month(s, default_dt):
            if not s:
                return default_dt.strftime('%Y-%m-01')
            y, m = s.split('-')
            return f'{int(y):04d}-{int(m):02d}-01'

        start_date = parse_first_of_month(opts.get('start'), min_dt)
        end_date = parse_first_of_month(opts.get('end'), max_dt)

        on_conflict = (
            'ON CONFLICT (property_code, year, month, account_code, is_mtd) DO NOTHING'
            if mode == 'fill' else
            'ON CONFLICT (property_code, year, month, account_code, is_mtd) DO UPDATE SET '
            '  amount        = EXCLUDED.amount,'
            '  as_of_date    = EXCLUDED.as_of_date,'
            '  imported_at   = EXCLUDED.imported_at,'
            '  import_batch  = EXCLUDED.import_batch,'
            '  property_name = EXCLUDED.property_name'
        )

        per_line = {}
        for account_name, category_id in SUMMARY_LINE_TO_FACT.items():
            params = {
                'account_code': ACCOUNT_CODES[account_name],
                'account_name': account_name,
                'category':     CATEGORIES[account_name],
                'subcategory':  account_name,
                'category_id':  category_id,
                'start':        start_date,
                'end':          end_date,
                'batch':        batch,
            }

            if dry:
                with connection.cursor() as cur:
                    cur.execute("""
                        SELECT COUNT(*)
                        FROM analytics.fact_income_statement f
                        WHERE f.category_id = %(category_id)s
                          AND f.month_end_date >= %(start)s::date
                          AND f.month_end_date < (DATE_TRUNC('month', %(end)s::date) + INTERVAL '1 month')
                          AND f."propertyID" IS NOT NULL
                    """, params)
                    per_line[account_name] = cur.fetchone()[0]
                continue

            sql = f"""
                INSERT INTO web_ai.income_statement_actual (
                    property_code, property_name, total_units, rentable_sqft,
                    year, month, is_mtd,
                    account_code, account_name, category, subcategory,
                    is_summary_line, amount,
                    as_of_date, imported_at, import_batch
                )
                SELECT f."propertyID"::text                            AS property_code,
                       COALESCE(MAX(p.community_name), '')             AS property_name,
                       NULL::int                                       AS total_units,
                       NULL::int                                       AS rentable_sqft,
                       EXTRACT(YEAR  FROM f.month_end_date)::smallint  AS year,
                       EXTRACT(MONTH FROM f.month_end_date)::smallint  AS month,
                       false                                           AS is_mtd,
                       %(account_code)s,
                       %(account_name)s,
                       %(category)s,
                       %(subcategory)s,
                       true                                            AS is_summary_line,
                       SUM(f.category_value::numeric)                  AS amount,
                       f.month_end_date::date                          AS as_of_date,
                       NOW()                                           AS imported_at,
                       %(batch)s                                       AS import_batch
                FROM analytics.fact_income_statement f
                LEFT JOIN web_ai.vw_property_source_of_truth p
                       ON p.property_code = f."propertyID"
                WHERE f.category_id   = %(category_id)s
                  AND f.month_end_date >= %(start)s::date
                  AND f.month_end_date <  (DATE_TRUNC('month', %(end)s::date) + INTERVAL '1 month')
                  AND f."propertyID" IS NOT NULL
                GROUP BY f."propertyID", f.month_end_date
                HAVING SUM(f.category_value::numeric) IS NOT NULL
                {on_conflict}
            """

            with transaction.atomic(), connection.cursor() as cur:
                cur.execute(sql, params)
                per_line[account_name] = cur.rowcount

        if dry:
            verb = 'fact-table source rows in window (dry-run, no de-dupe)'
        elif mode == 'fill':
            verb = 'rows inserted (gaps only — existing rows untouched)'
        else:
            verb = 'rows upserted (warehouse-wins replace)'

        self.stdout.write(self.style.SUCCESS(
            f'mode={mode}   window={start_date}..{end_date}   batch={batch}'
        ))
        for name, n in per_line.items():
            self.stdout.write(f'  {name:<26} {verb}: {n:>7,}')
        total = sum(per_line.values())
        self.stdout.write(self.style.SUCCESS(f'  TOTAL: {total:,}'))
