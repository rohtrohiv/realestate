"""Parser for the Weekly Site Visit Plan format (Theresa-mandated convention).

Going forward, RMs are required to log site visits via a single weekly Outlook
calendar event:
  - Title: "Weekly Site Visit Plan"
  - Mon-Fri, All Day
  - Body contains a table:
        Day        | Property #  | Property Name      | Description
        Monday     | Admin Day   |                    |
        Tuesday    | 118         | Olympus Las Colinas| Paint Color Review
        Wednesday  | 117         | The Davis          | Site Visit
        Thursday   | 116         | Olympus Woodbridge | Site Visit
        Friday     | Admin Day   |                    |

Each row with a property # OR property name produces ONE SiteVisit row dated
to that day-of-the-week. "Admin Day" rows are skipped. The Description column
becomes the visit_type/notes.

Per Theresa 2026-05-07: this is a HARD CUTOVER. Old subject formats
("Tessera Site Visit", "Site Visit - 138", etc.) are no longer ingested.
"""
from __future__ import annotations

import difflib
import re
import time
from datetime import date, timedelta
from typing import Optional

from django.db import connection


# ── Subject gate ──────────────────────────────────────────────────────────────

# Only events with this exact phrase in the subject are ingested.
_WEEKLY_SUBJECT_RE = re.compile(r"\bweekly\s+site\s+visit\s+plan\b", re.IGNORECASE)


def is_weekly_plan_subject(subject: str) -> bool:
    """True if this event is a Weekly Site Visit Plan candidate."""
    return bool(subject and _WEEKLY_SUBJECT_RE.search(subject))


# ── Day-of-week mapping ───────────────────────────────────────────────────────

_WEEKDAY_INDEX = {
    'monday': 0, 'mon': 0,
    'tuesday': 1, 'tues': 1, 'tue': 1,
    'wednesday': 2, 'wed': 2,
    'thursday': 3, 'thurs': 3, 'thu': 3,
    'friday': 4, 'fri': 4,
    'saturday': 5, 'sat': 5,
    'sunday': 6, 'sun': 6,
}

_ADMIN_DAY_RE = re.compile(r"\badmin(\s*day)?\b", re.IGNORECASE)


# ── Cache ────────────────────────────────────────────────────────────────────

_CACHE_TTL_SECONDS = 300
_cache: dict = {
    "sot": None,        # list of (property_code, lower(community_name), original_community_name)
    "sot_ts": 0.0,
}


def _load_sot() -> list[tuple[int, str, str]]:
    """Cached: active non-dev properties from SOT.
    Returns (property_code, community_name_lower, community_name_original)."""
    now = time.time()
    if _cache["sot"] is not None and now - _cache["sot_ts"] < _CACHE_TTL_SECONDS:
        return _cache["sot"]
    with connection.cursor() as c:
        c.execute(
            """
            SELECT property_code, community_name
              FROM web_ai.vw_property_source_of_truth
             WHERE is_current_flag = 'Y'
               AND type <> 'Development'
               AND property_code IS NOT NULL
               AND community_name IS NOT NULL
            """
        )
        rows = []
        for pc, cn in c.fetchall():
            if pc is None:
                continue
            orig = (cn or "").strip()
            rows.append((int(pc), orig.lower(), orig))
    _cache["sot"] = rows
    _cache["sot_ts"] = now
    return rows


def invalidate_caches() -> None:
    """Call when SOT changes."""
    _cache["sot"] = None


# ── Body table parser ────────────────────────────────────────────────────────

def parse_plan_body(body_html: str) -> list[dict]:
    """Extract row dicts from the Weekly Site Visit Plan table body.

    Returns a list of {day_name, property_token, property_name_token, description}.
    Skips header rows, blank rows, and "Admin Day" rows. The day_name column
    is the only mandatory non-blank field; missing property # / name is OK
    (we'll resolve later).
    """
    if not body_html:
        return []

    try:
        from bs4 import BeautifulSoup
        soup = BeautifulSoup(body_html, 'html.parser')
        all_rows = soup.find_all('tr')
        parsed: list[dict] = []
        for tr in all_rows:
            cells = tr.find_all(['td', 'th'])
            if not cells:
                continue
            texts = [(c.get_text(' ', strip=True) or '').strip() for c in cells]
            row = _classify_row(texts)
            if row:
                parsed.append(row)
        return parsed
    except ImportError:
        # bs4 should always be present; defensive fallback
        return _parse_body_via_regex(body_html)


