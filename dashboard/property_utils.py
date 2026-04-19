"""
Shared utility for determining the canonical set of active properties for a
given period.  Both Portfolio Overview and Property Overview consume this so
that property counts, KPI cards, charts, and modals are consistent.

IMPORTANT: This module MUST use web_ai.vw_property_timeline — NOT
vw_property_source_of_truth. The SOT view uses DISTINCT ON (property_id)
which collapses multiple tenures to one row, making it impossible to
correctly resolve properties for historical dates. The timeline view
preserves all tenures and the date gating logic here guarantees exactly
0 or 1 row per property_code for any given date.

Two views exist for property data — use the right one:

    vw_property_source_of_truth (213 rows, current-state only)
        - One row per property_id (DISTINCT ON, active tenure preferred)
        - Use for: dropdowns, property lists, current-period JOINs,
          anything that only needs "what's active right now"
        - Do NOT use for: as-of-date queries, historical analysis

    vw_property_timeline (221 rows, full history)
        - All tenures preserved (re-acquisitions, ownership transitions)
        - Use for: as-of-date logic, historical property resolution,
          any query that asks "was property X active on date Y?"
        - Used by: this module (property_utils) exclusively

Both views read from the same source table
(analytics.dim_real_estate_owned_managed_property_stage) and apply the
same PMS enrichment and recap mapping JOINs.

Usage
-----
    from dashboard.property_utils import get_active_properties_for_period

    active = get_active_properties_for_period(
        period_date=date(2026, 3, 31),
        allowed_property_numbers=[101, 102],
    )
    # active.codes          -> frozenset of int property_codes
    # active.names          -> dict  {code: community_name}
    # active.details        -> list  [{code, name, state, investor, acq, sold}]
    # active.recap_map      -> dict  {old_mapped_id: new_property_id}
    # active.recap_reverse  -> dict  {new_property_id: old_mapped_id}
"""

from __future__ import annotations

import calendar
import hashlib
import json
import re
from dataclasses import dataclass, field
from datetime import date, datetime
from typing import Dict, FrozenSet, List, Optional, Set, Tuple

from django.core.cache import cache as _django_cache
from django.db import connection


# ---------------------------------------------------------------------------
# Public dataclass returned by the resolver
# ---------------------------------------------------------------------------

@dataclass(frozen=True)
class ActivePropertySet:
    """Immutable result of the active-properties resolver."""

    codes: FrozenSet[int]
    names: Dict[int, str]           # code -> community_name
    states: Dict[int, str]          # code -> state
    investors: Dict[int, str]       # code -> equity_partner
    details: Tuple[dict, ...]       # full row dicts
    recap_map: Dict[int, int]       # old_mapped_id -> new_property_id
    recap_reverse: Dict[int, int]   # new_property_id -> old_mapped_id

    # Convenience ----------------------------------------------------------

    def code_list(self) -> List[int]:
        return sorted(self.codes)

    def name_set(self) -> Set[str]:
        return {n for n in self.names.values() if n}

    def sql_placeholders(self) -> str:
        """Return comma-separated %s placeholders for use in IN clauses."""
        return ','.join(['%s'] * len(self.codes))

    def contains(self, code: int) -> bool:
        return code in self.codes

    def __len__(self) -> int:
        return len(self.codes)

    def __bool__(self) -> bool:
        return len(self.codes) > 0


# ---------------------------------------------------------------------------
# Cache helpers
# ---------------------------------------------------------------------------

_ACTIVE_PROPS_TTL = 4 * 3600  # 4 hours


def _rls_hash(
    allowed_property_numbers: Optional[List[int]] = None,
    allowed_property_names: Optional[List[str]] = None,
) -> str:
    """Deterministic hash of the RLS scope for cache keying.

    Returns 'full' for unrestricted users, or a short hex digest of the
    sorted property codes/names for restricted users.
    """
    if allowed_property_numbers is None and allowed_property_names is None:
        return 'full'
    if allowed_property_numbers is not None:
        payload = json.dumps(sorted(allowed_property_numbers), separators=(',', ':'))
    else:
        payload = json.dumps(sorted(allowed_property_names or []), separators=(',', ':'))
    return hashlib.md5(payload.encode()).hexdigest()[:12]


