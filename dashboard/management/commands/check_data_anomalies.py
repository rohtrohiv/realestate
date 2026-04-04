"""Detect data anomalies in daily occupancy snapshots and alert via email.

Usage:
    python manage.py check_data_anomalies          # check today's data
    python manage.py check_data_anomalies --date 2026-04-03
    python manage.py check_data_anomalies --auto-patch   # patch and alert
"""
from datetime import date, timedelta
from django.core.management.base import BaseCommand
from django.db import connection


# Properties that dropped >50% occupancy in a single day are almost certainly bad data.
OCCUPANCY_DROP_THRESHOLD = 50  # percentage points


class Command(BaseCommand):
    help = 'Detect occupancy data anomalies and optionally patch + alert'

    def add_arguments(self, parser):
        parser.add_argument('--date', type=str, default='',
                            help='Check a specific date (YYYY-MM-DD). Default: today.')
        parser.add_argument('--auto-patch', action='store_true',
                            help='Automatically patch bad rows using prior day values.')
        parser.add_argument('--alert', action='store_true',
                            help='Send email alert for any anomalies found.')
        parser.add_argument('--dry-run', action='store_true',
                            help='Show what would be patched without making changes.')

    def handle(self, *args, **options):
        check_date = date.today()
        if options['date']:
            from datetime import datetime
            check_date = datetime.strptime(options['date'], '%Y-%m-%d').date()

        anomalies = self._detect_anomalies(check_date)

        if not anomalies:
            self.stdout.write(self.style.SUCCESS(f'No anomalies detected for {check_date}.'))
            return

        for a in anomalies:
            self.stdout.write(self.style.WARNING(
                f"ANOMALY: {a['name']} (code {a['code']}) — "
                f"occupied dropped from {a['prev_occupied']}/{a['total']} "
                f"to {a['curr_occupied']}/{a['total']} on {check_date}"
            ))

        if options['auto_patch'] and not options['dry_run']:
            patched = self._patch_anomalies(anomalies, check_date)
            self.stdout.write(self.style.SUCCESS(f'Patched {patched} rows.'))
        elif options['dry_run']:
            self.stdout.write('DRY RUN — no changes made.')

        if options['alert']:
            self._send_alert(anomalies, check_date, patched=options['auto_patch'])

    def _detect_anomalies(self, check_date):
        """Find properties where occupancy dropped drastically from the prior day."""
        prev_date = check_date - timedelta(days=1)
        anomalies = []

        with connection.cursor() as c:
            c.execute("""
                SELECT curr.community_name, curr.property_code,
                       curr.occupied_units, curr.total_units,
                       prev.occupied_units AS prev_occupied,
                       prev.percentage_occupacy AS prev_pct
                FROM web_ai.olympus_lease_trend_analysis curr
                JOIN web_ai.olympus_lease_trend_analysis prev
                    ON prev.community_name = curr.community_name
                    AND prev.snapshot_date = %s
                WHERE curr.snapshot_date = %s
                  AND prev.total_units > 0
                  AND prev.occupied_units > 0
                  AND (prev.percentage_occupacy - COALESCE(
                      CASE WHEN curr.total_units > 0
                           THEN curr.occupied_units::float / curr.total_units * 100
                           ELSE 0 END, 0)) > %s
                ORDER BY curr.community_name
            """, [prev_date, check_date, OCCUPANCY_DROP_THRESHOLD])

            for row in c.fetchall():
                anomalies.append({
                    'name': row[0],
                    'code': row[1],
                    'curr_occupied': row[2],
                    'total': row[3],
                    'prev_occupied': row[4],
                    'prev_pct': row[5],
                })

        return anomalies

    def _patch_anomalies(self, anomalies, check_date):
        """Restore occupancy to prior-day values for anomalous rows."""
        patched = 0
        prev_date = check_date - timedelta(days=1)

        with connection.cursor() as c:
            for a in anomalies:
                c.execute("""
                    UPDATE web_ai.olympus_lease_trend_analysis
                    SET occupied_units = %s,
                        percentage_occupacy = %s
                    WHERE community_name = %s
                      AND snapshot_date = %s
                      AND occupied_units != %s
                """, [a['prev_occupied'], a['prev_pct'], a['name'], check_date, a['prev_occupied']])
                patched += c.rowcount

        return patched

    def _send_alert(self, anomalies, check_date, patched=False):
        """Send email alert about detected anomalies."""
        try:
            from dashboard.graph_api import send_mail

            rows_html = ''
            for a in anomalies:
                rows_html += (
                    f'<tr>'
                    f'<td style="padding:8px 12px;border-bottom:1px solid #eee;">{a["name"]}</td>'
                    f'<td style="padding:8px 12px;border-bottom:1px solid #eee;">{a["code"]}</td>'
                    f'<td style="padding:8px 12px;border-bottom:1px solid #eee;">'
                    f'{a["prev_occupied"]}/{a["total"]} ({a["prev_pct"]:.1f}%)</td>'
                    f'<td style="padding:8px 12px;border-bottom:1px solid #eee;color:#D44040;font-weight:700;">'
                    f'{a["curr_occupied"]}/{a["total"]}</td>'
                    f'</tr>'
                )

            patch_note = ''
            if patched:
                patch_note = (
                    '<p style="color:#22915A;font-weight:600;">Auto-patched: '
                    'occupancy restored to prior-day values.</p>'
                )

            body = f'''<div style="font-family: Segoe UI, sans-serif; max-width: 700px;">
<h2 style="color: #D44040;">&#x1F6A8; Occupancy Data Anomaly — {check_date.strftime('%b %d, %Y')}</h2>
<p>The following properties show an abnormal occupancy drop (&gt;{OCCUPANCY_DROP_THRESHOLD}% in one day):</p>
<table style="border-collapse:collapse;width:100%;margin:12px 0;">
<tr style="background:#1E3A5F;color:#fff;">
<th style="padding:8px 12px;text-align:left;">Property</th>
<th style="padding:8px 12px;text-align:left;">Code</th>
<th style="padding:8px 12px;text-align:left;">Prior Day</th>
<th style="padding:8px 12px;text-align:left;">Current</th>
</tr>
{rows_html}
</table>
{patch_note}
<p><strong>Next steps:</strong> Investigate the RealPage scraper data feed for the affected properties.</p>
<p style="color:#6D6A63;font-size:12px;margin-top:20px;">
Generated by Olly anomaly detector (<code>manage.py check_data_anomalies</code>)</p>
</div>'''

            send_mail(
                from_email='theresa.morgan@olympusproperty.com',
                to_emails=[
                    'theresa.morgan@olympusproperty.com',
                    'nehal.patel@olympusproperty.com',
                ],
                subject=f'ALERT — Occupancy Data Anomaly Detected ({len(anomalies)} properties) — {check_date.strftime("%m/%d/%Y")}',
                body_html=body,
            )
            self.stdout.write(self.style.SUCCESS('Alert email sent.'))
        except Exception as e:
            self.stdout.write(self.style.ERROR(f'Failed to send alert: {e}'))
