"""Subject parser + property resolver for the Site Visit puller.

RMs format calendar entries inconsistently. Observed in production:
  "Site Visit - 138"            (preferred, code first)
  "Site Visit - Carrington"     (name after, with separator)
  "Tessera Site Visit"          (name BEFORE — most common)
  "Cielo on Gilbert Site Visit"
  "Ocio Site visit "            (trailing space, lowercase verb)
  "Andrew Kim/Seattle Site Visits" (plural, RM name first)

Resolution order:
  1. Strict code: any 2-4 digit token in the subject that's an active SOT property.
  2. Stored alias (web_ai.site_visit_alias) on the stripped payload.
  3. difflib.get_close_matches against active SOT community_name (cutoff 0.80).
  4. Substring containment (payload in cn or cn in payload), longest match wins.
  5. Return None -> caller logs to unmatched bucket.

SOT + alias caches are in-process with TTL 5 min, invalidated on alias create.
"""
from __future__ import annotations

import difflib
import re
import time
from typing import Optional

from django.db import connection

# ── Subject parsing ──────────────────────────────────────────────────────────

# 2-4 digit property code anywhere in the subject
_CODE_RE = re.compile(r"\b(\d{2,4})\b")

# Tokens to strip when deriving the property-identifier payload
_STRIP_TOKEN_RE = re.compile(r"\bsite\s*visits?\b", re.IGNORECASE)

# Trim leading/trailing punctuation + whitespace from payload
_TRIM_RE = re.compile(r"^[\s\-–—:/,.]+|[\s\-–—:/,.]+$")

# Common community-name prefixes to strip for substring comparison
_NAME_PREFIX_RE = re.compile(r"^(the|olympus|olympus at|at)\s+", re.IGNORECASE)


def _extract_payload(subject: str) -> str:
    """Strip 'Site Visit(s)' + surrounding punctuation; collapse whitespace."""
    s = _STRIP_TOKEN_RE.sub(" ", subject or "")
    s = _TRIM_RE.sub("", s).strip().lower()
    return re.sub(r"\s+", " ", s)


# ── Cache ────────────────────────────────────────────────────────────────────

