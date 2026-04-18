"""
Pre-warm the Portfolio Overview page cache so the first user after a deploy
or cache expiry does not pay the cold-cache penalty (10+ heavy queries).

NOTE: The full-page cache TTL has been reduced to ~2.5 min as a bridge while
migrating to query-level caching.  This warmer will be removed once Layer 2
(KPI card caching) is in place.  Cron interval should be ~2 min to match.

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

    def handle(self, *args, **options):
        from dashboard.views import overview_page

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
        warmed = 0

        for state in states:
            for as_of in as_of_values:
                params = {}
                if state:
                    params['state'] = state
                if as_of:
                    params['as_of'] = as_of

                query_string = '&'.join(f'{k}={v}' for k, v in params.items())
                path = f'/dashboard/?{query_string}' if query_string else '/dashboard/'

                request = factory.get(path)
                request.user = admin_user
                request.session = {}
                request.user_group_slugs = {'spdeveloper'}
                request.sso_claims = {}
                request.sso_groups = ['spdeveloper']
                request.sso_profile = {
                    'email': admin_user.email,
                    'name': admin_user.get_full_name(),
                    'groups': ['spdeveloper'],
                }
                request.sso_group_names = {'spdeveloper': 'spdeveloper'}
                request._sso_context_resolved = True

                label = f"state={state or 'ALL'}, as_of={as_of or 'current'}"
                self.stdout.write(f'Warming overview cache: {label} ...')
                t0 = time.time()

                try:
                    overview_page(request)
                    elapsed = time.time() - t0
                    self.stdout.write(self.style.SUCCESS(f'  Done in {elapsed:.1f}s'))
                    warmed += 1
                except Exception as exc:
                    elapsed = time.time() - t0
                    self.stderr.write(self.style.ERROR(f'  Failed after {elapsed:.1f}s: {exc}'))
                    logger.exception('warm_overview_cache failed for %s', label)

        self.stdout.write(self.style.SUCCESS(f'\nWarmed {warmed} cache entries.'))
