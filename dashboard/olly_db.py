"""
Olly Database Query Helpers
===========================
Pre-built query functions that Olly can invoke to answer data questions.
These are safe, read-only queries against the financial and property models.
"""
import logging
from collections import defaultdict
from django.db import connection

logger = logging.getLogger(__name__)


def query_properties(name_filter=None, code_filter=None, state_filter=None, limit=50):
    """List properties from the source of truth.
    Returns list of dicts with property_code, community_name, city, state, units, investor, etc.
    """
    try:
        with connection.cursor() as cur:
            sql = """
                SELECT property_code, community_name, city, state, unit_count,
                       equity_partner, acquisition_date, original_sold_date,
                       is_current_flag, type
                FROM web_ai.vw_property_source_of_truth
                WHERE property_code IS NOT NULL
            """
            params = []
            if name_filter:
                sql += " AND community_name ILIKE %s"
                params.append(f'%{name_filter}%')
            if code_filter:
                sql += " AND property_code = %s"
                params.append(int(code_filter))
            if state_filter:
                sql += " AND UPPER(state) = %s"
                params.append(state_filter.upper())
            sql += f" ORDER BY community_name LIMIT {int(limit)}"
            cur.execute(sql, params)
            cols = [d[0] for d in cur.description]
            return [dict(zip(cols, row)) for row in cur.fetchall()]
    except Exception as e:
        logger.warning('olly_db.query_properties failed: %s', e)
        return []


def query_balance_sheet(property_code=None, property_name=None, summary_only=True):
    """Query comparative balance sheet data.
    Returns per-property summary (total assets, liabilities, equity) or full detail.
    """
    from dashboard.models import ComparativeBalanceSheet
    try:
        qs = ComparativeBalanceSheet.objects.all()
        if property_code:
            qs = qs.filter(property_code=str(property_code))
        if property_name:
            qs = qs.filter(property_name__icontains=property_name)
        if summary_only:
            qs = qs.filter(is_summary_line=True)

        results = []
        for row in qs.values('property_code', 'property_name', 'account_name',
                             'category', 'current_month_amount', 'prior_month_amount',
                             'net_change', 'as_of_date').order_by('property_code', 'id')[:500]:
            results.append(row)
        return results
    except Exception as e:
        logger.warning('olly_db.query_balance_sheet failed: %s', e)
        return []


def query_income_statement(property_code=None, property_name=None, year=None, month=None, summary_only=True):
    """Query income statement actuals.
    Returns per-property P&L data.
    """
    from dashboard.models import IncomeStatementActual
    try:
        qs = IncomeStatementActual.objects.filter(is_mtd=False)
        if property_code:
            qs = qs.filter(property_code=str(property_code))
        if property_name:
            qs = qs.filter(property_name__icontains=property_name)
        if year:
            qs = qs.filter(year=int(year))
        if month:
            qs = qs.filter(month=int(month))
        if summary_only:
            qs = qs.filter(is_summary_line=True)

        results = []
        for row in qs.values('property_code', 'property_name', 'year', 'month',
                             'account_name', 'category', 'subcategory',
                             'amount').order_by('property_code', 'year', 'month', 'id')[:500]:
            row['amount'] = float(row['amount']) if row['amount'] else 0
            results.append(row)
        return results
    except Exception as e:
        logger.warning('olly_db.query_income_statement failed: %s', e)
        return []


def query_budget(property_code=None, property_name=None, year=2026, summary_only=True):
    """Query budget line items."""
    from dashboard.models import BudgetLineItem
    try:
        qs = BudgetLineItem.objects.filter(year=int(year))
        if property_code:
            qs = qs.filter(property_code=str(property_code))
        if property_name:
            qs = qs.filter(property_name__icontains=property_name)
        if summary_only:
            qs = qs.filter(is_summary_line=True)

        results = []
        for row in qs.values('property_code', 'property_name', 'year', 'month',
                             'account_name', 'category', 'subcategory',
                             'amount').order_by('property_code', 'month', 'id')[:500]:
            row['amount'] = float(row['amount']) if row['amount'] else 0
            results.append(row)
        return results
    except Exception as e:
        logger.warning('olly_db.query_budget failed: %s', e)
        return []


