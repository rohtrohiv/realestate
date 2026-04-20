"""
Pre-warm the Portfolio Overview page cache + trend endpoint caches so the
first user after a deploy or cache expiry does not pay the cold-cache
penalty (10+ heavy queries for the page; up to ~60 s of narrowed per-month
snapshot calls for the trend endpoints).

NOTE: The full-page cache TTL has been reduced to ~2.5 min as a bridge while
migrating to query-level caching.  This warmer will be removed once Layer 2
(KPI card caching) is in place.  Cron interval should be ~2 min to match.

Warmed endpoints (each iteration of the --states × --as-of matrix):
    - overview_page              (same as before)
    - kpi_trends_api             (Phase 1 endpoint cache, 60 s TTL)
    - overview_trends_api        (Phase 1 endpoint cache, 60 s TTL; months=12)

Usage:
    # Warm the default (full-access, no state filter) cache
    python manage.py warm_overview_cache

    # Warm with specific state filters
    python manage.py warm_overview_cache --states TX FL

    # Run via cron every 2 minutes (cache TTL is ~2.5 min)
    */2 * * * * cd /app && python manage.py warm_overview_cache
"""

import time
import logging

from django.core.management.base import BaseCommand
from django.test import RequestFactory
from django.contrib.auth import get_user_model

logger = logging.getLogger(__name__)


class Command(BaseCommand):
    help = 'Pre-warm the Portfolio Overview page cache to avoid cold-cache latency.'

    def add_arguments(self, parser):
        parser.add_argument(
            '--states', nargs='*', default=[''],
            help='State filters to warm (e.g. TX FL). Default: empty (all states).',
        )
        parser.add_argument(
            '--as-of', nargs='*', default=[''],
            help='as_of date values to warm (YYYY-MM-DD). Default: empty (current).',
        )

    def _build_request(self, factory, user, path, params):
        """Build a RequestFactory request with the same SSO/superuser context
        used by overview_page and the trend endpoints.  Shared by every
        endpoint we warm so cache keys match what a real user request produces."""
        query_string = '&'.join(f'{k}={v}' for k, v in params.items())
        full_path = f'{path}?{query_string}' if query_string else path
        request = factory.get(full_path)
        request.user = user
        request.session = {}
        request.user_group_slugs = {'spdeveloper'}
        request.sso_claims = {}
        request.sso_groups = ['spdeveloper']
        request.sso_profile = {
            'email': user.email,
            'name': user.get_full_name(),
            'groups': ['spdeveloper'],
        }
        request.sso_group_names = {'spdeveloper': 'spdeveloper'}
        request._sso_context_resolved = True
        return request

    def _warm(self, view_fn, view_label, request, label):
        """Call a view for warming; log success or failure.  Returns 1 on
        success, 0 on failure.  Never raises — a failure in one endpoint must
        not abort the overall warm loop."""
        t0 = time.time()
        try:
            view_fn(request)
            elapsed = time.time() - t0
            self.stdout.write(self.style.SUCCESS(f'  {view_label}: done in {elapsed:.1f}s  [{label}]'))
            return 1
        except Exception as exc:
            elapsed = time.time() - t0
            self.stderr.write(self.style.ERROR(f'  {view_label}: failed after {elapsed:.1f}s  [{label}]: {exc}'))
            logger.exception('warm_%s failed for %s', view_label, label)
            return 0

    def handle(self, *args, **options):
        # Trend endpoints are warmed alongside overview_page so users never see
        # the cold-open path (60 s+ for kpi_trends, 10 s+ for overview_trends)
        # right after a deploy or a cron cycle boundary.
        from dashboard.views import overview_page, kpi_trends_api, overview_trends_api

        User = get_user_model()
        factory = RequestFactory()

        # Use a superuser to get the full-access (non-RLS) cache path
        admin_user = User.objects.filter(is_superuser=True).first()
        if not admin_user:
            admin_user = User.objects.filter(is_staff=True).first()
        if not admin_user:
            self.stderr.write('No superuser/staff user found to impersonate for cache warming.')
            return

        states = options['states']
        as_of_values = options['as_of']
        overview_warmed = 0
        trends_warmed = 0

        for state in states:
            for as_of in as_of_values:
                params = {}
                if state:
                    params['state'] = state
                if as_of:
                    params['as_of'] = as_of

                label = f"state={state or 'ALL'}, as_of={as_of or 'current'}"
                self.stdout.write(f'Warming caches: {label} ...')

                # 1. overview_page — path kept as /dashboard/ to match prior behavior
                overview_warmed += self._warm(
                    overview_page, 'overview_page',
                    self._build_request(factory, admin_user, '/dashboard/', params),
                    label,
                )

                # 2. kpi_trends_api — same (state, as_of) params, no months (endpoint doesn't use it)
                trends_warmed += self._warm(
                    kpi_trends_api, 'kpi_trends_api',
                    self._build_request(factory, admin_user, '/api/kpi-trends/', params),
                    label,
                )

                # 3. overview_trends_api — same (state, as_of) + months=12 (UI default)
                ov_trend_params = dict(params)
                ov_trend_params['months'] = '12'
                trends_warmed += self._warm(
                    overview_trends_api, 'overview_trends_api(months=12)',
                    self._build_request(factory, admin_user, '/api/overview-trends/', ov_trend_params),
                    label,
                )

        self.stdout.write(self.style.SUCCESS(
            f'\nWarmed {overview_warmed} overview pages + {trends_warmed} trend endpoints.'
        ))
