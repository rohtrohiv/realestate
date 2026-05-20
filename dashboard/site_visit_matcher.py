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

# Property # tokens that are placeholders/non-properties and should never
# produce an unmatched row. Add new entries when Theresa flags additional
# placeholder codes RMs are using.
#   '100' — used for "Olympus Property" / "Leadership Conference" / corporate
#           weeks (per Theresa 2026-05-18).
#   '0'   — used for full-week placeholders like Leadership Retreat with no
#           actual property visits (per Theresa 2026-05-19, Samantha Mendoza).
_ALWAYS_IGNORE_PROPERTY_CODES: set[str] = {
    '100',
    '0', '00', '000',
}


_ADMIN_DAY_RE = re.compile(
    # Catches: "Admin", "Admin Day", "Admin. Day", "Admin All Day",
    # "Admin Office Day", "Admin in the AM/PM", "Travel Day - Admin".
    # Word boundary on the left; on the right we accept punctuation +
    # optional qualifiers like "all day", "office day", "in the am".
    r"\badmin(?:\s*[\.\-:]?\s*(?:all\s*day|office\s*day|day|in\s*the\s*a\.?m\.?|in\s*the\s*p\.?m\.?))?\b",
    re.IGNORECASE,
)

# Non-visit row tokens — when these appear in the Property # or Property Name
# column, the row is a legitimate "no site visit this day" entry, not a parse
# failure. The matcher skips them silently (no unmatched row logged).
#   PTO            — personal time off (per Theresa 2026-05-18)
#   OOO / Out      — out of office variants
#   Holiday        — company holiday
#   Vacation / Sick — generic time-off labels
#   Training / Conference / Leadership Conference / Travel — off-site days
_NON_VISIT_RE = re.compile(
    # Order matters: longer phrases first so 'out of office' doesn't get split
    # into 'out' + 'of' + 'office' by greedy backtracking. Word boundaries on
    # both sides keep us from chopping up real property names.
    # `leadership` covers "Florida Leadership", "Regional Leadership", etc.
    # which RMs sometimes use in lieu of "Leadership Conference".
    r"\b("
    r"out\s*of\s*office"
    r"|leadership\s*conference"
    r"|will\s*add\s*when\s*available"      # placeholder text
    r"|to\s*be\s*determined"                # "TBD" longform
    r"|pending\s*regional\s*need"           # RMs use this when waiting on assignment
    r"|leadership"
    r"|conference"
    r"|training"
    r"|holiday"
    r"|vacation"
    r"|travel(?:ing|ling)?"                # also catches "Traveling to ..."
    r"|interviews?"                         # "Pack 2 Interviews", "Team Interviews"
    r"|field\s*trip"                        # "Sons Field Trip"
    r"|closed"                              # "HOLIDAY - CLOSED"
    r"|disneyworld"                         # Leadership Retreat venue (Theresa 2026-05-19)
    r"|disney\s*world"                      # space variant
    r"|retreat"                             # Leadership Retreat / corporate retreat
    r"|placeholder"
    r"|tbd"
    r"|sick"
    r"|pto"
    r"|ooo"
    r"|off"
    r")\b",
    re.IGNORECASE,
)


def _is_only_non_visit_token(cell: str) -> bool:
    """True when the cell contains ONLY non-visit text (Admin, PTO, etc.)
    with no property number or other meaningful content.

    Examples (True → skip the row):
      ''                              → True (empty)
      'Admin Day'                     → True
      'PTO'                           → True
      'Out of Office'                 → True
      'Admin.'                        → True
      '  ADMIN DAY  '                 → True

    Examples (False → keep the row, try to resolve a property):
      'Admin - 362'                   → False (digits remain after stripping admin)
      'Admin in the AM - Site Visit'  → False (real subject after stripping admin)
      '362'                           → False (no non-visit token at all)
      'Avenue 25'                     → False (real property name)
    """
    s = (cell or '').strip()
    if not s:
        return True
    # Pass 1: Strip every non-visit phrase (PTO / OOO / Holiday / ...) and the
    # Admin Day phrase. Whatever remains is "meaningful content".
    s2 = _ADMIN_DAY_RE.sub(' ', s)
    s2 = _NON_VISIT_RE.sub(' ', s2)
    # Drop punctuation + extra whitespace.
    s2 = re.sub(r"[\s\-_,\.:/\\&+()\[\]]", '', s2)
    if s2 == '':
        return True
    # Pass 2: handle cells where a state / region word qualifies a non-visit
    # keyword. Examples: "Florida Leadership", "Regional Training",
    # "Pack 2 Interviews" (single digit, not a property code).
    # Rule: cell has no PROPERTY-CODE-LIKE digit run (\d{2,4}) AND contains a
    # non-visit keyword → treat as non-visit. We allow single digits like
    # "Pack 2" through because they're not property codes (codes are 2-4 digits).
    if not re.search(r'\b\d{2,4}\b', s) and (_NON_VISIT_RE.search(s) or _ADMIN_DAY_RE.search(s)):
        return True
    return False