def _classify_row(texts: list[str]) -> Optional[dict]:
    """Take a list of cell texts and classify it as a data row, header, or junk."""
    if not texts:
        return None
    # Detect header row: first cell is empty or "Day" or table column labels
    first = (texts[0] or '').strip().lower()
    # Header-row detection: contains "property" or "description"
    joined = ' '.join(t.lower() for t in texts)
    if 'property #' in joined and 'property name' in joined:
        return None
    if first == 'day' or first == '':
        # Might still be a data row if remaining cells have a day name
        # Outlook sometimes inserts empty leading TD cells — search for day name
        day_idx = _find_day_index(texts)
        if day_idx is None:
            return None
        # Re-anchor: use day_idx as col 0
        adjusted = texts[day_idx:]
        return _build_row_dict(adjusted)
    if first not in _WEEKDAY_INDEX:
        return None
    return _build_row_dict(texts)


def _find_day_index(texts: list[str]) -> Optional[int]:
    for i, t in enumerate(texts):
        if (t or '').strip().lower() in _WEEKDAY_INDEX:
            return i
    return None


def _build_row_dict(texts: list[str]) -> Optional[dict]:
    """Build a row dict from cells starting with the day name.

    Expected: [day, property#, property_name, description]
    Tolerant of fewer columns.
    """
    day_name = (texts[0] or '').strip().lower()
    if day_name not in _WEEKDAY_INDEX:
        return None
    prop_code_raw = (texts[1] if len(texts) > 1 else '').strip()
    prop_name_raw = (texts[2] if len(texts) > 2 else '').strip()
    description    = (texts[3] if len(texts) > 3 else '').strip()

    # Skip Admin Day / blank rows
    if not prop_code_raw and not prop_name_raw:
        return None
    if _ADMIN_DAY_RE.search(prop_code_raw or '') or _ADMIN_DAY_RE.search(prop_name_raw or ''):
        return None

    return {
        'day_name': day_name,
        'property_token': prop_code_raw,
        'property_name_token': prop_name_raw,
        'description': description or 'Site Visit',
    }


def _parse_body_via_regex(body_html: str) -> list[dict]:
    """Fallback parser if bs4 isn't available. Crude — expects standard Outlook HTML."""
    # Strip tags but keep cell boundaries
    rows_raw = re.split(r'</?tr[^>]*>', body_html, flags=re.IGNORECASE)
    parsed: list[dict] = []
    for raw in rows_raw:
        cells = re.split(r'</?td[^>]*>|</?th[^>]*>', raw, flags=re.IGNORECASE)
        texts = [re.sub(r'<[^>]+>', '', c).strip() for c in cells if c]
        # Drop empty cells from formatting whitespace
        texts = [t for t in texts if t]
        if not texts:
            continue
        row = _classify_row(texts)
        if row:
            parsed.append(row)
    return parsed


# ── Property resolution ──────────────────────────────────────────────────────

