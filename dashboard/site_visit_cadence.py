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
    Tiers: 'President' | 'SVP' | 'RVP' | 'RM' | 'BM'.

    The SVP vs RVP split comes from OllyEmployee.job_title of the person in
    the SOT regional_vp_sr_vp column.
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
    bm, bm_email, rm, rvp_or_svp = row

    if bm_email and bm_email.strip().lower() == email_lower:
        return 'BM'

    if rm:
        e = _find_email_by_full_name(rm)
        if e and e == email_lower:
            return 'RM'
    if rvp_or_svp:
        e = _find_email_by_full_name(rvp_or_svp)
        if e and e == email_lower:
            return _classify_vp_tier(rvp_or_svp) or 'RVP'
    return None


def _classify_vp_tier(full_name: str) -> Optional[str]:
    """Returns 'SVP' or 'RVP' based on the person's OllyEmployee.job_title.
    Defaults to 'RVP' when title is missing or unrecognized — RVP is the
    far more common assignment.
    """
    from .models import OllyEmployee
    if not full_name or not full_name.strip():
        return None
    parts = full_name.strip().split()
    if len(parts) < 2:
        return None
    first, last = parts[0], parts[-1]
    qs = OllyEmployee.objects.filter(first_name__iexact=first, last_name__iexact=last)
    e = qs.filter(employment_status__iexact='Active').first() or qs.first()
    if not e or not e.job_title:
        return 'RVP'
    title = e.job_title.lower()
    if 'senior vp' in title or 'sr. vp' in title or 'sr vp' in title or 'svp' in title:
        return 'SVP'
    return 'RVP'