# ── Cache ────────────────────────────────────────────────────────────────────

_CACHE_TTL_SECONDS = 300
_cache: dict = {
    "sot": None,        # list of (property_code, lower(community_name), original_community_name)
    "sot_ts": 0.0,
    "disposed": None,   # tuple({codes}, {lower(names)}) for is_current_flag != 'Y'
    "disposed_ts": 0.0,
}


def _load_disposed_set() -> tuple[set[int], set[str]]:
    """Cached: codes + lowercased community names for properties whose master
    row is no longer current (sold / no-longer-managed). Used to silently
    skip weekly-plan rows that reference a disposed property — those rows
    are stale carryover from before the disposition landed and shouldn't
    clog the unmatched queue. Per Theresa 2026-05-20.
    """
    now = time.time()
    if _cache["disposed"] is not None and now - _cache["disposed_ts"] < _CACHE_TTL_SECONDS:
        return _cache["disposed"]
    with connection.cursor() as c:
        c.execute(
            """
            SELECT property_id, property_name, disposition_date, is_current_flag
              FROM analytics.dim_real_estate_owned_managed_property_stage
             WHERE is_current_flag <> 'Y' OR disposition_date IS NOT NULL
            """
        )
        codes: set[int] = set()
        names: set[str] = set()
        for pid, pname, _disp, _flag in c.fetchall():
            if pid is not None:
                try:
                    codes.add(int(pid))
                except (TypeError, ValueError):
                    pass
            if pname:
                names.add(pname.strip().lower())
    out = (codes, names)
    _cache["disposed"] = out
    _cache["disposed_ts"] = now
    return out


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
    _cache["disposed"] = None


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


def _clean_cell(s: str) -> str:
    """Decode HTML entities and strip non-breaking-space residue from a cell.

    Outlook bodies occasionally arrive with literal `&nbsp;` text (rather than
    actual U+00A0 characters) — most commonly when the body is double-encoded
    upstream. We also see orphan `nbsp;` sequences (leading `&` swallowed).
    Both forms slip past the cadence rules because they look non-empty.

    This helper turns any of those forms into a real space, then collapses
    whitespace. Called on every cell value before classification so the rest
    of the parser only ever sees clean text.
    """
    if not s:
        return ''
    import html as _html
    out = _html.unescape(s)
    # Re-run unescape in case the body was double-encoded.
    out = _html.unescape(out)
    # Strip any orphan `nbsp;` / `&nbsp;` text that survived decoding.
    out = re.sub(r"&?nbsp;?", " ", out, flags=re.IGNORECASE)
    # Replace real non-breaking-space + zero-width joiners with plain space.
    out = out.replace(' ', ' ').replace('​', '')
    # Collapse whitespace.
    out = re.sub(r"\s+", " ", out).strip()
    return out


