from collections import defaultdict
from datetime import datetime, date, timedelta
import re
import threading
import calendar

from django.core.cache import cache
from django.core.paginator import Paginator
from django.db.models import IntegerField, Max, Avg, Q, Sum, F, OuterRef, Subquery, FloatField
from django.db.models.functions import Cast
from django.db.models.functions import ExtractYear, ExtractMonth
from django.db import connection

from .models import OlympusLeaseTrendAnalysis, OlympusLeaseKpisTrendMonthly, OlympusLeaseMoveoutReasonsTrendMonthly

_DRILL_VIEW = 'web_ai.total_unit_occupancy_drill_through'

# Module-level cache for the column introspection result so information_schema
# is only queried once per process lifetime instead of on every request.
_DRILL_VIEW_COLUMNS_CACHE: list | None = None
_DRILL_VIEW_TYPE_COL_CACHE: str | None = None


def _get_drill_view_columns():
    """Return (columns, type_col) for the drill-through view, cached after first call."""
    global _DRILL_VIEW_COLUMNS_CACHE, _DRILL_VIEW_TYPE_COL_CACHE
    if _DRILL_VIEW_COLUMNS_CACHE is not None:
        return _DRILL_VIEW_COLUMNS_CACHE, _DRILL_VIEW_TYPE_COL_CACHE
    with connection.cursor() as cur:
        cur.execute(
            "SELECT column_name FROM information_schema.columns "
            "WHERE table_schema = %s AND table_name = %s ORDER BY ordinal_position",
            ['web_ai', 'total_unit_occupancy_drill_through'],
        )
        columns = [r[0] for r in cur.fetchall()]
    type_col = None
    for candidate in ['type', 'unit_type', 'Unit Type', 'Vacant Status']:
        for c in columns:
            if c and c.lower() == candidate.lower():
                type_col = c
                break
        if type_col:
            break
    _DRILL_VIEW_COLUMNS_CACHE = columns
    _DRILL_VIEW_TYPE_COL_CACHE = type_col
    return columns, type_col


def _compute_live_occupancy(selected_community=None, selected_investor=None,
                            selected_regional_manager=None,
                            allowed_property_numbers=None, allowed_property_names=None):
    """Calculate occupancy from the unit-level materialized view.

    Uses the same methodology as the exposure drill-through page:
    nonoccupiable = rows where type IS NOT NULL AND type NOT IN ('NTV Leased','NTV Not Leased')
    occupancy = (total_units - nonoccupiable) / total_units * 100

    Returns the occupancy percentage as a float, or None on failure.
    """
    columns, type_col = _get_drill_view_columns()

    if not columns:
        return None

    if not type_col:
        return None

    # Build filter clauses
    clauses = []
    params = []

    # RLS: restrict to allowed properties
    if allowed_property_numbers is not None:
        prop_col = next((c for c in columns if c and 'property' in c.lower() and 'number' in c.lower()), None)
        community_col = next((c for c in columns if c and c.lower() == 'community'), None)
        if prop_col and allowed_property_numbers:
            phs = ','.join(['%s'] * len(allowed_property_numbers))
            clauses.append(f'TRIM("{prop_col}"::text) IN ({phs})')
            params.extend(str(n) for n in allowed_property_numbers)
        elif community_col and allowed_property_numbers:
            parts = []
            for n in allowed_property_numbers:
                parts.append(f'TRIM("{community_col}"::text) ILIKE %s')
                params.append(f'{n}-%')
            clauses.append('(' + ' OR '.join(parts) + ')')
        elif allowed_property_numbers:
            return None  # Cannot apply RLS

    # Community filter
    if selected_community:
        comm_col = next((c for c in columns if c and c.lower() == 'community'), None)
        if not comm_col:
            comm_col = next((c for c in columns if c and 'property' in c.lower() and 'name' in c.lower()), None)
        if comm_col:
            phs = ','.join(['%s'] * len(selected_community))
            clauses.append(f'TRIM("{comm_col}"::text) IN ({phs})')
            params.extend(selected_community)

    # Investor filter
    if selected_investor:
        inv_col = next((c for c in columns if c and c.lower() in ('equity_partner', 'investor')), None)
        if inv_col:
            phs = ','.join(['%s'] * len(selected_investor))
            clauses.append(f'TRIM("{inv_col}"::text) IN ({phs})')
            params.extend(selected_investor)

    # Regional manager filter
    if selected_regional_manager:
        rm_col = next((c for c in columns if c and 'regional' in c.lower() and 'manager' in c.lower()), None)
        if rm_col:
            phs = ','.join(['%s'] * len(selected_regional_manager))
            clauses.append(f'TRIM("{rm_col}"::text) IN ({phs})')
            params.extend(selected_regional_manager)

    # Exclude rows with null/empty property_name (matches exposure drill-through)
    prop_name_col = next((c for c in columns if c and 'property' in c.lower() and 'name' in c.lower()), None)
    prop_name_filter = ''
    if prop_name_col:
        prop_name_filter = f'"{prop_name_col}" IS NOT NULL AND TRIM("{prop_name_col}"::text) <> \'\''

    where = ''
    all_clauses = list(clauses)
    if prop_name_filter:
        all_clauses.append(prop_name_filter)
    if all_clauses:
        where = ' WHERE ' + ' AND '.join(all_clauses)

    # Total units
    with connection.cursor() as cur:
        cur.execute(f"SELECT COUNT(*) FROM {_DRILL_VIEW}{where}", params)
        live_total = cur.fetchone()[0] or 0

    if not live_total:
        return None

    # Nonoccupiable units
    type_ident = f'"{type_col}"'
    nonocc_sql = (
        f"SELECT COUNT(*) FROM {_DRILL_VIEW} "
        f"WHERE {type_ident} IS NOT NULL "
        f"AND {type_ident}::text NOT IN ('NTV Leased', 'NTV Not Leased')"
    )
    if prop_name_filter:
        nonocc_sql += ' AND ' + prop_name_filter
    if clauses:
        nonocc_sql += ' AND ' + ' AND '.join(clauses)

    with connection.cursor() as cur:
        cur.execute(nonocc_sql, params)
        nonoccupiable = cur.fetchone()[0] or 0

    return round(((live_total - nonoccupiable) / live_total) * 100.0, 2)


def _parse_month_start(pm: str):
    if not pm:
        return None
    m = re.match(r'([A-Za-z]{3})[- ](\d{4})', pm.strip())
    if not m:
        return None
    mon_abbr, yr = m.groups()
    try:
        mon_num = datetime.strptime(mon_abbr, "%b").month
        return date(int(yr), mon_num, 1)
    except Exception:
        return None


def _add_months(d: date, months: int) -> date:
    y = d.year + (d.month - 1 + months) // 12
    m = (d.month - 1 + months) % 12 + 1
    return date(y, m, 1)

def _rls_hash(allowed_property_numbers, allowed_property_names) -> str:
    """Return a short MD5 digest of the RLS restriction.

    Keeps cache keys well under the 250-char memcached/Redis limit regardless
    of how many property numbers or names the user can access.
    Shared by DashboardService and DashboardPageService.
    """
    import hashlib
    raw = (
        ','.join(str(n) for n in (allowed_property_numbers or []))
        or ','.join(allowed_property_names or [])
        or 'all'
    )
    return hashlib.md5(raw.encode()).hexdigest()


