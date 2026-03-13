"""
PageAccessMiddleware — Phase 3 SSO Access Management

Enforces page-level access control based on UserAccess/AccessRole records.

Enforcement logic (in priority order):
1. Skip non-dashboard paths (auth, login, static, admin).
2. Users with has_full_access (spcorporate / spregionalmanager) pass through.
3. If URL does not match any active PagePermission → pass through (uncontrolled page).
4. If user has an explicit UserAccess record → check role + extra_pages.
5. If user has NO UserAccess record → check default AccessRole pages as a soft gate.
6. Fallback: allow (preserves existing @login_required behaviour for users not yet migrated).
"""

_SKIP_PREFIXES = (
    '/auth/',
    '/login/',
    '/logout/',
    '/admin/',
    '/static/',
    '/favicon',
)

# Cached in-process to avoid a DB hit on every request for the page list.
# Invalidated when the process restarts (sufficient for our use case).
_PAGE_CACHE = None
_PAGE_CACHE_TS = 0
_PAGE_CACHE_TTL = 60  # seconds


def _get_active_pages():
    """Return list of active PagePermission objects, briefly cached."""
    import time
    global _PAGE_CACHE, _PAGE_CACHE_TS
    now = time.time()
    if _PAGE_CACHE is not None and (now - _PAGE_CACHE_TS) < _PAGE_CACHE_TTL:
        return _PAGE_CACHE
    try:
        from dashboard.models import PagePermission
        _PAGE_CACHE = list(PagePermission.objects.filter(is_active=True))
        _PAGE_CACHE_TS = now
    except Exception:
        _PAGE_CACHE = []
    return _PAGE_CACHE


class PageAccessMiddleware:
    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        if request.user.is_authenticated:
            denied = self._check_access(request)
            if denied:
                return denied
        return self.get_response(request)

    # ------------------------------------------------------------------
    def _check_access(self, request):
        path = request.path

        # 1. Skip non-dashboard paths
        if any(path.startswith(p) for p in _SKIP_PREFIXES):
            return None

        # 2. Resolve SSO context (reads from session; no-op if already resolved)
        try:
            from dashboard.views import _resolve_sso_context
            _resolve_sso_context(request)
        except Exception:
            pass

        # Corporate / Regional Manager → bypass all page checks
        if getattr(request, 'has_full_access', False):
            return None

        # 3. Find matching PagePermission (longest prefix wins)
        pages = _get_active_pages()
        matching = None
        match_len = 0
        for page in pages:
            if path.startswith(page.url_pattern) and len(page.url_pattern) > match_len:
                matching = page
                match_len = len(page.url_pattern)

        if matching is None:
            return None  # Uncontrolled path — allow

        # 4. Check explicit UserAccess record
        try:
            from dashboard.models import UserAccess
            ua = (
                UserAccess.objects
                .select_related('role')
                .prefetch_related('role__pages', 'extra_pages')
                .get(user=request.user)
            )
            allowed = ua.allowed_pages()
            if matching.slug in allowed:
                return None
            # User has an explicit record but the page is not in their allowed set
            return self._denied(request, matching)
        except UserAccess.DoesNotExist:
            pass  # No explicit record → fall through to default-role check

        # 5. Soft gate via default AccessRole (for users not yet assigned a role)
        try:
            from dashboard.models import AccessRole
            default_role = AccessRole.objects.prefetch_related('pages').get(is_default=True)
            if matching.slug in set(default_role.pages.values_list('slug', flat=True)):
                return None
            # Page is NOT in the default role → deny
            return self._denied(request, matching)
        except AccessRole.DoesNotExist:
            pass  # No default role defined → fall through

        # 6. Fallback: allow (safe during migration period)
        return None

    # ------------------------------------------------------------------
    @staticmethod
    def _denied(request, page):
        from django.shortcuts import render
        return render(request, 'dashboard/403.html', {
            'page_name': page.name,
            'page_slug': page.slug,
        }, status=403)