def _build_row_dict(texts: list[str]) -> Optional[dict]:
    """Build a row dict from cells starting with the day name.

    Expected: [day, property#, property_name, description]
    Tolerant of fewer columns.
    """
    # Clean every cell of HTML-entity residue before classification.
    texts = [_clean_cell(t) for t in texts]
    day_name = (texts[0] or '').strip().lower()
    if day_name not in _WEEKDAY_INDEX:
        return None
    prop_code_raw = (texts[1] if len(texts) > 1 else '').strip()
    prop_name_raw = (texts[2] if len(texts) > 2 else '').strip()
    description    = (texts[3] if len(texts) > 3 else '').strip()

    # Skip non-visit rows: blank, Admin Day, PTO, OOO, Holiday, Vacation, etc.
    # These are legitimate "no site visit this day" entries and should NOT be
    # logged as unmatched.
    #
    # IMPORTANT: a non-visit token is only a skip signal when it's the WHOLE
    # cell content (no real property number or name alongside it). Examples:
    #   'Admin Day'        → SKIP (whole-cell admin)
    #   'PTO'              → SKIP (whole-cell PTO)
    #   'Admin - 362'      → KEEP (admin is just a prefix; 362 is a real visit)
    #   'Site Visit (PTO half-day)' → KEEP (real subject, PTO is just context)
    # The whole-cell check uses _is_only_non_visit_token() which strips the
    # non-visit word and any punctuation/whitespace, then verifies nothing
    # property-like (digits or real letters) remains.
    if not prop_code_raw and not prop_name_raw:
        return None
    if _is_only_non_visit_token(prop_code_raw) and _is_only_non_visit_token(prop_name_raw):
        return None
    # PTO / OOO / Holiday / etc. in EITHER the Property # OR the Property
    # Name column → skip the whole row regardless of what's in the other
    # column.
    #   - When code is the non-visit token, the name typically describes where
    #     the RM is during time-off ("Transfer to Seattle", "Doctor Appt").
    #   - When name is the non-visit token, the code is usually a destination
    #     city ("Orlando" → "Leadership conference") or a travel keyword.
    # Either way the row is not a property visit. Per Theresa 2026-05-20.
    if _is_only_non_visit_token(prop_code_raw):
        return None
    if _is_only_non_visit_token(prop_name_raw):
        return None
    # Skip rows that have no real property identifier anywhere — Property Name
    # is blank AND Property # has no 2–4 digit code we could resolve. These
    # are typically event/job-fair / off-site placeholders ("NORTH PHOENIX JOB
    # FAIR", street addresses we can't parse, etc.) and shouldn't clog the
    # unmatched queue. Per Theresa 2026-05-20.
    if not prop_name_raw.strip() and not re.search(r'\b\d{2,4}\b', prop_code_raw or ''):
        return None
    # Always-ignore property codes — placeholders RMs use for non-visit weeks
    # (e.g. '100' = corporate / leadership conference per Theresa 2026-05-18).
    if prop_code_raw.strip() in _ALWAYS_IGNORE_PROPERTY_CODES:
        return None
    # Skip rows that reference a property that's no longer in our portfolio
    # (sold / management ended). RMs sometimes leave the row in the weekly
    # plan for a week or two after the disposition lands; those entries
    # shouldn't clog the unmatched queue. Per Theresa 2026-05-20.
    try:
        disposed_codes, disposed_names = _load_disposed_set()
        # By exact property code
        digit_run = re.search(r'\b(\d{2,4})\b', prop_code_raw or '')
        if digit_run and int(digit_run.group(1)) in disposed_codes:
            return None
        # By community name (lowercased exact match)
        name_lc = (prop_name_raw or '').strip().lower()
        if name_lc and name_lc in disposed_names:
            return None
    except Exception:
        # Don't let a DB hiccup break parsing — fall through and let the row
        # take its normal path to unmatched if anything goes wrong.
        pass
    # Description-driven skip — when Property # is empty OR non-visit-only,
    # AND Description carries a non-visit keyword (e.g. "Team Interviews" for
    # new-property scouting per Theresa 2026-05-18), the row is a no-track
    # entry even if Property Name carries a real-looking name (the property
    # isn't activated yet, so the name won't resolve in SOT either).
    #
    # Examples (skip):
    #   code='',                  name='Olympus at The Woodlands', desc='Team Interviews'
    #   code='Pack 2 Interviews', name='The Grove',                desc='Pack 2 Interviews'
    # Example (keep):
    #   code='362',               name='Avenue 25',                desc='Team Interviews'
    #     — has a real property #, the description is just context.
    code_blank_or_skip = (not prop_code_raw.strip()) or _is_only_non_visit_token(prop_code_raw)
    if code_blank_or_skip and (
        _NON_VISIT_RE.search(description) or _ADMIN_DAY_RE.search(description)
    ):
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
      1.  If prop_code_token is purely numeric, look up in SOT.
      1b. If prop_code_token STARTS with 2-4 digits (e.g. "183 Olympus 7th
          Street"), use the leading digits as the code. RMs sometimes pack the
          property # and name into the same column.
      2.  Else fuzzy match prop_name_token against SOT community_name (cutoff 0.80).
      3.  Else substring containment check (longest wins).
      4.  Return (None, None, {...}) if no match.
    """
    sot = _load_sot()
    code_to_name = {pc: orig for pc, _, orig in sot}
    sot_codes = set(code_to_name.keys())

    # 1. Strict code — whole cell is just digits
    if prop_code_token:
        m = re.fullmatch(r'\s*(\d{2,4})\s*', prop_code_token)
        if m:
            code = int(m.group(1))
            if code in sot_codes:
                return code, code_to_name[code], {'matched_via': 'strict_code', 'code': code}

    # 1b. Leading-digit code — cell starts with 2-4 digits followed by a name.
    # Example: "183 Olympus 7th Street" → 183 (Olympus 7th Street Station).
    # Only fires when the digits resolve to a real SOT property.
    if prop_code_token:
        m = re.match(r'^\s*(\d{2,4})\b', prop_code_token)
        if m:
            code = int(m.group(1))
            if code in sot_codes:
                return code, code_to_name[code], {'matched_via': 'leading_digit', 'code': code}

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
        # Split multi-property cells like '362/703' + 'Avenue/Monte' into
        # parallel sub-tokens. One row becomes N matched visits when an RM
        # blocks two communities on the same day.
        for code_tok, name_tok in _split_multi_property_tokens(
            row['property_token'], row['property_name_token']
        ):
            code, name, debug = resolve_property(code_tok, name_tok)
            if code is None:
                unmatched.append({
                    'day_name': row['day_name'],
                    'visit_date': visit_date,
                    'property_token': code_tok,
                    'property_name_token': name_tok,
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


# Multi-property splitter for weekly-plan rows like '362/703' or '701, 702'.
_MULTI_SPLIT_RE = re.compile(r'\s*(?:/|,|&|\band\b|\+)\s*', re.IGNORECASE)
# Numeric-range splitter: '330-331' → ['330','331']. Only fires when BOTH
# sides are pure digits so we don't accidentally split hyphenated names like
# 'Eight-Hundred Olympus'.
_NUM_RANGE_RE = re.compile(r'^\s*(\d{2,4})\s*-\s*(\d{2,4})\s*$')


def _split_multi_property_tokens(code_token: str,
                                  name_token: str) -> list[tuple[str, str]]:
    """Split a multi-property cell into per-property (code, name) pairs.

    Handles RM-typed plan rows that pack two properties into one day, e.g.:
      code_token = '362/703', name_token = 'Avenue/Monte'
        → [('362', 'Avenue'), ('703', 'Monte')]

      code_token = '701, 702', name_token = 'Waterford/Sierra'
        → [('701', 'Waterford'), ('702', 'Sierra')]

      code_token = '330-331', name_token = ''
        → [('330', ''), ('331', '')]   (numeric-only hyphen treated as comma)

    Pairing is positional: 1st code with 1st name, 2nd code with 2nd name, etc.
    If the lists are different lengths (e.g. code splits to 2, name doesn't),
    the shorter side falls back to the original full token for the missing
    slot — so the resolver still has a chance to fuzzy-match.

    A token with no separator just returns one pair (same as before).
    """
    code_raw = (code_token or '').strip()
    name_raw = (name_token or '').strip()

    # Numeric-only hyphen ranges: split '330-331' first so the standard splitter
    # below sees a comma-separated list.
    rng_match = _NUM_RANGE_RE.match(code_raw)
    if rng_match:
        code_raw = f"{rng_match.group(1)},{rng_match.group(2)}"

    # Period-between-digits separator: '302.306' → '302,306'. Per Theresa
    # 2026-05-19, RMs sometimes type 'NNN.NNN' to list two properties on one
    # day. Property codes are integers so a period between digits is always
    # a separator, never a decimal.
    code_raw = re.sub(r'(\d)\s*\.\s*(\d)', r'\1,\2', code_raw)

    code_parts = [p for p in _MULTI_SPLIT_RE.split(code_raw) if p] or ['']
    name_parts = [p for p in _MULTI_SPLIT_RE.split(name_raw) if p] or ['']
    # Most rows = single property, single name — short-circuit.
    if len(code_parts) == 1 and len(name_parts) == 1:
        return [(code_raw, name_raw)]
    n = max(len(code_parts), len(name_parts))
    pairs: list[tuple[str, str]] = []
    for i in range(n):
        c = code_parts[i] if i < len(code_parts) else code_raw
        n_ = name_parts[i] if i < len(name_parts) else name_raw
        pairs.append((c.strip(), n_.strip()))
    return pairs


# ── Backwards-compat shim ────────────────────────────────────────────────────
# These were the Phase 2 entry points. They now return "no match" — preserved
# only so any lingering imports don't crash. New callers should use
# parse_weekly_plan() instead.

def match_property(subject: str) -> tuple[Optional[int], Optional[str], dict]:
    return None, None, {'reason': 'phase 4: subject-only matching disabled'}


def match_multi_properties(subject: str, rm_email: Optional[str] = None) -> list:
    return []