def compare_data_sources(table1_name, table2_name, match_field='property_name'):
    """Compare two tables to find mismatches - e.g. which properties are in one but not the other."""
    try:
        # Get distinct property identifiers from both tables
        with connection.cursor() as cur:
            # Table 1
            if table1_name == 'source_of_truth':
                cur.execute("SELECT DISTINCT community_name FROM web_ai.vw_property_source_of_truth WHERE community_name IS NOT NULL AND is_current_flag = 'Y'")
            elif table1_name == 'balance_sheet':
                cur.execute("SELECT DISTINCT property_name FROM web_ai.comparative_balance_sheet")
            elif table1_name == 'income_statement':
                cur.execute("SELECT DISTINCT property_name FROM web_ai.income_statement_actual")
            elif table1_name == 'budget':
                cur.execute("SELECT DISTINCT property_name FROM web_ai.budget_line_item WHERE year = 2026")
            else:
                return {'error': f'Unknown table: {table1_name}'}
            set1 = {r[0].strip() for r in cur.fetchall() if r[0]}

            # Table 2
            if table2_name == 'source_of_truth':
                cur.execute("SELECT DISTINCT community_name FROM web_ai.vw_property_source_of_truth WHERE community_name IS NOT NULL AND is_current_flag = 'Y'")
            elif table2_name == 'balance_sheet':
                cur.execute("SELECT DISTINCT property_name FROM web_ai.comparative_balance_sheet")
            elif table2_name == 'income_statement':
                cur.execute("SELECT DISTINCT property_name FROM web_ai.income_statement_actual")
            elif table2_name == 'budget':
                cur.execute("SELECT DISTINCT property_name FROM web_ai.budget_line_item WHERE year = 2026")
            else:
                return {'error': f'Unknown table: {table2_name}'}
            set2 = {r[0].strip() for r in cur.fetchall() if r[0]}

        only_in_1 = sorted(set1 - set2)
        only_in_2 = sorted(set2 - set1)
        in_both = sorted(set1 & set2)

        return {
            'table1': table1_name,
            'table2': table2_name,
            'count_table1': len(set1),
            'count_table2': len(set2),
            'in_both': len(in_both),
            'only_in_table1': only_in_1,
            'only_in_table2': only_in_2,
        }
    except Exception as e:
        logger.warning('olly_db.compare_data_sources failed: %s', e)
        return {'error': str(e)}


