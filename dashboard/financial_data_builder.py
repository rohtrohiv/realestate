"""
Build the financial reporting data object (D) from database tables,
including per-property balance sheet data from CSV.

Sources:
  - IncomeStatementActual  : trailing 12-month per-property actuals
  - BudgetLineItem         : per-property monthly budget (current year)
  - IncomeStatementSummary : per-property YoY annual totals + YTD comparison
  - OlympusLeaseTrendAnalysis : property metadata (units, occupancy, investor)

Output format matches the React SPA's `const D = {...}` structure used in
templates/dashboard/financial_reporting.html.
"""

import csv
import io
import logging
import os
import re
import calendar
from collections import defaultdict, OrderedDict
from datetime import date
from decimal import Decimal

from django.db.models import Sum, Max, Min, F, Q

from dashboard.models import (
    IncomeStatementActual,
    BudgetLineItem,
    IncomeStatementSummary,
    OlympusLeaseTrendAnalysis,
)

logger = logging.getLogger(__name__)

# ── Account-code → KPI key mapping ────────────────────────────────────────
_SUMMARY_KPI_MAP = {
    'TOTAL_OPERATING_REVENUE':          'rev',
    'TOTAL_OPERATING_EXPENSE':          'opex',
    'NET_OPERATING_INCOME':             'noi',
    'NET_INCOME':                       'ni',
    'ADJUSTED_NET_CASH_FLOW':           'ancf',
    'TOTAL_OPERATING_CASH_FLOW':        'ocf',
    'TOTAL_INTEREST_EXPENSE':           'interest',
    'TOTAL_CAPITAL_EXPENDITURES':       'capex',
    'GROSS_INCOME':                     'gross',
    'TOTAL_ADJUSTMENT':                 'adj',
    'TOTAL_RENTAL_INCOME':              'rental',
    'TOTAL_OTHER_INCOME':               'other',
    'TOTAL_RETAIL_AND_COMMERCIAL_IN':   'comm',
    'TOTAL_PAYROLL_&_BENEFITS':         'payroll',
    'TOTAL_GENERAL_&_ADMINISTRATIVE':   'ga',
    'TOTAL_MANAGEMENT_FEE':             'mgmt',
    'TOTAL_MARKETING':                  'marketing',
    'TOTAL_CONTRACT_SERVICES':          'contract',
    'TOTAL_REPAIR_&_MAINTENANCE':       'rm',
    'TOTAL_TURNOVER_EXPENSE':           'turnover',
    'TOTAL_UTILITY_EXPENSE':            'utilities',
    'TOTAL_INSURANCE_&_TAXES':          'instax',
    'TOTAL_PARTNERSHIP_&_OTHER_EXPE':   'partnership',
}

# Expense subcategory → short label for exp_cats / exp_mo
# Maps both detail subcategories and "Total ..." summary subcategories
_EXP_SHORT = {
    'Payroll & Benefits':               'Payroll',
    'Total Payroll & Benefits':         'Payroll',
    'General & Administrative':         'G&A',
    'Total General & Administrative':   'G&A',
    'Management Fee':                   'Mgmt Fee',
    'Total Management Fee':             'Mgmt Fee',
    'Marketing':                        'Marketing',
    'Total Marketing':                  'Marketing',
    'Contract Services':                'Contract',
    'Total Contract Services':          'Contract',
    'Repair & Maintenance':             'R&M',
    'Total Repair & Maintenance':       'R&M',
    'Turnover Expense':                 'Turnover',
    'Total Turnover Expense':           'Turnover',
    'Utility Expense':                  'Utilities',
    'Total Utility Expense':            'Utilities',
    'Insurance & Taxes':                'Ins & Tax',
    'Total Insurance & Taxes':          'Ins & Tax',
    'Interest Expense':                 'Interest',
    'Total Interest Expense':           'Interest',
    'Partnership & Other Expenses':     'Other',
    'Total Partnership & Other Expenses': 'Other',
    'Total Operating Expense':          None,  # skip grand total
}

# Statement ordering for the income statement line items
_STMT_SECTION_ORDER = [
    ('Income', 'REVENUE'),
    ('Expense', 'OPERATING EXPENSES'),
    ('NOI', None),
    ('CapEx', 'CAPITAL EXPENDITURES'),
    ('Debt', 'DEBT SERVICE'),
]

# Summary account_name → KPI key for IncomeStatementSummary
_SUMMARY_NAME_KPI = {
    'Total Operating Revenue':    'rev',
    'Total Operating Expense':    'opex',
    'Net Operating Income':       'noi',
    'Net Income':                 'ni',
    'Adjusted Net Cash Flow':     'ancf',
    'Total Operating Cash Flow':  'ocf',
    'Capital Expenditures':       'capex',
    'Interest Expense':           'interest',
    'Mortgage Principal Reduction': 'mpr',
}


def _to_int(val):
    """Safely convert Decimal/float/None to int."""
    if val is None:
        return 0
    return int(round(float(val)))


_GL_PREFIX_RE = re.compile(r'^\s*\d+(?:\.\d+)?\s*[-–—:]\s*')


def _strip_gl_prefix(label):
    """Drop a leading GL code like '1710.01 - ' or '5100 – ' from an account name."""
    if not label:
        return label
    return _GL_PREFIX_RE.sub('', label).strip()


def _to_float(val):
    """Safely convert Decimal/None to float."""
    if val is None:
        return 0.0
    return float(val)


def _slugify(name):
    """Convert property name to a URL-safe slug ID."""
    s = name.lower().strip()
    s = re.sub(r'[^a-z0-9]+', '_', s)
    s = s.strip('_')
    return s


def _short_name(name):
    """Create abbreviated property name."""
    name = name.replace('Olympus ', '').replace('The ', '')
    # Trim common suffixes
    for suffix in [' Apartments', ' Apartment Homes', ' Luxury']:
        name = name.replace(suffix, '')
    return name.strip()


def _month_label(year, month):
    """Format month label like 'Jan 25' or 'Mar 26'."""
    return f"{calendar.month_abbr[month]} {str(year)[-2:]}"


import sys as _sys

# Section labels that act as group headers (no numeric values)
_BS_SECTION_HEADERS = {
    'Assets', 'Current Assets', 'Fixed Assets', 'Other Assets',
    'Liabilities & Equity', 'Liabilities', 'Current Liabilities',
    'Long-Term Liabilities', 'Equity', 'Retained Earnings',
    'Current Year Earnings',
}

# Totals rows we promote to top-level summary keys
_BS_TOTAL_KEYS = {
    'Total Current Assets': 'total_current_assets',
    'Total Fixed Assets': 'total_fixed_assets',
    'Total Other Assets': 'total_other_assets',
    'Total Assets': 'total_assets',
    'Total Current Liabilities': 'total_current_liabilities',
    'Total Long-Term Liabilities': 'total_long_term_liabilities',
    'Total Liabilities': 'total_liabilities',
    'Total Retained Earnings': 'total_retained_earnings',
    'Total Current Year Earnings': 'total_current_year_earnings',
    'Total Equity': 'total_equity',
    'Total Liabilities & Equity': 'total_liabilities_equity',
}


def _load_balance_sheet_from_db():
    """Load comparative balance sheet data from the database.

    Returns dict keyed by *property_code* (str) → {
        'as_of': str,             # e.g. '03/12/2026'
        'prior_label': str,       # prior month label
        'units': int,
        'sqft': int,
        'sections': [             # ordered list of sections
            {
                'name': 'Current Assets',
                'parent': 'Assets',
                'items': [{'label': '...', 'current': int, 'prior': int, 'change': int}, ...],
                'total': {'label': 'Total Current Assets', 'current': ..., 'prior': ..., 'change': ...},
            }, ...
        ],
        'summary': {              # quick-access totals
            'total_assets': {'current': int, 'prior': int, 'change': int},
            'total_liabilities': {...},
            'total_equity': {...},
            ...
        },
    }
    """
    from dashboard.models import ComparativeBalanceSheet

    qs = ComparativeBalanceSheet.objects.all().order_by(
        'property_code', 'id'
    ).values(
        'property_code', 'property_name', 'total_units', 'rentable_sqft',
        'account_name', 'category', 'subcategory', 'is_summary_line',
        'current_month_amount', 'prior_month_amount', 'net_change', 'as_of_date',
    )

    # Group rows by property
    from itertools import groupby
    rows_by_prop = defaultdict(list)
    for row in qs:
        rows_by_prop[row['property_code']].append(row)

    # Section ordering for consistent output
    _SECTION_ORDER = [
        ('Assets', 'Current Assets'),
        ('Assets', 'Fixed Assets'),
        ('Assets', 'Other Assets'),
        ('Liabilities', 'Current Liabilities'),
        ('Liabilities', 'Long-Term Liabilities'),
        ('Equity', 'Retained Earnings'),
        ('Equity', 'Current Year Earnings'),
        ('Equity', 'Equity'),
    ]

    result = {}

    for prop_code, rows in rows_by_prop.items():
        if not rows:
            continue

        first = rows[0]
        prop_name = first['property_name'] or f'Property {prop_code}'
        as_of_date = first['as_of_date']
        as_of = as_of_date.strftime('%m/%d/%Y') if as_of_date else ''
        units = first['total_units'] or 0
        sqft = first['rentable_sqft'] or 0

        # Build sections from subcategory grouping
        section_map = defaultdict(lambda: {'items': [], 'total': None})
        summary = {}

        for row in rows:
            cat = row['category'] or ''
            subcat = row['subcategory'] or cat
            label = _strip_gl_prefix(row['account_name'] or '')
            current = _to_int(row['current_month_amount'])
            prior = _to_int(row['prior_month_amount'])
            change = _to_int(row['net_change'])

            item = {'label': label, 'current': current, 'prior': prior, 'change': change}

            if row['is_summary_line']:
                total_key = _BS_TOTAL_KEYS.get(label)
                if total_key:
                    summary[total_key] = {'current': current, 'prior': prior, 'change': change}
                # Set as section total (unless it's a top-level total)
                if label not in ('Total Assets', 'Total Liabilities',
                                 'Total Equity', 'Total Liabilities & Equity'):
                    section_map[(cat, subcat)]['total'] = item
            else:
                section_map[(cat, subcat)]['items'].append(item)

        # Build ordered sections list
        sections = []
        for cat, subcat in _SECTION_ORDER:
            key = (cat, subcat)
            if key in section_map:
                data = section_map[key]
                if data['items'] or data['total']:
                    total = data['total']
                    if not total and data['items']:
                        total = {
                            'label': f'Total {subcat}',
                            'current': sum(it['current'] for it in data['items']),
                            'prior': sum(it['prior'] for it in data['items']),
                            'change': sum(it['change'] for it in data['items']),
                        }
                    sections.append({
                        'name': subcat,
                        'parent': cat,
                        'items': data['items'],
                        'total': total,
                    })

        # Include any sections not in the predefined order
        seen = {(cat, subcat) for cat, subcat in _SECTION_ORDER}
        for key, data in section_map.items():
            if key not in seen and (data['items'] or data['total']):
                cat, subcat = key
                total = data['total']
                if not total and data['items']:
                    total = {
                        'label': f'Total {subcat}',
                        'current': sum(it['current'] for it in data['items']),
                        'prior': sum(it['prior'] for it in data['items']),
                        'change': sum(it['change'] for it in data['items']),
                    }
                sections.append({
                    'name': subcat,
                    'parent': cat,
                    'items': data['items'],
                    'total': total,
                })

        result[str(prop_code)] = {
            'property_name': prop_name,
            'as_of': as_of,
            'prior_label': '',
            'units': units,
            'sqft': sqft,
            'sections': sections,
            'summary': summary,
        }

    logger.info('_load_balance_sheet_from_db: loaded %d properties', len(result))
    return result


