"""
Dashboard Middleware
--------------------
DatabaseHealthMiddleware — catches DB connectivity errors and shows a 503 page.
IdleTimeoutMiddleware    — expires idle sessions.
AccessControlMiddleware  — enforces page-level access via GroupAccessPolicy / UserAccessOverride.

Access rules:
  spdeveloper  — always full access; DB rows exist but are never checked.
  superuser    — always full access (admin fallback).
  spcorporate  — default full access; enforceable via Access Management UI.
  spregionalmanager — same as spcorporate.
  spbusinessmanagers — restricted by default; configurable via Access Management UI.

Policy is read directly from DB on every request so changes made via the
Access Management page take effect immediately across all gunicorn workers.
UserAccessOverride (per-user grant/deny) is also respected.
"""
import logging
import time
from pathlib import Path

from django.db import OperationalError, DatabaseError
from django.http import HttpResponse

logger = logging.getLogger(__name__)

# ── Pre-load the 503 template once at import time ──────────────────────────
_503_TEMPLATE_PATH = Path(__file__).resolve().parent.parent / 'templates' / '503.html'
try:
    _503_HTML = _503_TEMPLATE_PATH.read_text(encoding='utf-8')
except Exception:
    _503_HTML = (
        '<html><body style="font-family:sans-serif;text-align:center;padding:4rem">'
        '<h1>Service Temporarily Unavailable</h1>'
        '<p>The database is currently unreachable. Please try again in a few minutes.</p>'
        '</body></html>'
    )


class DatabaseHealthMiddleware:
    """Return a 503 page when the database is unreachable.

    Catches OperationalError / DatabaseError raised by any downstream
    middleware or view (session reads, auth lookups, etc.) and renders
    a self-contained 503 page that doesn't depend on the DB.

    Must be placed early in the MIDDLEWARE stack — right after
    SecurityMiddleware / WhiteNoiseMiddleware so static files still work.
    """

    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        try:
            return self.get_response(request)
        except (OperationalError, DatabaseError) as exc:
            logger.error("Database unreachable — returning 503: %s", exc)
            return HttpResponse(_503_HTML, status=503, content_type='text/html')


def invalidate_policy_cache():
    """No-op — kept for call-site compatibility. DB is read directly now."""
    pass


def _get_allowed_prefixes(group_slugs: set) -> frozenset:
    """
    Return frozenset of URL prefixes the user's groups are allowed to access,
    read directly from GroupAccessPolicy in the DB.
    """
    try:
        from .models import GroupAccessPolicy
        rows = GroupAccessPolicy.objects.filter(
            group_name__in=group_slugs,
            is_allowed=True,
        ).values_list('page_url_prefix', flat=True)
        return frozenset(p for p in rows if p)
    except Exception:
        return frozenset()


def _get_user_override(email: str, path: str):
    """
    Return 'grant', 'deny', or None for a specific user+path combination.
    Resolves page_slug → page_url_prefix via GroupAccessPolicy (spdeveloper rows).
    """
    if not email:
        return None
    try:
        from .models import UserAccessOverride, GroupAccessPolicy
        norm = path if path.endswith('/') else path + '/'

        # Get all overrides for this user
        overrides = UserAccessOverride.objects.filter(
            email__iexact=email
        ).values_list('page_slug', 'override_type')
        if not overrides:
            return None

        # Resolve page_slug → page_url_prefix from GroupAccessPolicy
        slugs = [slug for slug, _ in overrides]
        prefix_map = dict(
            GroupAccessPolicy.objects.filter(
                group_name='spdeveloper', page_slug__in=slugs
            ).values_list('page_slug', 'page_url_prefix')
        )

        for slug, override_type in overrides:
            prefix = prefix_map.get(slug, '')
            if not prefix:
                continue
            p = prefix if prefix.endswith('/') else prefix + '/'
            if norm.startswith(p):
                return override_type  # 'grant' or 'deny'
    except Exception:
        pass
    return None


def _user_has_any_grant(email: str, request=None) -> bool:
    """True if the user has at least one 'grant' override.

    Used so a per-user grant ALSO satisfies the shared-child check (/api/, /ai-,
    /verification/). Without this, a user granted a page via UserAccessOverride
    but with no group membership could open the page shell but every AJAX/data
    call (e.g. /api/renewal-workbook/) would 403 — making the page unusable.
    Cached on the request to avoid a query per shared-child path.
    """
    if not email:
        return False
    if request is not None:
        cached = getattr(request, '_has_any_grant', None)
        if cached is not None:
            return cached
    val = False
    try:
        from .models import UserAccessOverride
        val = UserAccessOverride.objects.filter(
            email__iexact=email, override_type='grant'
        ).exists()
    except Exception:
        val = False
    if request is not None:
        request._has_any_grant = val
    return val