def _prop_hash(codes: FrozenSet[int]) -> str:
    """Deterministic hash of a set of property codes for downstream cache keys."""
    if not codes:
        return 'empty'
    payload = ','.join(str(c) for c in sorted(codes))
    return hashlib.md5(payload.encode()).hexdigest()[:12]


def _data_version(key: str) -> str:
    """Read a data-version counter from cache.  Returns '' if unset."""
    return str(_django_cache.get(f'data_version:{key}') or '')


def _active_props_cache_key(
    period_date: date,
    rls: str,
    state: str,
    exclude_livcor: bool,
) -> str:
    v = _data_version('property_set')
    period = period_date.strftime('%Y_%m')
    st = (state or '').strip().upper()
    lc = '1' if exclude_livcor else '0'
    return f'active_props:{v}:{period}:{rls}:{st}:{lc}'


def _serialize_active_props(ap: 'ActivePropertySet') -> dict:
    """Serialize ActivePropertySet to a JSON-safe dict for caching."""
    return {
        'codes': sorted(ap.codes),
        'names': {str(k): v for k, v in ap.names.items()},
        'states': {str(k): v for k, v in ap.states.items()},
        'investors': {str(k): v for k, v in ap.investors.items()},
        'details': list(ap.details),
        'recap_map': {str(k): v for k, v in ap.recap_map.items()},
        'recap_reverse': {str(k): v for k, v in ap.recap_reverse.items()},
    }


def _deserialize_active_props(d: dict) -> 'ActivePropertySet':
    """Reconstruct ActivePropertySet from cached dict."""
    # Convert date strings back to date objects in details
    details = []
    for row in d.get('details', []):
        row_copy = dict(row)
        for date_key in ('acquisition_date', 'sold_date'):
            val = row_copy.get(date_key)
            if isinstance(val, str):
                try:
                    row_copy[date_key] = datetime.strptime(val, '%Y-%m-%d').date()
                except (ValueError, TypeError):
                    row_copy[date_key] = None
        details.append(row_copy)

    return ActivePropertySet(
        codes=frozenset(int(c) for c in d['codes']),
        names={int(k): v for k, v in d['names'].items()},
        states={int(k): v for k, v in d['states'].items()},
        investors={int(k): v for k, v in d['investors'].items()},
        details=tuple(details),
        recap_map={int(k): v for k, v in d['recap_map'].items()},
        recap_reverse={int(k): v for k, v in d['recap_reverse'].items()},
    )


# ---------------------------------------------------------------------------
# Recap mapping loader (cached per-request via module-level dict)
# ---------------------------------------------------------------------------