def build_financial_data(investor_exclude='LivCor', year=None, as_of_month=None):
    """
    Build the complete financial data dict (D) for the React SPA.

    Args:
        investor_exclude: investor name to exclude (default 'LivCor')
        year: filter actuals to a specific year (int); None = all years
        as_of_month: optional (year, month) tuple to filter actuals up to that month

    Returns dict with keys: portfolio, props, selected_year, available_years,
        as_of, available_months, selected_month
    """
    # ── 1. Gather property metadata ───────────────────────────────────────
    # From latest OlympusLeaseTrendAnalysis snapshot
    latest_snap = OlympusLeaseTrendAnalysis.objects.aggregate(d=Max('snapshotdate'))['d']
    prop_meta = {}  # property_code (str) -> metadata dict
    if latest_snap:
        trend_rows = OlympusLeaseTrendAnalysis.objects.filter(
            snapshotdate=latest_snap
        ).values(
            'property_number', 'property_name', 'investor',
            'regional_area_manager', 'total_units', 'occupied_units',
            'percentage_occupacy',
        )
        for row in trend_rows:
            code = str(row['property_number'])
            prop_meta[code] = {
                'name': row['property_name'] or '',
                'investor': row['investor'] or '',
                'ram': row['regional_area_manager'] or '',
                'units': row['total_units'] or 0,
                'occupied': row['occupied_units'] or 0,
                'occ_pct': _to_float(row['percentage_occupacy']),
            }

    # From _PROPERTY_STATE_MAP (imported from views to avoid duplication)
    try:
        from dashboard.views import _PROPERTY_STATE_MAP, _load_property_excel_data
    except ImportError:
        _PROPERTY_STATE_MAP = {}
        _load_property_excel_data = lambda: {}

    # Build code-keyed city/state lookup from Excel (prop_num is the 3-digit code)
    prop_location = {}  # property_code (str) -> {city, state}
    try:
        for _pname, _info in _load_property_excel_data().items():
            _code = str(_info.get('prop_num', '')).strip()
            # Normalize float-strings from Excel (e.g. "123.0" → "123")
            if _code:
                try:
                    _code = str(int(float(_code)))
                except ValueError:
                    pass
            if _code:
                prop_location[_code] = {
                    'city': _info.get('city', ''),
                    'state': _info.get('state', ''),
                }
    except Exception:
        pass

    # Fallback: fill any missing city/state from web_ai.vw_property_source_of_truth.
    # Build both code- and name-keyed maps so recapped properties (which carry a
    # legacy code in financial tables but a new code in SOT) still resolve a city.
    prop_location_by_name = {}  # normalized community name -> {city, state}

    def _norm_name(s):
        return ' '.join((s or '').strip().lower().split())

    try:
        from django.db import connection as _conn
        with _conn.cursor() as _cur:
            _cur.execute(
                "SELECT property_code, community_name, city, state "
                "FROM web_ai.vw_property_source_of_truth "
                "WHERE city IS NOT NULL AND city <> ''"
            )
            for _pnum, _cname, _city, _state in _cur.fetchall():
                _city_s = (_city or '').strip()
                _state_s = (_state or '').strip()
                if _pnum is not None:
                    try:
                        _code = str(int(_pnum))
                        if _code not in prop_location or not prop_location[_code].get('city'):
                            prop_location[_code] = {'city': _city_s, 'state': _state_s}
                    except (TypeError, ValueError):
                        pass
                _nkey = _norm_name(_cname)
                if _nkey and _nkey not in prop_location_by_name:
                    prop_location_by_name[_nkey] = {'city': _city_s, 'state': _state_s}
    except Exception:
        pass

    # ── 2. Determine which properties have financial data ─────────────────
    actual_props = set(
        IncomeStatementActual.objects.filter(is_mtd=False)
        .values_list('property_code', flat=True).distinct()
    )
    budget_props = set(
        BudgetLineItem.objects.filter(year=2026)
        .values_list('property_code', flat=True).distinct()
    )
    summary_props = set(
        IncomeStatementSummary.objects.values_list('property_code', flat=True).distinct()
    )

    # Properties with actuals or budget (not summary-only); discard blank codes
    all_prop_codes = (actual_props | budget_props) - {'', None}

    # Filter out excluded investors (LivCor + BX) and type='Development' properties.
    # Active-universe rule (per Theresa): financial reporting = is_current_flag='Y'
    # AND type <> 'Development' AND equity_partner NOT IN (Livcor, BX).
    sot_investors = {}
    sot_types = {}
    try:
        from django.db import connection as _conn
        with _conn.cursor() as _cur:
            _cur.execute(
                "SELECT property_code::text, equity_partner, type "
                "FROM web_ai.vw_property_source_of_truth"
            )
            for _code, _inv, _typ in _cur.fetchall():
                if _code:
                    if _inv:
                        sot_investors[_code] = _inv
                    if _typ:
                        sot_types[_code] = _typ
    except Exception:
        logger.warning('build_financial_data: failed to load SOT investors/types', exc_info=True)

    # Always exclude BX; also exclude the caller-supplied investor (defaults to LivCor)
    _excluded_investors = {'bx'}
    if investor_exclude:
        _excluded_investors.add(investor_exclude.lower())
    exclude_codes = set()
    for code in all_prop_codes:
        meta = prop_meta.get(code, {})
        investor = (meta.get('investor') or sot_investors.get(code, '') or '').lower()
        ptype = sot_types.get(code, '')
        if investor in _excluded_investors:
            exclude_codes.add(code)
        elif ptype == 'Development':
            exclude_codes.add(code)
    all_prop_codes -= exclude_codes

    # Filter out disposed/sold properties
    try:
        from dashboard.views import _get_disposed_property_codes
        all_prop_codes -= _get_disposed_property_codes()
    except Exception:
        logger.warning('build_financial_data: failed to load disposed property codes', exc_info=True)

    # Exclude legacy recap codes — their new codes already represent them.
    # For each (property_id, property_mapped_id) pair where the two differ,
    # the "current" side is the one that exists in SOT with is_current_flag='Y'
    # and the "legacy" side is whatever the OTHER value is.
    # Two orientations are observed in the table:
    #   (legacy_id, current_mapped) — e.g. Fusion: property_id=402 old, mapped=403 new
    #   (current_id, legacy_mapped) — e.g. Sundance: property_id=140 new, mapped=131 old
    # We also have to handle the case where the legacy code has been retired
    # from SOT entirely (e.g. Sundance 131 — sold_date set, no SOT row),
    # so we can't rely on joining the legacy side to SOT.
    try:
        from django.db import connection as _conn
        with _conn.cursor() as _cur:
            _cur.execute(
                "SELECT DISTINCT code::text FROM ("
                # Case A: property_id is current in SOT → property_mapped_id is legacy
                "  SELECT m.property_mapped_id::text AS code "
                "  FROM web_ai.map_recap_finincials_property m "
                "  JOIN web_ai.vw_property_source_of_truth s "
                "    ON s.property_code::text = m.property_id::text "
                "  WHERE m.property_mapped_id IS NOT NULL AND m.property_id IS NOT NULL "
                "    AND m.property_mapped_id <> m.property_id "
                "    AND s.is_current_flag = 'Y' "
                "  UNION "
                # Case B: property_mapped_id is current in SOT → property_id is legacy
                "  SELECT m.property_id::text AS code "
                "  FROM web_ai.map_recap_finincials_property m "
                "  JOIN web_ai.vw_property_source_of_truth s "
                "    ON s.property_code::text = m.property_mapped_id::text "
                "  WHERE m.property_mapped_id IS NOT NULL AND m.property_id IS NOT NULL "
                "    AND m.property_mapped_id <> m.property_id "
                "    AND s.is_current_flag = 'Y' "
                "  UNION "
                # Case C: legacy_flagged side is in SOT with is_current_flag='N'
                # (covers any pair where both sides survived in SOT)
                "  SELECT m.property_id::text AS code "
                "  FROM web_ai.map_recap_finincials_property m "
                "  JOIN web_ai.vw_property_source_of_truth s "
                "    ON s.property_code::text = m.property_id::text "
                "  WHERE m.property_mapped_id IS NOT NULL AND m.property_id IS NOT NULL "
                "    AND m.property_mapped_id <> m.property_id "
                "    AND s.is_current_flag = 'N' "
                "  UNION "
                "  SELECT m.property_mapped_id::text AS code "
                "  FROM web_ai.map_recap_finincials_property m "
                "  JOIN web_ai.vw_property_source_of_truth s "
                "    ON s.property_code::text = m.property_mapped_id::text "
                "  WHERE m.property_mapped_id IS NOT NULL AND m.property_id IS NOT NULL "
                "    AND m.property_mapped_id <> m.property_id "
                "    AND s.is_current_flag = 'N'"
                ") t WHERE code IS NOT NULL"
            )
            _legacy_recap_codes = {r[0] for r in _cur.fetchall() if r[0]}
        all_prop_codes -= _legacy_recap_codes
    except Exception:
        logger.warning('build_financial_data: failed to load recap legacy codes', exc_info=True)

    # ── 3. Get property names/units from financial tables ─────────────────
    # Some properties might not be in OlympusLeaseTrendAnalysis
    prop_info_from_actuals = {}
    for row in IncomeStatementActual.objects.filter(
        property_code__in=all_prop_codes
    ).values('property_code', 'property_name', 'total_units', 'rentable_sqft').distinct():
        code = row['property_code']
        if code not in prop_info_from_actuals:
            prop_info_from_actuals[code] = {
                'name': row['property_name'] or '',
                'units': row['total_units'] or 0,
                'sqft': row['rentable_sqft'] or 0,
            }

    prop_info_from_budget = {}
    for row in BudgetLineItem.objects.filter(
        property_code__in=all_prop_codes, year=2026
    ).values('property_code', 'property_name', 'total_units', 'rentable_sqft').distinct():
        code = row['property_code']
        if code not in prop_info_from_budget:
            prop_info_from_budget[code] = {
                'name': row['property_name'] or '',
                'units': row['total_units'] or 0,
                'sqft': row['rentable_sqft'] or 0,
            }

    # ── 4. Load all actual data (non-MTD) ─────────────────────────────────
    # Determine available years and months
    available_years = sorted(
        IncomeStatementActual.objects.filter(
            property_code__in=all_prop_codes, is_mtd=False
        ).values_list('year', flat=True).distinct(),
        reverse=True,
    )
    if year is None or year not in available_years:
        year = available_years[0] if available_years else None

    # Build available months for the selected year (descending)
    available_months_raw = sorted(
        IncomeStatementActual.objects.filter(
            property_code__in=all_prop_codes, is_mtd=False, year=year
        ).values_list('month', flat=True).distinct(),
        reverse=True,
    )
    _MONTH_NAMES = ['', 'Jan', 'Feb', 'Mar', 'Apr', 'May', 'Jun',
                    'Jul', 'Aug', 'Sep', 'Oct', 'Nov', 'Dec']
    available_months = [{'value': m, 'label': f'{_MONTH_NAMES[m]} {year}'} for m in available_months_raw]

    # Resolve selected month
    if as_of_month:
        sel_year, sel_month = as_of_month
        if sel_year != year:
            sel_month = available_months_raw[0] if available_months_raw else None
        elif sel_month not in available_months_raw:
            sel_month = available_months_raw[0] if available_months_raw else None
    else:
        sel_month = available_months_raw[0] if available_months_raw else None

    actuals_qs = IncomeStatementActual.objects.filter(
        property_code__in=all_prop_codes, is_mtd=False
    )
    if year is not None:
        actuals_qs = actuals_qs.filter(year=year)
    if sel_month is not None:
        actuals_qs = actuals_qs.filter(month__lte=sel_month)

    actual_rows = list(
        actuals_qs.values(
            'property_code', 'year', 'month',
            'account_code', 'account_name',
            'category', 'subcategory',
            'is_summary_line', 'amount',
        ).order_by('property_code', 'year', 'month', 'category', 'subcategory', 'account_code')
    )

    # ── 4b. Trailing 12-month actuals for chart data (unfiltered by month) ──
    _t12_qs = IncomeStatementActual.objects.filter(
        property_code__in=all_prop_codes, is_mtd=False
    )
    # Get the latest month endpoint
    _end_ym = (year or 2026) * 12 + (sel_month or 12)
    _start_ym = _end_ym - 11
    _t12_rows = list(
        _t12_qs.filter(
            year__gte=_start_ym // 12 - 1  # broad filter, refined below
        ).extra(
            where=["(year * 12 + month) >= %s AND (year * 12 + month) <= %s"],
            params=[_start_ym, _end_ym],
        ).values(
            'property_code', 'year', 'month',
            'account_code', 'account_name',
            'category', 'subcategory',
            'is_summary_line', 'amount', 'as_of_date',
        ).order_by('property_code', 'year', 'month', 'category', 'subcategory', 'account_code')
    )

    # ── 5. Load 2026 budget data ──────────────────────────────────────────
    budget_rows = list(
        BudgetLineItem.objects.filter(
            property_code__in=all_prop_codes, year=2026
        ).values(
            'property_code', 'month',
            'account_code', 'account_name',
            'category', 'subcategory',
            'is_summary_line', 'amount',
        ).order_by('property_code', 'month', 'category', 'subcategory', 'account_code')
    )

    # ── 6. Load summary data (YoY) ───────────────────────────────────────
    summary_rows = list(
        IncomeStatementSummary.objects.filter(
            property_code__in=all_prop_codes
        ).values(
            'property_code', 'account_name', 'category',
            'year', 'period_type', 'amount',
            'period_diff', 'period_pct_var',
        ).order_by('property_code', 'year', 'period_type')
    )

    # ── 6b. Load balance sheet data from database ──────────────────────────
    try:
        bs_by_code = _load_balance_sheet_from_db()
    except Exception:
        logger.warning('build_financial_data: failed to load balance sheet from DB', exc_info=True)
        bs_by_code = {}

    # ── 7. Index data by property ─────────────────────────────────────────
    actual_by_prop = defaultdict(list)
    for r in actual_rows:
        actual_by_prop[r['property_code']].append(r)

    t12_by_prop = defaultdict(list)
    for r in _t12_rows:
        t12_by_prop[r['property_code']].append(r)

    budget_by_prop = defaultdict(list)
    for r in budget_rows:
        budget_by_prop[r['property_code']].append(r)

    summary_by_prop = defaultdict(list)
    for r in summary_rows:
        summary_by_prop[r['property_code']].append(r)

    # ── 8. Build per-property data ────────────────────────────────────────
    # Recapitalized properties: new code → legacy code (for unit/meta fallback)
    _RECAP_CODE_MAP = {
        '348': '328',   # Olympus Fenwick
        '369': '351',   # Ocio Plaza Del Rio
        '345': '329',   # Olympus Carrington
        '140': '131',   # Sundance Creek
        '143': '142',   # Olympus Falcon Landing
    }

    # Load unit counts from single source of truth (vw_property_source_of_truth)
    _sot_units = {}  # property_code (str) -> unit_count (int)
    try:
        from django.db import connection as _conn
        with _conn.cursor() as _cur:
            _cur.execute(
                "SELECT property_code, unit_count "
                "FROM web_ai.vw_property_source_of_truth "
                "WHERE property_code IS NOT NULL AND unit_count IS NOT NULL"
            )
            for _pcode, _ucount in _cur.fetchall():
                _sot_units[str(int(_pcode))] = int(_ucount)
    except Exception:
        logger.warning('build_financial_data: failed to load units from vw_property_source_of_truth', exc_info=True)

    props = []
    portfolio_totals = defaultdict(float)

    for code in sorted(all_prop_codes, key=lambda c: (c.isdigit(), int(c) if c.isdigit() else 0, c)):
        # Resolve property info (fall back to legacy code for recapitalized properties)
        meta = prop_meta.get(code, {})
        legacy = _RECAP_CODE_MAP.get(code)
        if not meta and legacy:
            meta = prop_meta.get(legacy, {})
        info_a = prop_info_from_actuals.get(code, {})
        info_b = prop_info_from_budget.get(code, {})
        pname = meta.get('name') or info_a.get('name') or info_b.get('name') or f'Property {code}'
        units = _sot_units.get(code) or meta.get('units') or info_a.get('units') or info_b.get('units') or 0
        sqft = info_a.get('sqft') or info_b.get('sqft') or 0
        location = prop_location.get(code, {})
        city = location.get('city', '')
        state = location.get('state', '') or _PROPERTY_STATE_MAP.get(pname, '')
        # Recap fallback: legacy codes won't appear in SOT by code, but the
        # community name will. Resolve by name when the code-keyed lookup missed.
        if not city or not state:
            _name_loc = prop_location_by_name.get(_norm_name(pname), {})
            if not city:
                city = _name_loc.get('city', '')
            if not state:
                state = _name_loc.get('state', '')

        prop_actuals = actual_by_prop.get(code, [])
        prop_budget = budget_by_prop.get(code, [])
        prop_summary = summary_by_prop.get(code, [])

        # Skip properties with no actual or budget data
        if not prop_actuals and not prop_budget:
            continue

        prop_t12 = t12_by_prop.get(code, [])
        prop_data = _build_property(
            code, pname, units, sqft, city, state, meta,
            prop_actuals, prop_budget, prop_summary,
            t12_rows=prop_t12,
        )

        # Attach balance sheet data — join by property_code with recap fallback.
        # Joining by name slug was fragile when accounting's name drifted from
        # the dashboard's (e.g. "Alleia Luxury" vs "Alleia Luxury Apartments").
        bs_data = bs_by_code.get(code) or (
            bs_by_code.get(_RECAP_CODE_MAP.get(code)) if code in _RECAP_CODE_MAP else None
        )
        if bs_data:
            prop_data['bs'] = bs_data

        # Skip properties with negligible revenue (noise)
        # Exception: properties in the Portfolio Excel are always included (pre-opening, etc.)
        _ALWAYS_INCLUDE = {'470'}  # Olympus by the Sea
        actual_rev = abs(prop_data.get('kpis', {}).get('rev', 0))
        budget_rev = abs(prop_data.get('budget', {}).get('kpis', {}).get('rev', 0)) if prop_data.get('budget') else 0
        if actual_rev < 50000 and budget_rev < 50000 and code not in _ALWAYS_INCLUDE:
            continue

        props.append(prop_data)

        # Accumulate portfolio totals
        kpis = prop_data.get('kpis', {})
        for key in ['rev', 'opex', 'noi', 'ni', 'ancf', 'interest', 'capex']:
            portfolio_totals[key] += kpis.get(key, 0)

        bkpis = prop_data.get('budget', {}).get('kpis', {}) if prop_data.get('budget') else {}
        for key in ['rev', 'opex', 'noi', 'ni', 'ancf']:
            portfolio_totals[f'b_{key}'] += bkpis.get(key, 0)

    # Sort properties by revenue (descending)
    props.sort(key=lambda p: abs(p.get('kpis', {}).get('rev', 0)), reverse=True)

    # ── 9. Build portfolio summary ────────────────────────────────────────
    total_units = sum(p.get('units', 0) for p in props)
    ptrev = portfolio_totals['rev']
    ptnoi = portfolio_totals['noi']

    portfolio = {
        'total_rev': _to_int(ptrev),
        'total_opex': _to_int(portfolio_totals['opex']),
        'total_noi': _to_int(ptnoi),
        'total_ni': _to_int(portfolio_totals['ni']),
        'total_ancf': _to_int(portfolio_totals['ancf']),
        'total_units': total_units,
        'noi_margin': round(ptnoi / ptrev * 100, 1) if ptrev else 0,
        'properties': len(props),
        'fc_rev': _to_int(portfolio_totals.get('b_rev', 0) or ptrev),
        'fc_noi': _to_int(portfolio_totals.get('b_noi', 0) or ptnoi),
        'fc_ni': _to_int(portfolio_totals.get('b_ni', 0) or portfolio_totals['ni']),
        'fc_ancf': _to_int(portfolio_totals.get('b_ancf', 0) or portfolio_totals['ancf']),
        'fc_noi_margin': round(
            portfolio_totals.get('b_noi', 0) / portfolio_totals.get('b_rev', 1) * 100, 1
        ) if portfolio_totals.get('b_rev') else 0,
        'budget': {
            'rev': _to_int(portfolio_totals.get('b_rev', 0)),
            'noi': _to_int(portfolio_totals.get('b_noi', 0)),
            'ni': _to_int(portfolio_totals.get('b_ni', 0)),
            'ancf': _to_int(portfolio_totals.get('b_ancf', 0)),
            'noi_margin': round(
                portfolio_totals.get('b_noi', 0) / portfolio_totals.get('b_rev', 1) * 100, 1
            ) if portfolio_totals.get('b_rev') else 0,
        },
    }

    # Determine the latest as-of month from actuals
    latest_as_of = None
    try:
        latest_rec = IncomeStatementActual.objects.filter(
            is_mtd=False, property_code__in=all_prop_codes
        ).order_by('-as_of_date').values_list('as_of_date', flat=True).first()
        if latest_rec:
            latest_as_of = latest_rec.strftime('%b %Y')
    except Exception:
        pass

    return {
        'portfolio': portfolio,
        'props': props,
        'selected_year': year,
        'available_years': available_years,
        'selected_month': sel_month,
        'available_months': available_months,
        'as_of': f'{_MONTH_NAMES[sel_month]} {year}' if sel_month else latest_as_of,
    }


