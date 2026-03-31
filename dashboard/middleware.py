"""
AccessControlMiddleware
-----------------------
Enforces page-level access based on GroupAccessPolicy DB records.

Access rules:
  spdeveloper  — always full access; policy DB rows exist but are never checked.
  superuser    — always full access (admin fallback).
  spcorporate  — default full access; enforceable via Access Management UI.
  spregionalmanager — same as spcorporate.
  spbusinessmanager — restricted by default; configurable via Access Management UI.

Policy DB is cached in memory (60 s TTL) so there is no DB hit per request
after the first load.  Call invalidate_policy_cache() after DB changes to
ensure they take effect on the next request.
"""
import logging
import time
import threading

logger = logging.getLogger(__name__)

# ── In-memory policy cache ────────────────────────────────────────────────────
# {group_name: frozenset_of_allowed_url_prefixes}  (only is_allowed=True rows)
_cache_lock = threading.Lock()
_policy_cache: dict = {}
_policy_cache_ts: float = 0.0
_CACHE_TTL = 60  # seconds


def _load_policy_cache():
    """Reload GroupAccessPolicy from DB and rebuild cache."""
    global _policy_cache, _policy_cache_ts
    try:
        from .models import GroupAccessPolicy
        rows = GroupAccessPolicy.objects.filter(is_allowed=True).values_list(
            'group_name', 'page_url_prefix'
        )
        tmp: dict = {}
        for group_name, url_prefix in rows:
            if url_prefix:
                tmp.setdefault(group_name, set()).add(url_prefix)
        with _cache_lock:
            _policy_cache = {g: frozenset(prefixes) for g, prefixes in tmp.items()}
            _policy_cache_ts = time.monotonic()
    except Exception:
        pass  # DB unavailable — keep stale cache


def _get_cache() -> dict:
    if time.monotonic() - _policy_cache_ts > _CACHE_TTL:
        _load_policy_cache()
    return _policy_cache


def invalidate_policy_cache():
    """Force a cache reload on the next request (call after policy DB changes)."""
    global _policy_cache_ts
    _policy_cache_ts = 0.0


# ── Always-allowed paths (independent of DB policy) ──────────────────────────
# These cover auth flows, static files, and API endpoints used by all pages.
_SYSTEM_PREFIXES = (
    '/static/',
    '/staticfiles/',
    '/login/',
    '/logout/',
    '/oauth2/',
    '/sso/',
    '/api/property-snapshots/',
    '/api/activity-feed/',
)
# Root path is always accessible (login_required on the view handles auth).
_SYSTEM_EXACT = ('/',)


# ── Shared child prefixes ─────────────────────────────────────────────────────
# These paths serve drill-throughs, AJAX filters, and API calls that are used
# *within* pages the user already has access to.  Rather than tying them to a
# specific parent page, we allow them for any authenticated user who has access
# to at least one page.  This keeps the rule general: "if you can see a page,
# all sub-requests fired by that page work."
_SHARED_CHILD_PREFIXES = (
    '/drillthrough/',
    '/api/',
    '/ai-',
    '/verification/',
)


def _user_has_any_page(group_slugs: set) -> bool:
    """Return True if the user's groups grant access to at least one page."""
    cache = _get_cache()
    for group in group_slugs:
        if cache.get(group):
            return True
    return False


def _is_path_allowed(path: str, group_slugs: set) -> bool:
    """Return True if path is accessible for at least one of the group_slugs."""
    # System paths always pass through
    if path in _SYSTEM_EXACT:
        return True
    for p in _SYSTEM_PREFIXES:
        if path.startswith(p):
            return True

    # Normalize: ensure trailing slash so "/dashboard" matches prefix "/dashboard/"
    norm = path if path.endswith('/') else path + '/'

    # Check per-group DB policy for direct page access.
    # Use exact prefix match: norm must start with the registered prefix AND
    # the next character (if any) must be '/' or end-of-string, preventing
    # /insights/investor/ from granting access to /insights/reputation/.
    cache = _get_cache()
    for group in group_slugs:
        allowed_prefixes = cache.get(group, frozenset())
        for prefix in allowed_prefixes:
            if not prefix:
                continue
            p = prefix if prefix.endswith('/') else prefix + '/'
            if norm.startswith(p):
                return True

    # Shared child paths (drill-throughs, filters, API calls) are allowed
    # for any user who has access to at least one page
    for child in _SHARED_CHILD_PREFIXES:
        if norm.startswith(child):
            if _user_has_any_page(group_slugs):
                return True

    return False


class IdleTimeoutMiddleware:
    """
    Expire authenticated sessions after IDLE_SESSION_TIMEOUT seconds of inactivity.
    - Server-side safety net (JS handles the UX warning + redirect).
    - Exempt paths: auth flows, static files, admin.
    - AJAX / JSON requests receive a 401 JSON response on expiry.
    - Normal requests are redirected to /auth/login/.
    """

    _EXEMPT_PREFIXES = ('/static/', '/staticfiles/', '/auth/', '/login/', '/logout/', '/admin/')

    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        if request.user.is_authenticated and not self._is_exempt(request.path):
            from django.conf import settings
            timeout = getattr(settings, 'IDLE_SESSION_TIMEOUT', 1800)
            now_ts = time.time()
            last_activity = request.session.get('last_activity')

            if last_activity is None:
                # First authenticated request — initialise the timer
                request.session['last_activity'] = now_ts
            elif (now_ts - last_activity) > timeout:
                # Session idle-expired
                accept = request.META.get('HTTP_ACCEPT', '')
                is_ajax = (
                    request.headers.get('X-Requested-With') == 'XMLHttpRequest'
                    or 'application/json' in accept
                )
                if is_ajax:
                    # Don't call logout() for background API/AJAX requests —
                    # parallel AJAX calls can race with the page request and
                    # log the user out before last_activity is saved to the DB.
                    # Return 401 so JS can handle the redirect gracefully.
                    from django.http import JsonResponse
                    return JsonResponse({'error': 'session_expired'}, status=401)
                # Page navigation: fully log out and redirect
                from django.contrib.auth import logout
                logout(request)
                from django.shortcuts import redirect
                from django.conf import settings as _s
                return redirect(_s.LOGIN_URL)
            else:
                request.session['last_activity'] = now_ts

        return self.get_response(request)

    def _is_exempt(self, path):
        for prefix in self._EXEMPT_PREFIXES:
            if path.startswith(prefix):
                return True
        return False


class AccessControlMiddleware:
    """Enforce DB-based page policies; set request.user_group_slugs."""

    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        if request.user.is_authenticated:
            # Lazy import avoids circular dependency at module load time
            from .views import _get_user_group_slugs
            group_slugs = _get_user_group_slugs(request)
            request.user_group_slugs = group_slugs

            # spdeveloper and superusers always have full access — skip DB check
            is_full_access = 'spdeveloper' in group_slugs or request.user.is_superuser

            if not is_full_access:
                path = request.path_info
                if not _is_path_allowed(path, group_slugs):
                    from django.shortcuts import render
                    logger.info(
                        "AccessControlMiddleware: blocked %s %s from %s",
                        getattr(request.user, 'email', request.user.username),
                        group_slugs,
                        path,
                    )
                    return render(request, 'dashboard/403.html', status=403)
        else:
            request.user_group_slugs = set()

        return self.get_response(request)
