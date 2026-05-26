"""
One-time seed of web_ai.forecast_history from dashboard/_forecast_history.json.

The JSON file was the legacy write target before the table existed. It holds
forecasts from Apr 13-16, 2026 that can be back-loaded so the accuracy tracker
has something to compare against once forecast months close.

Usage:
    python manage.py seed_forecast_history
    python manage.py seed_forecast_history --dry-run
"""

import json
from datetime import date
from pathlib import Path

from django.core.management.base import BaseCommand
from django.db import connection


class Command(BaseCommand):
    help = 'Seed forecast_history from the legacy _forecast_history.json file.'

    def add_arguments(self, parser):
        parser.add_argument('--dry-run', action='store_true')

    def handle(self, *args, **options):
        dry_run = options['dry_run']
        json_path = Path(__file__).resolve().parents[2] / '_forecast_history.json'

        if not json_path.exists():
            self.stdout.write(self.style.ERROR(f'Not found: {json_path}'))
            return

        with open(json_path) as f:
            history = json.load(f)

        rows = []
        for forecast_date_str, payload in history.items():
            fc_date = date.fromisoformat(forecast_date_str)
            for i, lbl in enumerate(payload['labels']):
                rows.append((fc_date, lbl, payload['occupancy'][i], payload['revenue'][i]))

        self.stdout.write(f'Loaded {len(rows)} rows from {len(history)} forecast dates.')
        if dry_run:
            for r in rows[:5]:
                self.stdout.write(f'  would insert: {r}')
            self.stdout.write('... (dry run, no DB writes)')
            return

        inserted = 0
        with connection.cursor() as cur:
            for fc_date, lbl, occ, rev in rows:
                cur.execute('''
                    INSERT INTO web_ai.forecast_history (forecast_date, label, occupancy, revenue)
                    VALUES (%s, %s, %s, %s)
                    ON CONFLICT (forecast_date, label) DO NOTHING
                ''', [fc_date, lbl, occ, rev])
                if cur.rowcount:
                    inserted += 1

        self.stdout.write(self.style.SUCCESS(
            f'Inserted {inserted} new rows ({len(rows) - inserted} were already present).'
        ))