def _build_property(code, name, units, sqft, city, state, meta,
                    actual_rows, budget_rows, summary_rows, t12_rows=None):
    """Build a single property's data dict."""
    # ── Determine actual period (trailing 12 months) ──────────────────────
    actual_months = sorted(set((r['year'], r['month']) for r in actual_rows))
    month_labels = [_month_label(y, m) for y, m in actual_months]
    period_str = f"{month_labels[0]} - {month_labels[-1]}" if month_labels else ""

    # Determine the as-of date from actual rows
    actual_as_of = None
    for r in actual_rows:
        d = r.get('as_of_date')
        if d and (actual_as_of is None or d > actual_as_of):
            actual_as_of = d
    as_of_str = actual_as_of.strftime('%m/%d/%Y') if actual_as_of else ""

    # ── KPIs from actuals (sum over trailing 12 months) ───────────────────
    kpis = _build_kpis(actual_rows, units)

    # ── Monthly chart data (use trailing 12 months if available) ──────────
    chart_rows = t12_rows if t12_rows else actual_rows
    chart_months = sorted(set((r['year'], r['month']) for r in chart_rows))
    chart = _build_chart(chart_rows, chart_months)

    # ── Expense categories & monthly breakdown ────────────────────────────
    exp_cats, exp_mo = _build_expense_breakdown(actual_rows, actual_months)

    # ── Per-unit monthly data ─────────────────────────────────────────────
    pu = _build_per_unit(actual_rows, actual_months, units)

    # ── Revenue pie ───────────────────────────────────────────────────────
    rev_pie = _build_rev_pie(actual_rows)

    # ── Income statement detail ───────────────────────────────────────────
    stmt = _build_statement(actual_rows, actual_months)

    # ── Year-over-year from summary ───────────────────────────────────────
    yoy = _build_yoy(summary_rows)

    # ── Budget data ───────────────────────────────────────────────────────
    budget = _build_budget(budget_rows, units, summary_rows) if budget_rows else None

    # ── Forecast (use budget if available, else annualize actuals) ─────────
    fc = _build_forecast(kpis, budget)

    # ── Adjustment detail ─────────────────────────────────────────────────
    adj_detail = _build_adj_detail(actual_rows, actual_months)

    # ── MPR check ─────────────────────────────────────────────────────────
    has_mpr = any(
        'mortgage' in r['subcategory'].lower() or 'mortgage' in r['account_name'].lower()
        for r in actual_rows if r['category'] == 'Debt'
    )

    # ── Vacancy % ─────────────────────────────────────────────────────────
    vac_pct = 0
    if meta.get('occ_pct') and meta['occ_pct'] > 0:
        vac_pct = round(100 - meta['occ_pct'], 1)
    elif units > 0 and kpis.get('adj', 0) != 0 and kpis.get('gross', 0) != 0:
        # Estimate from adjustments / gross income
        vac_pct = round(abs(kpis['adj']) / kpis['gross'] * 100, 1)

    kpis['vac_pct'] = vac_pct

    # ── YoY % changes ────────────────────────────────────────────────────
    yoy_data = yoy.get('ytd', {})
    rev_yoy = round(yoy_data.get('rev', {}).get('diff', 0) / max(abs(yoy_data.get('rev', {}).get('prior', 1)), 1) * 100, 1) if yoy_data.get('rev', {}).get('prior') else 0
    noi_yoy = round(yoy_data.get('noi', {}).get('diff', 0) / max(abs(yoy_data.get('noi', {}).get('prior', 1)), 1) * 100, 1) if yoy_data.get('noi', {}).get('prior') else 0

    kpis['rev_yoy'] = rev_yoy
    kpis['noi_yoy'] = noi_yoy

    sqft_str = f"{sqft:,}" if sqft else "0"

    return {
        'id': _slugify(name),
        'code': code,
        'name': name,
        'short': _short_name(name),
        'units': units,
        'sqft': sqft_str,
        'city': city,
        'state': state,
        'has_mpr': has_mpr,
        'kpis': kpis,
        'fc': fc,
        'chart': chart,
        'exp_cats': exp_cats,
        'exp_mo': exp_mo,
        'pu': pu,
        'rev_pie': rev_pie,
        'stmt': stmt,
        'months': month_labels,
        'period': period_str,
        'as_of': as_of_str,
        'yoy': yoy,
        'budget': budget,
        'adj_detail': adj_detail,
    }


