"""Daily refresh of TrendChartCache for /api/kpi-trends/ and
/api/overview-trends/.

Re-runs the live compute for the canonical admin context (no RLS, no
state filter) so that admin users get a hot cache on their first cold
load each morning. Non-admin RLS contexts are populated lazily by the
endpoint's own write-on-miss path and stay warm for 24h afterwards.

Usage:
  python manage.py refresh_trend_cache              # default months
  python manage.py refresh_trend_cache --months 24  # also refresh 24m
  python manage.py refresh_trend_cache --quiet      # suppress per-call output

Schedule via Windows Task Scheduler — see README §6 (item slow-trend-charts).
"""
from __future__ import annotations

import time
import traceback

from django.contrib.auth import get_user_model
from django.core.management.base import BaseCommand
from django.test import RequestFactory


# Default (months,) tuples to refresh for each endpoint. The KPI endpoint
# ignores the months param entirely (always 12), so we only refresh once.
# The overview endpoint honors months — refresh the common selectors.
KPI_PARAM_SETS = (
    {},  # default
)
OVERVIEW_PARAM_SETS = (
    # Match the UI's actual lookback selector options (3/6/12/24 months)
    # per templates/dashboard/overview.html:935-939. Kamal's QA email said
    # "12, 6, 9, and 24" but inspection of the <select> shows there's no 9
    # option -- it's 3, 6, 12, 24. Other values still work via lazy-cache
    # on cold-load; these four are pre-warmed.
    {"months": "3"},
    {"months": "6"},
    {"months": "12"},
    {"months": "24"},
)


class Command(BaseCommand):
    help = "Refresh TrendChartCache rows for the canonical admin context"

    def add_arguments(self, parser):
        parser.add_argument(
            "--months",
            type=int,
            default=None,
            help="Override: refresh only this single overview months value",
        )
        parser.add_argument(
            "--quiet",
            action="store_true",
            help="Suppress per-call output (just the final summary)",
        )

    def handle(self, *args, **opts):
        # Lazy import — avoids circular imports at command discovery time.
        from dashboard.views import kpi_trends_api, overview_trends_api

        User = get_user_model()
        admin = (
            User.objects.filter(is_superuser=True, is_active=True)
            .order_by("id")
            .first()
        )
        if admin is None:
            self.stderr.write(self.style.ERROR(
                "No active superuser found — refresh_trend_cache requires "
                "a superuser to simulate the admin RLS context."
            ))
            return

        factory = RequestFactory()
        quiet = opts["quiet"]
        attempts = 0
        successes = 0

        def _run(label, view_fn, params):
            nonlocal attempts, successes
            attempts += 1
            params = dict(params)
            params["rebuild"] = "1"
            url = f"/api/{label}/"
            req = factory.get(url, params)
            req.user = admin
            t0 = time.time()
            try:
                resp = view_fn(req)
                elapsed = time.time() - t0
                successes += 1
                if not quiet:
                    self.stdout.write(
                        f"  OK  {label} {params} -> {resp.status_code} in {elapsed:.1f}s"
                    )
            except Exception as exc:
                elapsed = time.time() - t0
                self.stderr.write(self.style.WARNING(
                    f"  ERR {label} {params} failed in {elapsed:.1f}s: {exc}"
                ))
                if not quiet:
                    traceback.print_exc()

        for params in KPI_PARAM_SETS:
            _run("kpi-trends", kpi_trends_api, params)

        if opts["months"] is not None:
            overview_sets = ({"months": str(opts["months"])},)
        else:
            overview_sets = OVERVIEW_PARAM_SETS
        for params in overview_sets:
            _run("overview-trends", overview_trends_api, params)

        failed = attempts - successes
        if failed == 0:
            self.stdout.write(self.style.SUCCESS(
                f"refresh_trend_cache: {successes}/{attempts} call(s) succeeded"
            ))
        else:
            self.stdout.write(self.style.WARNING(
                f"refresh_trend_cache: {successes}/{attempts} succeeded, {failed} failed"
            ))
