"""Daily data verification for Portfolio Overview, Property Overview, and all drillthroughs.

Checks every data source that feeds the dashboard pages:
  1. Occupancy snapshots — sudden drops, zeros, missing properties
  2. KPI table — exposure, delinquency, turn time, service requests out of range
  3. Trade out — values match raw leases, month-over-month swings
  4. Revenue — nulls, zeros, sudden drops
  5. Renewal conversion — mismatches between KPI and lease-level data
  6. Drillthrough tables — stale data, missing properties
  7. Property coverage — active properties dropped from any report

Usage:
    python manage.py check_data_anomalies                    # check all
    python manage.py check_data_anomalies --auto-patch       # patch + alert
    python manage.py check_data_anomalies --alert            # email results
"""
from datetime import date, timedelta
from django.core.management.base import BaseCommand
from django.db import connection


OCCUPANCY_DROP_THRESHOLD = 50   # percentage points
TRADE_OUT_SWING_THRESHOLD = 200  # dollars month-over-month


class Command(BaseCommand):
    help = 'Daily data verification for all dashboard pages and drillthroughs'

    def add_arguments(self, parser):
        parser.add_argument('--date', type=str, default='')
        parser.add_argument('--auto-patch', action='store_true')
        parser.add_argument('--alert', action='store_true')
        parser.add_argument('--dry-run', action='store_true')

    def handle(self, *args, **options):
        check_date = date.today()
        if options['date']:
            from datetime import datetime
            check_date = datetime.strptime(options['date'], '%Y-%m-%d').date()

        all_issues = []
        patched_occ = False

        # ── 1. Occupancy Snapshots ──
        occ = self._check_occupancy(check_date)
        if occ:
            all_issues.append(('Occupancy Anomalies', occ))
            if options['auto_patch'] and not options['dry_run']:
                n = self._patch_occupancy(occ, check_date)
                self.stdout.write(self.style.SUCCESS(f'Patched {n} occupancy rows.'))
                patched_occ = True

        # ── 2. KPI Range Checks ──
        kpi = self._check_kpi_ranges()
        if kpi:
            all_issues.append(('KPI Values Out of Range', kpi))

        # ── 3. Revenue ──
        rev = self._check_revenue()
        if rev:
            all_issues.append(('Revenue Issues', rev))

        # ── 4. Trade Out ──
        to = self._check_trade_out()
        if to:
            all_issues.append(('Trade Out Swings', to))

        # ── 5. Renewal Conversion ──
        ren = self._check_renewal_conversion()
        if ren:
            all_issues.append(('Renewal Conversion Issues', ren))

        # ── 6. Drillthrough Freshness ──
        drill = self._check_drillthrough_freshness()
        if drill:
            all_issues.append(('Stale Drillthrough Data', drill))

        # ── 7. Property Coverage ──
        cov = self._check_property_coverage()
        if cov:
            all_issues.append(('Properties Missing from Reports', cov))

        # ── 8. Ranking Count Validation ──
        cnt = self._check_ranking_counts()
        if cnt:
            all_issues.append(('Ranking Count Mismatches', cnt))

        # Print summary
        for section, items in all_issues:
            for item in items:
                self.stdout.write(self.style.WARNING(f"{section}: {item['summary']}"))

        if not all_issues:
            self.stdout.write(self.style.SUCCESS(f'All checks passed for {check_date}.'))

        if options['alert'] and all_issues:
            self._send_alert(all_issues, check_date, patched_occ)

    # ── 1. Occupancy ─────────────────────────────────────────────────────

    def _check_occupancy(self, check_date):
        issues = []
        prev_date = check_date - timedelta(days=1)
        with connection.cursor() as c:
            # Sudden drops
            c.execute("""
                SELECT curr.community_name, curr.property_code,
                       curr.occupied_units, curr.total_units,
                       prev.occupied_units, prev.percentage_occupacy
                FROM web_ai.olympus_lease_trend_analysis curr
                JOIN web_ai.olympus_lease_trend_analysis prev
                    ON prev.community_name = curr.community_name
                    AND prev.snapshot_date = %s
                WHERE curr.snapshot_date = %s
                  AND prev.total_units > 0 AND prev.occupied_units > 0
                  AND (prev.percentage_occupacy - COALESCE(
                      CASE WHEN curr.total_units > 0
                           THEN curr.occupied_units::float / curr.total_units * 100
                           ELSE 0 END, 0)) > %s
            """, [prev_date, check_date, OCCUPANCY_DROP_THRESHOLD])
            for name, code, curr_occ, total, prev_occ, prev_pct in c.fetchall():
                issues.append({
                    'summary': f'{name} (code {code}) — {prev_occ}/{total} -> {curr_occ}/{total}',
                    'name': name, 'code': code, 'curr_occupied': curr_occ,
                    'total': total, 'prev_occupied': prev_occ, 'prev_pct': prev_pct,
                    'type': 'drop',
                })

            # Zero occupancy for properties that should have data
            c.execute("""
                SELECT curr.community_name, curr.property_code, curr.total_units,
                       prev.occupied_units, prev.percentage_occupacy
                FROM web_ai.olympus_lease_trend_analysis curr
                JOIN web_ai.vw_property_source_of_truth sot
                    ON sot.property_code = curr.property_code
                    AND sot.original_sold_date IS NULL
                LEFT JOIN web_ai.olympus_lease_trend_analysis prev
                    ON prev.property_code = curr.property_code
                    AND prev.snapshot_date = %s
                WHERE curr.snapshot_date = %s
                  AND curr.total_units > 10
                  AND curr.occupied_units = 0
                  AND LOWER(curr.equity_partner) NOT LIKE '%%livcor%%'
            """, [prev_date, check_date])
            for name, code, total, prev_occ, prev_pct in c.fetchall():
                # Don't double-count drops already caught above
                if not any(i['code'] == code for i in issues):
                    issues.append({
                        'summary': f'{name} (code {code}) — 0 occupied of {total} units',
                        'name': name, 'code': code, 'type': 'zero',
                        'total': total,
                        'prev_occupied': prev_occ or 0,
                        'prev_pct': float(prev_pct) if prev_pct else 0,
                        'curr_occupied': 0,
                    })
        return issues

    def _patch_occupancy(self, anomalies, check_date):
        patched = 0
        with connection.cursor() as c:
            for a in anomalies:
                if a['type'] == 'drop' and a['prev_occupied'] > 0:
                    c.execute("""
                        UPDATE web_ai.olympus_lease_trend_analysis
                        SET occupied_units = %s, percentage_occupacy = %s
                        WHERE community_name = %s AND snapshot_date = %s
                          AND occupied_units != %s
                    """, [a['prev_occupied'], a['prev_pct'], a['name'],
                          check_date, a['prev_occupied']])
                    patched += c.rowcount
                elif a['type'] == 'zero' and a['prev_occupied'] > 0:
                    # ETL bug: vac_counts CTE produces no row when a property
                    # has zero vacant units, so occupied_units defaults to 0.
                    # Restore from prior day until the stored proc is fixed.
                    c.execute("""
                        UPDATE web_ai.olympus_lease_trend_analysis
                        SET occupied_units = %s, percentage_occupacy = %s
                        WHERE community_name = %s AND snapshot_date = %s
                          AND occupied_units = 0
                    """, [a['prev_occupied'], a['prev_pct'], a['name'],
                          check_date])
                    patched += c.rowcount
        return patched

    # ── 2. KPI Ranges ────────────────────────────────────────────────────

    def _check_kpi_ranges(self):
        issues = []
        with connection.cursor() as c:
            c.execute("""
                SELECT community_name, property_code,
                       exposure, delinquency, average_turn_time,
                       renewel_conversion, service_request
                FROM web_ai.olympus_lease_kpis_trend_monthly
                WHERE enddateofmonth = (
                    SELECT MAX(enddateofmonth)
                    FROM web_ai.olympus_lease_kpis_trend_monthly)
                  AND LOWER(equity_partner) NOT LIKE '%%livcor%%'
            """)
            for name, code, exp, deli, att, rc, sr in c.fetchall():
                if exp is not None and float(exp) > 0.30:
                    issues.append({
                        'summary': f'{name} — Exposure {float(exp)*100:.1f}% (>30%)',
                        'metric': 'Exposure', 'value': f'{float(exp)*100:.1f}%',
                    })
                if deli is not None and (float(deli) > 0.20 or float(deli) < 0):
                    issues.append({
                        'summary': f'{name} — Delinquency {float(deli)*100:.1f}% (out of range)',
                        'metric': 'Delinquency', 'value': f'{float(deli)*100:.1f}%',
                    })
                if att is not None and float(att) > 60:
                    issues.append({
                        'summary': f'{name} — Turn Time {float(att):.0f} days (>60)',
                        'metric': 'Turn Time', 'value': f'{float(att):.0f} days',
                    })
                if sr is not None and int(sr) > 500:
                    issues.append({
                        'summary': f'{name} — {int(sr)} service requests (>500)',
                        'metric': 'Service Requests', 'value': str(int(sr)),
                    })
        return issues

    # ── 3. Revenue ───────────────────────────────────────────────────────

    def _check_revenue(self):
        issues = []
        with connection.cursor() as c:
            # Get last 2 complete months
            c.execute("""
                SELECT DISTINCT enddateofmonth
                FROM web_ai.olympus_lease_kpis_trend_monthly
                WHERE total_rental_income IS NOT NULL
                  AND LOWER(equity_partner) NOT LIKE '%%livcor%%'
                ORDER BY enddateofmonth DESC LIMIT 2
            """)
            months = [r[0] for r in c.fetchall()]
            if len(months) < 2:
                return issues

            curr_month, prev_month = months[0], months[1]

            # Properties with revenue that dropped >50%
            c.execute("""
                SELECT c.community_name, c.property_code,
                       c.total_rental_income AS curr_rev,
                       p.total_rental_income AS prev_rev
                FROM web_ai.olympus_lease_kpis_trend_monthly c
                JOIN web_ai.olympus_lease_kpis_trend_monthly p
                    ON p.property_code = c.property_code
                    AND p.enddateofmonth = %s
                WHERE c.enddateofmonth = %s
                  AND LOWER(c.equity_partner) NOT LIKE '%%livcor%%'
                  AND c.total_rental_income IS NOT NULL
                  AND p.total_rental_income IS NOT NULL
                  AND p.total_rental_income > 0
                  AND (c.total_rental_income::float / p.total_rental_income::float) < 0.5
            """, [prev_month, curr_month])
            for name, code, curr_rev, prev_rev in c.fetchall():
                issues.append({
                    'summary': (f'{name} (code {code}) — Revenue dropped >50%: '
                                f'${int(prev_rev):,} -> ${int(curr_rev):,}'),
                })

            # Properties with NULL revenue in current month that had it before
            c.execute("""
                SELECT c.community_name, c.property_code, p.total_rental_income
                FROM web_ai.olympus_lease_kpis_trend_monthly c
                JOIN web_ai.olympus_lease_kpis_trend_monthly p
                    ON p.property_code = c.property_code
                    AND p.enddateofmonth = %s
                JOIN web_ai.vw_property_source_of_truth sot
                    ON sot.property_code = c.property_code
                    AND sot.original_sold_date IS NULL
                WHERE c.enddateofmonth = %s
                  AND LOWER(c.equity_partner) NOT LIKE '%%livcor%%'
                  AND c.total_rental_income IS NULL
                  AND p.total_rental_income IS NOT NULL
                  AND p.total_rental_income > 0
            """, [prev_month, curr_month])
            for name, code, prev_rev in c.fetchall():
                issues.append({
                    'summary': f'{name} (code {code}) — Revenue is NULL (was ${int(prev_rev):,} last month)',
                })
        return issues

    # ── 4. Trade Out ─────────────────────────────────────────────────────

    def _check_trade_out(self):
        issues = []
        today = date.today()
        curr_start = today.replace(day=1)
        if curr_start.month == 12:
            curr_end = date(curr_start.year + 1, 1, 1)
        else:
            curr_end = date(curr_start.year, curr_start.month + 1, 1)
        if curr_start.month == 1:
            prev_start = date(curr_start.year - 1, 12, 1)
        else:
            prev_start = date(curr_start.year, curr_start.month - 1, 1)

        with connection.cursor() as c:
            # Get current and prior month averages per property
            c.execute("""
                WITH curr AS (
                    SELECT "Property_Name", AVG("Trade_Out_$"::numeric) AS avg_to, COUNT(*) AS cnt
                    FROM web_ai.fact_lease_trade_out
                    WHERE "Current_lease_Lease_Start"::date >= %s
                      AND "Current_lease_Lease_Start"::date < %s
                      AND "Property_Name" IS NOT NULL
                    GROUP BY "Property_Name" HAVING COUNT(*) >= 3
                ),
                prev AS (
                    SELECT "Property_Name", AVG("Trade_Out_$"::numeric) AS avg_to, COUNT(*) AS cnt
                    FROM web_ai.fact_lease_trade_out
                    WHERE "Current_lease_Lease_Start"::date >= %s
                      AND "Current_lease_Lease_Start"::date < %s
                      AND "Property_Name" IS NOT NULL
                    GROUP BY "Property_Name" HAVING COUNT(*) >= 3
                )
                SELECT c."Property_Name", c.avg_to, p.avg_to,
                       c.cnt, p.cnt, ABS(c.avg_to - p.avg_to) AS swing
                FROM curr c
                JOIN prev p ON p."Property_Name" = c."Property_Name"
                WHERE ABS(c.avg_to - p.avg_to) > %s
                ORDER BY swing DESC
            """, [curr_start, curr_end, prev_start, curr_start, TRADE_OUT_SWING_THRESHOLD])
            for name, curr_avg, prev_avg, curr_cnt, prev_cnt, swing in c.fetchall():
                issues.append({
                    'summary': (f'{name} — ${float(swing):.0f} swing '
                                f'(was ${float(prev_avg):.0f} [{int(prev_cnt)} leases], '
                                f'now ${float(curr_avg):.0f} [{int(curr_cnt)} leases])'),
                })
        return issues

    # ── 5. Renewal Conversion ────────────────────────────────────────────

    def _check_renewal_conversion(self):
        issues = []
        with connection.cursor() as c:
            # Properties with 0% renewal and >5 expirations — may indicate missing data
            c.execute("""
                SELECT community_name, property_code, expirations, renewed
                FROM web_ai.olympus_lease_kpis_trend_monthly
                WHERE enddateofmonth = (
                    SELECT MAX(enddateofmonth)
                    FROM web_ai.olympus_lease_kpis_trend_monthly)
                  AND LOWER(equity_partner) NOT LIKE '%%livcor%%'
                  AND expirations IS NOT NULL AND expirations > 5
                  AND (renewed IS NULL OR renewed = 0)
            """)
            for name, code, exp, ren in c.fetchall():
                issues.append({
                    'summary': (f'{name} (code {code}) — 0 renewed of {int(exp)} expirations '
                                f'(possible missing renewal data)'),
                })

            # Check for properties where fact_lease_expiration_renewal has all "Unknown"
            # but vw_fact_lease shows notices or renewals
            c.execute("""
                SELECT ler.property_code,
                       COUNT(*) AS total_unknown,
                       COUNT(*) FILTER (WHERE fl.notice_given_date IS NOT NULL
                                        OR fl.renewal_start_date IS NOT NULL) AS has_data
                FROM web_ai.vw_fact_lease_expiration_renewal ler
                JOIN web_ai.vw_fact_lease fl
                    ON fl.site_id_property_unit_number = ler.site_id_property_unit_number
                    AND fl.lease_end_date = ler.lease_end_date
                WHERE ler.import_type = 'Current'
                  AND ler.decision = 'Unknown'
                  AND ler.lease_end_date >= %s
                  AND ler.lease_end_date <= %s
                GROUP BY ler.property_code
                HAVING COUNT(*) FILTER (WHERE fl.notice_given_date IS NOT NULL
                                        OR fl.renewal_start_date IS NOT NULL) > 0
            """, [date.today().replace(day=1),
                  (date.today().replace(day=1) + timedelta(days=31)).replace(day=1) - timedelta(days=1)])
            for code, total_unk, has_data in c.fetchall():
                issues.append({
                    'summary': (f'Code {code} — {int(has_data)} leases marked "Unknown" in '
                                f'expiration_renewal but have notice/renewal data in vw_fact_lease'),
                })
        return issues

    # ── 6. Drillthrough Freshness ────────────────────────────────────────

    def _check_drillthrough_freshness(self):
        issues = []
        stale_days = 3  # alert if data is older than 3 days
        today = date.today()

        checks = [
            ('Occupancy Drill-Through', 'total_unit_occupancy_drill_through',
             "SELECT MAX(move_out_date::date) FROM web_ai.total_unit_occupancy_drill_through"),
            ('Service Request Drill-Through', 'service_request_drill_through',
             "SELECT MAX(created_date::date) FROM web_ai.service_request_drill_through"),
            ('Delinquency Drill-Through', 'delinquency_drill_through',
             "SELECT MAX(insert_date::date) FROM web_ai.delinquency_drill_through"),
            ('Occupancy Snapshot', 'olympus_lease_trend_analysis',
             "SELECT MAX(snapshot_date) FROM web_ai.olympus_lease_trend_analysis"),
        ]
        with connection.cursor() as c:
            for label, table, sql in checks:
                try:
                    c.execute(sql)
                    latest = c.fetchone()[0]
                    if latest and (today - latest).days > stale_days:
                        issues.append({
                            'summary': (f'{label} — last data is {latest} '
                                        f'({(today - latest).days} days old)'),
                        })
                except Exception as e:
                    issues.append({'summary': f'{label} — query failed: {e}'})
        return issues

    # ── 7. Property Coverage ─────────────────────────────────────────────

    def _check_property_coverage(self):
        issues = []
        with connection.cursor() as c:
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
                    'summary': (f'{name} (code {code}) — was in {prev_month} KPI data, '
                                f'missing from {curr_month}'),
                })
        return issues

    # ── 8. Ranking Count Validation ─────────────────────────────────────

    def _check_ranking_counts(self):
        """Verify that each ranking metric has the same property count as the overview page."""
        issues = []
        with connection.cursor() as c:
            # Get the expected count: properties shown on the overview page
            # This mirrors the overview_page logic: KPI properties for the latest month
            c.execute("""
                SELECT COUNT(DISTINCT community_name)
                FROM web_ai.olympus_lease_kpis_trend_monthly
                WHERE enddateofmonth = (
                    SELECT MAX(enddateofmonth)
                    FROM web_ai.olympus_lease_kpis_trend_monthly)
                  AND LOWER(equity_partner) NOT LIKE '%%livcor%%'
            """)
            expected = c.fetchone()[0]

            # Check each ranking metric's count
            metrics = {
                'Exposure': """
                    SELECT COUNT(*) FROM web_ai.olympus_lease_kpis_trend_monthly
                    WHERE enddateofmonth = (SELECT MAX(enddateofmonth) FROM web_ai.olympus_lease_kpis_trend_monthly)
                      AND LOWER(equity_partner) NOT LIKE '%%livcor%%'
                      AND exposure IS NOT NULL""",
                'Delinquency': """
                    SELECT COUNT(*) FROM web_ai.olympus_lease_kpis_trend_monthly
                    WHERE enddateofmonth = (SELECT MAX(enddateofmonth) FROM web_ai.olympus_lease_kpis_trend_monthly)
                      AND LOWER(equity_partner) NOT LIKE '%%livcor%%'
                      AND delinquency IS NOT NULL AND delinquency >= 0 AND delinquency <= 1""",
                'Service Requests': """
                    SELECT COUNT(*) FROM web_ai.olympus_lease_kpis_trend_monthly
                    WHERE enddateofmonth = (SELECT MAX(enddateofmonth) FROM web_ai.olympus_lease_kpis_trend_monthly)
                      AND LOWER(equity_partner) NOT LIKE '%%livcor%%'
                      AND service_request IS NOT NULL""",
                'Avg Turn Time': """
                    SELECT COUNT(*) FROM web_ai.olympus_lease_kpis_trend_monthly
                    WHERE enddateofmonth = (SELECT MAX(enddateofmonth) FROM web_ai.olympus_lease_kpis_trend_monthly)
                      AND LOWER(equity_partner) NOT LIKE '%%livcor%%'
                      AND average_turn_time IS NOT NULL""",
            }

            for metric_name, sql in metrics.items():
                try:
                    c.execute(sql)
                    actual = c.fetchone()[0]
                    if actual != expected:
                        issues.append({
                            'summary': (f'{metric_name} ranking has {actual} properties, '
                                        f'expected {expected} (page header count)'),
                        })
                except Exception as e:
                    issues.append({'summary': f'{metric_name} count check failed: {e}'})

        return issues

    # ── Alert Email ──────────────────────────────────────────────────────

    def _send_alert(self, all_issues, check_date, patched_occ=False):
        try:
            from dashboard.graph_api import send_mail

            total = sum(len(items) for _, items in all_issues)
            sections_html = ''

            for section_name, items in all_issues:
                rows = ''.join(
                    f'<tr><td style="padding:6px 12px;border-bottom:1px solid #eee;'
                    f'font-size:13px;">{item["summary"]}</td></tr>'
                    for item in items
                )
                color = '#D44040' if 'Anomal' in section_name or 'Missing' in section_name else '#D47820'
                sections_html += (
                    f'<h3 style="color:{color};margin:20px 0 8px;">{section_name} '
                    f'({len(items)})</h3>'
                    f'<table style="border-collapse:collapse;width:100%;">{rows}</table>'
                )

            if patched_occ:
                sections_html += (
                    '<p style="color:#22915A;font-weight:600;margin-top:16px;">'
                    'Occupancy anomalies were auto-patched with prior-day values.</p>'
                )

            body = f'''<div style="font-family:Segoe UI,sans-serif;max-width:800px;">
<h2 style="color:#1E3A5F;">Daily Data Verification — {check_date.strftime('%b %d, %Y')}</h2>
<p><strong>{total} issue{"s" if total != 1 else ""}</strong> found across
{len(all_issues)} check{"s" if len(all_issues) != 1 else ""}.</p>
<p style="font-size:13px;color:#6D6A63;">These checks cover: Portfolio Overview KPI cards,
property rankings, all drillthroughs (occupancy, exposure, renewal, trade out,
service requests, turn time, delinquency), revenue trends, and report coverage.</p>
{sections_html}
<p style="color:#6D6A63;font-size:11px;margin-top:24px;">
Generated by Olly &mdash; <code>manage.py check_data_anomalies --alert</code></p>
</div>'''

            send_mail(
                from_email='theresa.morgan@olympusproperty.com',
                to_emails=[
                    'theresa.morgan@olympusproperty.com',
                    'nehal.patel@olympusproperty.com',
                ],
                subject=(f'Daily Data Verification — {total} issue{"s" if total != 1 else ""} — '
                         f'{check_date.strftime("%m/%d/%Y")}'),
                body_html=body,
            )
            self.stdout.write(self.style.SUCCESS('Alert email sent.'))
        except Exception as e:
            self.stdout.write(self.style.ERROR(f'Failed to send alert: {e}'))
