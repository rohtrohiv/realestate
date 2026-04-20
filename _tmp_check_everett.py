from django.db import connection
from dashboard.models import OlympusLeaseKpisTrendMonthly
from django.db.models import Sum
from datetime import date

# FLR for code 160 May 2025
with connection.cursor() as cur:
    cur.execute("""
        SELECT COUNT(*) AS total_exp,
            COUNT(*) FILTER (
                WHERE (ler.decision = 'Renewed' OR (ler.decision IS NULL AND fl.renewal_start_date IS NOT NULL))
                AND lr."ActualLeaseEnd" IS NOT NULL
                AND EXTRACT(MONTH FROM lr."ActualLeaseEnd"::date) = EXTRACT(MONTH FROM lr."ScheduledLeaseEnd"::date)
                AND EXTRACT(YEAR FROM lr."ActualLeaseEnd"::date) = EXTRACT(YEAR FROM lr."ScheduledLeaseEnd"::date)
            ) AS total_renewed
        FROM web_ai.fact_lease_report lr
        LEFT JOIN web_ai.fact_lease_expiration_renewal ler
            ON ler.site_id_property_unit_number = lr.site_id_property_unit_number
            AND ler.import_type = 'Current'
            AND ler.lease_end_date = lr."ScheduledLeaseEnd"::date
        LEFT JOIN LATERAL (
            SELECT fl2.occupancy_status, fl2.moved_out_date, fl2.renewal_start_date
            FROM web_ai.vw_fact_lease fl2
            WHERE fl2.site_id_property_unit_number = lr.site_id_property_unit_number
                AND fl2.lease_end_date = lr."ScheduledLeaseEnd"::date
            ORDER BY fl2.is_current_lease DESC, fl2.lease_id DESC
            LIMIT 1
        ) fl ON true
        WHERE SPLIT_PART(lr.site_id_property_unit_number, '-', 2)::int = 160
            AND EXTRACT(MONTH FROM lr."ScheduledLeaseEnd"::date) = 5
            AND EXTRACT(YEAR FROM lr."ScheduledLeaseEnd"::date) = 2025
            AND fl.occupancy_status IN ('Current resident', 'Former resident')
            AND (
                (lr."ActualLeaseEnd" IS NOT NULL AND lr."ActualLeaseEnd"::date >= DATE_TRUNC('month', lr."ScheduledLeaseEnd"::date))
                OR (lr."ActualLeaseEnd" IS NULL AND ler.decision = 'MTM')
            )
    """)
    r = cur.fetchone()
    print(f'FLR code 160 May 2025: exp={r[0]}, ren={r[1]}')

# FLER
with connection.cursor() as cur:
    cur.execute("""
        SELECT decision, COUNT(*)
        FROM web_ai.fact_lease_expiration_renewal
        WHERE SPLIT_PART(site_id_property_unit_number, '-', 2)::int = 160
        AND lease_end_date >= '2025-05-01' AND lease_end_date <= '2025-05-31'
        AND import_type = 'Current'
        GROUP BY decision
    """)
    rows = cur.fetchall()
    if rows:
        for r in rows:
            print(f'FLER 160 May 2025: decision={r[0]}, count={r[1]}')
    else:
        print('FLER 160 May 2025: no data')

# KPI for name patterns
for name in ['The Everett at Ally Village', 'The Everett']:
    agg = OlympusLeaseKpisTrendMonthly.objects.filter(
        property_name=name, enddateofmonth=date(2025, 5, 31)
    ).aggregate(exp=Sum('expirations'), ren=Sum('renewed'))
    print(f'KPI "{name}" May 2025: exp={agg["exp"]}, ren={agg["ren"]}')

# KPI code 160 - does it have ANY data?
agg160 = OlympusLeaseKpisTrendMonthly.objects.filter(property_number=160).count()
print(f'KPI code 160 total rows: {agg160}')

# SOT sold date
with connection.cursor() as cur:
    cur.execute("SELECT property_code, community_name, original_sold_date, acquisition_date FROM web_ai.vw_property_source_of_truth WHERE community_name ILIKE '%everett%'")
    for r in cur.fetchall():
        print(f'SOT: code={r[0]}, name={r[1]}, sold={r[2]}, acq={r[3]}')
