"""
Save the current revenue/occupancy forecast to the forecast_history table and
compare past predictions against actuals.

This was previously inlined in the overview_page GET view (Block 23).  Running
INSERT/DELETE inside a read-only page load is incorrect — this management
command should be scheduled (e.g. daily via cron or Task Scheduler) instead.

Usage:
    python manage.py update_forecast_history
"""

from datetime import date

from django.core.management.base import BaseCommand
from django.db import connection


class Command(BaseCommand):
    help = 'Save current forecast predictions and prune old entries from forecast_history.'

    def handle(self, *args, **options):
        # Import here to avoid circular imports at module level
        from dashboard.views import _build_revenue_occupancy_forecast

        today = date.today()

        # ── Build current forecast ──
        forecast_data = _build_revenue_occupancy_forecast()
        if not forecast_data or not forecast_data.get('labels'):
            self.stdout.write('No forecast data generated — skipping.')
            return

        # ── Upsert today's predictions ──
        saved = 0
        with connection.cursor() as cur:
            for i, lbl in enumerate(forecast_data['labels']):
                cur.execute('''
                    INSERT INTO web_ai.forecast_history (forecast_date, label, occupancy, revenue)
                    VALUES (%s, %s, %s, %s)
                    ON CONFLICT (forecast_date, label)
                    DO UPDATE SET occupancy = EXCLUDED.occupancy, revenue = EXCLUDED.revenue
                ''', [today, lbl, forecast_data['occupancy'][i], forecast_data['revenue'][i]])
                saved += 1

        self.stdout.write(f'Saved {saved} forecast entries for {today}.')

        # ── Prune entries older than 6 months ──
        if today.month > 6:
            cutoff = date(today.year, today.month - 6, 1)
        else:
            cutoff = date(today.year - 1, today.month + 6, 1)

        with connection.cursor() as cur:
            cur.execute('DELETE FROM web_ai.forecast_history WHERE forecast_date < %s', [cutoff])
            deleted = cur.rowcount

        if deleted:
            self.stdout.write(f'Pruned {deleted} forecast entries older than {cutoff}.')

        self.stdout.write(self.style.SUCCESS('Done.'))
