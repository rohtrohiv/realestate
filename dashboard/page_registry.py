"""
dashboard/page_registry.py
==========================
Single source of truth for every managed page in the application.

────────────────────────────────────────────────────────────────
HOW TO ADD A NEW PAGE (zero extra files to edit)
────────────────────────────────────────────────────────────────
1. Write your view and URL as normal.
2. Decorate the view with @register_page:

    from dashboard.page_registry import register_page

    @register_page('my_page', 'My Page Label', url_prefix='/my-page/')
    @login_required
    def my_view(request):
        ...

3. Run `python manage.py migrate` (or `seed_group_policies`) — the new
   page appears in the Access Management UI automatically.

If the new page should be accessible to spbusinessmanagers by default,
pass bm_allowed=True to the decorator.

────────────────────────────────────────────────────────────────
Existing pages
────────────────────────────────────────────────────────────────
The 16 pre-existing pages are kept in ALL_PAGES below.  New pages
added via @register_page are merged in at runtime.  There is no need
to touch this file for new pages.

Field reference
---------------
slug        Unique identifier used in GroupAccessPolicy and URLs.
label       Human-readable name shown in the Access Management UI.
url_prefix  URL prefix used by the middleware to allow/block requests.
bm_allowed  Default access for spbusinessmanagers (True = allowed by default).
            Full-access groups (spcorporate, spregionalmanager, spdeveloper)
            are always allowed regardless of this flag.
"""

# ── Dynamic registry populated by @register_page decorator ──────────────────
# slug → (slug, label, url_prefix, bm_allowed)
_dynamic_registry: dict = {}


def register_page(slug: str, label: str, url_prefix: str = '', bm_allowed: bool = False):
    """
    Decorator that registers a view as a managed page.

    Example::

        @register_page('my_page', 'My Page Label', url_prefix='/my-page/')
        @login_required
        def my_view(request):
            ...
    """
    def decorator(fn):
        _dynamic_registry[slug] = (slug, label, url_prefix, bm_allowed)
        return fn
    return decorator


# ── Static list for pre-existing pages ──────────────────────────────────────
# slug                  label                           url_prefix              bm_allowed
ALL_PAGES = [
    ('dashboard',           'Property Overview',             '/dashboard/',          True),
    ('overview',            'Portfolio Overview',            '/overview/',           True),
    ('drillthrough',        'All Drillthrough Views',       '/drillthrough/',       True),
    ('analytics',           'Advanced Analytics',           '/analytics/',          False),
    ('financial_reporting', 'Financial Reporting',          '/financial-reporting/',False),
    ('demographics',        'Demographics Analytics',       '/demographics/',       False),
    ('renewal_conversion',  'Renewal Conversion',           '/renewal-conversion/', False),
    ('card_transactions',   'Card Transactions',            '/card-transactions/',  False),
    ('ai_chat',             'AI Chat',                      '/ai-chat/',            False),
    ('ai_agent',            'AI Agent',                     '/ai-agent/',           False),
    ('acquisitions',        'Acquisitions Intelligence',    '/acquisitions/',       False),
    ('market_rent',         'Market Rent',                  '/market-rent/',        False),
    ('financial',           'Investor / Financial',         '/financial/',          False),
    ('verification',        'Data Verification',            '/verification/',       False),
    ('critical_incidents',  'Critical Incidents',           '/critical-incidents/', False),
    ('access_management',   'Access Management',            '/access-management/',  False),
    ('overview_verification', 'Overview Verification',      '/overview-verification/', False),
]


def get_all_pages() -> list:
    """
    Return merged list of (slug, label, url_prefix, bm_allowed) tuples.
    Static ALL_PAGES + any pages registered via @register_page decorator.
    Dynamic entries take precedence if a slug appears in both (shouldn't happen).
    """
    merged = {slug: (slug, label, url, bm) for slug, label, url, bm in ALL_PAGES}
    merged.update(_dynamic_registry)
    return list(merged.values())


# ── Helpers for middleware ────────────────────────────────────────────────────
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


def get_bm_prefixes() -> tuple:
    """URL prefixes spbusinessmanagers can reach (page-derived + system paths)."""
    return tuple(
        url for _, _, url, bm in get_all_pages() if bm and url != '/'
    ) + _SYSTEM_PREFIXES


def get_bm_exact() -> tuple:
    """Exact paths spbusinessmanagers can reach (e.g. '/')."""
    return tuple(url for _, _, url, bm in get_all_pages() if bm and url == '/')


# spdeveloper: always full access — NOT checked via DB, never displayed in UI toggles.
# spcorporate / spregionalmanager: default full access but CONFIGURABLE via UI.
# spbusinessmanagers: restricted by default (bm_allowed flag per page).
FULL_ACCESS_GROUPS = ('spdeveloper',)
DEFAULT_TRUE_GROUPS = ('spcorporate', 'spregionalmanager')
ALL_GROUPS = ('spcorporate', 'spregionalmanager', 'spdeveloper', 'spbusinessmanagers')


def sync_registry_to_db():
    """
    Idempotently create GroupAccessPolicy rows for any pages returned by
    get_all_pages() that don't yet have DB rows.

    Called by the post_migrate signal (apps.py) so it runs automatically
    after `manage.py migrate`.  Also called by `seed_group_policies`.

    Rules applied for NEW rows only (existing rows are never overwritten):
      - Full-access groups  → is_allowed = True
      - spbusinessmanagers   → is_allowed = bm_allowed flag from registry
    """
    # Ensure views.py is imported so all @register_page decorators have run
    # and populated _dynamic_registry before we call get_all_pages().
    # This is a lazy function-level import — no circular import risk since
    # Python returns the cached module if views was already loaded.
    try:
        from . import views as _views  # noqa: F401
    except Exception:
        pass

    try:
        from .models import GroupAccessPolicy
    except Exception:
        return  # DB may not exist yet (initial migrate)

    try:
        existing = set(GroupAccessPolicy.objects.values_list('group_name', 'page_slug'))
    except Exception:
        return  # Table may not exist yet

    to_create = []
    for slug, label, url_prefix, bm_allowed in get_all_pages():
        for group in ALL_GROUPS:
            if (group, slug) in existing:
                continue  # already seeded — leave existing value untouched
            # spdeveloper: always True (never DB-enforced, just for record-keeping)
            # spcorporate/spregionalmanager: default True but DB-enforced
            # spbusinessmanagers: follows bm_allowed flag
            if group in FULL_ACCESS_GROUPS or group in DEFAULT_TRUE_GROUPS:
                is_allowed = True
            else:
                is_allowed = bm_allowed
            to_create.append(
                GroupAccessPolicy(
                    group_name=group,
                    page_slug=slug,
                    page_label=label,
                    page_url_prefix=url_prefix,
                    is_allowed=is_allowed,
                )
            )

    if to_create:
        GroupAccessPolicy.objects.bulk_create(to_create, ignore_conflicts=True)

    # ── Fix stale labels on existing rows ──────────────────────────────────
    registry_labels = {slug: label for slug, label, _, _ in get_all_pages()}
    for obj in GroupAccessPolicy.objects.filter(page_slug__in=registry_labels.keys()):
        expected = registry_labels[obj.page_slug]
        if obj.page_label != expected:
            obj.page_label = expected
            obj.save(update_fields=['page_label'])