def query_property_financials(property_code):
    """Get a comprehensive financial snapshot for a single property.
    Returns revenue, expenses, NOI, budget, balance sheet summary.
    """
    code = str(property_code)
    result = {'property_code': code}

    try:
        # Property info from source of truth
        with connection.cursor() as cur:
            cur.execute("""
                SELECT community_name, city, state, unit_count, equity_partner, acquisition_date
                FROM web_ai.vw_property_source_of_truth
                WHERE property_code = %s AND is_current_flag = 'Y'
            """, [int(code)])
            row = cur.fetchone()
            if row:
                result['name'] = row[0]
                result['city'] = row[1]
                result['state'] = row[2]
                result['units'] = row[3]
                result['investor'] = row[4]
                result['acquired'] = str(row[5]) if row[5] else None

        # Latest income statement actuals (summary lines only, most recent month)
        from dashboard.models import IncomeStatementActual
        latest = IncomeStatementActual.objects.filter(
            property_code=code, is_mtd=False, is_summary_line=True
        ).order_by('-year', '-month').first()
        if latest:
            result['latest_actuals_period'] = f'{latest.year}-{latest.month:02d}'
            actuals = {}
            for row in IncomeStatementActual.objects.filter(
                property_code=code, is_mtd=False, is_summary_line=True,
                year=latest.year, month=latest.month
            ).values('account_name', 'amount'):
                actuals[row['account_name']] = float(row['amount']) if row['amount'] else 0
            result['actuals'] = actuals

        # Budget (2026 annual totals)
        from dashboard.models import BudgetLineItem
        from django.db.models import Sum
        budget = {}
        for row in BudgetLineItem.objects.filter(
            property_code=code, year=2026, is_summary_line=True
        ).values('account_name').annotate(total=Sum('amount')):
            budget[row['account_name']] = float(row['total']) if row['total'] else 0
        if budget:
            result['budget_2026'] = budget

        # Balance sheet summary
        from dashboard.models import ComparativeBalanceSheet
        bs = {}
        for row in ComparativeBalanceSheet.objects.filter(
            property_code=code, is_summary_line=True
        ).values('account_name', 'current_month_amount', 'prior_month_amount', 'net_change'):
            bs[row['account_name']] = {
                'current': float(row['current_month_amount']) if row['current_month_amount'] else 0,
                'prior': float(row['prior_month_amount']) if row['prior_month_amount'] else 0,
                'change': float(row['net_change']) if row['net_change'] else 0,
            }
        if bs:
            result['balance_sheet'] = bs

        return result
    except Exception as e:
        logger.warning('olly_db.query_property_financials failed: %s', e)
        result['error'] = str(e)
        return result


def query_occupancy(date_from=None, date_to=None, property_code=None, property_name=None, single_date=None):
    """Query daily occupancy snapshots from OlympusLeaseTrendAnalysis.
    Data exists for every day going back to 2021. Use this for last week, last month,
    any specific date, or trends over a date range.
    """
    from dashboard.models import OlympusLeaseTrendAnalysis
    from django.db.models import Avg, Sum
    import datetime

    try:
        qs = OlympusLeaseTrendAnalysis.objects.filter(percentage_occupacy__gt=0)

        if single_date:
            qs = qs.filter(snapshotdate=single_date)
        elif date_from and date_to:
            qs = qs.filter(snapshotdate__gte=date_from, snapshotdate__lte=date_to)
        elif date_from:
            qs = qs.filter(snapshotdate__gte=date_from)
        else:
            # Default: last 7 days
            latest = OlympusLeaseTrendAnalysis.objects.values_list('snapshotdate', flat=True).order_by('-snapshotdate').first()
            if latest:
                qs = qs.filter(snapshotdate__gte=latest - datetime.timedelta(days=6), snapshotdate__lte=latest)

        if property_code:
            qs = qs.filter(property_number=str(property_code))
        if property_name:
            qs = qs.filter(property_name__icontains=property_name)

        if property_code or property_name:
            # Per-property daily data
            rows = list(qs.values('snapshotdate', 'property_name', 'total_units',
                                   'occupied_units', 'percentage_occupacy',
                                   'total_move_ins', 'total_move_outs').order_by('snapshotdate'))
            if not rows:
                return 'No occupancy data found for those criteria.\n'
            output = f'Occupancy data for {rows[0]["property_name"]} ({len(rows)} snapshots):\n'
            output += f'{"Date":<13} {"Occupied":<10} {"Total":<8} {"Occ%":<8} {"Move-ins":<10} {"Move-outs"}\n'
            output += '-' * 58 + '\n'
            for r in rows:
                output += f'{str(r["snapshotdate"]):<13} {r["occupied_units"] or 0:<10} {r["total_units"] or 0:<8} {float(r["percentage_occupacy"] or 0):.1f}%{"":<4} {r["total_move_ins"] or 0:<10} {r["total_move_outs"] or 0}\n'
        else:
            # Portfolio-level daily averages
            from django.db.models import Count
            daily = list(
                qs.values('snapshotdate')
                .annotate(
                    avg_occ=Avg('percentage_occupacy'),
                    total_units=Sum('total_units'),
                    occupied_units=Sum('occupied_units'),
                    properties=Count('property_number', distinct=True)
                )
                .order_by('snapshotdate')
            )
            if not daily:
                return 'No occupancy data found for those criteria.\n'
            output = f'Portfolio occupancy snapshots ({len(daily)} days):\n'
            output += f'{"Date":<13} {"Avg Occ%":<10} {"Occupied":<12} {"Total Units":<14} {"Properties"}\n'
            output += '-' * 60 + '\n'
            for r in daily:
                output += f'{str(r["snapshotdate"]):<13} {float(r["avg_occ"] or 0):.1f}%{"":<5} {r["occupied_units"] or 0:<12} {r["total_units"] or 0:<14} {r["properties"]}\n'

        return output
    except Exception as e:
        logger.warning('olly_db.query_occupancy failed: %s', e)
        return f'Error querying occupancy: {e}\n'


