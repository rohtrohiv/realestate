"""Subject parser + property resolver for the Site Visit puller.

Responsibility: take a free-text Outlook subject like "Site Visit - 138 - Carrington Oaks"
and resolve it to a (property_code, property_name) tuple, or return a debug-info
dict explaining why it didn't match. Caller (sync_site_visits) logs unmatched
events to web_ai.site_visit_unmatched.

Lookup order:
  1. Strict regex on property_code (digits) -> verify exists in SOT (active non-dev).
  2. Stored alias map (web_ai.site_visit_alias) on the normalized payload.
  3. Fuzzy match against SOT community_name (difflib, cutoff=0.85).
  4. Return None.

SOT + alias caches are in-process with TTL 5 min, invalidated on alias create.
"""
from __future__ import annotations

import difflib
import re
import time
from typing import Optional

from django.db import connection

# ── Subject regex ────────────────────────────────────────────────────────────
# Anchors on "Site Visit" prefix (case-insensitive), accepts -, –, or : separator.
# Two capture groups:
#   group(1) = property code if it leads with digits
#   group(2) = trailing free text (could be the property name, or after the code)
# We always pull the lowercased payload (everything after the prefix+sep) for alias lookup.
_SUBJECT_RE = re.compile(
    r"^\s*site\s*visit\s*[-–:]\s*(?:(\d{2,4})(?:\s*[-–:]\s*(.*))?|(.*))\s*$",
    re.IGNORECASE,
)

# ── Cache ────────────────────────────────────────────────────────────────────
_CACHE_TTL_SECONDS = 300  # 5 min
_cache: dict = {
    "sot": None,        # list of (property_code, lower(community_name))
    "sot_ts": 0.0,
    "aliases": None,    # dict alias_text(lower) -> property_code
    "aliases_ts": 0.0,
}


def _load_sot() -> list[tuple[int, str]]:
    """Cached: active non-dev properties from SOT."""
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
        rows = [(int(pc), (cn or "").strip().lower()) for pc, cn in c.fetchall() if pc is not None]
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


def _normalize(s: str) -> str:
    return (s or "").strip().lower()


def match_property(subject: str) -> tuple[Optional[int], Optional[str], dict]:
    """Resolve an Outlook subject to (property_code, property_name, debug_info).

    Returns (None, None, {...}) if not resolvable; caller logs to unmatched bucket.
    """
    if not subject:
        return None, None, {"reason": "empty subject"}

    m = _SUBJECT_RE.match(subject)
    if not m:
        return None, None, {"reason": "no Site Visit prefix"}

    code_str, trailing_after_code, trailing_only = m.group(1), m.group(2), m.group(3)
    payload = (trailing_after_code or trailing_only or "").strip()
    payload_norm = _normalize(payload)

    sot = _load_sot()
    sot_codes = {pc for pc, _ in sot}
    sot_names = {cn: pc for pc, cn in sot}

    # 1. Strict code match
    if code_str:
        code = int(code_str)
        if code in sot_codes:
            # Look up canonical name from SOT
            for pc, cn in sot:
                if pc == code:
                    return code, cn, {"matched_via": "strict_code"}
        else:
            return None, None, {"reason": f"code {code} not in active SOT", "code": code}

    # 2. Alias map (uses payload after stripping "Site Visit - ")
    if payload_norm:
        aliases = _load_aliases()
        if payload_norm in aliases:
            code = aliases[payload_norm]
            for pc, cn in sot:
                if pc == code:
                    return code, cn, {"matched_via": "alias", "alias_text": payload_norm}
            # Alias points to a code not in SOT — treat as unmatched
            return None, None, {"reason": "alias points to non-active property", "alias": payload_norm}

    # 3. Fuzzy match against SOT community names
    if payload_norm:
        candidates = list(sot_names.keys())
        close = difflib.get_close_matches(payload_norm, candidates, n=1, cutoff=0.85)
        if close:
            cn = close[0]
            return sot_names[cn], cn, {"matched_via": "fuzzy", "fuzzy_target": cn}

    return None, None, {"reason": "no match", "payload": payload_norm[:80]}
