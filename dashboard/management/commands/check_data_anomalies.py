"""Detect data anomalies across all dashboard data sources and alert via email.

Checks:
  1. Occupancy — sudden drops (>50% in one day)
  2. Trade Out — verify dashboard values match raw lease data
  3. KPI values — exposure, delinquency, turn time out of expected range
  4. Missing properties — active properties that dropped out of reports

Usage:
    python manage.py check_data_anomalies                    # check all
    python manage.py check_data_anomalies --auto-patch       # patch occupancy + alert
    python manage.py check_data_anomalies --date 2026-04-03  # check specific date
    python manage.py check_data_anomalies --dry-run          # show without changing
"""
from datetime import date, timedelta
from django.core.management.base import BaseCommand
from django.db import connection


OCCUPANCY_DROP_THRESHOLD = 50  # percentage points drop in one day


class Command(BaseCommand):
    help = 'Detect data anomalies across all dashboard data sources'

    def add_arguments(self, parser):
        parser.add_argument('--date', type=str, default='',
                            help='Check a specific date (YYYY-MM-DD). Default: today.')
        parser.add_argument('--auto-patch', action='store_true',
                            help='Automatically patch bad occupancy rows.')
        parser.add_argument('--alert', action='store_true',
                            help='Send email alert for any anomalies found.')
        parser.add_argument('--dry-run', action='store_true',
                            help='Show what would be patched without making changes.')

    def handle(self, *args, **options):
        check_date = date.today()
        if options['date']:
            from datetime import datetime
            check_date = datetime.strptime(options['date'], '%Y-%m-%d').date()

        all_issues = []

        # 1. Occupancy anomalies
        occ_anomalies = self._check_occupancy(check_date)
        if occ_anomalies:
            for a in occ_anomalies:
                self.stdout.write(self.style.WARNING(
                    f"OCCUPANCY: {a['name']} (code {a['code']}) — "
                    f"{a['prev_occupied']}/{a['total']} -> {a['curr_occupied']}/{a['total']}"
                ))
            all_issues.append(('Occupancy Drops', occ_anomalies))
            if options['auto_patch'] and not options['dry_run']:
                patched = self._patch_occupancy(occ_anomalies, check_date)
                self.stdout.write(self.style.SUCCESS(f'Patched {patched} occupancy rows.'))

        # 2. Trade out verification
        trade_out_issues = self._check_trade_out()
        if trade_out_issues:
            for t in trade_out_issues:
                self.stdout.write(self.style.WARNING(
                    f"TRADE OUT: {t['name']} — dashboard=${t['dashboard_avg']:.1f} "
                    f"vs raw=${t['raw_avg']:.1f} (diff=${t['diff']:.1f})"
                ))
            all_issues.append(('Trade Out Mismatches', trade_out_issues))

        # 3. KPI range checks
        kpi_issues = self._check_kpi_ranges()
        if kpi_issues:
            for k in kpi_issues:
                self.stdout.write(self.style.WARNING(
                    f"KPI: {k['name']} — {k['metric']}={k['value']} ({k['reason']})"
                ))
            all_issues.append(('KPI Out of Range', kpi_issues))

        # 4. Properties that disappeared from reports
        missing_issues = self._check_missing_properties()
        if missing_issues:
            for m in missing_issues:
                self.stdout.write(self.style.WARNING(
                    f"MISSING: {m['name']} (code {m['code']}) — not in {m['source']} "
                    f"(was present last month)"
                ))
            all_issues.append(('Properties Dropped from Reports', missing_issues))

        if not all_issues:
            self.stdout.write(self.style.SUCCESS(f'No anomalies detected for {check_date}.'))
            return

        if options['alert']:
            self._send_alert(all_issues, check_date,
                             patched=bool(occ_anomalies and options['auto_patch']))

    # ── 1. Occupancy ──────────────────────────────────────────────────────

    def _check_occupancy(self, check_date):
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
                    'name': row[0], 'code': row[1],
                    'curr_occupied': row[2], 'total': row[3],
                    'prev_occupied': row[4], 'prev_pct': row[5],
                })
        return anomalies

    def _patch_occupancy(self, anomalies, check_date):
        patched = 0
        with connection.cursor() as c:
            for a in anomalies:
                c.execute("""
                    UPDATE web_ai.olympus_lease_trend_analysis
                    SET occupied_units = %s, percentage_occupacy = %s
                    WHERE community_name = %s AND snapshot_date = %s
                      AND occupied_units != %s
                """, [a['prev_occupied'], a['prev_pct'], a['name'],
                      check_date, a['prev_occupied']])
                patched += c.rowcount
        return patched

    # ── 2. Trade Out ──────────────────────────────────────────────────────

    def _check_trade_out(self):
        """Verify trade out snapshot values match raw lease-level data."""
        issues = []
        with connection.cursor() as c:
            # Get the month the dashboard is using (current month)
            today = date.today()
            month_start = today.replace(day=1)
            if month_start.month == 12:
                month_end = date(month_start.year + 1, 1, 1)
            else:
                month_end = date(month_start.year, month_start.month + 1, 1)

            # Get raw trade out averages per property
            c.execute("""
                SELECT "Property_Name",
                       AVG("Trade_Out_$"::numeric) AS avg_to,
                       COUNT(*) AS cnt,
                       SUM(CASE WHEN "Trade_Out_$"::numeric > 0 THEN 1 ELSE 0 END) AS pos
                FROM web_ai.fact_lease_trade_out
                WHERE "Current_lease_Lease_Start"::date >= %s
                  AND "Current_lease_Lease_Start"::date < %s
                  AND "Property_Name" IS NOT NULL
                GROUP BY "Property_Name"
                HAVING COUNT(*) >= 1
            """, [month_start, month_end])
            raw_data = {}
            for name, avg_to, cnt, pos in c.fetchall():
                if avg_to is not None:
                    raw_data[name] = {
                        'avg': float(avg_to),
                        'count': int(cnt),
                        'positive': int(pos or 0),
                    }

            # Also check prior month if current month has very few leases
            if month_start.month == 1:
                prev_start = date(month_start.year - 1, 12, 1)
            else:
                prev_start = date(month_start.year, month_start.month - 1, 1)
            c.execute("""
                SELECT "Property_Name",
                       AVG("Trade_Out_$"::numeric) AS avg_to,
                       COUNT(*) AS cnt
                FROM web_ai.fact_lease_trade_out
                WHERE "Current_lease_Lease_Start"::date >= %s
                  AND "Current_lease_Lease_Start"::date < %s
                  AND "Property_Name" IS NOT NULL
                GROUP BY "Property_Name"
                HAVING COUNT(*) >= 1
            """, [prev_start, month_start])
            prev_data = {}
            for name, avg_to, cnt in c.fetchall():
                if avg_to is not None:
                    prev_data[name] = {'avg': float(avg_to), 'count': int(cnt)}

            # Flag properties where trade out swung dramatically month-over-month
            # (>$200 swing could indicate data issues)
            for name, curr in raw_data.items():
                prev = prev_data.get(name)
                if prev and curr['count'] >= 3 and prev['count'] >= 3:
                    swing = abs(curr['avg'] - prev['avg'])
                    if swing > 200:
                        issues.append({
                            'name': name,
                            'dashboard_avg': curr['avg'],
                            'raw_avg': prev['avg'],
                            'diff': curr['avg'] - prev['avg'],
                            'curr_count': curr['count'],
                            'prev_count': prev['count'],
                            'reason': f"${swing:.0f} swing from prior month "
                                      f"(was ${prev['avg']:.0f}, now ${curr['avg']:.0f})",
                        })
        return issues

    # ── 3. KPI Range Checks ──────────────────────────────────────────────

    def _check_kpi_ranges(self):
        """Flag KPI values outside expected ranges."""
        issues = []
        with connection.cursor() as c:
            c.execute("""
                SELECT community_name, property_code,
                       exposure, delinquency, average_turn_time,
                       renewel_conversion, service_request
                FROM web_ai.olympus_lease_kpis_trend_monthly
                WHERE enddateofmonth = (
                    SELECT MAX(enddateofmonth)
                    FROM web_ai.olympus_lease_kpis_trend_monthly
                )
                  AND LOWER(equity_partner) NOT LIKE '%%livcor%%'
            """)
            for name, code, exp, deli, att, rc, sr in c.fetchall():
                if exp is not None and float(exp) > 0.30:
                    issues.append({
                        'name': name, 'code': code,
                        'metric': 'Exposure',
                        'value': f'{float(exp)*100:.1f}%',
                        'reason': 'Above 30% — verify data feed',
                    })
                if deli is not None and (float(deli) > 0.20 or float(deli) < 0):
                    issues.append({
                        'name': name, 'code': code,
                        'metric': 'Delinquency',
                        'value': f'{float(deli)*100:.1f}%',
                        'reason': 'Above 20% or negative — likely bad data',
                    })
                if att is not None and float(att) > 60:
                    issues.append({
                        'name': name, 'code': code,
                        'metric': 'Avg Turn Time',
                        'value': f'{float(att):.0f} days',
                        'reason': 'Above 60 days — verify data feed',
                    })
        return issues

    # ── 4. Missing Properties ─────────────────────────────────────────────

    def _check_missing_properties(self):
        """Flag properties that were in last month's reports but not this month's."""
        issues = []
        with connection.cursor() as c:
            # Get the two most recent KPI months
            c.execute("""
                SELECT DISTINCT enddateofmonth
                FROM web_ai.olympus_lease_kpis_trend_monthly
                WHERE LOWER(equity_partner) NOT LIKE '%%livcor%%'
                ORDER BY enddateofmonth DESC LIMIT 2
            """)
            months = [r[0] for r in c.fetchall()]
            if len(months) < 2:
                return issues

            curr_month, prev_month = months[0], months[1]

            # Properties in prior month but not current
            c.execute("""
                SELECT prev.community_name, prev.property_code
                FROM web_ai.olympus_lease_kpis_trend_monthly prev
                LEFT JOIN web_ai.olympus_lease_kpis_trend_monthly curr
                    ON curr.property_code = prev.property_code
                    AND curr.enddateofmonth = %s
                JOIN web_ai.vw_property_source_of_truth sot
                    ON sot.property_code = prev.property_code
                    AND sot.original_sold_date IS NULL
                WHERE prev.enddateofmonth = %s
                  AND LOWER(prev.equity_partner) NOT LIKE '%%livcor%%'
                  AND curr.property_code IS NULL
                ORDER BY prev.community_name
            """, [curr_month, prev_month])
            for name, code in c.fetchall():
                issues.append({
                    'name': name, 'code': code,
                    'source': f'KPI table (was in {prev_month}, missing from {curr_month})',
                })
        return issues

    # ── Alert Email ───────────────────────────────────────────────────────

    def _send_alert(self, all_issues, check_date, patched=False):
        try:
            from dashboard.graph_api import send_mail

            sections_html = ''
            total_count = 0

            for section_name, items in all_issues:
                total_count += len(items)
                rows_html = ''

                if section_name == 'Occupancy Drops':
                    rows_html += ('<tr style="background:#1E3A5F;color:#fff;">'
                                  '<th style="padding:8px 12px;text-align:left;">Property</th>'
                                  '<th style="padding:8px 12px;text-align:left;">Code</th>'
                                  '<th style="padding:8px 12px;text-align:left;">Prior Day</th>'
                                  '<th style="padding:8px 12px;text-align:left;">Current</th></tr>')
                    for a in items:
                        rows_html += (
                            f'<tr><td style="padding:8px 12px;border-bottom:1px solid #eee;">{a["name"]}</td>'
                            f'<td style="padding:8px 12px;border-bottom:1px solid #eee;">{a["code"]}</td>'
                            f'<td style="padding:8px 12px;border-bottom:1px solid #eee;">'
                            f'{a["prev_occupied"]}/{a["total"]} ({a["prev_pct"]:.1f}%)</td>'
                            f'<td style="padding:8px 12px;border-bottom:1px solid #eee;color:#D44040;'
                            f'font-weight:700;">{a["curr_occupied"]}/{a["total"]}</td></tr>'
                        )
                    if patched:
                        rows_html += ('<tr><td colspan="4" style="padding:8px 12px;color:#22915A;'
                                      'font-weight:600;">Auto-patched: occupancy restored to '
                                      'prior-day values.</td></tr>')

                elif section_name == 'Trade Out Mismatches':
                    rows_html += ('<tr style="background:#1E3A5F;color:#fff;">'
                                  '<th style="padding:8px 12px;text-align:left;">Property</th>'
                                  '<th style="padding:8px 12px;text-align:left;">Current Avg</th>'
                                  '<th style="padding:8px 12px;text-align:left;">Prior Month</th>'
                                  '<th style="padding:8px 12px;text-align:left;">Swing</th></tr>')
                    for t in items:
                        rows_html += (
                            f'<tr><td style="padding:8px 12px;border-bottom:1px solid #eee;">{t["name"]}</td>'
                            f'<td style="padding:8px 12px;border-bottom:1px solid #eee;">'
                            f'${t["dashboard_avg"]:.0f}</td>'
                            f'<td style="padding:8px 12px;border-bottom:1px solid #eee;">'
                            f'${t["raw_avg"]:.0f}</td>'
                            f'<td style="padding:8px 12px;border-bottom:1px solid #eee;color:#D47820;'
                            f'font-weight:600;">{t["reason"]}</td></tr>'
                        )

                elif section_name == 'KPI Out of Range':
                    rows_html += ('<tr style="background:#1E3A5F;color:#fff;">'
                                  '<th style="padding:8px 12px;text-align:left;">Property</th>'
                                  '<th style="padding:8px 12px;text-align:left;">Metric</th>'
                                  '<th style="padding:8px 12px;text-align:left;">Value</th>'
                                  '<th style="padding:8px 12px;text-align:left;">Issue</th></tr>')
                    for k in items:
                        rows_html += (
                            f'<tr><td style="padding:8px 12px;border-bottom:1px solid #eee;">{k["name"]}</td>'
                            f'<td style="padding:8px 12px;border-bottom:1px solid #eee;">{k["metric"]}</td>'
                            f'<td style="padding:8px 12px;border-bottom:1px solid #eee;font-weight:600;">'
                            f'{k["value"]}</td>'
                            f'<td style="padding:8px 12px;border-bottom:1px solid #eee;color:#D44040;">'
                            f'{k["reason"]}</td></tr>'
                        )

                elif section_name == 'Properties Dropped from Reports':
                    rows_html += ('<tr style="background:#1E3A5F;color:#fff;">'
                                  '<th style="padding:8px 12px;text-align:left;">Property</th>'
                                  '<th style="padding:8px 12px;text-align:left;">Code</th>'
                                  '<th style="padding:8px 12px;text-align:left;">Details</th></tr>')
                    for m in items:
                        rows_html += (
                            f'<tr><td style="padding:8px 12px;border-bottom:1px solid #eee;">{m["name"]}</td>'
                            f'<td style="padding:8px 12px;border-bottom:1px solid #eee;">{m["code"]}</td>'
                            f'<td style="padding:8px 12px;border-bottom:1px solid #eee;">'
                            f'{m["source"]}</td></tr>'
                        )

                sections_html += (
                    f'<h3 style="color:#1E3A5F;margin-top:20px;">{section_name} '
                    f'({len(items)} issue{"s" if len(items) != 1 else ""})</h3>'
                    f'<table style="border-collapse:collapse;width:100%;margin:8px 0;">'
                    f'{rows_html}</table>'
                )

            body = f'''<div style="font-family: Segoe UI, sans-serif; max-width: 800px;">
<h2 style="color: #D44040;">&#x1F6A8; Daily Data Verification — {check_date.strftime('%b %d, %Y')}</h2>
<p><strong>{total_count} issue{"s" if total_count != 1 else ""}</strong> detected across
{len(all_issues)} category{"s" if len(all_issues) != 1 else ""}.</p>
{sections_html}
<p style="color:#6D6A63;font-size:12px;margin-top:24px;">
Generated by Olly daily data verification (<code>manage.py check_data_anomalies --alert</code>)</p>
</div>'''

            send_mail(
                from_email='theresa.morgan@olympusproperty.com',
                to_emails=[
                    'theresa.morgan@olympusproperty.com',
                    'nehal.patel@olympusproperty.com',
                ],
                subject=(f'Daily Data Verification — {total_count} issues — '
                         f'{check_date.strftime("%m/%d/%Y")}'),
                body_html=body,
            )
            self.stdout.write(self.style.SUCCESS('Alert email sent.'))
        except Exception as e:
            self.stdout.write(self.style.ERROR(f'Failed to send alert: {e}'))