def _build_kpis(actual_rows, units):
    """Build KPIs from trailing 12 months of actuals."""
    # Sum summary lines by account code
    totals = {}
    for r in actual_rows:
        if r['is_summary_line']:
            code = r['account_code']
            kpi_key = _SUMMARY_KPI_MAP.get(code)
            if kpi_key:
                totals[kpi_key] = totals.get(kpi_key, 0) + _to_float(r['amount'])

    # Also sum MPR from non-summary debt items
    mpr = 0
    for r in actual_rows:
        if r['category'] == 'Debt' and not r['is_summary_line']:
            mpr += _to_float(r['amount'])
    totals['mpr'] = mpr

    rev = totals.get('rev', 0)
    opex = totals.get('opex', 0)
    noi = totals.get('noi', 0)

    kpis = {
        'rev': _to_int(rev),
        'opex': _to_int(opex),
        'noi': _to_int(noi),
        'ni': _to_int(totals.get('ni', 0)),
        'ocf': _to_int(totals.get('ocf', 0)),
        'ancf': _to_int(totals.get('ancf', 0)),
        'interest': _to_int(totals.get('interest', 0)),
        'capex': _to_int(totals.get('capex', 0)),
        'mpr': _to_int(mpr),
        'noi_margin': round(noi / rev * 100, 1) if rev else 0,
        'opex_ratio': round(opex / rev * 100, 1) if rev else 0,
        'rev_pu': _to_int(rev / units) if units else 0,
        'noi_pu': _to_int(noi / units) if units else 0,
        'opex_pu': _to_int(opex / units) if units else 0,
        'adj': _to_int(totals.get('adj', 0)),
    }
    return kpis