_CACHE_TTL_SECONDS = 300  # 5 min
_cache: dict = {
    "sot": None,        # list of (property_code, lower(community_name), original_community_name)
    "sot_ts": 0.0,
    "aliases": None,    # dict alias_text(lower) -> property_code
    "aliases_ts": 0.0,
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


def _load_aliases() -> dict[str, int]:
    """Cached: alias_text -> property_code map from web_ai.site_visit_alias."""
    now = time.time()
    if _cache["aliases"] is not None and now - _cache["aliases_ts"] < _CACHE_TTL_SECONDS:
        return _cache["aliases"]
    with connection.cursor() as c:
        c.execute("SELECT alias_text, property_code FROM web_ai.site_visit_alias")
        out = {(r[0] or "").strip().lower(): int(r[1]) for r in c.fetchall()}
    _cache["aliases"] = out
    _cache["aliases_ts"] = now
    return out


def invalidate_caches() -> None:
    """Call when SOT or alias map changes (e.g., POST /alias/)."""
    _cache["sot"] = None
    _cache["aliases"] = None


def _load_rm_properties(rm_email: str) -> list[tuple[int, str, str]]:
    """Return active properties where this email is the RM or RVP/SVP.
    Returns (property_code, community_name_lower, community_name_original).
    Used by multi-property matching to narrow the candidate pool — RMs only
    visit properties they own, which dramatically reduces false matches.
    """
    if not rm_email:
        return []
    email = rm_email.strip().lower()
    # Resolve email -> name(s) via OllyEmployee, then name -> properties via SOT
    from dashboard.models import OllyEmployee
    qs = OllyEmployee.objects.filter(email__iexact=email)
    e = qs.filter(employment_status__iexact='Active').first() or qs.first()
    if not e:
        return []
    full_name = f"{e.first_name} {e.last_name}".strip()
    if not full_name:
        return []
    with connection.cursor() as c:
        c.execute(
            """
            SELECT property_code, community_name
              FROM web_ai.vw_property_source_of_truth
             WHERE is_current_flag = 'Y'
               AND type <> 'Development'
               AND property_code IS NOT NULL
               AND community_name IS NOT NULL
               AND (LOWER(regional_area_manager) = LOWER(%s)
                    OR LOWER(regional_vp_sr_vp) = LOWER(%s))
            """,
            [full_name, full_name],
        )
        out = []
        for pc, cn in c.fetchall():
            orig = (cn or "").strip()
            out.append((int(pc), orig.lower(), orig))
        return out


# ── Public API ────────────────────────────────────────────────────────────────

def match_property(subject: str) -> tuple[Optional[int], Optional[str], dict]:
    """Resolve an Outlook subject to (property_code, property_name, debug_info).

    Returns (None, None, {...}) if not resolvable; caller logs to unmatched bucket.
    The returned property_name is the *original-case* SOT community_name.
    """
    if not subject:
        return None, None, {"reason": "empty subject"}

    payload_norm = _extract_payload(subject)

    sot = _load_sot()
    sot_codes = {pc for pc, _, _ in sot}
    code_to_name = {pc: orig for pc, _, orig in sot}
    lower_to_code = {cn_lower: pc for pc, cn_lower, _ in sot}

    # 1. Strict code — first 2-4 digit token in subject that's an active property
    for m in _CODE_RE.finditer(subject):
        code = int(m.group(1))
        if code in sot_codes:
            return code, code_to_name[code], {"matched_via": "strict_code", "code": code}

    # 2. Stored alias on stripped payload
    if payload_norm:
        aliases = _load_aliases()
        if payload_norm in aliases:
            code = aliases[payload_norm]
            if code in code_to_name:
                return code, code_to_name[code], {"matched_via": "alias", "alias_text": payload_norm}
            return None, None, {"reason": "alias points to non-active property", "alias": payload_norm}

    # 3. Fuzzy match against SOT community names
    if payload_norm:
        candidates = list(lower_to_code.keys())
        close = difflib.get_close_matches(payload_norm, candidates, n=1, cutoff=0.80)
        if close:
            cn_lower = close[0]
            pc = lower_to_code[cn_lower]
            return pc, code_to_name[pc], {"matched_via": "fuzzy", "fuzzy_target": code_to_name[pc]}

        # 4. Substring containment — payload IS in community name (or vice versa).
        #    Skip very short payloads to avoid noise.
        if len(payload_norm) >= 4:
            hits = []  # (specificity_score, pc, original_name)
            for pc, cn_lower, orig in sot:
                cn_stripped = _NAME_PREFIX_RE.sub("", cn_lower).strip()
                if (payload_norm in cn_lower or
                    payload_norm in cn_stripped or
                    cn_stripped in payload_norm):
                    # Specificity: prefer longer community names (more specific match)
                    hits.append((len(cn_stripped), pc, orig))
            if len(hits) == 1:
                _, pc, orig = hits[0]
                return pc, orig, {"matched_via": "substring"}
            if len(hits) > 1:
                hits.sort(reverse=True)
                _, pc, orig = hits[0]
                return pc, orig, {
                    "matched_via": "substring_ambiguous",
                    "all_hits": [h[2] for h in hits[:5]],
                }

    return None, None, {"reason": "no match", "payload": payload_norm[:80]}


# ── Multi-property matching ───────────────────────────────────────────────────

# Phrases that signal a multi-property visit — split the subject on these
_MULTI_SPLITTERS = re.compile(r"\s*(?:,|&|\+|/|\band\b)\s*", re.IGNORECASE)

# Drop these tail clauses before splitting (they describe the *with whom*, not properties)
_TAIL_CLAUSE_RE = re.compile(
    r"\b(?:with|w/|alongside|joined by|along with|by|featuring)\s+.*$",
    re.IGNORECASE,
)


def match_multi_properties(subject: str, rm_email: Optional[str] = None) -> list[tuple[int, str, dict]]:
    """Resolve a subject like 'Montair, Stonepointe and 207 Site Visits with LivCor'
    into multiple (property_code, community_name, debug_info) tuples.

    Strategy:
      1. Strip 'Site Visit(s)' + tail clauses ('with X', 'by Y', etc.).
      2. Split remaining payload on ',', '&', '+', '/', 'and'.
      3. For each fragment: prefer the RM's own portfolio (passed in), then
         fall back to all active SOT.

    Returns [] if fewer than 2 fragments resolve — caller falls back to
    unmatched bucket. Skips empty fragments and the always-failing tail.
    """
    if not subject:
        return []

    # Strip site-visit token and tail-with clause
    s = _STRIP_TOKEN_RE.sub(" ", subject)
    s = _TAIL_CLAUSE_RE.sub("", s)
    s = _TRIM_RE.sub("", s).strip()

    fragments = [f.strip() for f in _MULTI_SPLITTERS.split(s) if f and f.strip()]
    if len(fragments) < 2:
        return []

    # Build candidate pool: RM portfolio first (high-confidence), then all SOT
    rm_pool = _load_rm_properties(rm_email) if rm_email else []
    sot_all = _load_sot()

    seen_codes: set[int] = set()
    matched: list[tuple[int, str, dict]] = []

    for frag in fragments:
        frag_norm = frag.strip().lower()
        if not frag_norm:
            continue

        # Strict code first (numeric fragment)
        m = _CODE_RE.fullmatch(frag.strip())
        if m:
            code = int(m.group(1))
            for pc, _, orig in sot_all:
                if pc == code and pc not in seen_codes:
                    seen_codes.add(pc)
                    matched.append((pc, orig, {"matched_via": "multi_strict_code", "fragment": frag}))
                    break
            continue

        # Try the RM pool first (substring + fuzzy)
        hit = _match_one_against(frag_norm, rm_pool, cutoff=0.75)
        if hit is None:
            # Broader: all of SOT
            hit = _match_one_against(frag_norm, sot_all, cutoff=0.80)
        if hit is not None:
            pc, orig, via = hit
            if pc not in seen_codes:
                seen_codes.add(pc)
                matched.append((pc, orig, {"matched_via": "multi_" + via, "fragment": frag}))

    # Only declare success if we resolved at least 2 distinct properties —
    # otherwise this is a single-property event that should fall through to
    # the unmatched bucket for normal triage.
    return matched if len(matched) >= 2 else []


def _match_one_against(frag_norm: str, pool: list[tuple[int, str, str]],
                        cutoff: float) -> Optional[tuple[int, str, str]]:
    """Try to match a single fragment against a candidate pool.
    Returns (property_code, original_name, via_tag) or None.
    """
    if not pool or not frag_norm:
        return None
    code_to_name = {pc: orig for pc, _, orig in pool}
    lower_to_code = {cn_lower: pc for pc, cn_lower, _ in pool}

    # Substring (longest-name wins for specificity)
    hits = []
    for pc, cn_lower, orig in pool:
        cn_stripped = _NAME_PREFIX_RE.sub("", cn_lower).strip()
        if (frag_norm in cn_lower or frag_norm in cn_stripped or
                cn_stripped in frag_norm or
                (len(cn_stripped) >= 4 and cn_stripped in frag_norm)):
            hits.append((len(cn_stripped), pc, orig))
    if hits:
        hits.sort(reverse=True)
        _, pc, orig = hits[0]
        return (pc, orig, "substring")

    # Fuzzy
    candidates = list(lower_to_code.keys())
    close = difflib.get_close_matches(frag_norm, candidates, n=1, cutoff=cutoff)
    if close:
        cn_lower = close[0]
        pc = lower_to_code[cn_lower]
        return (pc, code_to_name[pc], "fuzzy")

    return None