class DashboardService:
    """Service object that encapsulates dashboard-related queries and computations.

    Instantiate with a params-like dict (request.GET) and then call `get_context()`
    to receive the final context dict for rendering.
    """

    def __init__(self, params, allowed_property_numbers=None, allowed_property_names=None, active_property_codes=None):
        self.params = params or {}
        if allowed_property_numbers is not None:
            self.allowed_property_numbers = sorted({int(p) for p in allowed_property_numbers if p is not None})
        else:
            self.allowed_property_numbers = None
        if allowed_property_names is not None:
            self.allowed_property_names = sorted({str(p).strip() for p in allowed_property_names if p})
        else:
            self.allowed_property_names = None
        # Canonical active-property codes from the shared utility.
        # When set, these are used to further restrict querysets.
        self.active_property_codes = sorted(active_property_codes) if active_property_codes is not None else None

    @staticmethod
    def infer_period_from_legacy(legacy_period):
        if not legacy_period:
            return None, None
        if re.match(r'^\d{4}$', legacy_period):
            return 'year', legacy_period
        elif re.match(r'^[A-Za-z]{3}-\d{4}$', legacy_period) or re.match(r'^[A-Za-z]{3} \d{4}$', legacy_period):
            return 'month', legacy_period
        elif re.match(r'^Q\d[-_]?\d{4}$', legacy_period, re.I):
            return 'quarter', legacy_period
        return None, None

    def build_periods(self):
        """Return structured periods dict used by the UI: {year: {months: [...], quarters: {...}}}

        This encapsulates the DB query that extracts distinct year/month pairs.
        Result is cached in Django's cache backend for 1 hour (periods change only
        when new data is loaded, at most once per day).
        """
        # Build a cache key scoped to the property-access restriction.
        # Hash the property list so the key stays under 250 chars regardless
        # of how many properties the user can access.
        cache_key = f'dashboard_periods_v1_{self._rls_hash()}'
        cached = cache.get(cache_key)
        if cached is not None:
            return cached

        periods = {}
        base_qs = OlympusLeaseTrendAnalysis.objects.all()
        base_qs = self._filter_queryset(base_qs)
        year_month_qs = (
            base_qs
            .filter(snapshotdate__isnull=False)
            .annotate(
                year=ExtractYear('snapshotdate', output_field=IntegerField()),
                month=ExtractMonth('snapshotdate', output_field=IntegerField()),
            )
            .values('year', 'month')
            .distinct()
        )
        for ym in year_month_qs:
            y = ym.get('year')
            m = ym.get('month')
            if y is None or m is None:
                continue
            year = str(y)
            month_name = datetime.strptime(f"{m:02d}", "%m").strftime("%b")
            periods.setdefault(year, {"months": set(), "quarters": {}})
            periods[year]["months"].add(month_name)
            q = (m - 1) // 3 + 1
            periods[year]["quarters"].setdefault(f"Q{q}", set()).add(month_name)

        # Sort years descending, months/quarters ascending
        sorted_periods = {}
        for year in sorted(periods.keys(), reverse=True):
            sorted_periods[year] = {
                "months": sorted(periods[year]["months"], key=lambda m: datetime.strptime(m, "%b")),
                "quarters": {q: sorted(periods[year]["quarters"][q], key=lambda m: datetime.strptime(m, "%b")) for q in sorted(periods[year]["quarters"].keys())}
            }

        cache.set(cache_key, sorted_periods, timeout=3600)  # 1 hour
        return sorted_periods

    def _filter_queryset(self, queryset, number_field='property_number', name_field='property_name'):
        """Restrict a queryset to accessible properties.

        When ``active_property_codes`` is set (from the shared property utility),
        it takes precedence over raw RLS filters because it already incorporates
        sold-property exclusion, recap mapping, and acquisition-date gating.
        """
        if self.active_property_codes is not None:
            if not self.active_property_codes:
                return queryset.none()
            return queryset.filter(**{f"{number_field}__in": self.active_property_codes})
        if self.allowed_property_numbers is not None:
            if not self.allowed_property_numbers:
                return queryset.none()
            return queryset.filter(**{f"{number_field}__in": self.allowed_property_numbers})
        if self.allowed_property_names is not None and name_field:
            if not self.allowed_property_names:
                return queryset.none()
            return queryset.filter(**{f"{name_field}__in": self.allowed_property_names})
        return queryset

    def _rls_hash(self) -> str:
        return _rls_hash(self.allowed_property_numbers, self.allowed_property_names)

    def _get_previous_month_period(self, sorted_periods):
        """Calculate the previous month's period string from available data.
        
        Returns the previous month relative to the current date if it exists in the data,
        otherwise returns the most recent month available in the data.
        This ensures we show complete data rather than incomplete current month data.
        
        Returns: tuple of (period_string, period_mode) e.g. ("Oct-2025", "month")
        """
        if not sorted_periods:
            return None, None
            
        # Get current date
        today = datetime.now()
        current_year = today.year
        current_month = today.month
        
        # Calculate previous month
        if current_month == 1:
            prev_month = 12
            prev_year = current_year - 1
        else:
            prev_month = current_month - 1
            prev_year = current_year
        
        prev_month_name = datetime.strptime(f"{prev_month:02d}", "%m").strftime("%b")
        prev_year_str = str(prev_year)
        
        # Check if previous month exists in our data
        if prev_year_str in sorted_periods:
            if prev_month_name in sorted_periods[prev_year_str]["months"]:
                return f"{prev_month_name}-{prev_year_str}", "month"
        
        # If previous month doesn't exist, fall back to the latest available month
        latest_year = next(iter(sorted(sorted_periods.keys(), reverse=True)))
        latest_quarter = next(iter(sorted(sorted_periods[latest_year]['quarters'].keys(), reverse=True)))
        latest_month = sorted(sorted_periods[latest_year]['quarters'][latest_quarter], key=lambda m: datetime.strptime(m, "%b"))[-1]
        
        return f"{latest_month}-{latest_year}", "month"

    def _to_date_generic(self, dv):
        """Normalize various snapshotdate formats to a date object or None."""
        if dv is None:
            return None
        if isinstance(dv, date):
            return dv
        try:
            return datetime.strptime(str(dv), '%Y-%m-%d').date()
        except Exception:
            pass
        m = str(dv)
        if '-' in m:
            parts = m.split('-')
            if len(parts) == 2 and len(parts[1]) == 4:
                mn = parts[0]
                try:
                    month_num = list(calendar.month_abbr).index(mn)
                    return date(int(parts[1]), month_num, 1)
                except Exception:
                    pass
        try:
            return datetime.fromisoformat(str(dv)).date()
        except Exception:
            return None

    def _pick_last_day_from_qs(self, filtered_qs):
        """Return a queryset limited to rows matching the latest snapshotdate in filtered_qs."""
        if not filtered_qs.exists():
            return filtered_qs.none()
        max_date = filtered_qs.aggregate(max_date=Max('snapshotdate'))['max_date']
        return filtered_qs.filter(snapshotdate=max_date) if max_date else filtered_qs.none()
    
    def _pick_latest_per_property_from_qs(self, filtered_qs):
        """
        Return a queryset with the latest snapshot per property from filtered_qs.
        This is useful when multiple periods are selected - we want to show each property's
        most recent data across all selected periods.
        """
        if not filtered_qs.exists():
            return filtered_qs.none()
        
        # Get property numbers and their latest dates
        from django.db.models import Max
        latest_by_property = filtered_qs.values('property_number').annotate(
            latest_date=Max('snapshotdate')
        )
        
        # Build a list of (property_number, latest_date) tuples
        property_date_pairs = [
            (item['property_number'], item['latest_date']) 
            for item in latest_by_property
        ]
        
        # Build Q filter to match these exact combinations
        q_filter = Q()
        for prop_num, latest_date in property_date_pairs:
            q_filter |= Q(property_number=prop_num, snapshotdate=latest_date)
        
        # Return filtered queryset with latest snapshot per property
        return filtered_qs.filter(q_filter)

    def warm_full_dataset_cache(self, filter_kwargs=None, cache_key='lease_trend_full_data', timeout=60*60):
        """Load the full dataset (or filtered) into cache (background safe)."""
        def _job():
            try:
                qs_full = OlympusLeaseTrendAnalysis.objects.all()
                if filter_kwargs:
                    qs_full = qs_full.filter(**filter_kwargs)
                fields = [
                    'property_number',
                    'property_name',
                    'snapshotdate',
                    'total_units',
                    'occupied_units',
                    'percentage_occupacy',
                    'total_move_ins',
                    'total_move_outs',
                    'applications',
                    'avg_amount_per_sqft',
                    'effective_rent',
                    'market_rent',
                    'investor',
                    'regional_area_manager',
                    'regional_director',
                    'vacant_units_without_down_admin',
                ]
                data = list(qs_full.values(*fields))
                cache.set(cache_key, data, timeout=timeout)
            except Exception:
                import traceback; traceback.print_exc()
            finally:
                # Close the thread's DB connection on exit (per Muhammad's
                # idle-connection report 2026-05-19). Background threads
                # get their own connection from Django's pool; without an
                # explicit close it sits idle until the worker restarts.
                try:
                    from django.db import connections as _conns
                    _conns.close_all()
                except Exception:
                    pass
        threading.Thread(target=_job, daemon=True).start()


    def get_context(self):
        # periods
        sorted_periods = self.build_periods()

        # read params
        period_mode = self.params.get('period_mode') or ''
        # Support multiple years via getlist (handle both QueryDict and dict)
        if hasattr(self.params, 'getlist'):
            period_years = self.params.getlist('period_year')
        else:
            py = self.params.get('period_year')
            period_years = [py] if py else []
        period_year = period_years[0] if period_years else ''
        
        # Support multiple quarters via getlist
        if hasattr(self.params, 'getlist'):
            period_quarters = self.params.getlist('period_quarter')
        else:
            pq = self.params.get('period_quarter')
            period_quarters = [pq] if pq else []
        period_quarter = period_quarters[0] if period_quarters else ''
        
        period_month = self.params.get('period_month') or ''
        legacy_period = self.params.get('period')
        if not period_mode and legacy_period:
            mode, val = self.infer_period_from_legacy(legacy_period)
            if mode == 'year':
                period_mode, period_year = 'year', val
                period_years = [val]
            elif mode == 'month':
                period_mode, period_month = 'month', val
            elif mode == 'quarter':
                period_mode, period_quarter = 'quarter', val

        if not period_mode:
            period_mode = 'month'

        selected_period = self.params.get('period')
        # If the user explicitly requested 'all' years, present a friendly label
        if period_mode == 'year' and str(period_year).lower() == 'all':
            selected_period = 'All time'
        if not (period_year or period_quarter or period_month or selected_period) and sorted_periods:
            # Use previous month by default (since current month data may be incomplete)
            default_period, default_mode = self._get_previous_month_period(sorted_periods)
            if default_period:
                selected_period = default_period
                period_mode = default_mode
                period_month = selected_period

        # Build base queryset and apply simple filters from params
        qs = OlympusLeaseTrendAnalysis.objects.all()
        qs = self._filter_queryset(qs)
        # When active_property_codes is set, sold-property exclusion and Livcor
        # filtering are already applied by the shared property_utils utility.
        # Otherwise we rely on snapshot data as the source of truth.
        income_subquery = (OlympusLeaseKpisTrendMonthly.objects
            .filter(property_number=OuterRef('property_number'), enddateofmonth__lte=OuterRef('snapshotdate'))
            .order_by('-enddateofmonth')
            .values('total_rental_income')[:1])
        qs = qs.annotate(total_rental_income=Subquery(income_subquery))
        # Support multi-select: params may contain arrays or single strings
        selected_investor = self.params.getlist('investor') if hasattr(self.params, 'getlist') else (
            self.params.get('investor', []) if isinstance(self.params.get('investor', ''), list) else 
            [self.params.get('investor', '')] if self.params.get('investor', '') else []
        )
        selected_regional_manager = self.params.getlist('regional_manager') if hasattr(self.params, 'getlist') else (
            self.params.get('regional_manager', []) if isinstance(self.params.get('regional_manager', ''), list) else 
            [self.params.get('regional_manager', '')] if self.params.get('regional_manager', '') else []
        )
        selected_community = self.params.getlist('community') if hasattr(self.params, 'getlist') else (
            self.params.get('community', []) if isinstance(self.params.get('community', ''), list) else 
            [self.params.get('community', '')] if self.params.get('community', '') else []
        )
        
        # Filter out empty strings
        selected_investor = [i for i in selected_investor if i]
        selected_regional_manager = [rm for rm in selected_regional_manager if rm]
        selected_community = [c for c in selected_community if c]
        
        # Apply filters using __in lookup for arrays
        if selected_investor:
            qs = qs.filter(investor__in=selected_investor)
        if selected_regional_manager:
            qs = qs.filter(regional_area_manager__in=selected_regional_manager)
        if selected_community:
            qs = qs.filter(property_name__in=selected_community)

        # Business rule: exclude BLACKSTONE/LIVCOR data for periods after June 2025.
        # This investor's data should only be used for periods up to and including June 2025.
        def _period_after_jun_2025(mode, year, month, quarter):
            try:
                if mode == 'month' and month:
                    # month is like 'Oct-2025' or 'Oct 2025'
                    import re
                    m = re.match(r'([A-Za-z]{3})[- ](\d{4})', month)
                    if m:
                        mon_abbr, yr = m.groups()
                        mon_num = list(__import__('calendar').month_abbr).index(mon_abbr)
                        yr = int(yr)
                        return (yr > 2025) or (yr == 2025 and mon_num > 6)
                if mode == 'quarter' and quarter:
                    # quarter like 'Q3-2025' or 'Q3-2025'
                    import re
                    mm = re.search(r'Q(\d)', quarter, re.I)
                    yy = re.search(r'(\d{4})', quarter)
                    if mm and yy:
                        qnum = int(mm.group(1))
                        yr = int(yy.group(1))
                        # Q3 begins in July
                        return (yr > 2025) or (yr == 2025 and qnum >= 3)
                if mode == 'year' and year and str(year).isdigit():
                    y = int(year)
                    return y > 2025
            except Exception:
                return False
            return False

        exclude_blackstone = _period_after_jun_2025(period_mode, period_year, period_month, period_quarter)
        # Apply exclusion when period is after Jun-2025 and the user did not
        # explicitly select BLACKSTONE/LIVCOR or Livcor. If the user selected other
        # investors but not these, still exclude their rows.
        try:
            sel_up = [s.upper() for s in selected_investor] if selected_investor else []
        except Exception:
            sel_up = []
        livcor_selected = any(x in sel_up for x in ['BLACKSTONE/LIVCOR', 'LIVCOR'])
        if exclude_blackstone and not livcor_selected:
            qs = qs.exclude(investor__iexact='BLACKSTONE/LIVCOR').exclude(investor__iexact='Livcor')

        # Determine the initial latest-month selection: prefer explicit period params, otherwise previous month
        if not (period_year or period_quarter or period_month or selected_period) and sorted_periods:
            # Use previous month by default (since current month data may be incomplete)
            default_period, default_mode = self._get_previous_month_period(sorted_periods)
            if default_period:
                selected_period = default_period
                period_mode = default_mode
                period_month = selected_period

        # Build a filtered queryset for the selected period (support multi-month selection)
        period_qs = qs
        if period_mode == 'month':
            # Support multi-month: getlist, fall back to single value
            period_months = []
            if hasattr(self.params, 'getlist'):
                period_months = self.params.getlist('period_month')
            if not period_months and period_month:
                period_months = [period_month]
            
            if period_months:
                # Build OR query across multiple selected months
                q_filter = Q()
                for pm in period_months:
                    mm = re.match(r'([A-Za-z]{3})[- ](\d{4})', pm)
                    if mm:
                        month_name, year = mm.groups()
                        month_num = datetime.strptime(month_name, "%b").strftime("%m")
                        q_filter |= Q(snapshotdate__startswith=f"{year}-{month_num}") | Q(snapshotdate__icontains=f"{month_name}-{year}")
                if q_filter:
                    period_qs = qs.filter(q_filter)
        elif period_mode == 'quarter':
            # Support multi-quarter: getlist, fall back to single value
            if len(period_quarters) == 0 and period_quarter:
                period_quarters = [period_quarter]
            
            if period_quarters:
                # Build OR query across multiple selected quarters
                q_filter = Q()
                for pq in period_quarters:
                    parts = re.split('[-_]', pq)
                    qpart = parts[0].upper()
                    year = parts[-1]
                    qnum = int(re.sub('[^0-9]','', qpart))
                    start_month = (qnum-1)*3 + 1
                    months_nums = [ f"{m:02d}" for m in range(start_month, start_month+3) ]
                    for mnum in months_nums:
                        q_filter |= Q(snapshotdate__startswith=f"{year}-{mnum}")
                if q_filter:
                    period_qs = qs.filter(q_filter)
        elif period_mode == 'year' and period_year:
            # Support 'all' sentinel to indicate all available years
            if str(period_year).lower() == 'all':
                period_qs = qs
            else:
                # Support multiple years
                if len(period_years) > 1:
                    q_filter = Q()
                    for year in period_years:
                        q_filter |= Q(snapshotdate__startswith=f"{year}-") | Q(snapshotdate__endswith=f"-{year}")
                    period_qs = qs.filter(q_filter)
                else:
                    year = period_year
                    period_qs = qs.filter(Q(snapshotdate__startswith=f"{year}-") | Q(snapshotdate__endswith=f"-{year}"))

        # Narrow to last-day snapshot within selected period for KPI cards (dedupe per property)
        has_multiple_periods = False
        if period_mode == 'month' and hasattr(self.params, 'getlist'):
            period_months_list = self.params.getlist('period_month')
            has_multiple_periods = len([m for m in period_months_list if m]) > 1
        elif period_mode == 'quarter' and len(period_quarters) > 1:
            has_multiple_periods = True
        elif period_mode == 'year' and len(period_years) > 1:
            has_multiple_periods = True

        # When multiple periods are selected, we want to show ALL data from all periods
        # not just the latest per property. This allows users to see data across time.
        # For each period, we pick the last day snapshot, then combine all of them.
        if has_multiple_periods:
            distinct_dates = period_qs.values_list('snapshotdate', flat=True).distinct().order_by('snapshotdate')

            from collections import defaultdict
            dates_by_month = defaultdict(list)
            for d in distinct_dates:
                if d:
                    dates_by_month[(d.year, d.month)].append(d)

            q_filter = Q()
            for dates in dates_by_month.values():
                latest_date = max(dates)
                q_filter |= Q(snapshotdate=latest_date)

            last_day_qs = period_qs.filter(q_filter) if q_filter else period_qs.none()
        else:
            last_day_qs = self._pick_last_day_from_qs(period_qs)

        if not last_day_qs.exists():
            # fallback: limit to latest 30 days in the fully filtered dataset
            today = datetime.now().date()
            thirty_days_ago = today - timedelta(days=30)
            last_day_qs = qs.filter(snapshotdate__gte=thirty_days_ago)

        # Compute KPI summary from last_day_qs (dedup per property using latest snapshot)
        total_properties = 0
        total_units = 0
        occupied_units = 0
        avg_occupancy = 0

        if last_day_qs.exists():
            agg = last_day_qs.aggregate(total_units_sum=Sum('total_units'), occupied_units_sum=Sum('occupied_units'))
            total_units = int(agg.get('total_units_sum') or 0)
            occupied_units = int(agg.get('occupied_units_sum') or 0)
            total_properties = last_day_qs.values('property_number', 'property_name').distinct().count()
            if total_units:
                avg_occupancy = round((occupied_units / total_units) * 100.0, 2)
            else:
                avg_occupancy = 0.0

        kpi = {
            'total_properties': total_properties,
            'total_units': total_units,
            'occupied_units': occupied_units,
            'avg_occupancy': f"{avg_occupancy:.1f}%",
            # legacy template key expected by _kpi_cards.html
            'occupancy': f"{avg_occupancy:.1f}%",
            'occupancy_raw': round(avg_occupancy, 1),
        }

        # ── Override occupancy with live unit-level calculation ──────────────
        # Match the exposure drill-through methodology: query the unit-level
        # materialized view and count nonoccupiable units (status NOT IN
        # ('NTV Leased', 'NTV Not Leased')).
        # Note: This produces a slightly different number than Portfolio Overview
        # (which uses per-property AVG) because it weights by unit count.
        try:
            live_occ = _compute_live_occupancy(
                selected_community=selected_community,
                selected_investor=selected_investor,
                selected_regional_manager=selected_regional_manager,
                allowed_property_numbers=self.allowed_property_numbers,
                allowed_property_names=self.allowed_property_names,
            )
            if live_occ is not None:
                kpi['avg_occupancy'] = f"{live_occ:.1f}%"
                kpi['occupancy'] = f"{live_occ:.1f}%"
                kpi['occupancy_raw'] = round(live_occ, 1)
        except Exception as exc:
            print('Live occupancy override failed, using snapshot value:', exc)

        # Capture the snapshot date used for KPI (latest snapshot within the selected period)
        kpi_snapshot_date = None
        try:
            if last_day_qs.exists():
                kpi_snapshot_date = last_day_qs.aggregate(max_date=Max('snapshotdate'))['max_date']
        except Exception:
            kpi_snapshot_date = None

        # Table: prepare a small paginated property list from last_day_qs (10 per page)
        # Include additional metric fields so the client table can display
        # latest snapshot, occupancy%, rents, moves and application counts.
        
        # When multiple months are selected, show aggregated monthly data instead of snapshots
        if period_mode == 'month' and has_multiple_periods:
            # Build aggregated monthly data from period_qs (all days in selected months)
            # Note: Avg, Max, Sum, Q, F already imported at module level (line 9)
            import calendar as month_calendar
            
            # Group by property and month, then aggregate
            prop_values_raw = (period_qs
                .annotate(year=ExtractYear('snapshotdate'), month=ExtractMonth('snapshotdate'))
                .values('property_number', 'property_name', 'investor', 'regional_area_manager',
                       'business_manager', 'regional_director', 'asst_manager', 'year', 'month')
                .annotate(
                    total_units=Max('total_units'),  # Units typically constant per property
                    occupied_units=Avg('occupied_units'),  # Average occupancy across the month
                    percentage_occupacy=Avg('percentage_occupacy'),  # Average occupancy %
                    effective_rent=Avg('effective_rent'),  # Average effective rent
                    market_rent=Avg('market_rent'),  # Average market rent
                    total_move_ins=Sum('total_move_ins'),  # Sum of move-ins across all days
                    total_move_outs=Sum('total_move_outs'),  # Sum of move-outs across all days
                    applications=Sum('applications'),  # Sum of applications
                    avg_amount_per_sqft=Avg('avg_amount_per_sqft'),  # Average $/sqft
                    snapshotdate=Max('snapshotdate')  # Last snapshot date in the month for reference
                )
                .order_by('property_number', '-year', '-month'))
            
            # Convert to list and format the data
            prop_values = []
            for row in prop_values_raw:
                # Create a period label like "Jan-2025"
                month_name = month_calendar.month_abbr[row['month']]
                period_label = f"{month_name}-{row['year']}"
                
                # Round numeric values for display
                prop_values.append({
                    'property_number': row['property_number'],
                    'property_name': row['property_name'],
                    'investor': row['investor'],
                    'regional_area_manager': row['regional_area_manager'],
                    'business_manager': row.get('business_manager'),
                    'regional_director': row['regional_director'],
                    'regional_vp': row.get('regional_vp') or row.get('regional_director'),
                    'asst_manager': row['asst_manager'],
                    'total_units': int(row['total_units'] or 0),
                    'occupied_units': round(row['occupied_units'] or 0, 1),  # Show avg as decimal
                    'percentage_occupacy': round(row['percentage_occupacy'] or 0, 2),
                    'effective_rent': round(row['effective_rent'] or 0, 2),
                    'market_rent': round(row['market_rent'] or 0, 2),
                    'total_move_ins': int(row['total_move_ins'] or 0),
                    'total_move_outs': int(row['total_move_outs'] or 0),
                    'applications': int(row['applications'] or 0),
                    'avg_amount_per_sqft': round(row['avg_amount_per_sqft'] or 0, 2),
                    'snapshotdate': row['snapshotdate'],  # Reference date
                    'period_label': period_label,  # Add period label for display
                    'total_rental_income': None
                })
        else:
            # Single period or non-month mode: use snapshot data as before
            prop_values = last_day_qs.values(
                'property_number', 'property_name', 'total_units', 'investor', 'regional_area_manager',
                'business_manager', 'regional_director', 'asst_manager', 'occupied_units',
                'snapshotdate', 'percentage_occupacy', 'effective_rent', 'market_rent',
                'total_move_ins', 'total_move_outs', 'applications', 'avg_amount_per_sqft', 'total_rental_income'
            ).distinct()
            prop_values = list(prop_values)
        
        # Use in-memory paginator so view can render `properties` as page object
        paginator = Paginator(prop_values, 10)
        page = int(self.params.get('page', 1)) if str(self.params.get('page','1')).isdigit() else 1
        properties_page = paginator.get_page(page)

        # Build a full (non-paginated) properties list used by modals (contains dicts
        # with property_name and total_units). Using prop_values ensures this list
        # reflects the same latest-per-property rows used for the table/pagination.
        try:
            prop_list = list(prop_values)
            # --- Aggregate per-property move-out totals from moveout reasons table ---
            try:
                from dashboard.models import OlympusLeaseMoveoutReasonsTrendMonthly
                # use top-level Sum import (avoid local import which makes Sum a local name)
                # Determine selected year/months from the selected period so we query the same buckets
                sel_period = selected_period or (period_month or period_quarter or period_year)
                sel_mode = period_mode
                mo_qs = OlympusLeaseMoveoutReasonsTrendMonthly.objects.all()
                mo_qs = self._filter_queryset(mo_qs)
                # Apply same filters as for properties
                if selected_investor:
                    mo_qs = mo_qs.filter(investor__in=selected_investor)
                if selected_regional_manager:
                    mo_qs = mo_qs.filter(regional_area_manager__in=selected_regional_manager)
                if selected_community:
                    mo_qs = mo_qs.filter(property_name__in=selected_community)

                # Narrow by selected period: if month(s) available, filter by those month numbers and year
                def _period_to_year_months(mode, month_val, quarter_val, year_val):
                    import calendar as _cal
                    if mode == 'month' and month_val:
                        import re
                        m = re.match(r'([A-Za-z]{3})[- ](\d{4})', month_val)
                        if m:
                            mon_abbr, yy = m.groups()
                            mn = list(_cal.month_abbr).index(mon_abbr)
                            return int(yy), [mn]
                    if mode == 'quarter' and quarter_val:
                        import re
                        qm = re.search(r'Q(\d)', quarter_val, re.I)
                        yy = re.search(r'(\d{4})', quarter_val)
                        if qm and yy:
                            qnum = int(qm.group(1))
                            y = int(yy.group(1))
                            start = (qnum-1)*3 + 1
                            months = [m for m in range(start, start+3)]
                            return y, months
                    if mode == 'year' and year_val and str(year_val).isdigit():
                        return int(year_val), list(range(1,13))
                    return None, None

                year_for_mo, months_for_mo = _period_to_year_months(sel_mode, period_month, period_quarter, period_year)
                if year_for_mo and months_for_mo:
                    mo_qs = mo_qs.filter(enddateofmonth__year=year_for_mo, enddateofmonth__month__in=months_for_mo)

                # Aggregate per property
                mo_agg = mo_qs.values('property_number').annotate(total_move_outs_sum=Sum('move_out_count'))
                mo_map = {r['property_number']: int(r['total_move_outs_sum'] or 0) for r in mo_agg}
            except Exception:
                mo_map = {}

            # Build market_rent fallback map from unit-level drill-through view
            market_rent_map = {}
            try:
                from dashboard.models import TotalUnitOccupancyDrillThrough
                mr_agg = (
                    TotalUnitOccupancyDrillThrough.objects
                    .filter(market_rent__isnull=False)
                    .values('property_name')
                    .annotate(avg_market_rent=Avg(Cast('market_rent', FloatField())))
                )
                market_rent_map = {
                    r['property_name']: round(float(r['avg_market_rent']))
                    for r in mr_agg if r['avg_market_rent'] is not None and r['property_name']
                }
            except Exception:
                market_rent_map = {}

            # Fetch delinquency data for the selected period
            delinq_map = {}
            exposure_map = {}
            kpi_delinquency = None
            kpi_exposure = None
            try:
                kpi_qs = OlympusLeaseKpisTrendMonthly.objects.all()
                kpi_qs = self._filter_queryset(kpi_qs)

                # Apply filter-pane selections to monthly KPI source
                if selected_investor:
                    kpi_qs = kpi_qs.filter(investor__in=selected_investor)
                if selected_regional_manager:
                    kpi_qs = kpi_qs.filter(regional_area_manager__in=selected_regional_manager)
                if selected_community:
                    kpi_qs = kpi_qs.filter(property_name__in=selected_community)

                # Determine targeted KPI months based on the active period selection
                month_targets = set()
                if period_mode == 'month':
                    selected_months = []
                    if hasattr(self.params, 'getlist'):
                        selected_months = self.params.getlist('period_month')
                    if not selected_months and period_month:
                        selected_months = [period_month]
                    for pm in selected_months:
                        mm = re.match(r'([A-Za-z]{3})[- ](\d{4})', pm)
                        if mm:
                            mon_abbr, yr = mm.groups()
                            try:
                                mon_num = list(calendar.month_abbr).index(mon_abbr)
                                year_num = int(yr)
                                last_day = calendar.monthrange(year_num, mon_num)[1]
                                month_targets.add(date(year_num, mon_num, last_day))
                            except (ValueError, IndexError):
                                continue
                elif period_mode == 'quarter':
                    selected_quarters_local = list(period_quarters) if period_quarters else []
                    if not selected_quarters_local and period_quarter:
                        selected_quarters_local = [period_quarter]
                    for pq in selected_quarters_local:
                        match_q = re.search(r'Q(\d)', pq, re.I)
                        parts = re.split('[-_]', pq)
                        year_part = parts[-1] if parts else ''
                        if not match_q:
                            continue
                        try:
                            quarter_num = int(match_q.group(1))
                            year_num = int(re.sub('[^0-9]', '', year_part))
                        except (TypeError, ValueError):
                            continue
                        start_month = (quarter_num - 1) * 3 + 1
                        for offset in range(3):
                            mon_num = start_month + offset
                            if 1 <= mon_num <= 12:
                                last_day = calendar.monthrange(year_num, mon_num)[1]
                                month_targets.add(date(year_num, mon_num, last_day))
                elif period_mode == 'year':
                    selected_years_local = list(period_years) if period_years else []
                    if not selected_years_local and period_year:
                        selected_years_local = [period_year]
                    year_filter = [int(y) for y in selected_years_local if str(y).isdigit()]
                    if year_filter:
                        kpi_qs = kpi_qs.filter(enddateofmonth__year__in=year_filter)
                    elif period_year and str(period_year).isdigit():
                        kpi_qs = kpi_qs.filter(enddateofmonth__year=int(period_year))

                if month_targets:
                    kpi_qs = kpi_qs.filter(enddateofmonth__in=list(month_targets))

                kpi_qs = kpi_qs.order_by('-enddateofmonth')

                # Aggregate delinquency and exposure per property
                # Only use delinquency from rows with income data (incomplete months
                # like the current month have NULL/0 income and garbage delinquency).
                kpi_agg = kpi_qs.values('property_number', 'delinquency', 'exposure', 'total_rental_income')
                _period_has_income = False
                for r in kpi_agg:
                    prop_num = r['property_number']
                    if r.get('total_rental_income') and float(r['total_rental_income']) > 0:
                        _period_has_income = True
                    # Convert decimal values to percentages (multiply by 100)
                    # Filter out extreme outliers: valid range is 0–1 (0%–100%)
                    if r['delinquency'] is not None and 0 <= r['delinquency'] <= 1:
                        delinq_map[prop_num] = r['delinquency'] * 100
                    if r['exposure'] is not None and 0 <= r['exposure'] <= 1:
                        exposure_map[prop_num] = r['exposure'] * 100

                # If the period has no income data, the month is incomplete —
                # fall back to the most recent complete month for delinquency AND exposure.
                if not _period_has_income and (delinq_map or exposure_map):
                    delinq_map = {}
                    exposure_map = {}
                    fb_qs = OlympusLeaseKpisTrendMonthly.objects.filter(
                        total_rental_income__isnull=False,
                        total_rental_income__gt=0,
                    )
                    fb_qs = self._filter_queryset(fb_qs)
                    if selected_investor:
                        fb_qs = fb_qs.filter(investor__in=selected_investor)
                    if selected_regional_manager:
                        fb_qs = fb_qs.filter(regional_area_manager__in=selected_regional_manager)
                    if selected_community:
                        fb_qs = fb_qs.filter(property_name__in=selected_community)
                    fb_month = fb_qs.aggregate(_m=Max('enddateofmonth'))['_m']
                    if fb_month:
                        for r in fb_qs.filter(enddateofmonth=fb_month).values('property_number', 'delinquency', 'exposure'):
                            if r['delinquency'] is not None and 0 <= r['delinquency'] <= 1:
                                delinq_map[r['property_number']] = r['delinquency'] * 100
                            if r['exposure'] is not None and 0 <= r['exposure'] <= 1:
                                exposure_map[r['property_number']] = r['exposure'] * 100
                        kpi['delinquency_fallback_month'] = fb_month.strftime('%b %Y')

                # Calculate average delinquency and exposure for KPI cards
                if delinq_map:
                    kpi_delinquency = sum(delinq_map.values()) / len(delinq_map)
                if exposure_map:
                    kpi_exposure = sum(exposure_map.values()) / len(exposure_map)
            except Exception as e:
                import traceback
                print(f"❌ ERROR fetching delinquency: {e}")
                traceback.print_exc()
                delinq_map = {}
                exposure_map = {}
                kpi_delinquency = None
                kpi_exposure = None
            
            # Add delinquency and exposure to KPI dict
            if kpi_delinquency is not None:
                kpi['delinquency'] = kpi_delinquency
            if kpi_exposure is not None:
                kpi['exposure'] = kpi_exposure
            
            # Include additional fields so modals and client-side JSON have
            # investor / manager / director / business manager / occupied_units and metric columns
            def _round_currency(value):
                try:
                    if value in (None, ''):
                        return None
                    return round(float(value))
                except (TypeError, ValueError):
                    return None

            properties_full = sorted([
                {
                    'property_number': r.get('property_number'),
                    'property_name': r.get('property_name'),
                    'total_units': int(r.get('total_units') or 0),
                    'occupied_units': int(r.get('occupied_units') or 0),
                    'investor': r.get('investor') or '',
                    'regional_area_manager': r.get('regional_area_manager') or '',
                    'regional_director': r.get('regional_director') or '',
                    'regional_vp': (r.get('regional_vp') or r.get('regional_director') or r.get('senior_regional') or ''),
                    'business_manager': r.get('business_manager') or '',
                    'asst_manager': r.get('asst_manager') or '',
                    # metrics that may be present on summary rows or raw rows
                    'latest_snapshot_date': r.get('snapshotdate') or r.get('latest_snapshot_date') or None,
                    'period_label': r.get('period_label'),
                    'occupancy_pct': (r.get('occupancy_pct') if r.get('occupancy_pct') is not None else r.get('percentage_occupacy')),
                    'effective_rent': _round_currency(r.get('effective_rent')),
                    'market_rent': _round_currency(r.get('market_rent')) or market_rent_map.get(r.get('property_name')),
                    'total_move_ins': r.get('total_move_ins') or 0,
                    # prefer aggregated move-out totals from the moveout reasons table when available
                    'total_move_outs': (mo_map.get(r.get('property_number')) if mo_map.get(r.get('property_number')) is not None else (r.get('total_move_outs') or 0)),
                    'applications': r.get('applications') or 0,
                    'avg_amount_per_sqft': r.get('avg_amount_per_sqft'),
                    'total_rental_income': r.get('total_rental_income'),
                    # Add delinquency and exposure data for the selected period (already in percentage form)
                    'delinquency': delinq_map.get(r.get('property_number')),
                    'exposure': exposure_map.get(r.get('property_number'))
                } for r in prop_list
            ], key=lambda x: (x['property_name'] or '').lower())
        except Exception:
            properties_full = []            

        # --- Time series charts: chartRent and chartOccRev ---
        # Prepare rows for the selected period (period_qs already filtered to the period)
        
        chart_qs = qs

        if period_mode == 'month':
            period_months = []
            if hasattr(self.params, 'getlist'):
                period_months = [m for m in self.params.getlist('period_month') if m]
            if not period_months and period_month:
                period_months = [period_month]

            parsed_months = [d for d in (_parse_month_start(m) for m in period_months) if d]
            end_month = max(parsed_months) if parsed_months else _parse_month_start(period_month)

            if end_month is None:
                max_sd = qs.aggregate(max_date=Max('snapshotdate'))['max_date']
                end_month = date(max_sd.year, max_sd.month, 1) if max_sd else date.today().replace(day=1)

            start_month = _add_months(end_month, -11)
            next_month = _add_months(end_month, 1)

            chart_qs = qs.filter(
                snapshotdate__gte=start_month,
                snapshotdate__lt=next_month
            )
        else:
            chart_qs = period_qs

        rows = list(
            chart_qs
            .order_by('snapshotdate', 'property_number')
            .values(
                'property_number', 'property_name', 'snapshotdate',
                'effective_rent', 'market_rent', 'occupied_units',
                'percentage_occupacy', 'total_units', 'total_rental_income'
            )
        )

        # Helper: build bucket key depending on mode
        buckets = {}  # bucket_key -> { prop_key -> (snap_date, row) }
        # Pre-create 12 monthly buckets for month mode (ensures labels always render)
        if period_mode == 'month':
            buckets = { _add_months(start_month, i): {} for i in range(12) }

        # Determine if we should use weekly bucketing: only when exactly ONE month is selected
        selected_months_count = 0
        if period_mode == 'month':
            if hasattr(self.params, 'getlist'):
                selected_months_list = self.params.getlist('period_month')
                selected_months_count = len([m for m in selected_months_list if m])
            if selected_months_count == 0 and period_month:
                selected_months_count = 1

        #use_weekly_bucketing = (period_mode == 'month' and selected_months_count == 1)
        use_weekly_bucketing = False

        if use_weekly_bucketing:
            # Bucket by week within the selected month: Week 1 = days 1-7, Week 2 = 8-14, etc.
            # Parse selected month/year
            mm = re.match(r'([A-Za-z]{3})[- ](\d{4})', period_month or '')
            if mm:
                month_name_sel, year_sel = mm.groups()
                try:
                    month_num_sel = datetime.strptime(month_name_sel, "%b").month
                    year_num_sel = int(year_sel)
                except Exception:
                    month_num_sel = None
                    year_num_sel = None
            else:
                month_num_sel = None
                year_num_sel = None

            # compute number of weeks in month (7-day buckets starting at day 1)
            if month_num_sel and year_num_sel:
                _, days_in_month = calendar.monthrange(year_num_sel, month_num_sel)
                num_weeks = (days_in_month + 6) // 7
            else:
                num_weeks = 5

            # Do NOT pre-initialize buckets - only create them when we have actual data
            # This ensures we only show week groups that have data available
            
            for r in rows:
                sd = self._to_date_generic(r.get('snapshotdate'))
                if not sd:
                    continue
                # skip rows outside selected month/year
                if month_num_sel and year_num_sel:
                    if sd.year != year_num_sel or sd.month != month_num_sel:
                        continue
                day = sd.day
                bucket_idx = (day - 1) // 7
                if bucket_idx >= num_weeks:
                    bucket_idx = num_weeks - 1
                prop = r.get('property_number') or r.get('property_name')
                prop_key = str(prop)
                bucket = buckets.setdefault(bucket_idx, {})
                cur = bucket.get(prop_key)
                if cur is None or sd > cur[0]:
                    bucket[prop_key] = (sd, r)

        else:
            # quarter or year -> group by month normally, but if user requested ALL years
            # and we're in year mode, group by year (one bucket per year)
            group_by_year = (period_mode == 'year' and str(period_year).lower() == 'all')
            for r in rows:
                sd = self._to_date_generic(r.get('snapshotdate'))
                if not sd:
                    continue
                if group_by_year:
                    key = sd.year  # integer year as bucket key
                else:
                    key = date(sd.year, sd.month, 1)
                prop = r.get('property_number') or r.get('property_name')
                prop_key = str(prop)
                bucket = buckets.setdefault(key, {})
                cur = bucket.get(prop_key)
                if cur is None or sd > cur[0]:
                    bucket[prop_key] = (sd, r)

        # Aggregate per bucket into series
        labels = []
        eff_series = []
        mkt_series = []
        occ_series = []
        rev_series = []
        units_series = []  # Track total units per bucket for occupancy chart

        for key in sorted(buckets.keys()):
            bucket = buckets[key]
            if use_weekly_bucketing:
                # Prefer month range labels like 'Aug 1–7'
                try:
                    mname = month_name_sel
                    start_day = key * 7 + 1
                    end_day = min((key + 1) * 7, days_in_month)
                    labels.append(f"{mname} {start_day}–{end_day}")
                except Exception:
                    labels.append(f"Week {key+1}")
            else:
                # If we've used integer year keys, render as '2024'
                if isinstance(key, int):
                    labels.append(str(key))
                else:
                    labels.append(key.strftime('%b-%Y'))
            eff_vals = []
            mkt_vals = []
            occ_vals = []
            rev_sum = 0.0
            units_sum = 0  # Sum total units for this bucket
            for prop_key, (sd, row) in bucket.items():
                eff = row.get('effective_rent')
                mkt = row.get('market_rent')
                occ = row.get('percentage_occupacy')
                occ_n = None
                try:
                    if occ not in (None, '', 'None'):
                        occ_n = float(str(occ))
                except Exception:
                    occ_n = None
                if eff not in (None, ''):
                    try:
                        eff_vals.append(float(eff))
                    except Exception:
                        pass
                if mkt not in (None, ''):
                    try:
                        mkt_vals.append(float(mkt))
                    except Exception:
                        pass
                if occ_n is not None:
                    occ_vals.append(occ_n)
                # revenue estimate: prefer total_rental_income when available, otherwise fall back to effective_rent * occupied_units
                income_added = False
                try:
                    income_val = row.get('total_rental_income')
                    if income_val not in (None, '', 'None'):
                        rev_sum += float(income_val)
                        income_added = True
                except Exception:
                    income_added = False
                if not income_added:
                    try:
                        occ_units = float(row.get('occupied_units') or 0)
                        if eff not in (None, ''):
                            rev_sum += (float(eff) * occ_units)
                    except Exception:
                        pass
                # accumulate total units for this property
                try:
                    units_sum += int(row.get('total_units') or 0)
                except Exception:
                    pass

            eff_series.append(round(sum(eff_vals) / len(eff_vals), 2) if eff_vals else 0)
            mkt_series.append(round(sum(mkt_vals) / len(mkt_vals), 2) if mkt_vals else 0)
            # compute portfolio-weighted occupancy for the bucket using occupied_units/total_units
            try:
                total_units_bucket = sum(int(row.get('total_units') or 0) for (sd, row) in bucket.values())
                occupied_units_bucket = sum(int(row.get('occupied_units') or 0) for (sd, row) in bucket.values())
                if total_units_bucket:
                    occ_val = round((occupied_units_bucket / total_units_bucket) * 100.0, 2)
                else:
                    occ_val = 0
            except Exception:
                occ_val = round(sum(occ_vals) / len(occ_vals), 2) if occ_vals else 0
            occ_series.append(occ_val)
            rev_series.append(round(rev_sum / 1000.0, 2))  # k$
            units_series.append(units_sum)  # Total units for this time period

        chart_rent = {
            'labels': labels,
            'datasets': [
                {'label': 'Effective', 'data': eff_series, 'backgroundColor': '#0E555A', 'borderColor': '#0E555A'},
                {'label': 'Market', 'data': mkt_series, 'backgroundColor': '#C69A58', 'borderColor': '#C69A58'},
            ]
        }

        chart_occrev = {
            'labels': labels,
            'datasets': [
                {
                    'type': 'line',
                    'label': 'Occupancy %',
                    'yAxisID': 'yL',
                    'data': occ_series,
                    'borderColor': '#C69A58',
                    'backgroundColor': 'transparent',
                    'borderWidth': 2,
                    'tension': 0.3,
                    'pointRadius': 2,
                    'fill': False
                },
                {
                    'type': 'line',
                    'label': ' Revenue ($k)',
                    'yAxisID': 'yR',
                    'data': rev_series,
                    'borderColor': '#0E555A',
                    'backgroundColor': 'transparent',
                    'borderWidth': 2,
                    'tension': 0.3,
                    'pointRadius': 2,
                    'fill': False
                },
            ]
        }

        # Chart for modal total properties: count unique properties per bucket
        properties_count = [len(buckets[k]) for k in sorted(buckets.keys())]

        # Compute total units and average occupancy per bucket
        units_data = []
        occ_data = []
        for key in sorted(buckets.keys()):
            bucket = buckets[key]
            total_units_sum = 0
            occ_vals = []
            for prop_key, (sd, row) in bucket.items():
                try:
                    total_units_sum += int(row.get('total_units') or 0)
                except Exception:
                    try:
                        total_units_sum += int(float(row.get('total_units') or 0))
                    except Exception:
                        pass
                try:
                    occ_val = row.get('percentage_occupacy')
                    if occ_val not in (None, '', 'None'):
                        occ_vals.append(float(occ_val))
                except Exception:
                    pass
            units_data.append(total_units_sum)
            occ_data.append(round(sum(occ_vals) / len(occ_vals), 2) if occ_vals else 0)

        chart_properties = {
            'years': labels,
            'propertiesData': properties_count,
            'unitsData': units_data,
            'occupancyData': occ_data,
        }

        # Correlation chart: combine occupancy, rent, and units for pattern analysis
        chart_correlation = {
            'labels': labels,
            'datasets': [
                {
                    'type': 'line',
                    'label': 'Occupancy %',
                    'yAxisID': 'yOccupancy',
                    'data': occ_series,
                    'borderColor': '#0E555A',
                    'backgroundColor': 'rgba(14,85,90,0.1)',
                    'borderWidth': 2,
                    'tension': 0.3,
                    'fill': False,
                    'pointRadius': 4,
                    'pointHoverRadius': 6
                },
                {
                    'type': 'line',
                    'label': 'Avg Effective Rent',
                    'yAxisID': 'yRent',
                    'data': eff_series,
                    'borderColor': '#C69A58',
                    'backgroundColor': 'rgba(198,154,88,0.1)',
                    'borderWidth': 2,
                    'tension': 0.3,
                    'fill': False,
                    'pointRadius': 4,
                    'pointHoverRadius': 6
                },
                {
                    'type': 'line',
                    'label': 'Total Units',
                    'yAxisID': 'yUnits',
                    'data': units_series,
                    'borderColor': '#10B981',
                    'backgroundColor': 'rgba(16,185,129,0.1)',
                    'borderWidth': 2,
                    'tension': 0.3,
                    'fill': False,
                    'pointRadius': 4,
                    'pointHoverRadius': 6
                }
            ]
        }

        # Filters: build lists/maps used by UI
        distinct_base = OlympusLeaseTrendAnalysis.objects.all()
        distinct_base = self._filter_queryset(distinct_base)
        distinct_rows = list(distinct_base.values('investor','regional_area_manager','property_name').distinct())
        prop_set = set(); inv_set = set(); mgr_set = set()
        investor_properties = {}; investor_managers = {}; property_managers = {}
        for row in distinct_rows:
            inv = (row.get('investor') or '').strip()
            rm = (row.get('regional_area_manager') or '').strip()
            prop = (row.get('property_name') or '').strip()
            if prop: prop_set.add(prop)
            if inv: inv_set.add(inv)
            if rm: mgr_set.add(rm)
            if inv: investor_properties.setdefault(inv, set()).add(prop); investor_managers.setdefault(inv, set()).add(rm)
            if prop: property_managers.setdefault(prop, set()).add(rm)
        properties = sorted([p for p in prop_set if p])
        investors = sorted([i for i in inv_set if i])
        managers = sorted([m for m in mgr_set if m])
        investor_properties = {k: sorted([p for p in v if p]) for k, v in investor_properties.items()}
        investor_managers = {k: sorted([m for m in v if m]) for k, v in investor_managers.items()}
        property_managers = {k: sorted([m for m in v]) for k, v in property_managers.items()}

        # Start background cache warm if empty
        if cache.get('lease_trend_full_data') is None:
            self.warm_full_dataset_cache()

        # Create a comprehensive period label for display
        period_display_label = selected_period
        if period_mode == 'quarter' and len(period_quarters) > 1:
            # Show all selected quarters
            period_display_label = ', '.join(sorted(period_quarters, reverse=True))
        elif period_mode == 'year' and len(period_years) > 1:
            # Show all selected years
            period_display_label = ', '.join(sorted([str(y) for y in period_years], reverse=True))
        elif period_mode == 'month' and period_months:
            # For multiple months, show range or list
            if len(period_months) > 3:
                period_display_label = f"{len(period_months)} months selected"
            else:
                period_display_label = ', '.join(period_months)

        # Compose final context returned to view/template
        return {
            'periods': sorted_periods,
            'period_mode': period_mode,
            'period_year': period_year,
            'period_years': period_years,  # List of selected years for multi-year support
            'period_quarter': period_quarter,
            'period_quarters': period_quarters,  # List of selected quarters for multi-quarter support
            'period_month': period_month,
            'selected_period': selected_period,
            'period_display_label': period_display_label,  # Comprehensive label showing all selected periods
            'kpi': kpi,
            'properties_page': properties_page,
            'properties_list': properties_full,
            'investors': investors,
            'managers': managers,
            'investor_properties': investor_properties,
            'investor_managers': investor_managers,
            'property_managers': property_managers,
            'chart_rent': chart_rent,
            'chart_occrev': chart_occrev,
            'chart_properties': chart_properties,
            'chart_correlation': chart_correlation,
            'kpi_snapshot_date': kpi_snapshot_date,
        }


