"""Cadence engine for the Site Visit page.

Two distinct rule shapes (enforced by DB CHECK constraint):
  - Count-based  : "N visits per period_days for THIS property" (per-property compliance)
                   Used for RM, SVP_RVP, BM, and President-red.
  - Portfolio-pct: "Visit at least X% of all active properties in period_days"
                   (portfolio-level KPI shown on header card, NOT per-property)
                   Used only for President-standard.

Status thresholds for count-based rules:
  green  = actual >= expected
  yellow = 0 < actual < expected, OR (actual == expected AND last visit > period_days/2 ago)
  red    = actual == 0 after period_days has elapsed since last visit (or ever)

President role identity comes from OllyEmployee where first_name='Lisa', last_name='Clark';
fallback to env var SITE_VISIT_PRESIDENT_EMAIL.
"""
from __future__ import annotations

import os
from datetime import date, timedelta
from typing import Optional

from django.db import connection


# ── IP-first visit precedence ─────────────────────────────────────────────────
# Per Theresa 2026-07-01: "prior visits" should come from IP-detected visits
# (source='ip_match', from Entra sign-ins × the property IP report). Only when a
# person has NO IP visit to a property do we fall back to their Outlook/manual
# calendar visits. Future (calendar) rows are ALWAYS kept so "next scheduled"
# still works (IP visits are never in the future).
#
# This fragment is appended to a query's WHERE (the query must alias
# site_visit_day AS d and site_visit AS v). It adds TWO %s params, both the
# pivot date ("today"/on_date). Decision is per (property_code, person email):
#   - if that pair has any past IP visit  -> only source='ip_match' past rows
#   - else                                -> all sources (calendar + manual)
#   - future rows (visit_date_only > pivot) are kept regardless (next-scheduled)
_IP_FIRST_PAST_AND = (
    "\n              AND (\n"
    "                d.visit_date_only > %s\n"
    "                OR CASE WHEN EXISTS (\n"
    "                     SELECT 1 FROM web_ai.site_visit_day di\n"
    "                       JOIN web_ai.site_visit vi ON vi.id = di.visit_id\n"
    "                      WHERE di.property_code = d.property_code\n"
    "                        AND lower(di.regional_manager_email) = lower(d.regional_manager_email)\n"
    "                        AND vi.source = 'ip_match'\n"
    "                        AND COALESCE(vi.deleted_in_outlook, FALSE) = FALSE\n"
    "                        AND di.visit_date_only <= %s\n"
    "                   ) THEN v.source = 'ip_match' ELSE TRUE END\n"
    "              )\n"
)


# ── President identity ────────────────────────────────────────────────────────

def get_president_email() -> Optional[str]:
    """OllyEmployee lookup for Lisa Clark; fallback to env var."""
    from .models import OllyEmployee
    e = OllyEmployee.objects.filter(first_name__iexact='Lisa', last_name__iexact='Clark').first()
    if e and e.email:
        return e.email.strip().lower()
    return (os.environ.get('SITE_VISIT_PRESIDENT_EMAIL') or '').strip().lower() or None


# ── Role lookup ───────────────────────────────────────────────────────────────

def get_role_for_email(email: str, property_code: int) -> Optional[str]:
    """Returns the cadence-tier role for the given email at the given property,
    or None if the email isn't assigned any role for that property in SOT.
    Tiers: 'President' | 'SVP' | 'RVP' | 'RM' | 'BM'.

    SVP and RVP are now separate columns in SOT ("Senior VP" and "Regional VP").
    No more job-title heuristic.
    """
    if not email:
        return None
    email_lower = email.strip().lower()

    pres = get_president_email()
    if pres and email_lower == pres:
        return 'President'

    with connection.cursor() as c:
        c.execute(
            '''
            SELECT business_manager, bm_email_address,
                   regional_area_manager, "Regional VP", "Senior VP"
              FROM web_ai.vw_property_source_of_truth
             WHERE property_code = %s
               AND is_current_flag = 'Y'
             LIMIT 1
            ''',
            [property_code],
        )
        row = c.fetchone()
    if not row:
        return None
    bm, bm_email, rm_name, rvp_name, svp_name = row

    if bm_email and bm_email.strip().lower() == email_lower:
        return 'BM'

    if rm_name:
        e = _find_email_by_full_name(rm_name)
        if e and e == email_lower:
            return 'RM'
    if rvp_name:
        e = _find_email_by_full_name(rvp_name)
        if e and e == email_lower:
            return 'RVP'
    if svp_name:
        e = _find_email_by_full_name(svp_name)
        if e and e == email_lower:
            return 'SVP'
    return None


