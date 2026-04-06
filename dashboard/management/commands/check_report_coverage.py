"""Verify all active portfolio properties have data in every report source.

Checks that each active (non-LivCor, non-sold) property appears in:
  1. olympus_lease_trend_analysis (daily occupancy snapshot)
  2. olympus_lease_kpis_trend_monthly (monthly KPIs)
  3. fact_lease_report (lease-level data)
  4. fact_lease_expiration_renewal (renewal decisions)
  5. total_unit_occupancy_drill_through (unit-level detail)

Usage:
    python manage.py check_report_coverage              # check all reports
    python manage.py check_report_coverage --alert      # check and email gaps
    python manage.py check_report_coverage --verbose     # show per-property detail
"""
from datetime import date
from django.core.management.base import BaseCommand
from django.db import connection


REPORT_SOURCES = [
    {
        'name': 'Daily Occupancy Snapshot',
        'table': 'olympus_lease_trend_analysis',
        'sql': """
            SELECT DISTINCT community_name, property_code
            FROM web_ai.olympus_lease_trend_analysis
            WHERE snapshot_date = (SELECT MAX(snapshot_date) FROM web_ai.olympus_lease_trend_analysis)
              AND LOWER(equity_partner) NOT LIKE '%%livcor%%'
        """,
    },
    {
        'name': 'Monthly KPIs',
        'table': 'olympus_lease_kpis_trend_monthly',
        'sql': """
            SELECT DISTINCT community_name, property_code
            FROM web_ai.olympus_lease_kpis_trend_monthly
            WHERE enddateofmonth = (SELECT MAX(enddateofmonth) FROM web_ai.olympus_lease_kpis_trend_monthly)
              AND LOWER(equity_partner) NOT LIKE '%%livcor%%'
        """,
    },
    {
        'name': 'Lease Report',
        'table': 'fact_lease_report',
        'sql': """
            SELECT DISTINCT 'lease_report',
                   SPLIT_PART(site_id_property_unit_number, '-', 2)::int AS property_code
            FROM web_ai.fact_lease_report
            WHERE site_id_property_unit_number IS NOT NULL
        """,
    },
    {
        'name': 'Expiration/Renewal Decisions',
        'table': 'vw_fact_lease_expiration_renewal',
        'sql': """
            SELECT DISTINCT 'exp_renewal',
                   property_code::int AS property_code
            FROM web_ai.vw_fact_lease_expiration_renewal
            WHERE import_type = 'Current'
              AND property_code IS NOT NULL
        """,
    },
    {
        'name': 'Unit Occupancy Drill-Through',
        'table': 'total_unit_occupancy_drill_through',
        'sql': """
            SELECT DISTINCT community_name,
                   SPLIT_PART(site_id_property_unit_number, '-', 2)::int AS property_code
            FROM web_ai.total_unit_occupancy_drill_through
            WHERE community_name IS NOT NULL
              AND LOWER(COALESCE(equity_partner, '')) NOT LIKE '%%livcor%%'
        """,
    },
]