def _load_recap_map() -> Tuple[Dict[int, int], Dict[int, int], Dict[int, str]]:
    """Load recap mapping from web_ai.map_recap_finincials_property.

    The source table's property_id vs property_mapped_id direction is
    INCONSISTENT across rows — for some communities (Sundance, Fenwick,
    Carrington, Falcon, Ocio, Coronado) property_id is the current code and
    property_mapped_id is the historical alias, while for others (Fusion,
    Midtown, 7th Street, Las Colinas, Tacara, Davis, Woodbridge, Carrollton,
    Boulevard, Town Center) the direction is flipped. Previously this loader
    trusted property_id = new, which produced a reversed map for ~half the
    recapped properties and caused old codes to surface in the UI.

    Correct resolution per community: the row with sold_date IS NULL is the
    currently-owned tenure, so its property_id is the canonical (new) code;
    every other row's property_id is a historical alias mapping to it.

    Town Center is the ambiguous case (two rows with sold_date IS NULL, no
    historical transition — 12001 is a parallel Yardi alias for 120). The
    tiebreaker picks the numerically smaller property_id, which matches the
    code present in vw_property_source_of_truth.

    Returns (recap_map, recap_reverse, recap_names):
        recap_map    : alias_id -> current_property_id
        recap_reverse: current_property_id -> alias_id (one of them if
                       multiple aliases; used for historical data fan-out)
        recap_names  : current_property_id -> property_name
    """
    recap_map: Dict[int, int] = {}
    recap_reverse: Dict[int, int] = {}
    recap_names: Dict[int, str] = {}
    try:
        with connection.cursor() as cur:
            cur.execute(
                "SELECT property_id, property_name, sold_date "
                "FROM web_ai.map_recap_finincials_property "
                "WHERE property_id IS NOT NULL AND property_name IS NOT NULL"
            )
            rows = cur.fetchall()
        by_name: Dict[str, List[Tuple[int, object]]] = {}
        for pid, pname, sold in rows:
            by_name.setdefault(pname, []).append((int(pid), sold))
        for pname, items in by_name.items():
            if len(items) < 2:
                continue  # single row = not a recap/alias
            active = [pid for pid, sold in items if sold is None]
            if not active:
                continue  # fully disposed, no current code to map to
            current_pid = min(active)  # tiebreak for Town-Center-style ambiguity
            recap_names[current_pid] = pname
            for pid, _sold in items:
                if pid != current_pid:
                    recap_map[pid] = current_pid
                    recap_reverse[current_pid] = pid
    except Exception as exc:
        print(f'[property_utils] recap mapping load failed: {exc}')
    return recap_map, recap_reverse, recap_names


# ---------------------------------------------------------------------------
# Core resolver
# ---------------------------------------------------------------------------

_LIVCOR_EXCLUSION_SQL = (
    "LOWER(COALESCE(equity_partner,'')) NOT LIKE '%%livcor%%'"
    " AND LOWER(COALESCE(equity_partner,'')) NOT IN ('bx')"
)