def _find_email_by_full_name(full_name: str) -> Optional[str]:
    """Resolve a person name to an email address.

    Lookup order:
      1. OllyEmployee Active record exact match (canonical, correct casing).
      2. OllyEmployee Active record where first_name STARTS WITH the SOT
         first_name (handles SOT short-form like "Sam Mendoza" → "Samantha
         Mendoza"). Only used when exactly one Active match exists, so we
         can't accidentally pick a different Sam* / Mike* / etc.
      3. OllyEmployee any-status record (exact match).
      4. Derived `firstname.lastname@olympusproperty.com` — Olympus's universal
         email convention. Used when OllyEmployee doesn't have the row at all
         (real-world data gap: Nicole Harris, Kathy Ball, Aiza Kelley, etc.
         are RMs in SOT but missing from the HR import).

    Returns lowercased email or None.
    """
    from .models import OllyEmployee
    if not full_name or not full_name.strip():
        return None
    parts = full_name.strip().split()
    if len(parts) < 2:
        return None
    first, last = parts[0], parts[-1]

    # 1) Exact-name Active match
    qs_exact = OllyEmployee.objects.filter(first_name__iexact=first, last_name__iexact=last)
    e = qs_exact.filter(employment_status__iexact='Active').first()
    if e and e.email and e.email.strip():
        return e.email.strip().lower()

    # 2) Short-form fallback: SOT has "Sam", HR has "Samantha". Only use if
    #    exactly one Active record matches the prefix + last name (so a SOT
    #    "Mike Smith" doesn't accidentally pick "Michael" when there are also
    #    "Michelle Smith" or "Mikael Smith" rows).
    qs_prefix = OllyEmployee.objects.filter(
        first_name__istartswith=first, last_name__iexact=last,
        employment_status__iexact='Active',
    )
    if qs_prefix.count() == 1:
        e = qs_prefix.first()
        if e and e.email and e.email.strip():
            return e.email.strip().lower()

    # 3) Exact match against any status (on leave, etc.)
    e = qs_exact.first()
    if e and e.email and e.email.strip():
        return e.email.strip().lower()

    # 4) Fallback: derive from name using company convention
    safe_first = first.strip().lower().replace(' ', '').replace("'", '')
    safe_last = last.strip().lower().replace(' ', '').replace("'", '')
    if safe_first and safe_last:
        return f"{safe_first}.{safe_last}@olympusproperty.com"
    return None


# ── Red List membership ───────────────────────────────────────────────────────

def is_red_property(property_code: int, on_date: date) -> bool:
    """True if property is on the Red List on the given date."""
    with connection.cursor() as c:
        c.execute(
            """
            SELECT 1 FROM web_ai.site_visit_red_list
             WHERE property_code = %s
               AND effective_from <= %s
               AND (effective_to IS NULL OR effective_to >= %s)
             LIMIT 1
            """,
            [property_code, on_date, on_date],
        )
        return c.fetchone() is not None


# ── Cadence rule lookup ───────────────────────────────────────────────────────

def get_count_rule(role: str, status: str) -> Optional[dict]:
    """Returns the count-based cadence rule {expected_count, period_days, expectation}
    for the given role+status, or None if the rule is portfolio-pct (then use
    compute_president_portfolio_coverage instead)."""
    with connection.cursor() as c:
        c.execute(
            """
            SELECT period_days, expected_count, portfolio_pct, expectation
              FROM web_ai.site_visit_cadence_rule
             WHERE role = %s AND status = %s
            """,
            [role, status],
        )
        row = c.fetchone()
    if not row:
        return None
    period_days, expected_count, portfolio_pct, expectation = row
    if expected_count is None:
        return None  # portfolio-pct rule, not count-based
    return {
        'period_days': int(period_days),
        'expected_count': int(expected_count),
        'expectation': expectation,
    }


# ── Per-property compliance ───────────────────────────────────────────────────

def compute_property_compliance(property_code: int, on_date: Optional[date] = None) -> dict:
    """Per-property compliance for RM, RVP, SVP, and (when red) President.
    Returns dots + last-visit dates for the legacy All Communities table.

    For Phase 3 multi-month matrix, see compute_property_matrix_window.
    """
    if on_date is None:
        on_date = date.today()

    red = is_red_property(property_code, on_date)
    status = 'red' if red else 'standard'

    out = {
        'red': red,
        'rm_status': None,
        'rm_last_visit': None,
        'rm_email': None,
        'rm_name': None,
        'rvp_status': None,
        'rvp_last_visit': None,
        'rvp_email': None,
        'rvp_name': None,
        'svp_status': None,
        'svp_last_visit': None,
        'svp_email': None,
        'svp_name': None,
        # Backwards-compat alias for the existing All Communities UI; mirrors rvp_*
        # so old code that reads svp_status doesn't break during the cutover.
        'president_red_status': None,
        'president_last_visit': None,
    }

    rm_name, rvp_name, svp_name = _lookup_rm_rvp_svp(property_code)
    rm_email = _find_email_by_full_name(rm_name) if rm_name else None
    rvp_email = _find_email_by_full_name(rvp_name) if rvp_name else None
    svp_email = _find_email_by_full_name(svp_name) if svp_name else None
    out['rm_email'] = rm_email
    out['rm_name'] = rm_name

    rm_rule = get_count_rule('RM', status)
    if rm_email and rm_rule:
        out['rm_status'], out['rm_last_visit'] = _compute_dot(
            property_code, rm_email, on_date, rm_rule
        )

    rvp_rule = get_count_rule('RVP', status)
    if rvp_email and rvp_rule:
        out['rvp_status'], out['rvp_last_visit'] = _compute_dot(
            property_code, rvp_email, on_date, rvp_rule
        )
        out['rvp_email'] = rvp_email
        out['rvp_name'] = rvp_name

    svp_rule = get_count_rule('SVP', status)
    if svp_email and svp_rule:
        out['svp_status'], out['svp_last_visit'] = _compute_dot(
            property_code, svp_email, on_date, svp_rule
        )
        out['svp_email'] = svp_email
        out['svp_name'] = svp_name

    if red:
        pres_email = get_president_email()
        pres_rule = get_count_rule('President', 'red')
        if pres_email and pres_rule:
            out['president_red_status'], out['president_last_visit'] = _compute_dot(
                property_code, pres_email, on_date, pres_rule
            )
    return out