class Command(BaseCommand):
    help = 'Check that all active portfolio properties have data in every report source'

    def add_arguments(self, parser):
        parser.add_argument('--alert', action='store_true',
                            help='Send email alert if gaps are found.')
        parser.add_argument('--verbose', action='store_true',
                            help='Show per-property detail.')

    def handle(self, *args, **options):
        # Get active portfolio: properties that appeared in the KPI table last month
        # (not just source of truth, which includes properties not yet on RealPage)
        active_props = {}
        with connection.cursor() as c:
            # Use the two most recent KPI months to build the active set
            c.execute("""
                SELECT DISTINCT k.property_code, k.community_name
                FROM web_ai.olympus_lease_kpis_trend_monthly k
                JOIN web_ai.vw_property_source_of_truth s
                    ON s.property_code = k.property_code
                    AND s.original_sold_date IS NULL
                WHERE k.enddateofmonth >= (
                    SELECT MAX(enddateofmonth) - INTERVAL '60 days'
                    FROM web_ai.olympus_lease_kpis_trend_monthly
                )
                  AND LOWER(k.equity_partner) NOT LIKE '%%livcor%%'
                  AND k.property_code IS NOT NULL
                  AND k.community_name IS NOT NULL
                ORDER BY k.community_name
            """)
            for code, name in c.fetchall():
                active_props[int(code)] = name

        self.stdout.write(f'Active portfolio: {len(active_props)} properties (appeared in KPIs last 2 months, non-sold, non-LivCor)')
        self.stdout.write('')

        all_gaps = {}
        for source in REPORT_SOURCES:
            with connection.cursor() as c:
                try:
                    c.execute(source['sql'])
                    source_codes = {int(r[1]) for r in c.fetchall() if r[1]}
                except Exception as e:
                    self.stdout.write(self.style.ERROR(
                        f"  {source['name']}: QUERY FAILED — {e}"
                    ))
                    continue

            missing_codes = set(active_props.keys()) - source_codes
            missing_names = sorted([active_props[c] for c in missing_codes])

            if missing_names:
                all_gaps[source['name']] = missing_names
                self.stdout.write(self.style.WARNING(
                    f"  {source['name']}: MISSING {len(missing_names)} properties"
                ))
                if options['verbose']:
                    for name in missing_names:
                        self.stdout.write(f"    - {name}")
            else:
                self.stdout.write(self.style.SUCCESS(
                    f"  {source['name']}: all {len(active_props)} properties present"
                ))

        if not all_gaps:
            self.stdout.write('')
            self.stdout.write(self.style.SUCCESS('All reports have complete coverage.'))
            return

        if options['alert']:
            self._send_alert(active_props, all_gaps)

    def _send_alert(self, active_props, all_gaps):
        try:
            from dashboard.graph_api import send_mail

            rows_html = ''
            for source_name, missing in all_gaps.items():
                props_list = ', '.join(missing[:15])
                if len(missing) > 15:
                    props_list += f' ... and {len(missing) - 15} more'
                rows_html += (
                    f'<tr>'
                    f'<td style="padding:8px 12px;border-bottom:1px solid #eee;">{source_name}</td>'
                    f'<td style="padding:8px 12px;border-bottom:1px solid #eee;color:#D44040;'
                    f'font-weight:600;">{len(missing)}</td>'
                    f'<td style="padding:8px 12px;border-bottom:1px solid #eee;font-size:12px;">'
                    f'{props_list}</td>'
                    f'</tr>'
                )

            body = f'''<div style="font-family: Segoe UI, sans-serif; max-width: 800px;">
<h2 style="color: #D47820;">&#x26A0; Daily Report Coverage Check — {date.today().strftime('%b %d, %Y')}</h2>
<p>Active portfolio: <strong>{len(active_props)}</strong> properties (excl. LivCor and sold).
The following report sources are missing data for some properties:</p>
<table style="border-collapse:collapse;width:100%;margin:12px 0;">
<tr style="background:#1E3A5F;color:#fff;">
<th style="padding:8px 12px;text-align:left;">Report Source</th>
<th style="padding:8px 12px;text-align:left;">Missing</th>
<th style="padding:8px 12px;text-align:left;">Properties</th>
</tr>
{rows_html}
</table>
<p><strong>Action:</strong> Investigate whether the data feed for the missing properties
has stopped or if the property needs to be onboarded to the report.</p>
<p style="color:#6D6A63;font-size:12px;margin-top:20px;">
Generated by Olly report coverage checker (<code>manage.py check_report_coverage</code>)</p>
</div>'''

            send_mail(
                from_email='theresa.morgan@olympusproperty.com',
                to_emails=[
                    'theresa.morgan@olympusproperty.com',
                    'nehal.patel@olympusproperty.com',
                ],
                subject=f'Report Coverage Gaps — {len(all_gaps)} sources missing data — {date.today().strftime("%m/%d/%Y")}',
                body_html=body,
            )
            self.stdout.write(self.style.SUCCESS('Alert email sent.'))
        except Exception as e:
            self.stdout.write(self.style.ERROR(f'Failed to send alert: {e}'))
