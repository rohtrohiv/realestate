"""
warehouse_income_calibrate — read-only sanity check.

Compares summary-line totals in web_ai.income_statement_actual (CSV-fed)
against the equivalent rows in analytics.fact_income_statement (the
analytics warehouse). Used to validate that fact_income_statement can
become the canonical source for the Investor KPIs page, removing the
need for trailing-12 CSV imports.

No data is written. Output is printed to stdout.

Usage:
    python manage.py warehouse_income_calibrate
    python manage.py warehouse_income_calibrate --start 2025-05 --end 2026-04
    python manage.py warehouse_income_calibrate --tolerance 100
"""

from decimal import Decimal

from django.core.management.base import BaseCommand
from django.db import connection


# Page summary-line account_name  →  fact_income_statement category_name
SUMMARY_LINE_MAP = {
    'Total Rental Income':     'Total Rental Income',
    'Total Other Income':      'Total Other Income',
    'Total Operating Revenue': 'Total Operating Revenue',
    'Total Operating Expense': 'Total Operating Expense',
    'Net Operating Income':    'Net Operating Income',
    'Net Income':              'Total Net Income',
}


class Command(BaseCommand):
    help = (
        'Diff summary-line totals between income_statement_actual (CSV-fed) '
        'and fact_income_statement (analytics warehouse). Read-only.'
    )

    def add_arguments(self, parser):
        parser.add_argument('--start', help='Start month YYYY-MM (default: oldest in income_statement_actual)')
        parser.add_argument('--end',   help='End month YYYY-MM (default: latest in income_statement_actual)')
        parser.add_argument('--tolerance', type=float, default=1.0,
                            help='Report diffs >= this $ amount (default 1.00)')
        parser.add_argument('--top', type=int, default=20,
                            help='Show this many largest absolute diffs (default 20)')

    def handle(self, *args, **opts):
        tol = Decimal(str(opts['tolerance']))
        top_n = opts['top']

        def parse_ym(s):
            y, m = s.split('-')
            return int(y) * 100 + int(m)

        with connection.cursor() as cur:
            cur.execute("""
                SELECT MIN(year*100+month), MAX(year*100+month)
                FROM web_ai.income_statement_actual
                WHERE is_summary_line = true AND is_mtd = false
            """)
            min_ym, max_ym = cur.fetchone()

        start_ym = parse_ym(opts['start']) if opts.get('start') else min_ym
        end_ym = parse_ym(opts['end']) if opts.get('end') else max_ym

        if not start_ym or not end_ym:
            self.stdout.write(self.style.ERROR('No data available for calibration window.'))
            return

        self.stdout.write(self.style.HTTP_INFO(
            f'Calibration window: {start_ym} .. {end_ym}   (tolerance >= ${tol})'
        ))
        self.stdout.write('')

        actual = self._load_actual(start_ym, end_ym)
        warehouse = self._load_warehouse(start_ym, end_ym)

        all_keys = set(actual) | set(warehouse)
        diffs = []
        only_actual = []
        only_warehouse = []
        for key in all_keys:
            a = actual.get(key)
            w = warehouse.get(key)
            if a is None:
                only_warehouse.append((key, w))
                continue
            if w is None:
                only_actual.append((key, a))
                continue
            d = (w or 0) - (a or 0)
            if abs(d) >= tol:
                diffs.append((key, a, w, d))

        matching = len(all_keys) - len(diffs) - len(only_actual) - len(only_warehouse)
        self.stdout.write(self.style.SUCCESS(f'Compared keys: {len(all_keys):,}'))
        self.stdout.write(f'  Matching (within ${tol}):              {matching:,}')
        self.stdout.write(f'  Mismatched (|diff| >= ${tol}):         {len(diffs):,}')
        self.stdout.write(f'  Only in income_statement_actual (CSV): {len(only_actual):,}')
        self.stdout.write(f'  Only in fact_income_statement (whse):  {len(only_warehouse):,}')

        if diffs:
            total_abs = sum(abs(d[3]) for d in diffs)
            max_abs = max(abs(d[3]) for d in diffs)
            self.stdout.write(f'  Sum |diff|: ${float(total_abs):,.0f}')
            self.stdout.write(f'  Max |diff|: ${float(max_abs):,.0f}')

        diffs.sort(key=lambda x: abs(x[3]), reverse=True)
        if diffs[:top_n]:
            self.stdout.write('')
            self.stdout.write(self.style.HTTP_INFO(
                f'Top {min(top_n, len(diffs))} largest diffs (warehouse - CSV):'
            ))
            self.stdout.write(
                f'  {"prop":>6}  {"YYYY-MM":>7}  {"summary":<26}  '
                f'{"CSV":>16}  {"warehouse":>16}  {"diff":>16}'
            )
            for (pc, ym, sl), a, w, d in diffs[:top_n]:
                self.stdout.write(
                    f'  {pc:>6}  {ym//100}-{ym%100:02d}  {sl:<26}  '
                    f'{float(a):>16,.2f}  {float(w):>16,.2f}  {float(d):>16,.2f}'
                )

        if only_actual:
            self.stdout.write('')
            self.stdout.write(self.style.WARNING(
                f'Sample of keys only in CSV (no warehouse row), first 10:'
            ))
            for (pc, ym, sl), a in only_actual[:10]:
                self.stdout.write(f'  {pc} {ym//100}-{ym%100:02d} {sl}: ${float(a):,.2f}')

        if only_warehouse:
            self.stdout.write('')
            self.stdout.write(self.style.WARNING(
                f'Sample of keys only in warehouse (no CSV row), first 10:'
            ))
            for (pc, ym, sl), w in only_warehouse[:10]:
                self.stdout.write(f'  {pc} {ym//100}-{ym%100:02d} {sl}: ${float(w):,.2f}')

    def _load_actual(self, start_ym, end_ym):
        result = {}
        with connection.cursor() as cur:
            cur.execute("""
                SELECT property_code, year, month, account_name, SUM(amount)
                FROM web_ai.income_statement_actual
                WHERE is_summary_line = true
                  AND is_mtd = false
                  AND account_name = ANY(%s)
                  AND (year*100+month) BETWEEN %s AND %s
                GROUP BY property_code, year, month, account_name
            """, [list(SUMMARY_LINE_MAP.keys()), start_ym, end_ym])
            for pc, y, m, an, amt in cur.fetchall():
                if not pc:
                    continue
                result[(pc, y * 100 + m, an)] = Decimal(amt or 0)
        return result

    def _load_warehouse(self, start_ym, end_ym):
        cat_to_page = {v: k for k, v in SUMMARY_LINE_MAP.items()}
        result = {}
        with connection.cursor() as cur:
            cur.execute("""
                SELECT f."propertyID"::text AS property_code,
                       EXTRACT(YEAR  FROM f.month_end_date)::int AS y,
                       EXTRACT(MONTH FROM f.month_end_date)::int AS m,
                       d.category_name,
                       SUM(f.category_value::numeric)
                FROM analytics.fact_income_statement f
                JOIN analytics.dim_income_budget_category d ON d.category_id = f.category_id
                WHERE d.category_name = ANY(%s)
                  AND (EXTRACT(YEAR FROM f.month_end_date)::int * 100
                       + EXTRACT(MONTH FROM f.month_end_date)::int) BETWEEN %s AND %s
                GROUP BY f."propertyID", y, m, d.category_name
            """, [list(SUMMARY_LINE_MAP.values()), start_ym, end_ym])
            for pc, y, m, cn, amt in cur.fetchall():
                if not pc:
                    continue
                page_label = cat_to_page.get(cn)
                if not page_label:
                    continue
                result[(pc, int(y) * 100 + int(m), page_label)] = Decimal(amt or 0)
        return result
