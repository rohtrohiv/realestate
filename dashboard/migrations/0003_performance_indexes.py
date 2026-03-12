"""
Performance indexes for the dashboard page load path.

These indexes target the three most-queried tables/views:

  1. web_ai.olympus_lease_trend_analysis  — hit by almost every filter + period
     query on the main dashboard (build_periods, KPIs, charts, property list).

  2. web_ai.total_unit_occupancy_drill_through  — scanned on every dashboard
     load for the live occupancy KPI and the market-rent fallback map.

  3. web_ai.olympus_lease_kpis_trend_monthly  — used for the delinquency /
     exposure maps and the renewals chart.

All indexes use CREATE INDEX IF NOT EXISTS so they are safe to re-run and will
not fail if they already exist (e.g., after a DB restore).

Note: These target views/tables in the `web_ai` schema which are managed outside
Django migrations.  We use RunSQL so the migration is aware of them without
trying to introspect unmanaged models.
"""

from django.db import migrations


class Migration(migrations.Migration):

    dependencies = [
        ('dashboard', '0002_factleaseexpirationrenewal_financedrillthrough_and_more'),
    ]

    operations = [
        # ── olympus_lease_trend_analysis ─────────────────────────────────────────
        # Primary composite index: covers period filtering + property lookup in
        # build_periods(), _fetch_yearly_portfolio_summary(), and all KPI queries.
        migrations.RunSQL(
            sql="""
            CREATE INDEX IF NOT EXISTS idx_olta_snapshot_inv_rm_prop
                ON web_ai.olympus_lease_trend_analysis
                (snapshot_date, investor, regional_area_manager, property_name, property_number);
            """,
            reverse_sql="DROP INDEX IF EXISTS web_ai.idx_olta_snapshot_inv_rm_prop;",
        ),

        # Supports DISTINCT ON (property_number) ORDER BY … snapshot_date DESC
        # used in _fetch_unique_properties_raw() and _fetch_kpi().
        migrations.RunSQL(
            sql="""
            CREATE INDEX IF NOT EXISTS idx_olta_property_snapshot_desc
                ON web_ai.olympus_lease_trend_analysis
                (property_number, snapshot_date DESC);
            """,
            reverse_sql="DROP INDEX IF EXISTS web_ai.idx_olta_property_snapshot_desc;",
        ),

        # Supports the DISTINCT year/month scan in build_periods().
        migrations.RunSQL(
            sql="""
            CREATE INDEX IF NOT EXISTS idx_olta_year_month
                ON web_ai.olympus_lease_trend_analysis
                (EXTRACT(YEAR FROM snapshot_date), EXTRACT(MONTH FROM snapshot_date))
                WHERE snapshot_date IS NOT NULL;
            """,
            reverse_sql="DROP INDEX IF EXISTS web_ai.idx_olta_year_month;",
        ),

        # ── total_unit_occupancy_drill_through ───────────────────────────────────
        # Live-occupancy query counts rows by property_name and filters on
        # "Vacant Status".  A partial index on non-null property_name speeds
        # both the total-units count and the nonoccupiable filter.
        migrations.RunSQL(
            sql="""
            CREATE INDEX IF NOT EXISTS idx_tuodt_property_name
                ON web_ai.total_unit_occupancy_drill_through (property_name)
                WHERE property_name IS NOT NULL;
            """,
            reverse_sql="DROP INDEX IF EXISTS web_ai.idx_tuodt_property_name;",
        ),

        # Market-rent aggregation: filters on non-null "Market Rent" then groups by
        # property_name.
        migrations.RunSQL(
            sql=r"""
            CREATE INDEX IF NOT EXISTS idx_tuodt_property_market_rent
                ON web_ai.total_unit_occupancy_drill_through (property_name, "Market Rent")
                WHERE "Market Rent" IS NOT NULL;
            """,
            reverse_sql=r'DROP INDEX IF EXISTS web_ai.idx_tuodt_property_market_rent;',
        ),

        # ── olympus_lease_kpis_trend_monthly ─────────────────────────────────────
        # Delinquency / exposure maps filter by property_number + enddateofmonth.
        migrations.RunSQL(
            sql="""
            CREATE INDEX IF NOT EXISTS idx_olktm_prop_date
                ON web_ai.olympus_lease_kpis_trend_monthly
                (property_number, enddateofmonth DESC);
            """,
            reverse_sql="DROP INDEX IF EXISTS web_ai.idx_olktm_prop_date;",
        ),

        # Renewals chart filters by investor + regional_area_manager.
        migrations.RunSQL(
            sql="""
            CREATE INDEX IF NOT EXISTS idx_olktm_investor_rm
                ON web_ai.olympus_lease_kpis_trend_monthly
                (investor, regional_area_manager, property_name, enddateofmonth);
            """,
            reverse_sql="DROP INDEX IF EXISTS web_ai.idx_olktm_investor_rm;",
        ),

        # ── olympus_lease_moveout_reasons_trend_monthly ──────────────────────────
        # Move-out map query filters by property_number + enddateofmonth.
        migrations.RunSQL(
            sql="""
            CREATE INDEX IF NOT EXISTS idx_olmortm_prop_date
                ON web_ai.olympus_lease_moveout_reasons_trend_monthly
                (property_number, enddateofmonth);
            """,
            reverse_sql="DROP INDEX IF EXISTS web_ai.idx_olmortm_prop_date;",
        ),
    ]