def _build_chart(actual_rows, months):
    """Build monthly chart data from actuals."""
    # Collect summary totals per month
    month_data = OrderedDict()
    for y, m in months:
        month_data[(y, m)] = defaultdict(float)

    for r in actual_rows:
        key = (r['year'], r['month'])
        if key not in month_data:
            continue
        if r['is_summary_line']:
            kpi_key = _SUMMARY_KPI_MAP.get(r['account_code'])
            if kpi_key:
                month_data[key][kpi_key] += _to_float(r['amount'])

    chart = []
    for (y, m), vals in month_data.items():
        chart.append({
            'mo': _month_label(y, m),
            'rev': _to_int(vals.get('rev', 0)),
            'opex': _to_int(vals.get('opex', 0)),
            'noi': _to_int(vals.get('noi', 0)),
            'rental': _to_int(vals.get('rental', 0)),
            'other': _to_int(vals.get('other', 0)),
            'comm': _to_int(vals.get('comm', 0)),
            'interest': _to_int(vals.get('interest', 0)),
            'capex': _to_int(vals.get('capex', 0)),
            'vac': _to_int(vals.get('adj', 0)),
            'gpr': _to_int(vals.get('gross', 0)),
        })
    return chart


def _build_expense_breakdown(actual_rows, months):
    """Build expense categories (exp_cats) and monthly breakdown (exp_mo)."""
    # Group expenses by subcategory
    cat_totals = defaultdict(float)
    month_cat = OrderedDict()
    for y, m in months:
        month_cat[(y, m)] = defaultdict(float)

    for r in actual_rows:
        if r['category'] != 'Expense':
            continue
        if r['is_summary_line']:
            subcat = r['subcategory']
            short = _EXP_SHORT.get(subcat, subcat)
            if short is None or short in ('Interest', 'Other'):
                continue  # Skip grand totals and non-operating expense
            cat_totals[short] += _to_float(r['amount'])
            key = (r['year'], r['month'])
            if key in month_cat:
                month_cat[key][short] += _to_float(r['amount'])

    # Sort categories by total value (descending)
    exp_cats = sorted(
        [{'n': k, 'v': _to_int(v)} for k, v in cat_totals.items()],
        key=lambda x: abs(x['v']),
        reverse=True,
    )

    exp_mo = []
    for (y, m), vals in month_cat.items():
        entry = {'mo': _month_label(y, m)}
        for cat in exp_cats:
            entry[cat['n']] = _to_int(vals.get(cat['n'], 0))
        exp_mo.append(entry)

    return exp_cats, exp_mo


def _build_per_unit(actual_rows, months, units):
    """Build per-unit monthly data."""
    if not units:
        return []

    month_kpis = OrderedDict()
    for y, m in months:
        month_kpis[(y, m)] = defaultdict(float)

    for r in actual_rows:
        key = (r['year'], r['month'])
        if key not in month_kpis:
            continue
        if r['is_summary_line']:
            kpi_key = _SUMMARY_KPI_MAP.get(r['account_code'])
            if kpi_key:
                month_kpis[key][kpi_key] += _to_float(r['amount'])

    pu = []
    for (y, m), vals in month_kpis.items():
        pu.append({
            'mo': _month_label(y, m),
            'rev': _to_int(vals.get('rev', 0) / units),
            'opex': _to_int(vals.get('opex', 0) / units),
            'noi': _to_int(vals.get('noi', 0) / units),
        })
    return pu


def _build_rev_pie(actual_rows):
    """Build revenue breakdown pie chart data."""
    rental = 0
    other = 0
    comm = 0
    for r in actual_rows:
        if not r['is_summary_line']:
            continue
        code = r['account_code']
        if code == 'TOTAL_RENTAL_INCOME':
            rental += _to_float(r['amount'])
        elif code == 'TOTAL_OTHER_INCOME':
            other += _to_float(r['amount'])
        elif code == 'TOTAL_RETAIL_AND_COMMERCIAL_IN':
            comm += _to_float(r['amount'])

    pie = []
    if rental:
        pie.append({'n': 'Net Rental', 'v': _to_int(rental)})
    if other:
        pie.append({'n': 'Other Income', 'v': _to_int(other)})
    if comm:
        pie.append({'n': 'Commercial', 'v': _to_int(comm)})
    return pie


def _build_statement(actual_rows, months):
    """Build income statement detail lines from actuals.

    Produces a P&L-ordered list: detail items first, then their subtotal,
    following the standard Income → Expense → NOI → CapEx → Debt flow.
    """
    month_idx_map = {ym: i for i, ym in enumerate(months)}

    # Accumulate amounts per (account_code, account_name)
    line_data = {}  # (acct_code, acct_name) -> {cat, subcat, is_summary, monthly[], total}
    # Track first-seen order within each category for stable ordering
    _seen_order = {}
    _counter = 0

    for r in actual_rows:
        key = (r['account_code'], r['account_name'])
        if key not in line_data:
            line_data[key] = {
                'cat': r['category'],
                'subcat': r['subcategory'],
                'is_summary': r['is_summary_line'],
                'monthly': [0] * len(months),
                'total': 0,
            }
            _seen_order[key] = _counter
            _counter += 1
        idx = month_idx_map.get((r['year'], r['month']))
        if idx is not None:
            amt = _to_float(r['amount'])
            line_data[key]['monthly'][idx] += amt
            line_data[key]['total'] += amt

    # P&L section ordering - subcategories in the order they should appear
    _INCOME_SECTIONS = [
        'Operating Revenue', 'Gross Income',
        'Adjustment', 'Total Adjustment',
        'Total Rental Income',
        'Other Income', 'Total Other Income',
        'Retail and Commercial Income', 'Total Retail and Commercial Income',
        'Total Operating Revenue',
    ]
    _EXPENSE_SECTIONS = [
        'Payroll & Benefits', 'Total Payroll & Benefits',
        'General & Administrative', 'Total General & Administrative',
        'Management Fee', 'Total Management Fee',
        'Marketing', 'Total Marketing',
        'Contract Services', 'Total Contract Services',
        'Repair & Maintenance', 'Total Repair & Maintenance',
        'Turnover Expense', 'Total Turnover Expense',
        'Utility Expense', 'Total Utility Expense',
        'Insurance & Taxes', 'Total Insurance & Taxes',
        'Total Operating Expense',
        'Interest Expense', 'Total Interest Expense',
        'Partnership & Other Expenses', 'Total Partnership & Other Expenses',
    ]
    _NOI_SECTIONS = [
        'Net Operating Income',
        'Interest Expense', 'Total Interest Expense',
        'Total Operating Cash Flow',
        'Partnership & Other Expenses', 'Total Partnership & Other Expenses',
    ]
    _CAPEX_SECTIONS = [
        'Capital Expenditures', 'Total Capital Expenditures',
    ]
    _DEBT_SECTIONS = [
        'Mortgage Principal Reduction',
    ]
    _FINAL_SECTIONS = [
        'Net Income', 'Adjusted Net Cash Flow',
    ]

    def _subcat_sort_key(cat, subcat):
        """Return (cat_order, subcat_order) for sorting."""
        if subcat == 'Adjusted Net Cash Flow':
            return (5, 0)
        if cat == 'Income':
            order_list = _INCOME_SECTIONS
            cat_idx = 0
        elif cat == 'Expense':
            order_list = _EXPENSE_SECTIONS
            cat_idx = 1
        elif cat == 'NOI':
            order_list = _NOI_SECTIONS + _FINAL_SECTIONS
            cat_idx = 2
        elif cat == 'CapEx':
            order_list = _CAPEX_SECTIONS
            cat_idx = 3
        elif cat == 'Debt':
            order_list = _DEBT_SECTIONS
            cat_idx = 6  # after Net Income (moved to end) and before Adj NCF
        else:
            return (99, 0)
        try:
            return (cat_idx, order_list.index(subcat))
        except ValueError:
            return (cat_idx, len(order_list))

    # Group lines by (category, subcategory)
    section_lines = defaultdict(list)
    for (acct_code, acct_name), info in line_data.items():
        section_lines[(info['cat'], info['subcat'])].append(
            (acct_code, acct_name, info['is_summary'], info['monthly'], info['total'],
             _seen_order[(acct_code, acct_name)])
        )

    # Sort within each section: detail lines by order, then summary
    for key in section_lines:
        section_lines[key].sort(key=lambda x: (1 if x[2] else 0, x[5]))

    # Sort sections
    sorted_sections = sorted(
        section_lines.items(),
        key=lambda item: _subcat_sort_key(item[0][0], item[0][1])
    )

    # Type classification for lines
    _GRAND_LINES = {
        'Net Operating Income', 'Net Income', 'Adjusted Net Cash Flow',
        'Total Operating Cash Flow',
    }
    _TOTAL_LINES = {'Total Operating Revenue', 'Total Operating Expense'}

    # Build output
    stmt = []
    _SECTION_HEADERS = {
        'Income': 'REVENUE',
        'Expense': 'OPERATING EXPENSES',
        'CapEx': 'CAPITAL EXPENDITURES',
        'Debt': 'DEBT SERVICE',
    }
    # Below-the-line Expense sub-sections that need their own headers
    _BELOW_LINE_EXPENSE_HEADERS = {
        'Interest Expense': 'INTEREST EXPENSE',
        'Total Interest Expense': 'INTEREST EXPENSE',
        'Partnership & Other Expenses': 'PARTNERSHIP & OTHER EXPENSES',
        'Total Partnership & Other Expenses': 'PARTNERSHIP & OTHER EXPENSES',
    }
    # Subcategories that are standalone grand lines — no section header needed
    _GRAND_SUBCATS = {'Net Operating Income', 'Net Income', 'Adjusted Net Cash Flow',
                      'Total Operating Cash Flow'}
    last_cat = None
    _last_below_line_hdr = None

    for (cat, subcat), lines in sorted_sections:
        # Add category header on category change (skip for standalone grand lines)
        if cat != last_cat and subcat not in _GRAND_SUBCATS:
            hdr = _SECTION_HEADERS.get(cat)
            if hdr:
                stmt.append({'n': hdr, 'l': 0, 't': 'hdr'})
            last_cat = cat
            _last_below_line_hdr = None

        # Below-the-line expense sub-sections get their own section headers
        bl_hdr = _BELOW_LINE_EXPENSE_HEADERS.get(subcat)
        if cat == 'Expense' and bl_hdr and bl_hdr != _last_below_line_hdr:
            stmt.append({'n': bl_hdr, 'l': 0, 't': 'hdr'})
            _last_below_line_hdr = bl_hdr

        for acct_code, acct_name, is_summary, monthly, total, _ in lines:
            monthly_int = [_to_int(v) for v in monthly]

            if not is_summary:
                stmt.append({
                    'n': acct_name, 'l': 2, 't': 'item',
                    'm': monthly_int, 'a': _to_int(total),
                    'g': acct_code,
                })
            else:
                if acct_name in _GRAND_LINES:
                    t, l = 'grand', 0
                elif acct_name in _TOTAL_LINES:
                    t, l = 'total', 0
                else:
                    t, l = 'sub', 1
                stmt.append({
                    'n': acct_name, 'l': l, 't': t,
                    'm': monthly_int, 'a': _to_int(total),
                    'g': acct_code,
                })

    # Reorder grand lines to their correct P&L positions
    # Place after a specific anchor line; None = move to very end
    _REORDER = [
        ('Net Operating Income', 'Total Operating Expense'),
        ('Total Operating Cash Flow', 'Total Interest Expense'),
        ('Net Income', 'Total Capital Expenditures'),  # after CapEx, before Debt
        ('Adjusted Net Cash Flow', None),              # always last
    ]
    for line_name, after_name in _REORDER:
        li = next((i for i, l in enumerate(stmt) if l['n'] == line_name), None)
        if li is None:
            continue
        if after_name is None:
            # Move to end
            stmt.append(stmt.pop(li))
        else:
            ai = next((i for i, l in enumerate(stmt) if l['n'] == after_name), None)
            if ai is not None and li != ai + 1:
                line = stmt.pop(li)
                ai = next(i for i, l in enumerate(stmt) if l['n'] == after_name)
                stmt.insert(ai + 1, line)

    return stmt