def resolve_property(prop_code_token: str, prop_name_token: str) -> tuple[Optional[int], Optional[str], dict]:
    """Resolve a (#, name) pair to (property_code, canonical_name, debug_info).

    Strategy:
      1. If prop_code_token is purely numeric, look up in SOT.
      2. Else fuzzy match prop_name_token against SOT community_name (cutoff 0.80).
      3. Else substring containment check (longest wins).
      4. Return (None, None, {...}) if no match.
    """
    sot = _load_sot()
    code_to_name = {pc: orig for pc, _, orig in sot}
    sot_codes = set(code_to_name.keys())

    # 1. Strict code
    if prop_code_token:
        m = re.fullmatch(r'\s*(\d{2,4})\s*', prop_code_token)
        if m:
            code = int(m.group(1))
            if code in sot_codes:
                return code, code_to_name[code], {'matched_via': 'strict_code', 'code': code}

    # 2. Fuzzy on name
    name_norm = (prop_name_token or '').strip().lower()
    if name_norm:
        candidates = [cn_lower for _, cn_lower, _ in sot]
        lower_to_code = {cn_lower: pc for pc, cn_lower, _ in sot}
        close = difflib.get_close_matches(name_norm, candidates, n=1, cutoff=0.80)
        if close:
            cn_lower = close[0]
            pc = lower_to_code[cn_lower]
            return pc, code_to_name[pc], {'matched_via': 'fuzzy', 'fuzzy_target': code_to_name[pc]}

        # 3. Substring containment (longest match wins)
        if len(name_norm) >= 4:
            hits = []
            for pc, cn_lower, orig in sot:
                cn_stripped = re.sub(r'^(the|olympus|olympus at|at)\s+', '', cn_lower).strip()
                if (name_norm in cn_lower or name_norm in cn_stripped or
                        cn_stripped in name_norm):
                    hits.append((len(cn_stripped), pc, orig))
            if hits:
                hits.sort(reverse=True)
                _, pc, orig = hits[0]
                return pc, orig, {'matched_via': 'substring', 'fuzzy_target': orig}

    return None, None, {'reason': 'no match',
                         'code_token': prop_code_token[:40],
                         'name_token': prop_name_token[:40]}


# ── Top-level: parse a Weekly Site Visit Plan event ───────────────────────────

def parse_weekly_plan(subject: str, body_html: str,
                      week_start: date) -> tuple[list[dict], list[dict]]:
    """Parse a Weekly Site Visit Plan calendar event into per-day visit rows.

    Inputs:
      subject     — Outlook subject (must contain "Weekly Site Visit Plan")
      body_html   — Outlook body content (HTML)
      week_start  — date of Monday for this week (caller computes from event.start)

    Returns (matched_visits, unmatched_rows):
      matched_visits = [
        {
          'visit_date': date,      # the specific weekday's date
          'day_name': 'tuesday',
          'property_code': int,
          'property_name': str,
          'description': str,      # raw description from the row (e.g., 'Paint Color Review')
        },
        ...
      ]
      unmatched_rows = [
        {
          'day_name': str,
          'visit_date': date,
          'property_token': str,
          'property_name_token': str,
          'description': str,
          'reason': str,
        },
        ...
      ]

    The caller (sync_site_visits) writes matched rows to web_ai.site_visit and
    unmatched rows to web_ai.site_visit_unmatched.
    """
    if not is_weekly_plan_subject(subject):
        return [], []

    rows = parse_plan_body(body_html)
    matched: list[dict] = []
    unmatched: list[dict] = []

    for row in rows:
        weekday_idx = _WEEKDAY_INDEX[row['day_name']]
        visit_date = week_start + timedelta(days=weekday_idx)
        code, name, debug = resolve_property(row['property_token'], row['property_name_token'])
        if code is None:
            unmatched.append({
                'day_name': row['day_name'],
                'visit_date': visit_date,
                'property_token': row['property_token'],
                'property_name_token': row['property_name_token'],
                'description': row['description'],
                'reason': debug.get('reason') or 'no match',
            })
        else:
            matched.append({
                'visit_date': visit_date,
                'day_name': row['day_name'],
                'property_code': code,
                'property_name': name,
                'description': row['description'],
            })

    return matched, unmatched


# ── Backwards-compat shim ────────────────────────────────────────────────────
# These were the Phase 2 entry points. They now return "no match" — preserved
# only so any lingering imports don't crash. New callers should use
# parse_weekly_plan() instead.

def match_property(subject: str) -> tuple[Optional[int], Optional[str], dict]:
    return None, None, {'reason': 'phase 4: subject-only matching disabled'}


def match_multi_properties(subject: str, rm_email: Optional[str] = None) -> list:
    return []