def _find_email_by_full_name(full_name: str) -> Optional[str]:
    """Resolve a person name to an email address.

    Lookup order:
      1. OllyEmployee Active record (canonical, has correct casing).
      2. OllyEmployee any-status record (e.g., on leave but still working).
      3. Derived `firstname.lastname@olympusproperty.com` — Olympus's universal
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

    qs = OllyEmployee.objects.filter(first_name__iexact=first, last_name__iexact=last)
    e = qs.filter(employment_status__iexact='Active').first() or qs.first()
    if e and e.email and e.email.strip():
        return e.email.strip().lower()

    # Fallback: derive from name using company convention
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

    rm_name, vp_name = _lookup_rm_and_vp(property_code)
    rm_email = _find_email_by_full_name(rm_name) if rm_name else None
    vp_email = _find_email_by_full_name(vp_name) if vp_name else None
    vp_tier = _classify_vp_tier(vp_name) if vp_name else None
    out['rm_email'] = rm_email
    out['rm_name'] = rm_name

    rm_rule = get_count_rule('RM', status)
    if rm_email and rm_rule:
        out['rm_status'], out['rm_last_visit'] = _compute_dot(
            property_code, rm_email, on_date, rm_rule
        )

    if vp_email and vp_tier:
        # Populate the column matching the VP's actual tier (RVP or SVP)
        rule = get_count_rule(vp_tier, status)
        if rule:
            dot_status, dot_last = _compute_dot(property_code, vp_email, on_date, rule)
            if vp_tier == 'SVP':
                out['svp_status'], out['svp_last_visit'] = dot_status, dot_last
                out['svp_email'] = vp_email
                out['svp_name'] = vp_name
            else:
                out['rvp_status'], out['rvp_last_visit'] = dot_status, dot_last
                out['rvp_email'] = vp_email
                out['rvp_name'] = vp_name

    if red:
        pres_email = get_president_email()
        pres_rule = get_count_rule('President', 'red')
        if pres_email and pres_rule:
            out['president_red_status'], out['president_last_visit'] = _compute_dot(
                property_code, pres_email, on_date, pres_rule
            )
    return out


def _lookup_rm_and_vp(property_code: int) -> tuple[Optional[str], Optional[str]]:
    """Returns (regional_area_manager_name, regional_vp_sr_vp_name) for a property."""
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
        return (None, None)
    return (row[0], row[1])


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
            """,
            [today, today, property_code, email.lower(), win_start, win_end],
        )
        actual, scheduled, last_visit = c.fetchone()
    return int(actual or 0), int(scheduled or 0), last_visit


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
                'by_month': {'2026-05': 'green', '2026-06': 'red'}},
        'rvp': {...same shape...},
        'svp': {...same shape...},
      }
    None values mean "no person assigned" or "no rule" — UI renders as grey '—'.
    """
    if on_date is None:
        on_date = date.today()
    if not months:
        months = [(on_date.year, on_date.month)]

    rm_name, vp_name = _lookup_rm_and_vp(property_code)
    rm_email = _find_email_by_full_name(rm_name) if rm_name else None
    vp_email = _find_email_by_full_name(vp_name) if vp_name else None
    vp_tier = _classify_vp_tier(vp_name) if vp_name else None  # 'SVP' or 'RVP'

    out = {
        'red_now': is_red_property(property_code, on_date),
        'rm':  {'name': rm_name, 'email': rm_email, 'aggregate': None, 'by_month': {}},
        'rvp': {'name': None,    'email': None,    'aggregate': None, 'by_month': {}},
        'svp': {'name': None,    'email': None,    'aggregate': None, 'by_month': {}},
    }
    if vp_tier == 'SVP':
        out['svp'] = {'name': vp_name, 'email': vp_email, 'aggregate': None, 'by_month': {}}
    elif vp_tier == 'RVP':
        out['rvp'] = {'name': vp_name, 'email': vp_email, 'aggregate': None, 'by_month': {}}

    today = on_date

    def fill_role(role_key: str, role: str, email: Optional[str]):
        if not email:
            return
        for (yr, mo) in months:
            month_key = f"{yr:04d}-{mo:02d}"
            win_start, win_end = _month_window(yr, mo)
            # Red List status at end-of-window
            status_word = 'red' if is_red_property(property_code, win_end) else 'standard'
            rule = get_count_rule(role, status_word)
            if not rule:
                continue
            actual, scheduled, _last = _count_visits_in_window(
                property_code, email, win_start, win_end
            )
            out[role_key]['by_month'][month_key] = _month_dot_status(
                actual, scheduled, rule['expected_count'], win_end, today
            )
        out[role_key]['aggregate'] = _aggregate_status(out[role_key]['by_month'])

    fill_role('rm', 'RM', rm_email)
    if vp_tier == 'SVP':
        fill_role('svp', 'SVP', vp_email)
    elif vp_tier == 'RVP':
        fill_role('rvp', 'RVP', vp_email)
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

    # Resolve person from SOT for this role
    rm_name, vp_name = _lookup_rm_and_vp(property_code)
    person_name = None
    person_email = None
    if role == 'RM':
        person_name = rm_name
        person_email = _find_email_by_full_name(rm_name) if rm_name else None
    elif role == 'RVP':
        if _classify_vp_tier(vp_name) == 'RVP':
            person_name = vp_name
            person_email = _find_email_by_full_name(vp_name) if vp_name else None
    elif role == 'SVP':
        if _classify_vp_tier(vp_name) == 'SVP':
            person_name = vp_name
            person_email = _find_email_by_full_name(vp_name) if vp_name else None
    elif role == 'President':
        person_name = 'Lisa Clark'
        person_email = get_president_email()

    status_word_red = 'red' if is_red_property(property_code, win_end) else 'standard'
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

    actual = scheduled = 0
    last_visit = None
    visit_dates: list[str] = []
    if person_email:
        actual, scheduled, last_visit = _count_visits_in_window(
            property_code, person_email, win_start, win_end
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
                 ORDER BY d.visit_date_only
                """,
                [property_code, person_email.lower(), win_start, win_end],
            )
            visit_dates = [r[0].isoformat() for r in c.fetchall()]

    expected = rule['expected_count']
    combined = actual + scheduled
    missing = max(0, expected - combined)
    status_color = _month_dot_status(actual, scheduled, expected, win_end, today)
    status_word = {'green': 'ON TRACK', 'yellow': 'DRIFTING', 'red': 'BEHIND'}.get(status_color, '—')

    days_ago = None
    if last_visit:
        days_ago = (today - last_visit).days

    # Generate human-readable missing-slot bullets
    missing_slots = _missing_slots(rule, visit_dates, win_start, win_end, today)

    return {
        'person': {'name': person_name, 'email': person_email, 'role': role},
        'rule': {
            'expectation': rule['expectation'],
            'expected_count': rule['expected_count'],
            'period_days': rule['period_days'],
        },
        'counts': {'actual': actual, 'scheduled': scheduled, 'missing': missing},
        'last_visit': last_visit.isoformat() if last_visit else None,
        'days_ago': days_ago,
        'missing_slots': missing_slots,
        'status_word': status_word,
        'status_color': status_color,
        'visit_dates': visit_dates,
        'month_label': month_label,
    }


def _missing_slots(rule: dict, visit_dates: list[str],
                    win_start: date, win_end: date, today: date) -> list[str]:
    """Human-readable bullets describing where in the period there are gaps.
    For RM bi-weekly (period_days=14), checks each 14-day slot in the month.
    For monthly/quarterly/annual rules, returns at most one summary bullet.
    """
    expected = rule['expected_count']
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
        bullets.append(f"No visits in {win_start:%B}")

    if period_days <= 14:
        # For bi-weekly + weekly, walk through 14-day slots
        slot = win_start
        while slot <= win_end:
            slot_end = min(slot + timedelta(days=period_days - 1), win_end)
            in_slot = [d for d in visit_dates if slot.isoformat() <= d <= slot_end.isoformat()]
            if not in_slot:
                bullets.append(f"No visits {md(slot)}-{md(slot_end)}")
            slot = slot_end + timedelta(days=1)
    else:
        # Annual / quarterly — single summary
        if actual + scheduled < expected:
            bullets.append(
                f"{expected - actual - scheduled} visit(s) still needed before {md(win_end)}"
            )

    return bullets[:6]  # cap at 6 bullets to keep modal readable