def get_active_properties_for_period(
    period_date: date,
    *,
    allowed_property_numbers: Optional[List[int]] = None,
    allowed_property_names: Optional[List[str]] = None,
    exclude_livcor: bool = True,
    include_sold_after: bool = True,
    state_filter: Optional[str] = None,
) -> ActivePropertySet:
    """Return the canonical set of properties active as of *period_date*.

    A property is "active" when:
        1. It has a non-null property_code in vw_property_source_of_truth.
        2. is_current_flag = 'Y'  (current SOT row).
        3. acquisition_date <= period_date  OR  acquisition_date IS NULL.
        4. original_sold_date IS NULL  OR  original_sold_date > period_date
           (i.e. not yet sold by the period end).

    Parameters
    ----------
    period_date : date
        The reference date (typically a month-end).
    allowed_property_numbers : list[int] | None
        RLS filter — restrict to these property codes.  ``None`` = full access.
    allowed_property_names : list[str] | None
        RLS filter — restrict to these community names.  ``None`` = full access.
    exclude_livcor : bool
        Whether to exclude Livcor / Blackstone-Livcor properties.
    include_sold_after : bool
        If True (default), properties sold *after* period_date are included.
        Set False to also exclude properties sold at any time.
    state_filter : str | None
        Optional US state abbreviation (e.g. 'TX') to restrict results.
    """

    # ── Layer 1 cache lookup ──
    # Cache the result for the default (include_sold_after=True) case.
    # Non-default callers bypass the cache.
    _use_cache = include_sold_after  # only cache the default path
    _cache_key = None
    if _use_cache:
        _rls = _rls_hash(allowed_property_numbers, allowed_property_names)
        _cache_key = _active_props_cache_key(
            period_date, _rls, state_filter or '', exclude_livcor,
        )
        _cached = _django_cache.get(_cache_key)
        if _cached is not None:
            try:
                return _deserialize_active_props(_cached)
            except Exception:
                pass  # cache corrupt — fall through to fresh query

    where_clauses = [
        "property_code IS NOT NULL",
    ]
    params: list = []

    # ── Acquisition gate ──
    # A property is active if it has been acquired or is being managed by the
    # period date.  When acquisition_date is NULL but management_date exists,
    # the management_date follows the same rules as the acquisition_date.
    # Properties with neither date are developments and excluded.
    where_clauses.append(
        "((acquisition_date IS NOT NULL AND acquisition_date <= %s)"
        " OR (acquisition_date IS NULL AND management_date IS NOT NULL AND management_date <= %s))"
    )
    params.extend([period_date, period_date])

    # ── Sold gate ──
    # A property is active if it was NOT sold before the period date.
    # This naturally handles recap'd properties: the old code row has a sold_date
    # (the recap date) and the new code row has an acquisition_date (also the
    # recap date). For dates before the recap, the old row passes; after, the new.
    if include_sold_after:
        where_clauses.append(
            "(original_sold_date IS NULL OR original_sold_date > %s)"
        )
        params.append(period_date)
    else:
        where_clauses.append("original_sold_date IS NULL")

    # ── Type exclusion ──
    # Development properties are not part of the active portfolio.
    where_clauses.append("COALESCE(type, '') != 'Development'")

    # ── Livcor exclusion ──
    if exclude_livcor:
        where_clauses.append(_LIVCOR_EXCLUSION_SQL)

    # ── RLS: property numbers ──
    if allowed_property_numbers is not None:
        if not allowed_property_numbers:
            return _empty_result()
        ph = ','.join(['%s'] * len(allowed_property_numbers))
        where_clauses.append(f"property_code IN ({ph})")
        params.extend(allowed_property_numbers)
    elif allowed_property_names is not None:
        if not allowed_property_names:
            return _empty_result()
        ph = ','.join(['%s'] * len(allowed_property_names))
        where_clauses.append(f"community_name IN ({ph})")
        params.extend(allowed_property_names)

    # ── State filter ──
    if state_filter:
        where_clauses.append("UPPER(state) = %s")
        params.append(state_filter.strip().upper())

    where_sql = " AND ".join(where_clauses)

    sql = f"""
        SELECT property_code, community_name, state, equity_partner,
               acquisition_date, original_sold_date
        FROM web_ai.vw_property_timeline  -- full history (221 rows), NOT the SOT view (213 rows)
        WHERE {where_sql}
        ORDER BY community_name
    """

    codes: set = set()
    names: dict = {}
    states: dict = {}
    investors: dict = {}
    details: list = []

    try:
        with connection.cursor() as cur:
            cur.execute(sql, params)
            for pcode, cname, st, inv, acq, sold in cur.fetchall():
                code = int(pcode)
                codes.add(code)
                names[code] = (cname or '').strip()
                states[code] = (st or '').strip()
                investors[code] = (inv or '').strip()
                details.append({
                    'code': code,
                    'name': (cname or '').strip(),
                    'state': (st or '').strip(),
                    'investor': (inv or '').strip(),
                    'acquisition_date': acq,
                    'sold_date': sold,
                })
    except Exception as exc:
        print(f'[property_utils] active property query failed: {exc}')

    # ── Recap mapping ──
    recap_map, recap_reverse, recap_names = _load_recap_map()

    # Recap is used only for mapping report data to the new property_code.
    # The old code should NOT appear as a separate active community —
    # if it has a disposition date it is considered sold.

    result = ActivePropertySet(
        codes=frozenset(codes),
        names=names,
        states=states,
        investors=investors,
        details=tuple(details),
        recap_map=recap_map,
        recap_reverse=recap_reverse,
    )

    # ── Layer 1 cache write ──
    if _use_cache and _cache_key:
        try:
            _django_cache.set(_cache_key, _serialize_active_props(result), _ACTIVE_PROPS_TTL)
        except Exception:
            pass  # cache write failure is non-fatal

    return result


# ---------------------------------------------------------------------------
# Multi-period resolver (for Property Overview multi-month selection)
# ---------------------------------------------------------------------------