def _build_yoy(summary_rows):
    """Build year-over-year data from IncomeStatementSummary."""
    if not summary_rows:
        return {'ytd': {}, 'yoy_stmt': [], 'yoy_chart': [], 'ytd_meta': None}

    # ── YTD comparison ────────────────────────────────────────────────────
    ytd_data = {}
    prior_data = {}
    for r in summary_rows:
        name = r['account_name']
        kpi = _SUMMARY_NAME_KPI.get(name)
        if not kpi:
            continue
        amt = _to_float(r['amount'])
        if r['period_type'] == 'ytd':
            ytd_data[kpi] = amt
        elif r['period_type'] == 'prior_ytd':
            prior_data[kpi] = amt

    ytd = {}
    for key in ['rev', 'opex', 'noi', 'ni']:
        current = ytd_data.get(key, 0)
        prior = prior_data.get(key, 0)
        ytd[key] = {
            'current': _to_int(current),
            'prior': _to_int(prior),
            'diff': _to_int(current - prior),
        }

    # ── YTD per-line-item (for Annual Trend tab comparison columns) ──────
    ytd_by_name = {}       # account_name -> current YTD amount
    prior_ytd_by_name = {} # account_name -> prior YTD amount
    diff_by_name = {}      # account_name -> period_diff
    pct_by_name = {}       # account_name -> period_pct_var
    ytd_year = None
    prior_ytd_year = None
    for r in summary_rows:
        name = r['account_name']
        if r['period_type'] == 'ytd':
            ytd_by_name[name] = _to_float(r['amount'])
            if r.get('period_diff') is not None:
                diff_by_name[name] = _to_float(r['period_diff'])
            if r.get('period_pct_var') is not None:
                pct_by_name[name] = _to_float(r['period_pct_var'])
            ytd_year = r['year']
        elif r['period_type'] == 'prior_ytd':
            prior_ytd_by_name[name] = _to_float(r['amount'])
            prior_ytd_year = r['year']

    # ── YoY statement (annual totals by year) ─────────────────────────────
    annual_by_name = defaultdict(dict)  # account_name -> {year: amount}
    for r in summary_rows:
        if r['period_type'] == 'annual':
            annual_by_name[r['account_name']][r['year']] = _to_float(r['amount'])

    # Get all years present
    all_years = sorted(set(
        r['year'] for r in summary_rows if r['period_type'] == 'annual'
    ))

    # Build statement lines — structure mirrors the Income Statement tab exactly.
    #
    # Section layout:
    #   REVENUE → items → Total Operating Revenue (grand)
    #   OPERATING EXPENSES → above-line items → Total Operating Expense (grand)
    #   [standalone] Net Operating Income (grand)
    #   INTEREST EXPENSE → Interest Expense item (if present)
    #   PARTNERSHIP & OTHER EXPENSES → Partnership item (if present)
    #   [standalone] Total Operating Cash Flow (grand)
    #   CAPITAL EXPENDITURES → items
    #   [standalone] Net Income (grand)
    #   DEBT SERVICE → items (if present)
    #   [standalone] Adjusted Net Cash Flow (grand, always last)

    # Collect all annual account names per category
    cat_names = defaultdict(list)
    seen_names = set()
    for r in summary_rows:
        if r['period_type'] == 'annual' and r['account_name'] not in seen_names:
            seen_names.add(r['account_name'])
            cat_names[r['category']].append(r['account_name'])

    # Below-the-line expense items get their own sub-headers (not in main OpEx block)
    _BELOW_LINE = {'Interest Expense', 'Partnership & Other Expenses'}
    _BELOW_LINE_HDR = {
        'Interest Expense': 'INTEREST EXPENSE',
        'Partnership & Other Expenses': 'PARTNERSHIP & OTHER EXPENSES',
    }
    # Grand standalone lines placed outside any section
    _GRAND_NAMES = {
        'Total Operating Revenue', 'Total Operating Expense',
        'Net Operating Income', 'Net Income', 'Adjusted Net Cash Flow',
        'Total Operating Cash Flow',
    }

    def _row(name):
        years_data = annual_by_name.get(name, {})
        y_dict = {str(yr): _to_int(years_data.get(yr, 0)) for yr in all_years}
        # YTD comparison columns
        pytd = _to_int(prior_ytd_by_name.get(name, 0))
        cytd = _to_int(ytd_by_name.get(name, 0))
        diff = _to_int(diff_by_name.get(name, 0))
        pct = round(pct_by_name[name], 2) if name in pct_by_name else None
        ytd_c = {'pytd': pytd, 'cytd': cytd, 'diff': diff, 'pct': pct}
        if name in _GRAND_NAMES:
            return {'n': name, 'l': 0, 't': 'grand', 'y': y_dict, 'c': ytd_c}
        elif name.startswith('Total '):
            return {'n': name, 'l': 0, 't': 'total', 'y': y_dict, 'c': ytd_c}
        else:
            return {'n': name, 'l': 2, 't': 'item', 'y': y_dict, 'c': ytd_c}

    yoy_stmt = []

    # ── REVENUE ───────────────────────────────────────────────────────────
    income_names = cat_names.get('Income', [])
    if income_names:
        _INCOME_ORDER = ['Operating Revenue', 'Adjustment', 'Total Rental Income',
                         'Other Income', 'Retail and Commercial Income', 'Total Operating Revenue']
        om = {n: i for i, n in enumerate(_INCOME_ORDER)}
        income_names = sorted(income_names, key=lambda n: (om.get(n, 999), n))
        yoy_stmt.append({'n': 'REVENUE', 'l': 0, 't': 'hdr'})
        for name in income_names:
            yoy_stmt.append(_row(name))

    # ── OPERATING EXPENSES (above-the-line only) ──────────────────────────
    expense_names = cat_names.get('Expense', [])
    above_line = [n for n in expense_names if n not in _BELOW_LINE and not n.startswith('Total ')]
    above_total = [n for n in expense_names if n.startswith('Total ') and n not in _BELOW_LINE]
    if above_line or above_total:
        _OPEX_ORDER = ['Payroll & Benefits', 'General & Administrative', 'Management Fee',
                       'Marketing', 'Contract Services', 'Repair & Maintenance',
                       'Turnover Expense', 'Utility Expense', 'Insurance & Taxes',
                       'Acquisition & Placement Costs', 'Total Operating Expense']
        om = {n: i for i, n in enumerate(_OPEX_ORDER)}
        above_line_sorted = sorted(above_line, key=lambda n: (om.get(n, 999), n))
        above_total_sorted = sorted(above_total, key=lambda n: (om.get(n, 999), n))
        yoy_stmt.append({'n': 'OPERATING EXPENSES', 'l': 0, 't': 'hdr'})
        for name in above_line_sorted + above_total_sorted:
            yoy_stmt.append(_row(name))

    # ── Net Operating Income (standalone grand) ───────────────────────────
    if 'Net Operating Income' in seen_names:
        yoy_stmt.append(_row('Net Operating Income'))

    # ── INTEREST EXPENSE sub-section ──────────────────────────────────────
    if 'Interest Expense' in seen_names:
        yoy_stmt.append({'n': 'INTEREST EXPENSE', 'l': 0, 't': 'hdr'})
        yoy_stmt.append(_row('Interest Expense'))

    # ── PARTNERSHIP & OTHER EXPENSES sub-section ──────────────────────────
    if 'Partnership & Other Expenses' in seen_names:
        yoy_stmt.append({'n': 'PARTNERSHIP & OTHER EXPENSES', 'l': 0, 't': 'hdr'})
        yoy_stmt.append(_row('Partnership & Other Expenses'))

    # ── Total Operating Cash Flow (standalone grand) ───────────────────────
    if 'Total Operating Cash Flow' in seen_names:
        yoy_stmt.append(_row('Total Operating Cash Flow'))

    # ── CAPITAL EXPENDITURES ──────────────────────────────────────────────
    capex_names = cat_names.get('CapEx', [])
    if capex_names:
        _CAPEX_ORDER = ['Capital Expenditures', 'Total Capital Expenditures']
        om = {n: i for i, n in enumerate(_CAPEX_ORDER)}
        capex_names = sorted(capex_names, key=lambda n: (om.get(n, 999), n))
        yoy_stmt.append({'n': 'CAPITAL EXPENDITURES', 'l': 0, 't': 'hdr'})
        for name in capex_names:
            yoy_stmt.append(_row(name))

    # ── Net Income (standalone grand) ─────────────────────────────────────
    if 'Net Income' in seen_names:
        yoy_stmt.append(_row('Net Income'))

    # ── DEBT SERVICE ──────────────────────────────────────────────────────
    debt_names = cat_names.get('Debt', [])
    if debt_names:
        _DEBT_ORDER = ['Mortgage Principal', 'Total Debt Service']
        om = {n: i for i, n in enumerate(_DEBT_ORDER)}
        debt_names = sorted(debt_names, key=lambda n: (om.get(n, 999), n))
        yoy_stmt.append({'n': 'DEBT SERVICE', 'l': 0, 't': 'hdr'})
        for name in debt_names:
            yoy_stmt.append(_row(name))

    # ── Adjusted Net Cash Flow (always last) ──────────────────────────────
    if 'Adjusted Net Cash Flow' in seen_names:
        yoy_stmt.append(_row('Adjusted Net Cash Flow'))

    # ── Annual trend chart data ────────────────────────────────────────────
    _chart_kpi_accounts = {
        'rev':  'Total Operating Revenue',
        'opex': 'Total Operating Expense',
        'noi':  'Net Operating Income',
        'ni':   'Net Income',
    }
    yoy_chart = []
    for yr in all_years:
        rev  = annual_by_name[_chart_kpi_accounts['rev']].get(yr, 0)
        opex = annual_by_name[_chart_kpi_accounts['opex']].get(yr, 0)
        noi  = annual_by_name[_chart_kpi_accounts['noi']].get(yr, 0)
        ni   = annual_by_name[_chart_kpi_accounts['ni']].get(yr, 0)
        noi_margin = round(noi / rev * 100, 1) if rev else 0
        yoy_chart.append({
            'year': yr,
            'rev':  _to_int(rev),
            'opex': _to_int(opex),
            'noi':  _to_int(noi),
            'ni':   _to_int(ni),
            'noi_margin': noi_margin,
        })

    # YTD period labels for column headers
    ytd_meta = None
    if ytd_year or prior_ytd_year:
        ytd_meta = {'prior_yr': prior_ytd_year, 'current_yr': ytd_year}

    return {'ytd': ytd, 'yoy_stmt': yoy_stmt, 'yoy_chart': yoy_chart,
            'ytd_meta': ytd_meta}


