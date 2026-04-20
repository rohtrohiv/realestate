"""Refresh web_ai.exposure_drill_through_v2 materialized view.

Intended for nightly Task Scheduler execution after the analytics snapshot
pipeline writes today's row into analytics.fact_availability_history_snapshot.

Usage
-----
    python manage.py refresh_exposure_drill_v2
    python manage.py refresh_exposure_drill_v2 --concurrent

Concurrent refresh requires a UNIQUE index on the matview; skip it for now
since the view is SELECT DISTINCT without a natural key. Non-concurrent
refresh briefly locks readers for the rebuild window (~140s at current size).
"""

import time

from django.core.management.base import BaseCommand
from django.db import connection


class Command(BaseCommand):
    help = "Refresh web_ai.exposure_drill_through_v2 materialized view."

    def add_arguments(self, parser):
        parser.add_argument(
            "--concurrent",
            action="store_true",
            help="Attempt REFRESH MATERIALIZED VIEW CONCURRENTLY (requires unique index).",
        )

    def handle(self, *args, **options):
        concurrent = options["concurrent"]
        verb = "CONCURRENTLY" if concurrent else ""

        with connection.cursor() as cur:
            cur.execute(
                "SELECT COUNT(*), MAX(insert_date::date) "
                "FROM web_ai.exposure_drill_through_v2"
            )
            before_rows, before_max = cur.fetchone()

        self.stdout.write(
            f"Before refresh: {before_rows:,} rows, max insert_date = {before_max}"
        )

        t0 = time.perf_counter()
        with connection.cursor() as cur:
            cur.execute(
                f"REFRESH MATERIALIZED VIEW {verb} web_ai.exposure_drill_through_v2"
            )
        dt = time.perf_counter() - t0
        self.stdout.write(self.style.SUCCESS(f"Refreshed in {dt:.1f}s."))

        with connection.cursor() as cur:
            cur.execute(
                "SELECT COUNT(*), MAX(insert_date::date) "
                "FROM web_ai.exposure_drill_through_v2"
            )
            after_rows, after_max = cur.fetchone()

        self.stdout.write(
            f"After refresh:  {after_rows:,} rows, max insert_date = {after_max}"
        )

        delta = after_rows - before_rows
        if delta == 0:
            self.stdout.write(self.style.WARNING("Row count unchanged."))
        else:
            self.stdout.write(
                self.style.SUCCESS(f"Row delta: {delta:+,} ({after_rows - before_rows:+,})")
            )

        if after_max == before_max:
            self.stdout.write(
                self.style.WARNING(
                    "max(insert_date) did not advance — upstream snapshot may not have loaded yet."
                )
            )