def query_turn_times(property_code=None, property_name=None, year=None, month=None):
    """Query unit-level turnover history — days to make a unit rent-ready after move-out."""
    try:
        # Resolve property code if name given
        code = str(property_code) if property_code else None
        if not code and property_name:
            props = query_properties(name_filter=property_name, limit=1)
            if props:
                code = str(props[0]['property_code'])
        if not code:
            return 'Need a property name or code to query turn times.\n'

        with connection.cursor() as cur:
            sql = """
                SELECT site_id_property_unit_number, move_out_date, move_in_date,
                       turnover_days, number_of_make_ready_days, make_ready_date
                FROM analytics.fact_turnover_history
                WHERE site_id_property_unit_number LIKE %s
                AND is_current_turn = 1
            """
            params = [f'%-{code}-%']
            if year and month:
                sql += " AND move_out_date >= %s AND move_out_date < %s"
                import datetime
                start = datetime.date(int(year), int(month), 1)
                if int(month) == 12:
                    end = datetime.date(int(year) + 1, 1, 1)
                else:
                    end = datetime.date(int(year), int(month) + 1, 1)
                params.extend([start, end])
            elif year:
                sql += " AND EXTRACT(YEAR FROM move_out_date) = %s"
                params.append(int(year))
            sql += " ORDER BY move_out_date, site_id_property_unit_number LIMIT 100"
            cur.execute(sql, params)
            rows = cur.fetchall()

        if not rows:
            return f'No turn data found for property {code}' + (f' in {year}-{month:02d}' if year and month else '') + '.\n'

        # Get property name
        p_info = query_properties(code_filter=code, limit=1)
        p_name = p_info[0]['community_name'] if p_info else f'Property {code}'

        output = f'Turn times for {p_name} (code {code})'
        if year and month:
            import calendar
            output += f' — {calendar.month_name[int(month)]} {year}'
        output += f' ({len(rows)} units):\n'
        output += f'{"Unit":<8} {"Move Out":<12} {"Move In":<12} {"Turn Days":<10} {"Make Ready":<10}\n'
        output += '-' * 52 + '\n'
        total_days = 0
        count = 0
        for r in rows:
            _parts = r[0].split('-') if r[0] else []
            unit = '-'.join(_parts[2:]) if len(_parts) > 2 else (r[0] or '?')
            mo = str(r[1]) if r[1] else '-'
            mi = str(r[2]) if r[2] else 'Vacant'
            td = r[3] if r[3] is not None else 0
            mr = r[4] if r[4] is not None else 0
            output += f'{unit:<8} {mo:<12} {mi:<12} {td:<10} {mr:<10}\n'
            total_days += td
            count += 1
        if count:
            output += f'\nAverage turn: {total_days / count:.1f} days across {count} units\n'
        return output
    except Exception as e:
        logger.warning('olly_db.query_turn_times failed: %s', e)
        return f'Error querying turn times: {e}\n'