def _build_budget(budget_rows, units, summary_rows=None):
    """Build budget data dict."""
    if not budget_rows:
        return None

    # ── Full-year 2025 actuals from IncomeStatementSummary ────────────────
    # Budget is always 2026; the comparison column should be full-year 2025,
    # NOT the partial-year actuals in IncomeStatementActual.
    # Summary uses different names for some lines, so map budget → summary names.
    _BNAME_TO_SUMMARY = {
        'Gross Income':                        'Operating Revenue',
        'Total Adjustment':                    'Adjustment',
        'Total Other Income':                  'Other Income',
        'Total Payroll & Benefits':            'Payroll & Benefits',
        'Total General & Administrative':      'General & Administrative',
        'Total Management Fee':                'Management Fee',
        'Total Marketing':                     'Marketing',
        'Total Contract Services':             'Contract Services',
        'Total Repair & Maintenance':          'Repair & Maintenance',
        'Total Turnover Expense':              'Turnover Expense',
        'Total Utility Expense':               'Utility Expense',
        'Total Insurance & Taxes':             'Insurance & Taxes',
        'Total Interest Expense':              'Interest Expense',
        'Total Partnership & Other Expenses':  'Partnership & Other Expenses',
        'Total Capital Expenditures':          'Capital Expenditures',
    }
    summary_2025 = {}  # summary account_name → full-year 2025 amount
    if summary_rows:
        for r in summary_rows:
            if r.get('period_type') == 'annual' and r.get('year') == 2025:
                summary_2025[r['account_name']] = _to_int(_to_float(r['amount']))

    def _prev_a(bname):
        """Return full-year 2025 actual for a budget line name, or None."""
        sname = _BNAME_TO_SUMMARY.get(bname, bname)
        val = summary_2025.get(sname)
        # If mapped name not found, try the original budget name as fallback
        if val is None and sname != bname:
            val = summary_2025.get(bname)
        return val  # None if not found in summary at all

    # Monthly summary totals
    monthly_kpis = defaultdict(lambda: defaultdict(float))
    for r in budget_rows:
        if r['is_summary_line']:
            kpi_key = _SUMMARY_KPI_MAP.get(r['account_code'])
            if kpi_key:
                monthly_kpis[r['month']][kpi_key] += _to_float(r['amount'])

    # Annual totals
    annual = defaultdict(float)
    for m_data in monthly_kpis.values():
        for k, v in m_data.items():
            annual[k] += v

    rev = annual.get('rev', 0)
    opex = annual.get('opex', 0)
    noi = annual.get('noi', 0)
    ni = annual.get('ni', 0)
    ancf = annual.get('ancf', 0)

    bkpis = {
        'rev': _to_int(rev),
        'opex': _to_int(opex),
        'noi': _to_int(noi),
        'ni': _to_int(ni),
        'ancf': _to_int(ancf),
        'interest': _to_int(annual.get('interest', 0)),
        'capex': _to_int(annual.get('capex', 0)),
        'noi_margin': round(noi / rev * 100, 1) if rev else 0,
        'opex_pu': _to_int(opex / units) if units else 0,
    }

    # Build budget statement lines
    line_data = OrderedDict()
    for r in budget_rows:
        key = (r['category'], r['subcategory'], r['account_code'], r['account_name'], r['is_summary_line'])
        if key not in line_data:
            line_data[key] = {'monthly': [0] * 12, 'total': 0}
        idx = r['month'] - 1
        amt = _to_float(r['amount'])
        line_data[key]['monthly'][idx] += amt
        line_data[key]['total'] += amt

    # Collect summary lines AND detail lines
    name_data = {}   # acct_name -> data dict (for summary lines)
    cat_names = defaultdict(list)  # cat -> [acct_name, ...]
    seen_bnames = set()
    # detail_by_sub groups detail lines under their subcategory
    detail_by_sub = defaultdict(list)  # subcategory -> [(acct_code, acct_name, data), ...]
    for (cat, subcat, acct_code, acct_name, is_summary), data in line_data.items():
        if is_summary and acct_name not in seen_bnames:
            seen_bnames.add(acct_name)
            name_data[acct_name] = data
            cat_names[cat].append(acct_name)
        elif not is_summary:
            detail_by_sub[subcat].append((acct_code, acct_name, data))

    # Grand lines styled with gold border (standalone, outside any section)
    _BUDGET_GRAND = {
        'Total Operating Revenue', 'Total Operating Expense',
        'Net Operating Income', 'Net Income', 'Adjusted Net Cash Flow',
        'Total Operating Cash Flow',
    }
    # Budget uses "Total Interest Expense" / "Total Partnership & Other Expenses"
    # (import assigns these to Expense category; placed below NOI without a visible header)
    _BELOW_LINE = {'Total Interest Expense', 'Total Partnership & Other Expenses'}
    # These end up in category='Income' due to import logic ('Income' in label wins)
    # but belong AFTER operating expenses as standalone grands
    _INCOME_GRAND = {'Net Operating Income', 'Net Income'}

    # Map summary "Total X" names to their subcategory for detail lookup
    _TOTAL_TO_SUB = {
        'Gross Income': 'Operating Revenue',
        'Total Adjustment': 'Adjustment',
        'Total Rental Income': 'Rental Income',
        'Total Other Income': 'Other Income',
        'Total Retail and Commercial Income': 'Retail and Commercial Income',
        'Total Payroll & Benefits': 'Payroll & Benefits',
        'Total General & Administrative': 'General & Administrative',
        'Total Management Fee': 'Management Fee',
        'Total Marketing': 'Marketing',
        'Total Contract Services': 'Contract Services',
        'Total Repair & Maintenance': 'Repair & Maintenance',
        'Total Turnover Expense': 'Turnover Expense',
        'Total Utility Expense': 'Utility Expense',
        'Total Insurance & Taxes': 'Insurance & Taxes',
        'Total Interest Expense': 'Interest Expense',
        'Total Partnership & Other Expenses': 'Partnership & Other Expenses',
        'Total Capital Expenditures': 'Capital Expenditures',
    }

    def _brow(acct_name):
        data = name_data.get(acct_name, {'monthly': [0] * 12, 'total': 0})
        monthly = [_to_int(v) for v in data['monthly']]
        if acct_name in _BUDGET_GRAND:
            t, l = 'grand', 0
        elif acct_name.startswith('Total '):
            t, l = 'total', 0
        else:
            t, l = 'item', 2
        row = {'n': acct_name, 'l': l, 't': t, 'a': _to_int(data['total']), 'm': monthly}
        p = _prev_a(acct_name)
        if p is not None:
            row['p'] = p
        return row

    def _detail_rows(summary_name):
        """Return detail line rows for a given summary total name."""
        subcat = _TOTAL_TO_SUB.get(summary_name, summary_name.replace('Total ', ''))
        details = detail_by_sub.get(subcat, [])
        if not details:
            # Try with the raw summary name minus "Total " prefix
            alt = summary_name.replace('Total ', '').strip()
            details = detail_by_sub.get(alt, [])
        rows = []
        for acct_code, acct_name, data in sorted(details, key=lambda x: x[0]):
            monthly = [_to_int(v) for v in data['monthly']]
            total = _to_int(data['total'])
            if total == 0 and all(m == 0 for m in monthly):
                continue  # Skip zero lines
            rows.append({'n': acct_name, 'l': 2, 't': 'detail', 'a': total, 'm': monthly})
        return rows

    bstmt = []

    # ── REVENUE ───────────────────────────────────────────────────────────
    # Filter out grand-line names that landed in Income category due to import logic
    income_names = [n for n in cat_names.get('Income', []) if n not in _INCOME_GRAND]
    if income_names:
        _INCOME_ORDER = ['Gross Income', 'Total Adjustment', 'Total Rental Income',
                         'Total Other Income', 'Total Retail and Commercial Income',
                         'Total Operating Revenue']
        om = {n: i for i, n in enumerate(_INCOME_ORDER)}
        income_names = sorted(income_names, key=lambda n: (om.get(n, 999), n))
        bstmt.append({'n': 'REVENUE', 'l': 0, 't': 'hdr'})
        for name in income_names:
            # Insert detail rows before the summary total
            if name not in _BUDGET_GRAND:
                bstmt.extend(_detail_rows(name))
            bstmt.append(_brow(name))

    # ── OPERATING EXPENSES (above-the-line only) ──────────────────────────
    expense_names = cat_names.get('Expense', [])
    above_exp = [n for n in expense_names if n not in _BELOW_LINE]
    if above_exp:
        _OPEX_ORDER = [
            'Total Payroll & Benefits', 'Total General & Administrative', 'Total Management Fee',
            'Total Marketing', 'Total Contract Services', 'Total Repair & Maintenance',
            'Total Turnover Expense', 'Total Utility Expense', 'Total Insurance & Taxes',
            'Total Operating Expense',
        ]
        om = {n: i for i, n in enumerate(_OPEX_ORDER)}
        above_exp_sorted = sorted(above_exp, key=lambda n: (om.get(n, 999), n))
        bstmt.append({'n': 'OPERATING EXPENSES', 'l': 0, 't': 'hdr'})
        for name in above_exp_sorted:
            if name not in _BUDGET_GRAND:
                bstmt.extend(_detail_rows(name))
            bstmt.append(_brow(name))

    # ── Net Operating Income (standalone grand) ───────────────────────────
    if 'Net Operating Income' in seen_bnames:
        bstmt.append(_brow('Net Operating Income'))

    # ── INTEREST EXPENSE sub-section (header hidden in frontend) ──────────
    if 'Total Interest Expense' in seen_bnames:
        bstmt.append({'n': 'INTEREST EXPENSE', 'l': 0, 't': 'hdr'})
        bstmt.extend(_detail_rows('Total Interest Expense'))
        bstmt.append(_brow('Total Interest Expense'))

    # ── PARTNERSHIP & OTHER EXPENSES sub-section (header hidden) ──────────
    if 'Total Partnership & Other Expenses' in seen_bnames:
        bstmt.append({'n': 'PARTNERSHIP & OTHER EXPENSES', 'l': 0, 't': 'hdr'})
        bstmt.extend(_detail_rows('Total Partnership & Other Expenses'))
        bstmt.append(_brow('Total Partnership & Other Expenses'))

    # ── Total Operating Cash Flow (standalone grand) ──────────────────────
    if 'Total Operating Cash Flow' in seen_bnames:
        bstmt.append(_brow('Total Operating Cash Flow'))

    # ── CAPITAL EXPENDITURES ──────────────────────────────────────────────
    capex_names = cat_names.get('CapEx', [])
    if capex_names:
        capex_names = sorted(capex_names, key=lambda n: (0 if n == 'Total Capital Expenditures' else 999, n))
        bstmt.append({'n': 'CAPITAL EXPENDITURES', 'l': 0, 't': 'hdr'})
        for name in capex_names:
            if name not in _BUDGET_GRAND:
                bstmt.extend(_detail_rows(name))
            bstmt.append(_brow(name))

    # ── Net Income (standalone grand) ─────────────────────────────────────
    if 'Net Income' in seen_bnames:
        bstmt.append(_brow('Net Income'))

    # ── DEBT SERVICE ──────────────────────────────────────────────────────
    debt_names = cat_names.get('Debt', [])
    if debt_names:
        debt_names = sorted(debt_names, key=lambda n: (0 if n == 'Total Debt Service' else 999, n))
        bstmt.append({'n': 'DEBT SERVICE', 'l': 0, 't': 'hdr'})
        for name in debt_names:
            bstmt.append(_brow(name))

    # ── Adjusted Net Cash Flow (always last) ──────────────────────────────
    if 'Adjusted Net Cash Flow' in seen_bnames:
        bstmt.append(_brow('Adjusted Net Cash Flow'))

    months = [f"{calendar.month_abbr[m]} 26" for m in range(1, 13)]

    # ── Full-year 2025 KPIs for chart/card comparisons ────────────────────
    _S2KPI = {
        'Total Operating Revenue': 'rev',
        'Total Operating Expense': 'opex',
        'Net Operating Income':    'noi',
        'Net Income':              'ni',
        'Adjusted Net Cash Flow':  'ancf',
        'Total Operating Cash Flow': 'ocf',
        'Interest Expense':        'interest',
        'Capital Expenditures':    'capex',
        'Total Capital Expenditures': 'capex',
    }
    prev_kpis = {}
    for sname, kkey in _S2KPI.items():
        if sname in summary_2025 and kkey not in prev_kpis:
            prev_kpis[kkey] = summary_2025[sname]

    return {
        'kpis': bkpis,
        'prev_kpis': prev_kpis,
        'stmt': bstmt,
        'months': months,
    }