# ── Manual SOT overrides ─────────────────────────────────────────────────────
# Stopgap until Pratiksha adds rows for these property codes in
# analytics.dim_info_property (which feeds SOT). The SOT view pulls
# regional_area_manager directly from analytics.dim_info_property; when that
# row is missing, the SOT returns NULL for RM even though Regional VP /
# Senior VP come through from the rmpi role-mapping table.
#
# Two override types:
#   - rm: fill in a Regional Manager name when SOT has NULL
#   - name: rename a property when the master table carries an older name
#
# Each entry should be removed once the DBA fixes the upstream row.
# Source: Theresa's working sheet, 2026-05-19.
_PROPERTY_OVERRIDES: dict[int, dict] = {
    181: {'rm': 'Chris Singleterry'},                 # Fivetwo at Highlands
    339: {'rm': 'Michael Rogers', 'name': 'Oceanside Lantana'},
    719: {'rm': 'Kathy Ball'},                        # Forena Revelstoke
    720: {'rm': 'Kathy Ball'},                        # Sire Wellington
    721: {'rm': 'Kathy Ball'},                        # Solay Fort Worth
    722: {'rm': 'Efrain Villagrana'},                 # The Avalyn
    728: {'rm': 'Kathy Ball'},                        # Alleia at Presidio
}


def get_property_name_override(property_code: int) -> Optional[str]:
    """Returns a renamed property label when SOT carries a stale master name.

    Caller: any UI path that displays the community name and wants the
    corrected label. Returns None when no override applies.
    """
    return (_PROPERTY_OVERRIDES.get(int(property_code)) or {}).get('name')


def _lookup_rm_rvp_svp(property_code: int) -> tuple[Optional[str], Optional[str], Optional[str]]:
    """Returns (RM name, RVP name, SVP name) for a property from SOT.
    Reads the now-separate Regional VP / Senior VP columns directly.

    When the SOT row carries NULL for regional_area_manager (the upstream
    analytics.dim_info_property is missing a row), falls back to the manual
    override in _PROPERTY_OVERRIDES so the Site Visit dashboard still shows
    the correct RM until the DBA backfills.
    """
    with connection.cursor() as c:
        c.execute(
            '''
            SELECT regional_area_manager, "Regional VP", "Senior VP"
              FROM web_ai.vw_property_source_of_truth
             WHERE property_code = %s
               AND is_current_flag = 'Y'
             LIMIT 1
            ''',
            [property_code],
        )
        row = c.fetchone()
    if not row:
        return (None, None, None)
    rm, rvp, svp = row[0], row[1], row[2]
    if not rm:
        override = _PROPERTY_OVERRIDES.get(int(property_code))
        if override and override.get('rm'):
            rm = override['rm']
    return (rm, rvp, svp)


def _lookup_rm_and_vp(property_code: int) -> tuple[Optional[str], Optional[str]]:
    """Backwards-compat shim — returns (rm, rvp_or_svp). Prefer _lookup_rm_rvp_svp."""
    rm, rvp, svp = _lookup_rm_rvp_svp(property_code)
    return (rm, rvp or svp)