def run_safe_query(description):
    """Parse a natural language data question and run the appropriate query.
    Returns a formatted string result for injection into Olly's context.
    """
    desc = description.lower().strip()
    output = ''
    import re
    import datetime

    # Occupancy queries (daily snapshots available since 2021)
    if any(w in desc for w in ['occupancy', 'occupied', 'occ%', 'occ rate', 'vacancy', 'vacant units']):
        # Parse property filter
        code_match = re.search(r'(?:property|code)\s*#?\s*(\d{2,4})', desc)
        name_match = re.search(r'(?:at|for)\s+([A-Z][A-Za-z][\w\s]+?)(?:\s+(?:in|on|for|last|this|from|since)\s|\s*$)', description)

        # Parse date range
        today = datetime.date.today()
        date_from = date_to = single_date = None

        if 'last week' in desc:
            date_to = today - datetime.timedelta(days=today.weekday() + 1)  # last Sunday
            date_from = date_to - datetime.timedelta(days=6)
        elif 'this week' in desc:
            date_from = today - datetime.timedelta(days=today.weekday())
            date_to = today
        elif 'yesterday' in desc:
            single_date = today - datetime.timedelta(days=1)
        elif 'today' in desc:
            single_date = today
        elif 'last month' in desc:
            first_this = today.replace(day=1)
            date_to = first_this - datetime.timedelta(days=1)
            date_from = date_to.replace(day=1)
        elif 'last 7 days' in desc or 'past 7 days' in desc or 'past week' in desc:
            date_from = today - datetime.timedelta(days=6)
            date_to = today
        elif 'last 30 days' in desc or 'past 30 days' in desc or 'past month' in desc:
            date_from = today - datetime.timedelta(days=29)
            date_to = today
        else:
            # Try to find a specific date or month
            month_match = re.search(r'(january|february|march|april|may|june|july|august|september|october|november|december)\s+(\d{4})', desc)
            date_match = re.search(r'(\d{1,2})[/-](\d{1,2})[/-](\d{2,4})', desc)
            if month_match:
                month_names = {'january':1,'february':2,'march':3,'april':4,'may':5,'june':6,
                               'july':7,'august':8,'september':9,'october':10,'november':11,'december':12}
                m = month_names[month_match.group(1)]
                y = int(month_match.group(2))
                date_from = datetime.date(y, m, 1)
                if m == 12:
                    date_to = datetime.date(y + 1, 1, 1) - datetime.timedelta(days=1)
                else:
                    date_to = datetime.date(y, m + 1, 1) - datetime.timedelta(days=1)
            elif date_match:
                try:
                    y = int(date_match.group(3))
                    if y < 100:
                        y += 2000
                    single_date = datetime.date(y, int(date_match.group(1)), int(date_match.group(2)))
                except:
                    pass

        return query_occupancy(
            date_from=date_from, date_to=date_to, single_date=single_date,
            property_code=code_match.group(1) if code_match else None,
            property_name=name_match.group(1).strip() if name_match and not code_match else None,
        )

    # Turn times (check FIRST - very specific)
    if any(w in desc for w in ['turn time', 'turn days', 'turnover', 'make ready', 'make-ready', 'turned', 'units that turned', 'how long to turn']):
        code_match = re.search(r'(?:property|code)\s*#?\s*(\d{2,4})', desc)
        # Match property name: "at Olympus Waterford in" or "for Olympus Waterford"
        name_match = re.search(r'(?:at|for)\s+((?:olympus|the|sundance|anatole|sedona|coronado|primrose|tacara)\s+\w[\w\s]*?)(?:\s+in\s|\s+for\s|\s*$)', desc)
        if not name_match:
            # Broader fallback: grab capitalized words after "at" or "for"
            name_match = re.search(r'(?:turned at|at|for)\s+([A-Z][\w\s]+?)(?:\s+in\s|\s+for\s|\s*$)', description)
        month_match = re.search(r'(january|february|march|april|may|june|july|august|september|october|november|december)\s+(\d{4})', desc)
        if not month_match:
            month_match = re.search(r'(\d{1,2})[/-](\d{4})', desc)
        year, month = None, None
        if month_match:
            month_names = {'january':1,'february':2,'march':3,'april':4,'may':5,'june':6,
                           'july':7,'august':8,'september':9,'october':10,'november':11,'december':12}
            if month_match.group(1).isdigit():
                month, year = int(month_match.group(1)), int(month_match.group(2))
            else:
                month = month_names.get(month_match.group(1).lower())
                year = int(month_match.group(2))
        return query_turn_times(
            property_code=code_match.group(1) if code_match else None,
            property_name=name_match.group(1).strip() if name_match and not code_match else None,
            year=year, month=month
        )

    # Property financials (check SECOND - most specific)
    if any(w in desc for w in ['financials for', 'financial snapshot', 'revenue for property', 'noi for property', 'balance sheet for property', 'income statement for property', 'budget for property', 'data for property']):
        code_match = re.search(r'(?:property|code)\s*#?\s*(\d{2,4})', desc)
        name_match = re.search(r'(?:for|at)\s+(.+?)(?:\s*$|\s+property|\s+code)', desc)
        if code_match:
            result = query_property_financials(code_match.group(1))
        elif name_match:
            props = query_properties(name_filter=name_match.group(1), limit=1)
            if props:
                result = query_property_financials(props[0]['property_code'])
            else:
                result = {'error': f'Property not found: {name_match.group(1)}'}
        else:
            result = {'error': 'Could not determine which property'}

        if 'error' in result:
            output = f'Error: {result["error"]}\n'
        else:
            output = f'Financial snapshot for {result.get("name", "?")} (code {result["property_code"]}):\n'
            output += f'  Location: {result.get("city","")}, {result.get("state","")} | Units: {result.get("units","")} | Investor: {result.get("investor","")}\n'
            if result.get('actuals'):
                output += f'  Latest actuals ({result.get("latest_actuals_period","")}):\n'
                for k, v in result['actuals'].items():
                    output += f'    {k}: ${v:,.0f}\n'
            if result.get('budget_2026'):
                output += f'  2026 Budget (annual):\n'
                for k, v in list(result['budget_2026'].items())[:10]:
                    output += f'    {k}: ${v:,.0f}\n'
            if result.get('balance_sheet'):
                output += f'  Balance Sheet:\n'
                for k, v in result['balance_sheet'].items():
                    output += f'    {k}: ${v["current"]:,.0f} (prior: ${v["prior"]:,.0f}, change: ${v["change"]:,.0f})\n'
        return output

    # Compare/mismatch (check SECOND)
    if any(w in desc for w in ['missing', 'mismatch', 'compare the', 'not in the', 'cross-reference', 'cross reference', 'which are in', 'which aren']):
        t1, t2 = 'source_of_truth', 'balance_sheet'
        if 'income' in desc:
            t2 = 'income_statement'
        elif 'budget' in desc:
            t2 = 'budget'
        elif 'balance' in desc:
            t2 = 'balance_sheet'

        result = compare_data_sources(t1, t2)
        if 'error' in result:
            output = f'Error comparing: {result["error"]}\n'
        else:
            output = f'Comparison: {result["table1"]} vs {result["table2"]}\n'
            output += f'  {result["table1"]}: {result["count_table1"]} properties\n'
            output += f'  {result["table2"]}: {result["count_table2"]} properties\n'
            output += f'  In both: {result["in_both"]}\n'
            if result['only_in_table1']:
                output += f'  Only in {result["table1"]} ({len(result["only_in_table1"])}): {", ".join(result["only_in_table1"][:20])}\n'
            if result['only_in_table2']:
                output += f'  Only in {result["table2"]} ({len(result["only_in_table2"])}): {", ".join(result["only_in_table2"][:20])}\n'
        return output

    # Property lookup (check THIRD - broadest)
    if any(w in desc for w in ['find property', 'look up property', 'which properties', 'list properties', 'property code', 'how many properties', 'what properties']):
        # Extract search terms
        import re
        name_match = re.search(r'(?:named?|called?|for)\s+["\']?(.+?)["\']?(?:\s+in|\s*$)', desc)
        state_match = re.search(r'\bin\s+([A-Z]{2})\b', desc, re.IGNORECASE)
        code_match = re.search(r'code\s+(\d+)', desc)

        props = query_properties(
            name_filter=name_match.group(1) if name_match else None,
            state_filter=state_match.group(1) if state_match else None,
            code_filter=code_match.group(1) if code_match else None,
        )
        output = f'Found {len(props)} properties:\n'
        for p in props[:25]:
            active = 'Active' if p.get('is_current_flag') == 'Y' else 'Disposed'
            output += f"  {p['property_code']}: {p['community_name']} | {p.get('city','')}, {p.get('state','')} | {p.get('unit_count',0)} units | {p.get('equity_partner','')} | {active}\n"

    # Fallback - try to find a property code in the message
    elif any(w in desc for w in ['financials', 'financial', 'revenue', 'noi', 'balance sheet', 'income statement', 'budget']):
        code_match = re.search(r'(\d{2,4})', desc)
        if code_match:
            result = query_property_financials(code_match.group(1))
            if 'error' not in result:
                output = f'Financial snapshot for {result.get("name", "?")} (code {result["property_code"]}):\n'
                output += f'  Location: {result.get("city","")}, {result.get("state","")} | Units: {result.get("units","")} | Investor: {result.get("investor","")}\n'
                if result.get('actuals'):
                    output += f'  Latest actuals ({result.get("latest_actuals_period","")}):\n'
                    for k, v in result['actuals'].items():
                        output += f'    {k}: ${v:,.0f}\n'
                if result.get('budget_2026'):
                    output += f'  2026 Budget (annual):\n'
                    for k, v in list(result['budget_2026'].items())[:10]:
                        output += f'    {k}: ${v:,.0f}\n'
                if result.get('balance_sheet'):
                    output += f'  Balance Sheet:\n'
                    for k, v in result['balance_sheet'].items():
                        output += f'    {k}: ${v["current"]:,.0f} (prior: ${v["prior"]:,.0f}, change: ${v["change"]:,.0f})\n'
            else:
                output = f'Error: {result["error"]}\n'
        else:
            output = 'I can query property financials — tell me the property name or code.\n'

    # Fallback
    else:
        output = f'I can query: properties, balance sheet, income statement, budget, or compare data sources. Try asking about a specific property or comparison.\n'

    return output