def _build_forecast(kpis, budget):
    """Build forecast data (use budget if available, else use actuals as forecast)."""
    if budget and budget.get('kpis'):
        bk = budget['kpis']
        brev = bk.get('rev', 0)
        return {
            'rev': bk.get('rev', kpis.get('rev', 0)),
            'opex': bk.get('opex', kpis.get('opex', 0)),
            'noi': bk.get('noi', kpis.get('noi', 0)),
            'ni': bk.get('ni', kpis.get('ni', 0)),
            'ocf': kpis.get('ocf', 0),  # Not in budget
            'ancf': bk.get('ancf', kpis.get('ancf', 0)),
            'interest': bk.get('interest', kpis.get('interest', 0)),
            'capex': bk.get('capex', kpis.get('capex', 0)),
            'noi_margin': bk.get('noi_margin', 0),
            'opex_ratio': round(bk.get('opex', 0) / brev * 100, 1) if brev else 0,
            'rev_chg': round((bk.get('rev', 0) - kpis.get('rev', 0)) / max(abs(kpis.get('rev', 1)), 1) * 100, 1),
            'noi_chg': round((bk.get('noi', 0) - kpis.get('noi', 0)) / max(abs(kpis.get('noi', 1)), 1) * 100, 1),
        }
    return {
        'rev': kpis.get('rev', 0),
        'opex': kpis.get('opex', 0),
        'noi': kpis.get('noi', 0),
        'ni': kpis.get('ni', 0),
        'ocf': kpis.get('ocf', 0),
        'ancf': kpis.get('ancf', 0),
        'interest': kpis.get('interest', 0),
        'capex': kpis.get('capex', 0),
        'noi_margin': kpis.get('noi_margin', 0),
        'opex_ratio': kpis.get('opex_ratio', 0),
        'rev_chg': 0,
        'noi_chg': 0,
    }


def _build_adj_detail(actual_rows, months):
    """Build adjustment detail (concessions, bad debt, vacancy, other)."""
    month_idx_map = {ym: i for i, ym in enumerate(months)}

    # Find adjustment detail lines
    adj_items = defaultdict(lambda: {'monthly': [0] * len(months), 'total': 0})
    vacancy_items = defaultdict(lambda: {'monthly': [0] * len(months), 'total': 0})

    for r in actual_rows:
        if r['is_summary_line']:
            continue
        name = r['account_name'].lower()
        acct_name = r['account_name']
        idx = month_idx_map.get((r['year'], r['month']))
        if idx is None:
            continue
        amt = _to_float(r['amount'])

        if r['subcategory'] == 'Adjustment':
            if 'concess' in name:
                adj_items[('concessions', acct_name)]['monthly'][idx] += amt
                adj_items[('concessions', acct_name)]['total'] += amt
            elif 'bad debt' in name or 'write off' in name:
                adj_items[('bad_debt', acct_name)]['monthly'][idx] += amt
                adj_items[('bad_debt', acct_name)]['total'] += amt
            elif 'vacan' in name or 'loss' in name:
                adj_items[('vacancy', acct_name)]['monthly'][idx] += amt
                adj_items[('vacancy', acct_name)]['total'] += amt
            else:
                adj_items[('other', acct_name)]['monthly'][idx] += amt
                adj_items[('other', acct_name)]['total'] += amt

    result = {}
    for category in ['concessions', 'bad_debt', 'vacancy', 'other']:
        items = [(label, data) for (cat, label), data in adj_items.items() if cat == category]
        if not items:
            continue
        total_monthly = [0] * len(months)
        total_sum = 0
        detail_items = []
        for label, data in items:
            monthly = [_to_int(v) for v in data['monthly']]
            total = _to_int(data['total'])
            for i, v in enumerate(monthly):
                total_monthly[i] += v
            total_sum += total
            detail_items.append({'label': label, 'monthly': monthly, 'total': total})
        result[category] = {
            'monthly': [_to_int(v) for v in total_monthly],
            'total': _to_int(total_sum),
            'items': detail_items,
        }

    return result
