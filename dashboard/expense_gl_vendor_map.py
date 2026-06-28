"""Map a receipt vendor string to a suggested GL code.

Used by the SMS receipt pipeline to surface a GL suggestion in the reply
text. The list of codes themselves lives in views.EXPENSE_GL_CODES (sourced
from Linh's "Expense - GL Code List.xlsx", 2026-06-01). This module only
holds the vendor-name -> code mapping, which is purely heuristic and easy
to grow.

The pattern matcher is intentionally simple: each entry is a regex (case-
insensitive) tested against the vendor string. First match wins. To add a
new vendor, prepend or append to VENDOR_PATTERNS - more specific patterns
should come first.
"""
from __future__ import annotations

import re
from typing import Optional

_EMAIL_RE = re.compile(r'\S+@\S+')
_WS_RE = re.compile(r'\s+')


def normalize_merchant(name: str) -> str:
    """Normalize a merchant string into the same lookup key the importer uses
    (see import_navan_expense_history._norm_merchant). Keep the two in sync."""
    if not name:
        return ''
    s = str(name).strip().lower()
    s = _EMAIL_RE.sub('', s)
    s = re.sub(r'#\s*\d+', '', s)
    s = re.sub(r"[^a-z0-9&\s'-]", ' ', s)
    s = _WS_RE.sub(' ', s).strip()
    return s


# (regex, gl_code) - first match wins
VENDOR_PATTERNS: list[tuple[re.Pattern, str]] = [
    # Meals / restaurants -> Employee Relations / Team Building
    (re.compile(r"chuy|olive garden|applebee|chili|outback|cheesecake|panera|chipotle|pinstripe|texas roadhouse|cracker barrel|denny|ihop|red lobster|longhorn|carrabba|first watch|dave\s*&\s*buster", re.I), '5650.02'),
    (re.compile(r"\brestaurant\b|\bbistro\b|\bgrill\b|\bcafe\b|\bdiner\b|\bbbq\b|\bsteakhouse\b|\bpizzeria\b", re.I), '5650.02'),
    # Quick coffee / refreshments at the office -> Prospect Refreshments
    (re.compile(r"starbucks|dunkin|peet|caribou|tim horton", re.I), '5925.01'),
    # Fuel / gas -> Travel Reimbursements
    (re.compile(r"shell|exxon|chevron|valero|7-eleven|7eleven|circle\s*k|buc-ee|bucees|qt\b|quiktrip|race\s?trac|wawa|love'?s|pilot\b|flying j", re.I), '5645'),
    # Hotels / lodging -> Travel Reimbursements (or per diem, but lodging codes here)
    (re.compile(r"hilton|marriott|hyatt|holiday inn|hampton|courtyard|residence inn|embassy|sheraton|westin|best western|comfort inn|fairfield|hampton inn|la quinta|drury|tru by|tru hotel|four seasons|days inn|airbnb|vrbo", re.I), '5645'),
    # Airlines -> Travel Reimbursements
    (re.compile(r"southwest|american airlines|delta|united\s*airlines|jetblue|spirit|frontier|alaska air", re.I), '5645'),
    # Rental car -> Travel Reimbursements
    (re.compile(r"hertz|avis|enterprise|budget|national\s*car|alamo|sixt|thrifty|dollar\s*rent", re.I), '5645'),
    # Rideshare / cabs -> Travel Reimbursements
    (re.compile(r"\buber\b|\blyft\b|\btaxi\b|\bcab\b", re.I), '5645'),
    # Office supplies / electronics -> Computer & Office Supplies/Equipment
    (re.compile(r"office depot|office max|staples|best buy|micro center", re.I), '5655'),
    # Software / subscriptions -> Software Subscriptions
    (re.compile(r"adobe|microsoft|zoom|slack|dropbox|atlassian|github", re.I), '5655.01'),
    # Postage -> Postage
    (re.compile(r"\busps\b|\bups store\b|fedex office|\bfedex\b|stamps\.com", re.I), '5670'),
    # Hardware / repairs -> Hardware Supplies
    (re.compile(r"home depot|lowe'?s|ace hardware|harbor freight", re.I), '6160'),
    # Landscape supplies
    (re.compile(r"\bnursery\b|landscape supply|garden center", re.I), '6190'),
    # Cleaning -> Cleaning Supplies
    (re.compile(r"sam'?s club|costco", re.I), '6120'),  # bulk - generally cleaning/supplies
    # Promotions / model expense -> Promotions or Model Expense
    (re.compile(r"hobby lobby|michaels|target", re.I), '5925'),
    # Walmart / Amazon: ambiguous, fallback to office supplies (5655) - most common in practice
    (re.compile(r"walmart|wal-mart|amazon\b|amzn", re.I), '5655'),
    # PetSmart -> employee relations (per Theresa's "team building" use case)
    (re.compile(r"petsmart|petco", re.I), '5650.02'),
]