def _compute_dot(property_code: int, email: str, on_date: date, rule: dict) -> tuple[str, Optional[date]]:
    """Returns (status, last_visit_date)."""
    period_days = rule['period_days']
    expected = rule['expected_count']
    window_start = on_date - timedelta(days=period_days)

    with connection.cursor() as c:
        c.execute(
            """
            SELECT COUNT(*) AS actual,
                   MAX(visit_date_only) AS last_visit
              FROM web_ai.site_visit_day d
              JOIN web_ai.site_visit v ON v.id = d.visit_id
             WHERE d.property_code = %s
               AND lower(d.regional_manager_email) = %s
               AND d.visit_date_only >= %s
               AND d.visit_date_only <= %s
               AND COALESCE(v.deleted_in_outlook, FALSE) = FALSE
            """ + _IP_FIRST_PAST_AND,
            [property_code, email.lower(), window_start, on_date, on_date, on_date],
        )
        actual, last_visit = c.fetchone()

    actual = int(actual or 0)
    if actual == 0:
        return 'red', last_visit
    if actual >= expected:
        # Yellow if last visit > period_days/2 ago
        if last_visit and (on_date - last_visit).days > (period_days // 2):
            return 'yellow', last_visit
        return 'green', last_visit
    return 'yellow', last_visit


# ── Portfolio-pct (President-standard) ────────────────────────────────────────

def compute_president_portfolio_coverage(on_date: Optional[date] = None) -> dict:
    """Returns the President-standard portfolio-coverage KPI for the page header.
    {'pct_visited_365d': float, 'target_pct': 50.0, 'status': 'green'|'yellow'|'red',
     'visited_count': int, 'active_count': int, 'period_days': 365}
    """
    if on_date is None:
        on_date = date.today()

    with connection.cursor() as c:
        c.execute(
            """
            SELECT period_days, portfolio_pct
              FROM web_ai.site_visit_cadence_rule
             WHERE role = 'President' AND status = 'standard'
            """
        )
        row = c.fetchone()
    if not row:
        return {'pct_visited_365d': 0.0, 'target_pct': 0.0, 'status': 'red',
                'visited_count': 0, 'active_count': 0, 'period_days': 365}
    period_days, target_pct = int(row[0]), float(row[1] or 0.0)
    window_start = on_date - timedelta(days=period_days)

    pres_email = get_president_email()
    if not pres_email:
        return {'pct_visited_365d': 0.0, 'target_pct': target_pct, 'status': 'red',
                'visited_count': 0, 'active_count': 0, 'period_days': period_days}

    with connection.cursor() as c:
        c.execute(
            """
            SELECT COUNT(DISTINCT d.property_code)
              FROM web_ai.site_visit_day d
              JOIN web_ai.site_visit v ON v.id = d.visit_id
             WHERE lower(d.regional_manager_email) = %s
               AND d.visit_date_only >= %s
               AND d.visit_date_only <= %s
               AND COALESCE(v.deleted_in_outlook, FALSE) = FALSE
            """ + _IP_FIRST_PAST_AND,
            [pres_email, window_start, on_date, on_date, on_date],
        )
        visited = int(c.fetchone()[0] or 0)
        c.execute(
            """
            SELECT COUNT(*) FROM web_ai.vw_property_source_of_truth
             WHERE is_current_flag = 'Y' AND type <> 'Development'
            """
        )
        active = int(c.fetchone()[0] or 0)

    pct = (100.0 * visited / active) if active else 0.0
    if pct >= target_pct:
        status = 'green'
    elif pct >= target_pct * 0.5:
        status = 'yellow'
    else:
        status = 'red'
    return {
        'pct_visited_365d': round(pct, 1),
        'target_pct': target_pct,
        'status': status,
        'visited_count': visited,
        'active_count': active,
        'period_days': period_days,
    }


# ── Phase 3: multi-month matrix + gap detail ──────────────────────────────────

def _month_window(year: int, month: int) -> tuple[date, date]:
    """First and last day of a month."""
    first = date(year, month, 1)
    if month == 12:
        last = date(year, 12, 31)
    else:
        last = date(year, month + 1, 1) - timedelta(days=1)
    return first, last


def _count_visits_in_window(property_code: int, email: str,
                             win_start: date, win_end: date,
                             include_future: bool = True) -> tuple[int, int, Optional[date]]:
    """Returns (actual_visits_to_date, scheduled_future_visits, last_visit_date).
    actual = visits with date <= today.
    scheduled = visits with date > today (still in future, but counted toward goal).
    last_visit = MAX(visit_date_only) of any visit in [win_start, win_end].
    """
    today = date.today()
    with connection.cursor() as c:
        c.execute(
            """
            SELECT
              COUNT(*) FILTER (WHERE d.visit_date_only <= %s) AS actual,
              COUNT(*) FILTER (WHERE d.visit_date_only >  %s) AS scheduled,
              MAX(d.visit_date_only) AS last_visit
            FROM web_ai.site_visit_day d
            JOIN web_ai.site_visit v ON v.id = d.visit_id
            WHERE d.property_code = %s
              AND lower(d.regional_manager_email) = %s
              AND d.visit_date_only >= %s
              AND d.visit_date_only <= %s
              AND COALESCE(v.deleted_in_outlook, FALSE) = FALSE
            """ + _IP_FIRST_PAST_AND,
            [today, today, property_code, email.lower(), win_start, win_end, today, today],
        )
        actual, scheduled, last_visit = c.fetchone()
    return int(actual or 0), int(scheduled or 0), last_visit


def _resolve_window_for_rule(year: int, month: int, rule: dict) -> tuple[date, date, int]:
    """Pick the right (window_start, window_end, expected_count) for evaluating
    a monthly cell against the rule.

    Two cases:
      - Tight cadence (rule fits in a month, e.g. bi-weekly = 1 per 14 days):
        Use the calendar month as the window; pro-rate expected_count by
        (month_days / period_days). Bi-weekly in May → expect 2.
      - Loose cadence (rule period >= a month, e.g. quarterly / annual):
        Use a rolling window from end-of-month back period_days; expected
        stays as the rule's expected_count. RVP quarterly evaluated in May
        means: did they visit in the 91 days ending May 31?
    """
    first, last = _month_window(year, month)
    month_days = (last - first).days + 1
    pro_rated = round(month_days / rule['period_days'] * rule['expected_count'])
    if pro_rated >= 1:
        return first, last, pro_rated
    # Loose cadence — rolling window
    rolling_start = last - timedelta(days=rule['period_days'] - 1)
    return rolling_start, last, rule['expected_count']


def _month_dot_status(actual: int, scheduled: int, expected: int,
                      win_end: date, today: date) -> str:
    """Per-month rule:
      green  = actual+scheduled meets/exceeds expected
      yellow = at least half expected achieved (actual+scheduled), but short
      red    = below half expected, or zero with no schedule to recover
    """
    combined = actual + scheduled
    if combined >= expected:
        return 'green'
    if combined == 0:
        return 'red'
    # Partial — yellow if half-or-more
    if combined * 2 >= expected:
        return 'yellow'
    return 'red'


def _aggregate_status(per_month: dict[str, str]) -> str:
    """Multi-month aggregate per the 'each month must independently pass' rule:
      - any 'red' month → red
      - any 'yellow' month → yellow
      - all 'green' → green
    """
    if not per_month:
        return None
    values = list(per_month.values())
    if 'red' in values:
        return 'red'
    if 'yellow' in values:
        return 'yellow'
    return 'green'


# Per Theresa 2026-05-11: cadence color evaluation starts Q2 2026 — visits
# before this don't count toward the current-period check, and people aren't
# penalized for the absence of visits in Q1 2026. Independent of last/next
# visit DISPLAY, which always shows whatever's on the calendar.
CADENCE_EVAL_FLOOR_2026 = date(2026, 4, 1)


def _count_visits_in_window_simple(property_code: int, email: str,
                                     win_start: date, win_end: date) -> int:
    """Count visits in [win_start, win_end] (inclusive). Ignores past/future
    distinction — all visits in window count."""
    if not email or win_start > win_end:
        return 0
    with connection.cursor() as c:
        c.execute(
            """
            SELECT COUNT(*)
              FROM web_ai.site_visit_day d
              JOIN web_ai.site_visit v ON v.id = d.visit_id
             WHERE d.property_code = %s
               AND lower(d.regional_manager_email) = %s
               AND d.visit_date_only >= %s
               AND d.visit_date_only <= %s
               AND COALESCE(v.deleted_in_outlook, FALSE) = FALSE
            """,
            [property_code, email.lower(), win_start, win_end],
        )
        return int(c.fetchone()[0] or 0)


def _current_bucket_for_rule(rule: dict, on_date: date, floor: date) -> dict:
    """Pick the natural evaluation bucket for a cadence rule.

    Buckets match how people actually think about each rule:
      - period_days <= 14 (weekly / bi-weekly): rolling N-day window ending today
      - period_days <= 30 (monthly): current calendar month
      - period_days <= 91 (quarterly): current calendar quarter
      - period_days > 91 and count >= 4 (e.g. 4x/yr): current calendar quarter
      - period_days > 91 and count <= 3 (e.g. annual): current calendar year

    The expected count for the bucket is the rule's count divided into the
    bucket. So SVP red (4x/year) in Q2 → expected=1 per quarter, not 4 per month.

    All buckets are clamped at `floor` on the left side so Q1 2026 doesn't count
    against anyone.

    Returns: {
      'start': date,      # inclusive
      'end':   date,      # inclusive (end of bucket, often in the future)
      'expected': int,    # visits needed within [start, end]
      'label': str,       # e.g. 'Q2 2026' or 'May 2026' or 'last 14 days'
      'window_days': int, # nominal length of the bucket BEFORE flooring
    }
    """
    pd = rule['period_days']
    ec = rule['expected_count'] or 0

    def _q_start_end(d: date) -> tuple[date, date, int]:
        q = (d.month - 1) // 3  # 0..3
        start = date(d.year, q * 3 + 1, 1)
        end_month = q * 3 + 3
        if end_month == 12:
            end = date(d.year, 12, 31)
        else:
            end = date(d.year, end_month + 1, 1) - timedelta(days=1)
        return start, end, q + 1

    if pd <= 14:
        # Rolling window of period_days ending today
        nominal_start = on_date - timedelta(days=pd - 1)
        start = max(nominal_start, floor)
        return {
            'start': start, 'end': on_date, 'expected': max(1, ec),
            'label': 'this week' if pd <= 7 else f'last {pd} days',
            'window_days': pd,
        }

    if pd <= 30:
        # Current calendar month
        start = date(on_date.year, on_date.month, 1)
        if on_date.month == 12:
            end = date(on_date.year, 12, 31)
        else:
            end = date(on_date.year, on_date.month + 1, 1) - timedelta(days=1)
        start = max(start, floor)
        return {
            'start': start, 'end': end, 'expected': max(1, ec),
            'label': on_date.strftime('%B %Y'),
            'window_days': (end - date(on_date.year, on_date.month, 1)).days + 1,
        }

    if pd <= 91:
        # Current calendar quarter
        q_start, q_end, q_num = _q_start_end(on_date)
        start = max(q_start, floor)
        return {
            'start': start, 'end': q_end, 'expected': max(1, ec),
            'label': f'Q{q_num} {on_date.year}',
            'window_days': (q_end - q_start).days + 1,
        }

    # period_days > 91 (annual-ish)
    if ec >= 4:
        # 4x/yr or more → quarterly bucket; expected = ec / 4 rounded up
        q_start, q_end, q_num = _q_start_end(on_date)
        start = max(q_start, floor)
        per_q = max(1, round(ec / 4))
        return {
            'start': start, 'end': q_end, 'expected': per_q,
            'label': f'Q{q_num} {on_date.year}',
            'window_days': (q_end - q_start).days + 1,
        }

    # 1-3x/yr → year-to-date (or floor onward)
    yr_start = date(on_date.year, 1, 1)
    yr_end = date(on_date.year, 12, 31)
    start = max(yr_start, floor)
    return {
        'start': start, 'end': yr_end, 'expected': max(1, ec),
        'label': str(on_date.year),
        'window_days': (yr_end - yr_start).days + 1,
    }


def _bucket_status(actual: int, scheduled: int, expected: int,
                    bucket_end: date, today: date,
                    bucket_start: date) -> str:
    """Status for a single bucket using actual+scheduled (counts future visits
    on the calendar).

    green  = combined >= expected
    yellow = combined > 0 but < expected (partial credit)
    red    = combined == 0 AND we're past the midpoint of the bucket
    yellow = combined == 0 AND still early in the bucket
    """
    combined = (actual or 0) + (scheduled or 0)
    if combined >= expected:
        return 'green'
    if combined > 0:
        return 'yellow'
    # No visits at all — yellow if early in bucket, red if past midpoint or ended
    if today >= bucket_end:
        return 'red'
    total_days = max(1, (bucket_end - bucket_start).days + 1)
    elapsed = max(0, (today - bucket_start).days + 1)
    return 'red' if elapsed * 2 >= total_days else 'yellow'


def _current_dot_status(property_code: int, email: str, role: str, on_date: date,
                         floor: date) -> str:
    """Single-dot cadence status using the natural bucket for the rule."""
    status_word = 'red' if is_red_property(property_code, on_date) else 'standard'
    rule = get_count_rule(role, status_word)
    if not rule:
        return None
    bucket = _current_bucket_for_rule(rule, on_date, floor)
    if bucket['start'] > bucket['end']:
        # Floor still in the future — system hasn't started evaluating yet.
        return 'green'
    # Count past + scheduled-future visits within the FULL bucket
    actual, scheduled, _last = _count_visits_in_window(
        property_code, email, bucket['start'], bucket['end'],
    )
    return _bucket_status(
        actual, scheduled, bucket['expected'],
        bucket['end'], on_date, bucket['start'],
    )


def compute_property_current_status(property_code: int,
                                     on_date: Optional[date] = None,
                                     floor: Optional[date] = None) -> dict:
    """Single-dot status per role for the matrix's no-date current view.

    Cadence window is rolling (last period_days from on_date), floored at
    `floor` (default CADENCE_EVAL_FLOOR_2026). Returns:
      {
        'red_now': bool,
        'rm':  {'name', 'email', 'status', 'last_visit', 'next_visit'},
        'rvp': {...},
        'svp': {...},
      }
    last_visit + next_visit are NOT floored — they show whatever is on the
    calendar (lifetime past / future). Only `status` uses the floor.
    """
    if on_date is None:
        on_date = date.today()
    if floor is None:
        floor = CADENCE_EVAL_FLOOR_2026

    rm_name, rvp_name, svp_name = _lookup_rm_rvp_svp(property_code)
    rm_email = _find_email_by_full_name(rm_name) if rm_name else None
    rvp_email = _find_email_by_full_name(rvp_name) if rvp_name else None
    svp_email = _find_email_by_full_name(svp_name) if svp_name else None

    def _ln_iso(email: Optional[str]) -> tuple[Optional[str], Optional[str], Optional[str]]:
        if not email:
            return (None, None, None)
        last, nxt, last_is_ip = _last_and_next_visit_by_person_to_property(
            property_code, email, on_date,
        )
        src = (('ip' if last_is_ip else 'calendar') if last else None)
        return (last.isoformat() if last else None,
                nxt.isoformat() if nxt else None, src)

    def _status_for(role: str, email: Optional[str]) -> Optional[str]:
        if not email:
            return None
        return _current_dot_status(property_code, email, role, on_date, floor)

    rm_last, rm_next, rm_src = _ln_iso(rm_email)
    rvp_last, rvp_next, rvp_src = _ln_iso(rvp_email)
    svp_last, svp_next, svp_src = _ln_iso(svp_email)

    return {
        'red_now': is_red_property(property_code, on_date),
        'rm':  {'name': rm_name,  'email': rm_email,
                'status': _status_for('RM', rm_email),
                'last_visit': rm_last,  'next_visit': rm_next, 'last_source': rm_src},
        'rvp': {'name': rvp_name, 'email': rvp_email,
                'status': _status_for('RVP', rvp_email),
                'last_visit': rvp_last, 'next_visit': rvp_next, 'last_source': rvp_src},
        'svp': {'name': svp_name, 'email': svp_email,
                'status': _status_for('SVP', svp_email),
                'last_visit': svp_last, 'next_visit': svp_next, 'last_source': svp_src},
    }


def _count_any_visits_in_window(property_code: int,
                                 win_start: date, win_end: date,
                                 ) -> tuple[int, int]:
    """Counts visits to a property in [win_start, win_end] by ANY mailbox.

    Used for property-level "did anyone visit this place" status — independent
    of who is currently the RM/RVP/SVP. (A property is still being looked
    after even if the visitor isn't the current role-holder.)

    Returns (actual_to_date, scheduled_future).
    """
    today = date.today()
    with connection.cursor() as c:
        c.execute(
            """
            SELECT
              COUNT(*) FILTER (WHERE d.visit_date_only <= %s) AS actual,
              COUNT(*) FILTER (WHERE d.visit_date_only >  %s) AS scheduled
              FROM web_ai.site_visit_day d
              JOIN web_ai.site_visit v ON v.id = d.visit_id
             WHERE d.property_code = %s
               AND d.visit_date_only >= %s
               AND d.visit_date_only <= %s
               AND COALESCE(v.deleted_in_outlook, FALSE) = FALSE
            """ + _IP_FIRST_PAST_AND,
            [today, today, property_code, win_start, win_end, today, today],
        )
        actual, scheduled = c.fetchone()
    return int(actual or 0), int(scheduled or 0)


def compute_property_overall_status(property_code: int,
                                     on_date: Optional[date] = None,
                                     floor: Optional[date] = None,
                                     ) -> Optional[str]:
    """Single-dot status for a property regardless of who visited.

    Combines the RM, RVP, and SVP cadence rules (red or standard based on
    Red List), and asks: did the property get visited by ANYONE at the rate
    each role expects, since the cadence floor?

    Aggregation = worst-of-three (red > yellow > green). A role with no rule
    on file is skipped.

    Returns 'green' | 'yellow' | 'red', or None if no cadence rules apply.
    """
    if on_date is None:
        on_date = date.today()
    if floor is None:
        floor = CADENCE_EVAL_FLOOR_2026
    status_word = 'red' if is_red_property(property_code, on_date) else 'standard'

    role_statuses: list[str] = []
    for role in ('RM', 'RVP', 'SVP'):
        rule = get_count_rule(role, status_word)
        if not rule:
            continue
        bucket = _current_bucket_for_rule(rule, on_date, floor)
        if bucket['start'] > bucket['end']:
            role_statuses.append('green')
            continue
        actual, scheduled = _count_any_visits_in_window(
            property_code, bucket['start'], bucket['end'],
        )
        role_statuses.append(_bucket_status(
            actual, scheduled, bucket['expected'],
            bucket['end'], on_date, bucket['start'],
        ))

    if not role_statuses:
        return None
    if 'red' in role_statuses:
        return 'red'
    if 'yellow' in role_statuses:
        return 'yellow'
    return 'green'


def _last_and_next_visit_by_person_to_property(
    property_code: int, email: str, on_date: date,
) -> tuple[Optional[date], Optional[date], Optional[bool]]:
    """Returns (last_completed_visit, next_scheduled_visit, last_is_ip) for this
    person at this property. last/next are MAX/MIN of visit_date_only on either
    side of on_date. last_is_ip is True when the effective last visit is an
    IP-confirmed sign-in (source='ip_match'), False when it's a calendar/manual
    visit, None when there's no completed visit. (IP-first precedence is applied,
    so all counted past visits share one source — the last is representative.)"""
    if not email:
        return (None, None, None)
    with connection.cursor() as c:
        c.execute(
            """
            SELECT
              MAX(d.visit_date_only) FILTER (WHERE d.visit_date_only <= %s)  AS last_done,
              MIN(d.visit_date_only) FILTER (WHERE d.visit_date_only >  %s)  AS next_sched,
              bool_or(v.source = 'ip_match') FILTER (WHERE d.visit_date_only <= %s) AS last_is_ip
              FROM web_ai.site_visit_day d
              JOIN web_ai.site_visit v ON v.id = d.visit_id
             WHERE d.property_code = %s
               AND lower(d.regional_manager_email) = %s
               AND COALESCE(v.deleted_in_outlook, FALSE) = FALSE
            """ + _IP_FIRST_PAST_AND,
            [on_date, on_date, on_date, property_code, email.lower(), on_date, on_date],
        )
        row = c.fetchone()
    if not row:
        return (None, None, None)
    return (row[0], row[1], row[2])


def compute_property_matrix_window(property_code: int,
                                    months: list[tuple[int, int]],
                                    on_date: Optional[date] = None) -> dict:
    """Phase 3 helper: per-property × per-role × per-month status grid.

    months: list of (year, month) tuples. The aggregate dot per role passes
    only when EVERY selected month passes (per Theresa's "each month must
    independently pass" decision 2026-05-07).

    Returns:
      {
        'red_now': bool,
        'rm':  {'name': str|None, 'email': str|None,
                'aggregate': 'green'|'yellow'|'red'|None,
                'by_month': {'2026-05': 'green', '2026-06': 'red'},
                'last_visit': 'YYYY-MM-DD'|None,    # last completed visit
                'next_visit': 'YYYY-MM-DD'|None},   # next scheduled (future) visit
        'rvp': {...same shape...},
        'svp': {...same shape...},
      }
    last_visit + next_visit are this person's most recent past visit and
    next scheduled future visit at this property — shown inline next to the
    name in the matrix.
    None values mean "no person assigned" or "no rule" — UI renders as grey '—'.
    """
    if on_date is None:
        on_date = date.today()
    if not months:
        months = [(on_date.year, on_date.month)]

    rm_name, rvp_name, svp_name = _lookup_rm_rvp_svp(property_code)
    rm_email = _find_email_by_full_name(rm_name) if rm_name else None
    rvp_email = _find_email_by_full_name(rvp_name) if rvp_name else None
    svp_email = _find_email_by_full_name(svp_name) if svp_name else None

    def _ln_iso(email: Optional[str]) -> tuple[Optional[str], Optional[str], Optional[str]]:
        if not email:
            return (None, None, None)
        last, nxt, last_is_ip = _last_and_next_visit_by_person_to_property(
            property_code, email, on_date,
        )
        src = (('ip' if last_is_ip else 'calendar') if last else None)
        return (last.isoformat() if last else None,
                nxt.isoformat() if nxt else None, src)

    rm_last, rm_next, rm_src = _ln_iso(rm_email)
    rvp_last, rvp_next, rvp_src = _ln_iso(rvp_email)
    svp_last, svp_next, svp_src = _ln_iso(svp_email)

    out = {
        'red_now': is_red_property(property_code, on_date),
        'rm':  {'name': rm_name,  'email': rm_email,  'aggregate': None,
                'by_month': {}, 'last_visit': rm_last,  'next_visit': rm_next, 'last_source': rm_src},
        'rvp': {'name': rvp_name, 'email': rvp_email, 'aggregate': None,
                'by_month': {}, 'last_visit': rvp_last, 'next_visit': rvp_next, 'last_source': rvp_src},
        'svp': {'name': svp_name, 'email': svp_email, 'aggregate': None,
                'by_month': {}, 'last_visit': svp_last, 'next_visit': svp_next, 'last_source': svp_src},
    }

    today = on_date

    def fill_role(role_key: str, role: str, email: Optional[str]):
        if not email:
            return
        for (yr, mo) in months:
            month_key = f"{yr:04d}-{mo:02d}"
            _, month_end = _month_window(yr, mo)
            # Red List status at end-of-window
            status_word = 'red' if is_red_property(property_code, month_end) else 'standard'
            rule = get_count_rule(role, status_word)
            if not rule:
                continue
            win_start, win_end, expected = _resolve_window_for_rule(yr, mo, rule)
            actual, scheduled, _last = _count_visits_in_window(
                property_code, email, win_start, win_end
            )
            out[role_key]['by_month'][month_key] = _month_dot_status(
                actual, scheduled, expected, win_end, today
            )
        out[role_key]['aggregate'] = _aggregate_status(out[role_key]['by_month'])

    fill_role('rm', 'RM', rm_email)
    fill_role('rvp', 'RVP', rvp_email)
    fill_role('svp', 'SVP', svp_email)
    return out


def compute_property_gaps(property_code: int, role: str,
                           year: int, month: int) -> dict:
    """Drill-down detail for one (property, role, month) cell.

    Returns the data the modal renders:
      - person: {name, email, role}
      - rule:   {expectation, expected_count, period_days}
      - counts: {actual, scheduled, missing}
      - last_visit: date|None, days_ago: int|None
      - missing_slots: list of human-readable strings
      - status_word: 'ON TRACK' | 'DRIFTING' | 'BEHIND'
      - status_color: 'green' | 'yellow' | 'red'
      - visit_dates: list of visit-date strings (YYYY-MM-DD) within the month,
                     for the mini-calendar marker.
      - month_label: e.g. 'May 2026'

    role: one of 'RM' | 'RVP' | 'SVP' | 'President'.
    """
    today = date.today()
    win_start, win_end = _month_window(year, month)
    month_label = f"{date(year, month, 1):%B %Y}"

    # Resolve person from SOT for this role (RVP and SVP are now separate columns)
    rm_name, rvp_name, svp_name = _lookup_rm_rvp_svp(property_code)
    person_name = None
    person_email = None
    if role == 'RM':
        person_name = rm_name
        person_email = _find_email_by_full_name(rm_name) if rm_name else None
    elif role == 'RVP':
        person_name = rvp_name
        person_email = _find_email_by_full_name(rvp_name) if rvp_name else None
    elif role == 'SVP':
        person_name = svp_name
        person_email = _find_email_by_full_name(svp_name) if svp_name else None
    elif role == 'President':
        person_name = 'Lisa Clark'
        person_email = get_president_email()

    status_word_red = 'red' if is_red_property(property_code, today) else 'standard'
    rule = get_count_rule(role, status_word_red)
    if not rule:
        return {
            'person': {'name': person_name, 'email': person_email, 'role': role},
            'rule': None,
            'counts': {'actual': 0, 'scheduled': 0, 'missing': 0},
            'last_visit': None, 'days_ago': None,
            'missing_slots': [],
            'status_word': '—',
            'status_color': None,
            'visit_dates': [],
            'month_label': month_label,
        }

    # Use the SAME natural bucket as the matrix dot (per-rule: rolling N-day,
    # current month, current quarter, or current year). Q1 2026 is excluded by
    # the floor — people aren't penalized for visits that pre-date the system.
    bucket = _current_bucket_for_rule(rule, today, CADENCE_EVAL_FLOOR_2026)
    eff_win_start = bucket['start']
    eff_win_end = bucket['end']
    expected = bucket['expected']
    bucket_label = bucket['label']

    actual = scheduled = 0
    last_visit = None
    visit_dates: list[str] = []
    if person_email and eff_win_start <= eff_win_end:
        actual, scheduled, last_visit = _count_visits_in_window(
            property_code, person_email, eff_win_start, eff_win_end
        )
        with connection.cursor() as c:
            c.execute(
                """
                SELECT DISTINCT d.visit_date_only
                  FROM web_ai.site_visit_day d
                  JOIN web_ai.site_visit v ON v.id = d.visit_id
                 WHERE d.property_code = %s
                   AND lower(d.regional_manager_email) = %s
                   AND d.visit_date_only >= %s
                   AND d.visit_date_only <= %s
                   AND COALESCE(v.deleted_in_outlook, FALSE) = FALSE
                """ + _IP_FIRST_PAST_AND + """
                 ORDER BY d.visit_date_only
                """,
                [property_code, person_email.lower(), eff_win_start, eff_win_end, today, today],
            )
            visit_dates = [r[0].isoformat() for r in c.fetchall()]

    combined = actual + scheduled
    missing = max(0, expected - combined)
    status_color = _bucket_status(
        actual, scheduled, expected, eff_win_end, today, eff_win_start,
    )
    status_word = {'green': 'ON TRACK', 'yellow': 'DRIFTING', 'red': 'BEHIND'}.get(status_color, '—')

    days_ago = None
    if last_visit:
        days_ago = (today - last_visit).days

    # Generate human-readable missing-slot bullets (uses the bucket window)
    missing_slots = _missing_slots(
        rule, visit_dates, eff_win_start, eff_win_end, today,
        bucket_expected=expected, bucket_label=bucket_label,
    )

    return {
        'person': {'name': person_name, 'email': person_email, 'role': role},
        'rule': {
            'expectation': rule['expectation'],
            'expected_count': expected,        # for the bucket (e.g. 1 per quarter)
            'period_days': rule['period_days'],
            'bucket_label': bucket_label,      # e.g. 'Q2 2026'
        },
        'counts': {'actual': actual, 'scheduled': scheduled, 'missing': missing},
        'last_visit': last_visit.isoformat() if last_visit else None,
        'days_ago': days_ago,
        'missing_slots': missing_slots,
        'status_word': status_word,
        'status_color': status_color,
        'visit_dates': visit_dates,
        'month_label': bucket_label,            # backwards-compat field for the UI
    }


def _missing_slots(rule: dict, visit_dates: list[str],
                    win_start: date, win_end: date, today: date,
                    *, bucket_expected: Optional[int] = None,
                    bucket_label: Optional[str] = None) -> list[str]:
    """Human-readable bullets describing where in the period there are gaps.
    For RM weekly/bi-weekly (period_days<=14), checks each slot in the window.
    For monthly/quarterly/annual rules, returns at most one summary bullet.

    bucket_expected overrides rule.expected_count — use the per-bucket count
    (e.g. SVP red is 4/year but pro-rated to 1 per quarter).
    bucket_label is e.g. 'Q2 2026' — used in the summary bullet.
    """
    expected = bucket_expected if bucket_expected is not None else rule['expected_count']
    period_days = rule['period_days']
    actual = sum(1 for d in visit_dates if d <= today.isoformat())
    scheduled = sum(1 for d in visit_dates if d > today.isoformat())

    def md(d: date) -> str:
        return f"{d.month}/{d.day}"

    bullets: list[str] = []
    if visit_dates:
        last = visit_dates[-1]
        last_dt = date.fromisoformat(last)
        if last_dt <= today:
            bullets.append(f"Last visit: {md(last_dt)} ({(today - last_dt).days} days ago)")
        else:
            bullets.append(f"Next scheduled: {md(last_dt)}")
    else:
        bullets.append(f"No visits in {bucket_label or win_start.strftime('%B')}")

    if period_days <= 14:
        slot = win_start
        while slot <= win_end:
            slot_end = min(slot + timedelta(days=period_days - 1), win_end)
            in_slot = [d for d in visit_dates if slot.isoformat() <= d <= slot_end.isoformat()]
            if not in_slot and slot <= today:
                bullets.append(f"No visits {md(slot)}-{md(slot_end)}")
            slot = slot_end + timedelta(days=1)
    else:
        remaining = expected - actual - scheduled
        if remaining > 0:
            bullets.append(
                f"{remaining} visit(s) still needed in {bucket_label or 'this period'} (by {md(win_end)})"
            )

    return bullets[:6]
