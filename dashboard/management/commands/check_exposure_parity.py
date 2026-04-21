"""Nightly parity check between the exposure headline card and the rebuilt
drill-through matview (web_ai.exposure_drill_through_v2).

Logic
-----
For each of the last 3 complete month-ends:
  card_value  = AVG(exposure) FROM olympus_lease_kpis_trend_monthly
                WHERE enddateofmonth = <month_end>
                  AND delinquency BETWEEN 0 AND 1
                  AND investor NOT ILIKE 'Livcor'
  v2_value    = AVG(property_exposure_pct) FROM v2 aggregated per property
                (exposed_rows_per_property / total_active_units_per_property)
                for the nearest snapshot on-or-before <month_end>.

Alerts (email Theresa + Nehal) if abs(card_value - v2_value) > 1.0 pp
for any of the three months.

Usage
-----
    python manage.py check_exposure_parity             # dry-run, prints table
    python manage.py check_exposure_parity --alert     # send email if drift
"""

from datetime import date, timedelta

from django.core.management.base import BaseCommand
from django.db import connection

DELTA_THRESHOLD_PP = 1.0


class Command(BaseCommand):
    help = "Compare exposure card values vs v2 drill-through for the last 3 month-ends."

    def add_arguments(self, parser):
        parser.add_argument(
            "--alert",
            action="store_true",
            help="Email Theresa + Nehal if any month's delta exceeds 1.0 pp.",
        )
        parser.add_argument(
            "--months",
            type=int,
            default=3,
            help="Number of prior month-ends to check (default 3).",
        )

    def handle(self, *args, **options):
        months = options["months"]
        rows = []
        with connection.cursor() as cur:
            cur.execute(
                """
                SELECT DISTINCT enddateofmonth::date
                FROM web_ai.olympus_lease_kpis_trend_monthly
                WHERE total_rental_income IS NOT NULL
                  AND enddateofmonth <= CURRENT_DATE
                ORDER BY 1 DESC
                LIMIT %s
                """,
                [months],
            )
            month_ends = [r[0] for r in cur.fetchall()]

        if not month_ends:
            self.stdout.write(self.style.ERROR("No complete month-ends found in KPI table."))
            return

        for m in month_ends:
            card = self._card_exposure(m)
            v2 = self._v2_exposure(m)
            delta = None if (card is None or v2 is None) else abs(card - v2)
            rows.append({
                "month_end": m,
                "card_pct": card,
                "v2_pct": v2,
                "delta_pp": delta,
                "breach": bool(delta is not None and delta > DELTA_THRESHOLD_PP),
            })

        self._print(rows)

        breaches = [r for r in rows if r["breach"]]
        if options["alert"] and breaches:
            self._send_alert(rows, breaches)
        elif options["alert"]:
            self.stdout.write(self.style.SUCCESS("No parity breaches; no email sent."))

    def _card_exposure(self, month_end):
        with connection.cursor() as cur:
            cur.execute(
                """
                SELECT AVG(exposure) * 100
                FROM web_ai.olympus_lease_kpis_trend_monthly
                WHERE enddateofmonth = %s
                  AND exposure IS NOT NULL
                  AND (equity_partner IS NULL
                       OR (equity_partner NOT ILIKE %s AND equity_partner NOT ILIKE %s))
                """,
                [month_end, "%Livcor%", "%Blackstone/Livcor%"],
            )
            row = cur.fetchone()
        return float(row[0]) if row and row[0] is not None else None

    def _v2_exposure(self, month_end):
        """Property-averaged exposure from the v2 matview, aligned to the nearest
        snapshot on-or-before month_end (within 3 days)."""
        with connection.cursor() as cur:
            cur.execute(
                """
                SELECT MAX(insert_date::date)
                FROM web_ai.exposure_drill_through_v2
                WHERE insert_date::date <= %s AND insert_date::date >= %s
                """,
                [month_end, month_end - timedelta(days=3)],
            )
            row = cur.fetchone()
            resolved = row[0] if row else None
            if not resolved:
                return None

            cur.execute(
                """
                WITH exposed_per_property AS (
                    SELECT property_code,
                           COUNT(*) FILTER (
                               WHERE type IN ('Vacant Not Leased Ready','Vacant Not Leased Not Ready','NTV Not Leased')
                                 AND move_out_date <= %s + INTERVAL '56 days'
                           ) AS exposed_count
                    FROM web_ai.exposure_drill_through_v2
                    WHERE insert_date::date = %s
                    GROUP BY property_code
                ),
                totals_per_property AS (
                    SELECT COALESCE(m.property_mapped_id,
                                    split_part(dm.site_id_property_unit_number,'-',2)::int) AS property_code,
                           COUNT(DISTINCT dm.site_id_property_unit_number) AS total_units
                    FROM analytics.vw_bi_dim_unit dm
                    LEFT JOIN analytics.dim_map_recap_finincials_property m
                      ON split_part(dm.site_id_property_unit_number,'-',2)::int = m.property_id
                     AND m.property_mapped_id <> m.property_id
                    LEFT JOIN web_ai.vw_property_source_of_truth vw
                      ON COALESCE(m.property_mapped_id,
                                  split_part(dm.site_id_property_unit_number,'-',2)::int) = vw.property_code
                    WHERE vw.equity_partner <> 'Livcor'
                      AND vw.equity_partner IS NOT NULL
                      AND lower(dm.floor_plan::text) NOT LIKE %s
                    GROUP BY 1
                )
                SELECT AVG(COALESCE(e.exposed_count, 0)::numeric / t.total_units) * 100
                FROM totals_per_property t
                LEFT JOIN exposed_per_property e USING (property_code)
                WHERE t.total_units > 0
                """,
                [resolved, resolved, "%retail%"],
            )
            v = cur.fetchone()
        return float(v[0]) if v and v[0] is not None else None

    def _print(self, rows):
        self.stdout.write("")
        self.stdout.write(f"{'Month':12s} {'Card %':>8s} {'v2 %':>8s} {'Delta pp':>10s} {'':6s}")
        self.stdout.write("-" * 46)
        for r in rows:
            card = f"{r['card_pct']:.2f}" if r["card_pct"] is not None else "--"
            v2 = f"{r['v2_pct']:.2f}" if r["v2_pct"] is not None else "--"
            delta = f"{r['delta_pp']:.2f}" if r["delta_pp"] is not None else "--"
            flag = "  BREACH" if r["breach"] else ""
            self.stdout.write(
                f"{r['month_end'].isoformat():12s} {card:>8s} {v2:>8s} {delta:>10s}{flag}"
            )
        self.stdout.write("")

    def _send_alert(self, all_rows, breaches):
        try:
            from dashboard.graph_api import send_mail

            def _row(r):
                card = f"{r['card_pct']:.2f}%" if r["card_pct"] is not None else "--"
                v2 = f"{r['v2_pct']:.2f}%" if r["v2_pct"] is not None else "--"
                delta = f"{r['delta_pp']:.2f} pp" if r["delta_pp"] is not None else "--"
                bg = "#fee2e2" if r["breach"] else "#ffffff"
                return (
                    f'<tr style="background:{bg};">'
                    f'<td style="padding:6px 12px;border-bottom:1px solid #eee;">{r["month_end"]}</td>'
                    f'<td style="padding:6px 12px;border-bottom:1px solid #eee;text-align:right;">{card}</td>'
                    f'<td style="padding:6px 12px;border-bottom:1px solid #eee;text-align:right;">{v2}</td>'
                    f'<td style="padding:6px 12px;border-bottom:1px solid #eee;text-align:right;"><strong>{delta}</strong></td>'
                    f'</tr>'
                )

            body = (
                f'<div style="font-family:Segoe UI,sans-serif;max-width:720px;">'
                f'<h2 style="color:#D44040;">Exposure parity breach '
                f'({len(breaches)} month{"s" if len(breaches) != 1 else ""})</h2>'
                f'<p>Card (<code>olympus_lease_kpis_trend_monthly.exposure</code>) and '
                f'drill-through (<code>web_ai.exposure_drill_through_v2</code>) differ by '
                f'more than {DELTA_THRESHOLD_PP} pp for one or more recent month-ends.</p>'
                f'<table style="border-collapse:collapse;width:100%;margin:12px 0;font-size:13px;">'
                f'<thead><tr style="background:#F1F5F9;">'
                f'<th style="padding:6px 12px;text-align:left;">Month</th>'
                f'<th style="padding:6px 12px;text-align:right;">Card avg</th>'
                f'<th style="padding:6px 12px;text-align:right;">v2 avg</th>'
                f'<th style="padding:6px 12px;text-align:right;">Delta</th>'
                f'</tr></thead><tbody>'
                + "".join(_row(r) for r in all_rows)
                + f'</tbody></table>'
                f'<p style="color:#6D6A63;font-size:11px;margin-top:24px;">'
                f'Generated by <code>manage.py check_exposure_parity --alert</code></p>'
                f'</div>'
            )

            send_mail(
                from_email="theresa.morgan@olympusproperty.com",
                to_emails=[
                    "theresa.morgan@olympusproperty.com",
                    "nehal.patel@olympusproperty.com",
                ],
                subject=f"Exposure parity breach — {len(breaches)} month(s) over {DELTA_THRESHOLD_PP} pp",
                body_html=body,
            )
            self.stdout.write(self.style.SUCCESS("Alert email sent."))
        except Exception as e:
            self.stdout.write(self.style.ERROR(f"Failed to send alert: {e}"))
