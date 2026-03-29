"""
Import EliseAI metrics from CSV into EliseAIMetrics table.

Usage:
    python manage.py import_elise_ai "C:\path\to\1. Metrics by Building All Metrics.csv"
    python manage.py import_elise_ai "C:\path\to\file.csv" --start 2026-03-01 --end 2026-03-28
"""
import csv
from datetime import datetime
from django.core.management.base import BaseCommand
from dashboard.models import EliseAIMetrics


def _int(val):
    if not val or not val.strip():
        return 0
    try:
        return int(val.strip().replace(',', ''))
    except (ValueError, TypeError):
        return 0


def _float(val):
    if not val or not val.strip():
        return 0.0
    try:
        return float(val.strip().replace(',', ''))
    except (ValueError, TypeError):
        return 0.0


class Command(BaseCommand):
    help = 'Import EliseAI metrics CSV into the database'

    def add_arguments(self, parser):
        parser.add_argument('file', help='Path to EliseAI metrics CSV')
        parser.add_argument('--start', help='Report start date (YYYY-MM-DD)', default='')
        parser.add_argument('--end', help='Report end date (YYYY-MM-DD)', default='')
        parser.add_argument('--replace', action='store_true', help='Delete existing data for this date range first')

    def handle(self, *args, **options):
        filepath = options['file']
        start = None
        end = None
        if options['start']:
            start = datetime.strptime(options['start'], '%Y-%m-%d').date()
        if options['end']:
            end = datetime.strptime(options['end'], '%Y-%m-%d').date()

        self.stdout.write(f'Reading: {filepath}')

        # Try UTF-16 first (EliseAI export default), fallback to UTF-8
        for enc in ['utf-16', 'utf-8-sig', 'utf-8']:
            try:
                with open(filepath, 'r', encoding=enc) as f:
                    reader = csv.reader(f, delimiter='\t')
                    headers = next(reader)
                    rows = list(reader)
                self.stdout.write(f'Encoding: {enc}, Rows: {len(rows)}')
                break
            except (UnicodeDecodeError, UnicodeError):
                continue
        else:
            self.stderr.write('Could not read file with any encoding')
            return

        if options['replace'] and end:
            deleted = EliseAIMetrics.objects.filter(report_end=end).delete()[0]
            self.stdout.write(f'Deleted {deleted} existing rows for {end}')

        created = 0
        updated = 0
        for row in rows:
            name = row[0].strip() if row[0] else ''
            if not name or name == '-':
                continue

            defaults = {
                'report_start': start,
                'report_end': end,
                'interests': _int(row[2]) if len(row) > 2 else 0,
                'engaged_leads': _int(row[3]) if len(row) > 3 else 0,
                'leads': _int(row[5]) if len(row) > 5 else 0,
                'tours_booked': _int(row[6]) if len(row) > 6 else 0,
                'tours_attended': _int(row[8]) if len(row) > 8 else 0,
                'applications': _int(row[10]) if len(row) > 10 else 0,
                'leases_signed': _int(row[12]) if len(row) > 12 else 0,
                'ai_messages': _int(row[16]) if len(row) > 16 else 0,
                'hours_saved': _float(row[17]) if len(row) > 17 else 0,
                'lead_messages': _int(row[18]) if len(row) > 18 else 0,
                'follow_ups': _int(row[19]) if len(row) > 19 else 0,
                'lead_messages_email_sms': _int(row[21]) if len(row) > 21 else 0,
                'cross_sell_leads': _int(row[28]) if len(row) > 28 else 0,
                're_engaged_leads': _int(row[29]) if len(row) > 29 else 0,
                'ai_tours_booked': _int(row[30]) if len(row) > 30 else 0,
                'ai_tours_attended': _int(row[32]) if len(row) > 32 else 0,
                'ai_leases_signed': _int(row[34]) if len(row) > 34 else 0,
                'lead_engaged_rate': (row[4].strip() if len(row) > 4 else ''),
                'lead_booked_tour_rate': (row[7].strip() if len(row) > 7 else ''),
                'lead_attended_tour_rate': (row[9].strip() if len(row) > 9 else ''),
                'lead_signed_rate': (row[13].strip() if len(row) > 13 else ''),
            }

            _, is_new = EliseAIMetrics.objects.update_or_create(
                property_name=name,
                report_end=end,
                defaults=defaults,
            )
            if is_new:
                created += 1
            else:
                updated += 1

        self.stdout.write(self.style.SUCCESS(
            f'Done! Created: {created}, Updated: {updated}, Total: {EliseAIMetrics.objects.count()}'
        ))