# ── Always-allowed paths (independent of DB policy) ──────────────────────────
_SYSTEM_PREFIXES = (
    '/static/',
    '/staticfiles/',
    '/login/',
    '/logout/',
    '/oauth2/',
    '/sso/',
    '/health/',
    '/api/property-snapshots/',
    '/api/activity-feed/',
)
_SYSTEM_EXACT = ('/',)


# ── Shared child prefixes ─────────────────────────────────────────────────────
# Drill-throughs, AJAX filters, and API calls used within pages the user
# already has access to — allowed for any user with at least one page.
_SHARED_CHILD_PREFIXES = (
    '/api/',
    '/ai-',
    '/verification/',
)


def _get_allowed_prefixes_cached(group_slugs: set, request=None) -> frozenset:
    """Return allowed prefixes, using request-level cache to avoid duplicate DB hits."""
    if request is not None:
        cached = getattr(request, '_allowed_prefixes', None)
        if cached is not None:
            return cached
    result = _get_allowed_prefixes(group_slugs)
    if request is not None:
        request._allowed_prefixes = result
    return result


def _is_path_allowed(path: str, group_slugs: set, user_email: str = '', request=None) -> bool:
    """Return True if path is accessible for the given groups and user."""
    # System paths always pass through
    if path in _SYSTEM_EXACT:
        return True
    for p in _SYSTEM_PREFIXES:
        if path.startswith(p):
            return True

    # Normalize path
    norm = path if path.endswith('/') else path + '/'

    # ── User-level override (checked first — takes priority over group policy) ──
    override = _get_user_override(user_email, path)
    if override == 'grant':
        return True
    if override == 'deny':
        return False

    # ── Group-level policy (read directly from DB, cached on request) ──
    allowed_prefixes = _get_allowed_prefixes_cached(group_slugs, request)
    for prefix in allowed_prefixes:
        p = prefix if prefix.endswith('/') else prefix + '/'
        if norm.startswith(p):
            return True

    # ── Shared child paths — allowed if user has access to at least one page,
    # OR has at least one per-user grant override (so an override-only user can
    # actually USE the page's AJAX/data endpoints). ──
    for child in _SHARED_CHILD_PREFIXES:
        if norm.startswith(child):
            if allowed_prefixes or _user_has_any_grant(user_email, request):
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

    _EXEMPT_PREFIXES = ('/static/', '/staticfiles/', '/auth/', '/login/', '/logout/', '/admin/', '/health/')

    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        if request.user.is_authenticated and not self._is_exempt(request.path):
            from django.conf import settings
            timeout = getattr(settings, 'IDLE_SESSION_TIMEOUT', 1800)
            now_ts = time.time()
            last_activity = request.session.get('last_activity')

            if last_activity is None:
                request.session['last_activity'] = now_ts
            elif (now_ts - last_activity) > timeout:
                accept = request.META.get('HTTP_ACCEPT', '')
                is_ajax = (
                    request.headers.get('X-Requested-With') == 'XMLHttpRequest'
                    or 'application/json' in accept
                )
                if is_ajax:
                    from django.http import JsonResponse
                    return JsonResponse({'error': 'session_expired'}, status=401)
                from django.contrib.auth import logout
                logout(request)
                from django.shortcuts import redirect
                from django.conf import settings as _s
                return redirect(_s.LOGIN_URL)
            elif (now_ts - last_activity) > 60:
                # Throttle session writes: only update if >60s since last activity.
                # This avoids a DB write on every single request while still
                # tracking idle timeout with sufficient precision (60s granularity
                # vs 1800s timeout = 3.3% margin).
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
            from .views import _get_user_group_slugs
            group_slugs = _get_user_group_slugs(request)
            request.user_group_slugs = group_slugs

            # spdeveloper and superusers always have full access — skip DB check
            is_full_access = 'spdeveloper' in group_slugs or request.user.is_superuser

            if not is_full_access:
                path = request.path_info
                user_email = getattr(request.user, 'email', '') or ''
                if not _is_path_allowed(path, group_slugs, user_email, request=request):
                    from django.shortcuts import render
                    logger.info(
                        "AccessControlMiddleware: blocked %s %s from %s",
                        user_email or request.user.username,
                        group_slugs,
                        path,
                    )
                    return render(request, 'dashboard/403.html', status=403)
        else:
            request.user_group_slugs = set()

        return self.get_response(request)
