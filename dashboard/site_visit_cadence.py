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
    Tiers: 'President' | 'SVP_RVP' | 'RM' | 'BM'.
    """
    if not email:
        return None
    email_lower = email.strip().lower()

    pres = get_president_email()
    if pres and email_lower == pres:
        return 'President'

    with connection.cursor() as c:
        c.execute(
            """
            SELECT business_manager, bm_email_address,
                   regional_area_manager, regional_vp_sr_vp
              FROM web_ai.vw_property_source_of_truth
             WHERE property_code = %s
               AND is_current_flag = 'Y'
             LIMIT 1
            """,
            [property_code],
        )
        row = c.fetchone()
    if not row:
        return None
    bm, bm_email, rm, rvp = row

    if bm_email and bm_email.strip().lower() == email_lower:
        return 'BM'

    # RM / RVP are stored as names; resolve to email via OllyEmployee.
    from .models import OllyEmployee
    if rm:
        e = _find_email_by_full_name(rm)
        if e and e == email_lower:
            return 'RM'
    if rvp:
        e = _find_email_by_full_name(rvp)
        if e and e == email_lower:
            return 'SVP_RVP'
    return None


def _find_email_by_full_name(full_name: str) -> Optional[str]:
    from .models import OllyEmployee
    if not full_name or not full_name.strip():
        return None
    parts = full_name.strip().split()
    if len(parts) < 2:
        return None
    first, last = parts[0], parts[-1]
    e = OllyEmployee.objects.filter(first_name__iexact=first, last_name__iexact=last).first()
    if e and e.email:
        return e.email.strip().lower()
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
    """Per-property compliance for RM, SVP_RVP, and (when red) President.
    Returns dots + last-visit dates for the table display.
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
        'svp_status': None,
        'svp_last_visit': None,
        'svp_email': None,
        'president_red_status': None,  # only meaningful when status='red'
        'president_last_visit': None,
    }

    with connection.cursor() as c:
        c.execute(
            """
            SELECT regional_area_manager, regional_vp_sr_vp
              FROM web_ai.vw_property_source_of_truth
             WHERE property_code = %s
               AND is_current_flag = 'Y'
             LIMIT 1
            """,
            [property_code],
        )
        row = c.fetchone()
    if not row:
        return out
    rm_name, rvp_name = row

    rm_email = _find_email_by_full_name(rm_name) if rm_name else None
    rvp_email = _find_email_by_full_name(rvp_name) if rvp_name else None
    out['rm_email'] = rm_email
    out['svp_email'] = rvp_email

    rm_rule = get_count_rule('RM', status)
    rvp_rule = get_count_rule('SVP_RVP', status)

    if rm_email and rm_rule:
        out['rm_status'], out['rm_last_visit'] = _compute_dot(
            property_code, rm_email, on_date, rm_rule
        )
    if rvp_email and rvp_rule:
        out['svp_status'], out['svp_last_visit'] = _compute_dot(
            property_code, rvp_email, on_date, rvp_rule
        )
    if red:
        pres_email = get_president_email()
        pres_rule = get_count_rule('President', 'red')
        if pres_email and pres_rule:
            out['president_red_status'], out['president_last_visit'] = _compute_dot(
                property_code, pres_email, on_date, pres_rule
            )
    return out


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
            """,
            [property_code, email.lower(), window_start, on_date],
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
            """,
            [pres_email, window_start, on_date],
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