class DashboardPageService:
    """Page-focused service for `dashboard.html`.

    Behavior:
    - For period_mode='year' and period_year='all' uses SQL against
      `web_ai.lease_trend_summary` to fetch latest-per-property rows and KPIs.
    - For other period selections delegates to the existing DashboardService
      to preserve current behavior.
    """

    def __init__(self, params, allowed_property_numbers=None, allowed_property_names=None, active_property_codes=None):
        self.params = params or {}
        if allowed_property_numbers is not None:
            self.allowed_property_numbers = sorted({int(p) for p in allowed_property_numbers if p is not None})
        else:
            self.allowed_property_numbers = None
        if allowed_property_names is not None:
            self.allowed_property_names = sorted({str(p).strip() for p in allowed_property_names if p})
        else:
            self.allowed_property_names = None
        # Canonical active-property codes from the shared utility.
        # When set, these override the property_code filter in WHERE clauses
        # to ensure sold/acquired/recap properties are handled consistently.
        self.active_property_codes = sorted(active_property_codes) if active_property_codes is not None else None

    def _filter_queryset(self, queryset, number_field='property_number', name_field='property_name'):
        if self.allowed_property_numbers is not None:
            if not self.allowed_property_numbers:
                return queryset.none()
            return queryset.filter(**{f"{number_field}__in": self.allowed_property_numbers})
        if self.allowed_property_names is not None and name_field:
            if not self.allowed_property_names:
                return queryset.none()
            return queryset.filter(**{f"{name_field}__in": self.allowed_property_names})
        return queryset

    def _rls_hash(self) -> str:
        return _rls_hash(self.allowed_property_numbers, self.allowed_property_names)

    def _build_where(self):
        where = []
        params = []
        sel_inv = self.params.getlist('investor') if hasattr(self.params, 'getlist') else (
            self.params.get('investor', []) if isinstance(self.params.get('investor', ''), list) else
            [self.params.get('investor', '')] if self.params.get('investor', '') else []
        )
        sel_mgr = self.params.getlist('regional_manager') if hasattr(self.params, 'getlist') else (
            self.params.get('regional_manager', []) if isinstance(self.params.get('regional_manager', ''), list) else
            [self.params.get('regional_manager', '')] if self.params.get('regional_manager', '') else []
        )
        sel_comm = self.params.getlist('community') if hasattr(self.params, 'getlist') else (
            self.params.get('community', []) if isinstance(self.params.get('community', ''), list) else
            [self.params.get('community', '')] if self.params.get('community', '') else []
        )
        sel_inv = [i for i in sel_inv if i]
        sel_mgr = [m for m in sel_mgr if m]
        sel_comm = [c for c in sel_comm if c]

        if sel_inv:
            placeholders = ','.join(['%s'] * len(sel_inv))
            where.append(f'equity_partner IN ({placeholders})')
            params.extend(sel_inv)
        if sel_mgr:
            placeholders = ','.join(['%s'] * len(sel_mgr))
            where.append(f'regional_area_manager IN ({placeholders})')
            params.extend(sel_mgr)
        if sel_comm:
            placeholders = ','.join(['%s'] * len(sel_comm))
            where.append(f'community_name IN ({placeholders})')
            params.extend(sel_comm)

        # Active-property codes from the shared utility take precedence.
        # They already incorporate RLS, sold-property exclusion, and recap mapping.
        if self.active_property_codes is not None:
            if not self.active_property_codes:
                where.append('1=0')
            else:
                placeholders = ','.join(['%s'] * len(self.active_property_codes))
                where.append(f'property_code IN ({placeholders})')
                params.extend(self.active_property_codes)
        elif self.allowed_property_numbers is not None:
            if not self.allowed_property_numbers:
                where.append('1=0')
            else:
                placeholders = ','.join(['%s'] * len(self.allowed_property_numbers))
                where.append(f'property_code IN ({placeholders})')
                params.extend(self.allowed_property_numbers)
        elif self.allowed_property_names is not None:
            if not self.allowed_property_names:
                where.append('1=0')
            else:
                placeholders = ','.join(['%s'] * len(self.allowed_property_names))
                where.append(f'community_name IN ({placeholders})')
                params.extend(self.allowed_property_names)

        try:
            period_months = []
            if hasattr(self.params, 'getlist'):
                period_months = self.params.getlist('period_month')
            if not period_months:
                pm_single = self.params.get('period_month') or self.params.get('period')
                if pm_single:
                    period_months = [pm_single]
            period_month = period_months[0] if period_months else None
            period_quarter = self.params.get('period_quarter')
            period_year = self.params.get('period_year')

            def _period_after_jun_2025_p(period_mode, y, m, q):
                import re
                import calendar
                try:
                    if period_mode == 'month' and m:
                        mm = re.match(r'([A-Za-z]{3})[- ](\d{4})', m)
                        if mm:
                            mon_abbr, yr = mm.groups()
                            mon_num = list(calendar.month_abbr).index(mon_abbr)
                            yr = int(yr)
                            return (yr > 2025) or (yr == 2025 and mon_num > 6)
                    if period_mode == 'quarter' and q:
                        mm = re.search(r'Q(\d)', q, re.I)
                        yy = re.search(r'(\d{4})', q)
                        if mm and yy:
                            qnum = int(mm.group(1))
                            yr = int(yy.group(1))
                            return (yr > 2025) or (yr == 2025 and qnum >= 3)
                    if period_mode == 'year' and y and str(y).isdigit():
                        return int(y) > 2025
                except Exception:
                    return False
                return False

            period_mode = self.params.get('period_mode') or ''
            sel_up = [s.upper() for s in sel_inv] if sel_inv else []
            livcor_selected = any(x in sel_up for x in ['BLACKSTONE/LIVCOR', 'LIVCOR'])
            if _period_after_jun_2025_p(period_mode, period_year, period_month, period_quarter) and not livcor_selected:
                where = where + ["(equity_partner <> %s AND equity_partner <> %s)"]
                params = params + ['BLACKSTONE/LIVCOR', 'Livcor']
        except Exception:
            pass

        where_sql = ('WHERE ' + ' AND '.join(where)) if where else ''
        return where_sql, params

    def _fetch_latest_rows(self, where_sql, params):
        rows_sql = f"""
        SELECT property_code AS property_number, community_name AS property_name, snapshotdate, total_units, occupied_units, percentage_occupacy,
               effective_rent, market_rent, equity_partner AS investor, regional_area_manager
        FROM (
          SELECT DISTINCT ON (property_code) property_code, community_name, snapshotdate, total_units, occupied_units, percentage_occupacy,
                 effective_rent, market_rent, equity_partner, regional_area_manager
          FROM web_ai.lease_trend_summary
          {where_sql}
          ORDER BY property_code, snapshotdate DESC
        ) t
        ORDER BY community_name
        ;
        """
        with connection.cursor() as cur:
            cur.execute(rows_sql, params)
            cols = [c[0] for c in cur.description]
            results = [dict(zip(cols, r)) for r in cur.fetchall()]
        return results

    def _fetch_kpi(self, where_sql, params):
        kpi_sql = f"""
        SELECT
          COUNT(*) AS total_properties,
          COALESCE(SUM(total_units),0) AS total_units,
          COALESCE(SUM(occupied_units),0) AS occupied_units,
          COALESCE(AVG(CASE WHEN percentage_occupacy > 0 THEN percentage_occupacy END),0) AS avg_occupancy
        FROM (
          SELECT DISTINCT ON (property_code) property_code, total_units, occupied_units, percentage_occupacy, snapshotdate
          FROM web_ai.lease_trend_summary
          {where_sql}
          ORDER BY property_code, snapshotdate DESC
        ) t;
        """
        with connection.cursor() as cur:
            cur.execute(kpi_sql, params)
            row = cur.fetchone()
        if row:
            _occ = round(float(row[3] or 0), 1)
            return {
                'total_properties': int(row[0] or 0),
                'total_units': int(row[1] or 0),
                'occupied_units': int(row[2] or 0),
                'avg_occupancy': f"{_occ:.1f}%",
                'occupancy': f"{_occ:.1f}%",
                'occupancy_raw': _occ,
            }
        return {'total_properties': 0, 'total_units': 0, 'occupied_units': 0, 'avg_occupancy': '0.0%', 'occupancy': '0.0%', 'occupancy_raw': 0.0}

    def _get_snapshot_range(self, where_sql, params):
        range_sql = f"SELECT MIN(snapshot_date), MAX(snapshot_date) FROM web_ai.olympus_lease_trend_analysis {where_sql};"
        with connection.cursor() as cur:
            cur.execute(range_sql, params)
            row = cur.fetchone()
        if row and row[0] and row[1]:
            return (row[0].strftime('%Y-%m-%d') if hasattr(row[0], 'strftime') else str(row[0]),
                    row[1].strftime('%Y-%m-%d') if hasattr(row[1], 'strftime') else str(row[1]))
        return ('1970-01-01', datetime.now().strftime('%Y-%m-%d'))

    def _fetch_yearly_portfolio_summary(self, where_sql, params, start_date, end_date):
        base_where = f'"snapshot_date" BETWEEN %s AND %s'
        where_pred = ''
        extra_params = []
        if where_sql:
            where_pred = ' AND ' + where_sql[6:]

        has_investor_param = any((isinstance(p, str) and p.upper() in ['BLACKSTONE/LIVCOR', 'LIVCOR']) for p in params)
        if not has_investor_param:
            where_pred += " AND NOT ((equity_partner = %s OR equity_partner = %s) AND EXTRACT(YEAR FROM snapshot_date) = 2025 AND EXTRACT(MONTH FROM snapshot_date) > 6)"
            extra_params.extend(['BLACKSTONE/LIVCOR', 'Livcor'])

        yearly_sql = f"""
        WITH property_yearly_latest AS (
            SELECT DISTINCT ON ("property_code", DATE_TRUNC('year', "snapshot_date"))
                DATE_TRUNC('year', "snapshot_date") AS year,
                "snapshot_date" AS last_snapshot_date,
                "property_code" AS "property_number",
                "community_name" AS "property_name",
                "equity_partner" AS "investor",
                "regional_area_manager",
                "regional_director",
                "senior_regional",
                "asst_manager",
                "total_units",
                "occupied_units",
                "percentage_occupacy",
                "total_move_ins",
                "total_move_outs",
                "avg_amount_per_sqft",
                "average_rent_move_ins",
                "average_rent_move_outs",
                "effective_rent",
                "market_rent",
                "eff_rent_modified_date",
                "visit",
                "applications",
                "cancelled",
                "denied",
                "vacant_pre_leased",
                "occupied_pre_leased",
                "NTV",
                "make_ready",
                "MTM",
                "current_month_expiring",
                "next_month_expiring",
                "month_after_next_expiring",
                "tbd_90_days",
                "down",
                "vacant_units_without_down_admin"
            FROM web_ai.olympus_lease_trend_analysis
            WHERE {base_where}{where_pred}
            ORDER BY
                "property_code",
                DATE_TRUNC('year', "snapshot_date"),
                "snapshot_date" DESC,
                COALESCE("eff_rent_modified_date", "snapshot_date") DESC
        ),

        yearly_portfolio_summary AS (
            SELECT
                year,
                COUNT(DISTINCT "property_number") AS total_properties,
                MAX(last_snapshot_date) AS last_data_date,
                SUM("total_units") AS total_units_sum,
                SUM("occupied_units") AS total_occupied_units,
                ROUND(
                    CASE
                        WHEN SUM("total_units") > 0 THEN (SUM("occupied_units")::numeric / SUM("total_units")) * 100
                        ELSE NULL
                    END, 2
                ) AS weighted_occupancy_pct,
                SUM("total_move_ins") AS total_move_ins_sum,
                SUM("total_move_outs") AS total_move_outs_sum,
                ROUND(AVG("avg_amount_per_sqft")::numeric, 2) AS avg_rent_per_sqft,
                ROUND(AVG("effective_rent")::numeric, 2) AS avg_effective_rent,
                ROUND(AVG("market_rent")::numeric, 2) AS avg_market_rent,
                SUM("applications") AS total_applications,
                SUM("cancelled") AS total_cancelled,
                SUM("denied") AS total_denied,
                SUM("make_ready") AS total_make_ready,
                SUM("MTM") AS total_mtm,
                SUM("current_month_expiring") AS current_month_expiring_sum,
                SUM("next_month_expiring") AS next_month_expiring_sum
            FROM property_yearly_latest
            GROUP BY year
        )

        SELECT * FROM yearly_portfolio_summary ORDER BY year DESC;
        """
        exec_params = [start_date, end_date] + params + extra_params
        with connection.cursor() as cur:
            cur.execute(yearly_sql, exec_params)
            cols = [c[0] for c in cur.description]
            rows = [dict(zip(cols, r)) for r in cur.fetchall()]
        return rows

    def _fetch_unique_properties_raw(self, where_sql, params):
        import re
        import calendar

        period_month = None
        period_months = []
        if hasattr(self.params, 'getlist'):
            period_months = self.params.getlist('period_month')
        if not period_months:
            pm_single = self.params.get('period_month') or self.params.get('period')
            if pm_single:
                period_months = [pm_single]

        if period_months and period_months[0]:
            period_str = period_months[0]
            mm = re.match(r'([A-Za-z]{3})[- ](\d{4})', period_str)
            if mm:
                mon_abbr, yr = mm.groups()
                try:
                    mon_num = list(calendar.month_abbr).index(mon_abbr)
                    yr = int(yr)
                    last_day = calendar.monthrange(yr, mon_num)[1]
                    period_month = f"{yr}-{mon_num:02d}-{last_day:02d}"
                except (ValueError, IndexError):
                    pass

        if period_month:
            kpi_join = f'''
            LEFT JOIN LATERAL (
                SELECT "delinquency",
                       "total_rental_income"
                FROM web_ai.olympus_lease_kpis_trend_monthly
                WHERE "property_code" = olt."property_code"
                    AND "enddateofmonth" = '{period_month}'::date
                LIMIT 1
            ) kpi_latest ON true
            '''
        else:
            kpi_join = '''
            LEFT JOIN LATERAL (
                SELECT "delinquency",
                       "total_rental_income"
                FROM web_ai.olympus_lease_kpis_trend_monthly
                WHERE "property_code" = olt."property_code"
                    AND "enddateofmonth" <= olt."snapshot_date"
                ORDER BY "enddateofmonth" DESC
                LIMIT 1
            ) kpi_latest ON true
            '''

        rows_sql = f'''
        SELECT DISTINCT ON (olt."property_code")
            olt."property_code" AS "property_number",
            olt."community_name" AS "property_name",
            olt."equity_partner" AS "investor",
            olt."regional_area_manager",
            olt."regional_director",
            olt."senior_regional",
            olt."asst_manager",
            olt."snapshot_date" AS latest_snapshot_date,
            olt."total_units",
            olt."occupied_units",
            ROUND(
                CASE
                    WHEN olt."total_units" > 0 THEN (olt."occupied_units"::numeric / olt."total_units") * 100
                    ELSE NULL
                END, 2
            ) AS occupancy_pct,
            olt."effective_rent",
            olt."market_rent",
            kpi_latest."delinquency",
            kpi_latest."total_rental_income"
        FROM web_ai.olympus_lease_trend_analysis olt
        {kpi_join}
        {where_sql}
        ORDER BY
            olt."property_code",
            olt."snapshot_date" DESC,
            COALESCE(olt."eff_rent_modified_date", olt."snapshot_date") DESC;
        '''
        with connection.cursor() as cur:
            cur.execute(rows_sql, params)
            cols = [c[0] for c in cur.description]
            rows = [dict(zip(cols, r)) for r in cur.fetchall()]
        return rows

    def _build_charts_from_rows(self, rows, period_mode, period_year, period_month):
        buckets = {}
        group_by_year = (period_mode == 'year' and str(period_year).lower() == 'all')
        for r in rows:
            try:
                sd = r.get('snapshotdate')
                if isinstance(sd, str):
                    try:
                        sd = datetime.strptime(sd, '%Y-%m-%d').date()
                    except Exception:
                        sd = None
                if not sd:
                    continue
                key = sd.year if group_by_year else date(sd.year, sd.month, 1)
                prop = r.get('property_number') or r.get('property_name')
                prop_key = str(prop)
                bucket = buckets.setdefault(key, {})
                cur = bucket.get(prop_key)
                if cur is None or sd > cur[0]:
                    bucket[prop_key] = (sd, r)
            except Exception:
                continue

        labels = []
        eff_series = []
        mkt_series = []
        occ_series = []
        rev_series = []
        for key in sorted(buckets.keys()):
            bucket = buckets[key]
            if isinstance(key, date):
                label = key.strftime('%b-%Y')
            else:
                label = str(key)
            labels.append(label)

            eff_vals = []
            mkt_vals = []
            occ_vals = []
            rev_sum = 0.0
            for prop_key, (sd, row) in bucket.items():
                eff = row.get('effective_rent')
                mkt = row.get('market_rent')
                occ = row.get('percentage_occupacy')
                if eff not in (None, ''):
                    try:
                        eff_vals.append(float(eff))
                    except Exception:
                        pass
                if mkt not in (None, ''):
                    try:
                        mkt_vals.append(float(mkt))
                    except Exception:
                        pass
                try:
                    if occ not in (None, '', 'None'):
                        occ_vals.append(float(occ))
                except Exception:
                    pass
                income_added = False
                try:
                    income_val = row.get('total_rental_income')
                    if income_val not in (None, '', 'None'):
                        rev_sum += float(income_val)
                        income_added = True
                except Exception:
                    income_added = False
                if not income_added:
                    try:
                        occ_units = float(row.get('occupied_units') or 0)
                        if eff not in (None, ''):
                            rev_sum += (float(eff) * occ_units)
                    except Exception:
                        pass

            eff_series.append(round(sum(eff_vals) / len(eff_vals), 2) if eff_vals else 0)
            mkt_series.append(round(sum(mkt_vals) / len(mkt_vals), 2) if mkt_vals else 0)
            occ_series.append(round(sum(occ_vals) / len(occ_vals), 2) if occ_vals else 0)
            rev_series.append(round(rev_sum / 1000.0, 2))

        chart_rent = {
            'labels': labels,
            'datasets': [
                {'label': 'Effective', 'data': eff_series, 'borderColor': '#0E555A', 'backgroundColor': 'transparent', 'borderWidth': 2, 'tension': 0.3},
                {'label': 'Market', 'data': mkt_series, 'borderColor': '#59E6F6', 'backgroundColor': 'transparent', 'borderWidth': 2, 'tension': 0.3},
            ]
        }

        chart_occrev = {
            'labels': labels,
            'datasets': [
                {'type': 'line', 'label': 'Occupancy %', 'yAxisID': 'yL', 'data': occ_series, 'borderColor': '#59E6F6', 'backgroundColor': 'transparent', 'borderWidth': 2, 'tension': 0.3},
                {'label': 'Total Revenue (k$)', 'yAxisID': 'yR', 'data': rev_series, 'backgroundColor': '#C69A58'},
            ]
        }

        properties_count = [len(buckets[k]) for k in sorted(buckets.keys())]
        units_data = []
        occ_data = []
        for key in sorted(buckets.keys()):
            bucket = buckets[key]
            total_units_sum = 0
            occ_vals = []
            for prop_key, (sd, row) in bucket.items():
                try:
                    total_units_sum += int(row.get('total_units') or 0)
                except Exception:
                    try:
                        total_units_sum += int(float(row.get('total_units') or 0))
                    except Exception:
                        pass
                try:
                    occ_val = row.get('percentage_occupacy')
                    if occ_val not in (None, '', 'None'):
                        occ_vals.append(float(occ_val))
                except Exception:
                    pass
            units_data.append(total_units_sum)
            occ_data.append(round(sum(occ_vals) / len(occ_vals), 2) if occ_vals else 0)

        chart_properties = {
            'years': labels,
            'propertiesData': properties_count,
            'unitsData': units_data,
            'occupancyData': occ_data,
        }

        return chart_rent, chart_occrev, chart_properties

    def get_filter_options(self):
        """Return only the investor/manager/community dropdown data and the
        investor_properties / property_managers / investor_managers mappings.

        This is a lightweight alternative to a full get_context() call and is
        used by the view to build the unfiltered dropdown lists without running
        the expensive KPI, chart, and occupancy queries a second time.

        Result is cached per RLS identity for 30 minutes.
        """
        # Cache key bumped to v2 (2026-04-27): manager list now excludes RMs
        # whose properties are entirely LivCor / Blackstone-LivCor. Old v1
        # cached entries are stale and would still surface the excluded RMs.
        #
        # v3 (2026-05-26): the dropdowns (and the investor/manager→community
        # cascade map built from these maps) are now scoped to the selected
        # period's active properties when the caller supplies
        # active_property_codes. Without scoping, every dropdown listed every
        # property that EVER appeared in the lease-trend table (all-time, ~118)
        # instead of those active in the selected month (~78). Because the
        # scoped result depends on the active-code set, it must be part of the
        # cache key.
        import hashlib as _hashlib, json as _json
        _apc = self.active_property_codes
        _apc_digest = (
            _hashlib.md5(_json.dumps(sorted(_apc)).encode()).hexdigest()[:10]
            if _apc is not None else 'all'
        )
        cache_key = f'dashboard_filter_options_v3_{self._rls_hash()}_{_apc_digest}'
        cached = cache.get(cache_key)
        if cached is not None:
            return cached

        base_qs = OlympusLeaseTrendAnalysis.objects.all()
        base_qs = self._filter_queryset(base_qs)
        if _apc is not None:
            if not _apc:
                base_qs = base_qs.none()
            else:
                # Fan out to recap alias (old) codes. Recapped properties carry
                # their current-month lease-trend rows under the NEW code but
                # historical rows under the OLD code; active_property_codes holds
                # only NEW codes. Without the alias fan-out the 6 recapped Olympus
                # communities (Sundance, Coronado, Fenwick, Carrington, Ocio,
                # Falcon) get dropped here (78 → 72). Names are recap-invariant, so
                # including the alias rows surfaces those communities correctly.
                allowed = set(_apc)
                try:
                    from .property_utils import _load_recap_map
                    _rmap, _, _ = _load_recap_map()  # alias(old) -> current(new)
                    for _old, _new in _rmap.items():
                        if _new in allowed:
                            allowed.add(_old)
                except Exception:
                    pass
                base_qs = base_qs.filter(property_number__in=allowed)
        distinct_rows = list(
            base_qs.values('investor', 'regional_area_manager', 'property_name').distinct()
        )

        prop_set, inv_set, mgr_set = set(), set(), set()
        investor_properties: dict = {}
        investor_managers: dict = {}
        property_managers: dict = {}
        manager_investors: dict = {}  # rm → set(investor lowercased)
        for row in distinct_rows:
            inv  = (row.get('investor') or '').strip()
            rm   = (row.get('regional_area_manager') or '').strip()
            prop = (row.get('property_name') or '').strip()
            if prop: prop_set.add(prop)
            if inv:  inv_set.add(inv)
            if rm:   mgr_set.add(rm)
            if inv:
                investor_properties.setdefault(inv, set()).add(prop)
                investor_managers.setdefault(inv, set()).add(rm)
            if prop:
                property_managers.setdefault(prop, set()).add(rm)
            if rm:
                manager_investors.setdefault(rm, set()).add(inv.lower())

        # Drop RMs whose entire property book is LivCor/Blackstone — Property
        # Overview hides those properties so the RM has no rows to manage in
        # the user's view, and surfacing them in the filter dropdown is
        # confusing (selection appears to do nothing). Theresa flagged
        # 2026-04-27 with Arnold Nevarez as an example.
        def _is_livcor(inv_lower: str) -> bool:
            # Catches both 'livcor' and 'blackstone/livcor' (BX) variants.
            return ('livcor' in inv_lower) if inv_lower else True
        mgr_set = {
            rm for rm in mgr_set
            if any(not _is_livcor(inv) for inv in manager_investors.get(rm, ()))
        }

        result = {
            'properties':          sorted(p for p in prop_set if p),
            'investors':           sorted(i for i in inv_set if i),
            'managers':            sorted(m for m in mgr_set if m),
            'investor_properties': {k: sorted(p for p in v if p) for k, v in investor_properties.items()},
            'investor_managers':   {k: sorted(m for m in v) for k, v in investor_managers.items()},
            'property_managers':   {k: sorted(m for m in v) for k, v in property_managers.items()},
        }
        cache.set(cache_key, result, timeout=1800)  # 30 minutes
        return result

    def _context_cache_key(self):
        """Build a stable, short cache key from all params + RLS identity."""
        import hashlib, json as _json
        # Normalise params to a plain dict; handle both QueryDict and plain dict
        if hasattr(self.params, 'lists'):
            raw = {k: self.params.getlist(k) for k in self.params}
        elif hasattr(self.params, 'items'):
            raw = dict(self.params.items())
        else:
            raw = {}
        apc = sorted(self.active_property_codes) if self.active_property_codes else None
        payload = _json.dumps({'p': raw, 'rls': self._rls_hash(), 'apc': apc}, sort_keys=True, default=str)
        digest = hashlib.md5(payload.encode()).hexdigest()
        return f'dashboard_ctx_v2_{digest}'

    def get_context(self):
        # --- cache check ---
        _cache_key = self._context_cache_key()
        _cached = cache.get(_cache_key)
        if _cached is not None:
            return _cached

        svc = DashboardService(
            self.params,
            allowed_property_numbers=self.allowed_property_numbers,
            allowed_property_names=self.allowed_property_names,
            active_property_codes=self.active_property_codes,
        )
        sorted_periods = svc.build_periods()

        period_mode = self.params.get('period_mode') or ''
        period_year = self.params.get('period_year') or ''
        period_quarter = self.params.get('period_quarter') or ''
        period_month = self.params.get('period_month') or ''
        selected_period = self.params.get('period')
        if period_mode == 'year' and str(period_year).lower() == 'all':
            selected_period = 'All time'

        use_sql_summary = (period_mode == 'year' and str(period_year).lower() == 'all')
        if not use_sql_summary:
            result = svc.get_context()
            cache.set(_cache_key, result, timeout=300)  # 5 minutes
            return result

        where_sql, params = self._build_where()
        rows = self._fetch_unique_properties_raw(where_sql, params)

        for r in rows:
            if 'latest_snapshot_date' in r and 'snapshotdate' not in r:
                r['snapshotdate'] = r.get('latest_snapshot_date')
            if 'occupancy_pct' in r and 'percentage_occupacy' not in r:
                r['percentage_occupacy'] = r.get('occupancy_pct')

        start_date, end_date = self._get_snapshot_range(where_sql, params)
        yearly_rows = self._fetch_yearly_portfolio_summary(where_sql, params, start_date, end_date)

        if yearly_rows:
            latest_year = yearly_rows[0]
            _occ_val = latest_year.get('weighted_occupancy_pct') or 0
            kpi = {
                'total_properties': int(latest_year.get('total_properties') or 0),
                'total_units': int(latest_year.get('total_units_sum') or 0),
                'occupied_units': int(latest_year.get('total_occupied_units') or 0),
                'avg_occupancy': f"{_occ_val:.1f}%",
                'occupancy': f"{_occ_val:.1f}%",
                'occupancy_raw': round(float(_occ_val), 1),
            }
        else:
            kpi = self._fetch_kpi(where_sql, params)

        # ── Override occupancy with live unit-level calculation ──────────────
        # Match the exposure drill-through methodology.
        try:
            sel_comm = self.params.getlist('community') if hasattr(self.params, 'getlist') else (
                self.params.get('community', []) if isinstance(self.params.get('community', ''), list) else
                [self.params.get('community', '')] if self.params.get('community', '') else []
            )
            sel_inv = self.params.getlist('investor') if hasattr(self.params, 'getlist') else (
                self.params.get('investor', []) if isinstance(self.params.get('investor', ''), list) else
                [self.params.get('investor', '')] if self.params.get('investor', '') else []
            )
            sel_mgr = self.params.getlist('regional_manager') if hasattr(self.params, 'getlist') else (
                self.params.get('regional_manager', []) if isinstance(self.params.get('regional_manager', ''), list) else
                [self.params.get('regional_manager', '')] if self.params.get('regional_manager', '') else []
            )
            sel_comm = [c for c in sel_comm if c]
            sel_inv = [i for i in sel_inv if i]
            sel_mgr = [m for m in sel_mgr if m]

            live_occ = _compute_live_occupancy(
                selected_community=sel_comm,
                selected_investor=sel_inv,
                selected_regional_manager=sel_mgr,
                allowed_property_numbers=self.allowed_property_numbers,
                allowed_property_names=self.allowed_property_names,
            )
            if live_occ is not None:
                kpi['avg_occupancy'] = f"{live_occ:.1f}%"
                kpi['occupancy'] = f"{live_occ:.1f}%"
                kpi['occupancy_raw'] = round(live_occ, 1)
        except Exception as exc:
            print('Live occupancy override failed (DashboardPageService), using snapshot value:', exc)

        prop_values = rows
        paginator = Paginator(prop_values, 10)
        page = int(self.params.get('page', 1)) if str(self.params.get('page','1')).isdigit() else 1
        properties_page = paginator.get_page(page)

        distinct_base = OlympusLeaseTrendAnalysis.objects.all()
        distinct_base = self._filter_queryset(distinct_base)
        distinct_rows = list(distinct_base.values('investor','regional_area_manager','property_name').distinct())
        prop_set = set(); inv_set = set(); mgr_set = set()
        investor_properties = {}; investor_managers = {}; property_managers = {}
        for row in distinct_rows:
            inv = (row.get('investor') or '').strip()
            rm = (row.get('regional_area_manager') or '').strip()
            prop = (row.get('property_name') or '').strip()
            if prop: prop_set.add(prop)
            if inv: inv_set.add(inv)
            if rm: mgr_set.add(rm)
            if inv: investor_properties.setdefault(inv, set()).add(prop); investor_managers.setdefault(inv, set()).add(rm)
            if prop: property_managers.setdefault(prop, set()).add(rm)
        properties = sorted([p for p in prop_set if p])
        investors = sorted([i for i in inv_set if i])
        managers = sorted([m for m in mgr_set if m])
        investor_properties = {k: sorted([p for p in v if p]) for k, v in investor_properties.items()}
        investor_managers = {k: sorted([m for m in v]) for k, v in investor_managers.items()}
        property_managers = {k: sorted([m for m in v]) for k, v in property_managers.items()}

        if yearly_rows:
            labels = []
            eff_series = []
            mkt_series = []
            occ_series = []
            rev_series = []
            props_count = []
            units_data = []
            for yr in sorted(yearly_rows, key=lambda x: x.get('year'), reverse=False):
                y = yr.get('year')
                if hasattr(y, 'year'):
                    label = str(y.year)
                else:
                    label = str(y)
                labels.append(label)
                eff_series.append(float(yr.get('avg_effective_rent') or 0))
                mkt_series.append(float(yr.get('avg_market_rent') or 0))
                occ_series.append(float(yr.get('weighted_occupancy_pct') or 0))
                rev_series.append(float(yr.get('total_move_ins_sum') or 0))
                props_count.append(int(yr.get('total_properties') or 0))
                units_data.append(int(yr.get('total_units_sum') or 0))

            chart_rent = {
                'labels': labels,
                'datasets': [
                    {'label': 'Effective', 'data': eff_series, 'borderColor': '#0E555A', 'backgroundColor': 'transparent', 'borderWidth': 2, 'tension': 0.3},
                    {'label': 'Market', 'data': mkt_series, 'borderColor': '#59E6F6', 'backgroundColor': 'transparent', 'borderWidth': 2, 'tension': 0.3},
                ]
            }

            chart_occrev = {
                'labels': labels,
                'datasets': [
                    {'type': 'line', 'label': 'Occupancy %', 'yAxisID': 'yL', 'data': occ_series, 'borderColor': '#59E6F6', 'backgroundColor': 'transparent', 'borderWidth': 2, 'tension': 0.3},
                    {'label': 'Total Move-Ins', 'yAxisID': 'yR', 'data': rev_series, 'backgroundColor': '#C69A58'},
                ]
            }

            chart_properties = {
                'years': labels,
                'propertiesData': props_count,
                'unitsData': units_data,
                'occupancyData': occ_series,
            }
        else:
            chart_rent, chart_occrev, chart_properties = self._build_charts_from_rows(rows, period_mode, period_year, period_month)

        result = {
            'periods': sorted_periods,
            'period_mode': period_mode,
            'period_year': period_year,
            'period_quarter': period_quarter,
            'period_month': period_month,
            'selected_period': selected_period,
            'kpi': kpi,
            'properties_page': properties_page,
            'properties_list': prop_values,
            'investors': investors,
            'managers': managers,
            'investor_properties': investor_properties,
            'investor_managers': investor_managers,
            'property_managers': property_managers,
            'chart_rent': chart_rent,
            'chart_occrev': chart_occrev,
            'chart_properties': chart_properties,
        }
        cache.set(_cache_key, result, timeout=300)  # 5 minutes
        return result