def format_for_olly(query_type, **kwargs):
    """Main entry point for Olly. Routes the query and returns formatted context string."""
    try:
        if query_type == 'properties':
            props = query_properties(**kwargs)
            if not props:
                return 'No properties found matching those criteria.\n'
            output = f'Found {len(props)} properties:\n'
            for p in props[:30]:
                active = 'Active' if p.get('is_current_flag') == 'Y' else 'Disposed'
                output += f"  {p['property_code']}: {p['community_name']} | {p.get('city','')}, {p.get('state','')} | {p.get('unit_count',0)} units | {active}\n"
            return output

        elif query_type == 'compare':
            result = compare_data_sources(**kwargs)
            if 'error' in result:
                return f'Error: {result["error"]}\n'
            output = f'{result["table1"]} ({result["count_table1"]}) vs {result["table2"]} ({result["count_table2"]}): {result["in_both"]} in common\n'
            if result['only_in_table1']:
                output += f'Only in {result["table1"]}: {", ".join(result["only_in_table1"])}\n'
            if result['only_in_table2']:
                output += f'Only in {result["table2"]}: {", ".join(result["only_in_table2"])}\n'
            return output

        elif query_type == 'financials':
            result = query_property_financials(kwargs.get('property_code'))
            if 'error' in result:
                return f'Error: {result["error"]}\n'
            return str(result)

        elif query_type == 'natural':
            return run_safe_query(kwargs.get('question', ''))

        else:
            return 'Unknown query type.\n'
    except Exception as e:
        return f'Query error: {e}\n'