def get_active_properties_for_periods(
    period_dates: List[date],
    **kwargs,
) -> ActivePropertySet:
    """Union of active property sets across multiple period dates.

    A property is included if it was active in *any* of the given periods.
    Useful for Property Overview multi-month / quarter / year selections.
    """
    if not period_dates:
        return _empty_result()

    if len(period_dates) == 1:
        return get_active_properties_for_period(period_dates[0], **kwargs)

    all_codes: set = set()
    all_names: dict = {}
    all_states: dict = {}
    all_investors: dict = {}
    all_details: list = []
    recap_map: dict = {}
    recap_reverse: dict = {}

    seen_codes: set = set()
    for pd in period_dates:
        result = get_active_properties_for_period(pd, **kwargs)
        all_codes |= result.codes
        all_names.update(result.names)
        all_states.update(result.states)
        all_investors.update(result.investors)
        for d in result.details:
            if d['code'] not in seen_codes:
                all_details.append(d)
                seen_codes.add(d['code'])
        if not recap_map:
            recap_map = dict(result.recap_map)
            recap_reverse = dict(result.recap_reverse)

    return ActivePropertySet(
        codes=frozenset(all_codes),
        names=all_names,
        states=all_states,
        investors=all_investors,
        details=tuple(all_details),
        recap_map=recap_map,
        recap_reverse=recap_reverse,
    )


# ---------------------------------------------------------------------------
# Period-date helpers
# ---------------------------------------------------------------------------

def month_label_to_date(label: str) -> Optional[date]:
    """Convert 'Jan-2026' or 'Jan 2026' to a month-end date."""
    m = re.match(r'([A-Za-z]{3})[- ](\d{4})', (label or '').strip())
    if not m:
        return None
    try:
        mon = list(calendar.month_abbr).index(m.group(1))
        yr = int(m.group(2))
        last_day = calendar.monthrange(yr, mon)[1]
        return date(yr, mon, last_day)
    except (ValueError, IndexError):
        return None


def month_end(year: int, month: int) -> date:
    """Return the last day of the given month."""
    return date(year, month, calendar.monthrange(year, month)[1])


def parse_period_dates(params) -> Tuple[List[date], Optional[str]]:
    """Extract period dates from request params.

    Returns (dates_list, period_mode).
    Works with both QueryDict and plain dict.
    """
    period_mode = _get(params, 'period_mode', '')

    if period_mode == 'month':
        raw = _getlist(params, 'period_month')
        dates = [d for label in raw if (d := month_label_to_date(label))]
        return dates, 'month'

    if period_mode == 'quarter':
        raw = _getlist(params, 'period_quarter')
        dates = []
        for q_label in raw:
            qm = re.match(r'Q(\d)[- ](\d{4})', q_label or '')
            if qm:
                qnum = int(qm.group(1))
                yr = int(qm.group(2))
                months_in_q = list(range((qnum - 1) * 3 + 1, qnum * 3 + 1))
                for mo in months_in_q:
                    dates.append(month_end(yr, mo))
        return dates, 'quarter'

    if period_mode == 'year':
        yr_val = _get(params, 'period_year', '')
        if str(yr_val).lower() == 'all':
            # All-time: use today as the reference
            return [date.today()], 'year'
        try:
            yr = int(yr_val)
            return [month_end(yr, 12)], 'year'
        except (ValueError, TypeError):
            pass

    # Fallback: try as_of
    as_of = _get(params, 'as_of', '')
    if as_of:
        try:
            return [datetime.strptime(as_of, '%Y-%m-%d').date()], None
        except (ValueError, TypeError):
            pass

    # Default: current month-end
    today = date.today()
    return [month_end(today.year, today.month)], None


# ---------------------------------------------------------------------------
# Private helpers
# ---------------------------------------------------------------------------

def _empty_result() -> ActivePropertySet:
    return ActivePropertySet(
        codes=frozenset(),
        names={},
        states={},
        investors={},
        details=(),
        recap_map={},
        recap_reverse={},
    )


def _get(params, key: str, default: str = '') -> str:
    """Get a single value from dict or QueryDict."""
    if hasattr(params, 'get'):
        return params.get(key, default) or default
    return default


def _getlist(params, key: str) -> list:
    """Get a list of values from dict or QueryDict."""
    if hasattr(params, 'getlist'):
        return [v for v in params.getlist(key) if v]
    val = _get(params, key)
    if isinstance(val, list):
        return [v for v in val if v]
    return [val] if val else []