def suggest_gl_code(vendor: str) -> Optional[str]:
    """Return a GL code string (e.g. '5650.02') for the given vendor name, or None."""
    if not vendor:
        return None
    text = vendor.strip()
    if not text:
        return None
    for pattern, code in VENDOR_PATTERNS:
        if pattern.search(text):
            return code
    return None


def gl_account_name(code: str) -> Optional[str]:
    """Look up the friendly account name for a GL code, using the same list
    rendered in the Spend Smart UI. Import is local to avoid a circular
    import at module load time."""
    if not code:
        return None
    from dashboard.views import EXPENSE_GL_CODES
    for c, name in EXPENSE_GL_CODES:
        if c == code:
            return name
    return None


def suggest_gl_for_vendor(vendor: str) -> Optional[tuple[str, str]]:
    """Convenience: return (code, name) for a vendor, or None.

    Backward-compatible wrapper (used by the SMS receipt pipeline). Prefers the
    data-backed layered suggester and falls back to the regex map."""
    result = suggest_gl(vendor)
    if result:
        return result[0], result[1]
    return None


# Placeholder / catch-all GL codes that exist in historical data but must never
# be *suggested* — they mean "ops didn't assign a real code yet".
PLACEHOLDER_GL = {'5635', '5635.01'}


def _best_pattern(qs):
    """Return the highest-frequency, non-placeholder row from a queryset, or None."""
    return qs.exclude(gl_code__in=PLACEHOLDER_GL).order_by('-frequency', '-confidence').first()


def suggest_gl(vendor: str, merchant_category: Optional[str] = None):
    """Layered GL suggestion, best signal first:

      1. Historical MERCHANT-name match  (specific; from approved past coding)
      2. Historical MERCHANT-CATEGORY match  (coarse fallback)
      3. Regex VENDOR_PATTERNS  (last resort; hand-written guesses)

    Returns (code, name, confidence, signal) or None.
      signal ∈ {'history-merchant', 'history-category', 'regex'}
    DB access is guarded so a missing table / DB error degrades to regex.
    """
    norm = normalize_merchant(vendor)

    # Layers 1 & 2 — data-backed history.
    try:
        from dashboard.models import ExpenseGLPattern

        if norm:
            row = _best_pattern(
                ExpenseGLPattern.objects.filter(
                    match_type='merchant', match_key=norm, is_active=True)
            )
            if not row:
                # Tolerant match for noisy merchant strings (e.g. trailing city/loc).
                # The merchant table is small (tens of rows); a Python scan is fine.
                best = None
                for cand in ExpenseGLPattern.objects.filter(
                        match_type='merchant', is_active=True).exclude(
                        gl_code__in=PLACEHOLDER_GL):
                    k = cand.match_key
                    if k and (k in norm or norm in k):
                        if best is None or cand.frequency > best.frequency:
                            best = cand
                row = best
            if row:
                return (row.gl_code, row.gl_name, row.confidence, 'history-merchant')

        if merchant_category:
            mcc = normalize_merchant(merchant_category)
            if mcc:
                row = _best_pattern(
                    ExpenseGLPattern.objects.filter(
                        match_type='mcc', match_key=mcc, is_active=True)
                )
                if row:
                    return (row.gl_code, row.gl_name, row.confidence, 'history-category')
    except Exception:
        # Table not migrated yet, or transient DB error — fall through to regex.
        pass

    # Layer 3 — regex fallback.
    code = suggest_gl_code(vendor)
    if code:
        return code, (gl_account_name(code) or ''), 0.3, 'regex'
    return None
