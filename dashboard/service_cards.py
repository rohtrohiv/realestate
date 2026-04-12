"""
Service Card metadata registry.

Each KPI's service-card metadata is defined here — close to the models and
data sources.  Tables and fields are introspected from Django model classes
so the service card always reflects the *actual* schema, even after renames.

Raw-SQL tables (views, materialized views, analytics tables without a Django
model) are verified against information_schema + pg_matviews at query time.
"""

from django.db import connection

from dashboard.models import (
    OlympusLeaseTrendAnalysis,
    OlympusLeaseKpisTrendMonthly,
    IncomeStatementActual,
    IncomeStatementSummary,
    TotalUnitOccupancyDrillThrough,
    FactLeaseExpirationRenewal,
    FinanceKpiScorecard,
    DelinquencyDrillThrough,
    ServiceRequestDrillThrough,
    AvgTurnTimeDrillThrough,
    TradeOutDrillThrough,
)


# ── Helpers ──────────────────────────────────────────────────────────────────

def _tbl(model):
    """Return the db_table from a Django model, stripping outer quotes."""
    return model._meta.db_table.replace('"', '')


def _cols(model, field_names):
    """Return actual DB column names for the given model field names."""
    result = []
    for name in field_names:
        try:
            f = model._meta.get_field(name)
            result.append(f.db_column or f.name)
        except Exception:
            result.append(name)
    return result


def _verify_tables(raw_names):
    """Batch-verify which raw-SQL tables exist in the database.

    Returns {name: True|False|None}.  None means verification failed.
    """
    if not raw_names:
        return {}

    # Build conditions for information_schema (tables + views)
    is_conds, is_params = [], []
    mv_conds, mv_params = [], []
    for name in raw_names:
        parts = name.replace('"', '').split('.')
        schema = parts[0] if len(parts) == 2 else 'public'
        table = parts[-1]
        is_conds.append("(table_schema = %s AND table_name = %s)")
        is_params.extend([schema, table])
        mv_conds.append("(schemaname = %s AND matviewname = %s)")
        mv_params.extend([schema, table])

    found = set()
    try:
        with connection.cursor() as cur:
            cur.execute(
                "SELECT table_schema || '.' || table_name "
                "FROM information_schema.tables WHERE "
                + " OR ".join(is_conds),
                is_params,
            )
            for (row,) in cur.fetchall():
                found.add(row)

            cur.execute(
                "SELECT schemaname || '.' || matviewname "
                "FROM pg_matviews WHERE "
                + " OR ".join(mv_conds),
                mv_params,
            )
            for (row,) in cur.fetchall():
                found.add(row)
    except Exception:
        return {n: None for n in raw_names}

    result = {}
    for name in raw_names:
        clean = name.replace('"', '')
        result[name] = clean in found
    return result


# ── Shorthand aliases ────────────────────────────────────────────────────────

OLTA  = OlympusLeaseTrendAnalysis
OKKTM = OlympusLeaseKpisTrendMonthly
ISA   = IncomeStatementActual
ISS   = IncomeStatementSummary
TUODT = TotalUnitOccupancyDrillThrough
FLER  = FactLeaseExpirationRenewal
FKS   = FinanceKpiScorecard
DDT   = DelinquencyDrillThrough
SRDT  = ServiceRequestDrillThrough
ATTDT = AvgTurnTimeDrillThrough
TODT  = TradeOutDrillThrough


# ── Raw SQL tables (no Django model) ─────────────────────────────────────────

RAW_FACT_LEASE_REPORT    = 'analytics.fact_lease_report'
RAW_DIM_RECAP            = 'analytics.dim_map_recap_finincials_property'
RAW_VW_FACT_LEASE        = 'web_ai.vw_fact_lease'
RAW_FACT_TRADE_OUT       = 'web_ai.fact_lease_trade_out'
RAW_MAP_RECAP            = 'web_ai.map_recap_finincials_property'
RAW_VW_SOT               = 'web_ai.vw_property_source_of_truth'
RAW_FACT_TURNOVER        = 'analytics.fact_turnover_history'


# ═════════════════════════════════════════════════════════════════════════════
#  KPI SERVICE CARDS  (opened from the top-row KPI cards + health cards)
# ═════════════════════════════════════════════════════════════════════════════

KPI_CARDS = {

    # ── Top-row KPI cards ────────────────────────────────────────────────────

    'total_units': lambda ctx: {
        'title': 'Total Units',
        'formula': 'SUM(total_units) from latest snapshot + recap mapping',
        'models': {_tbl(OLTA): _cols(OLTA, ['snapshotdate', 'total_units', 'property_number'])},
        'raw_tables': [RAW_DIM_RECAP],
        'yoy': 'N/A — shows current total',
        'notes': (
            'Total apartment units across all active non-LivCor properties. '
            'Recapped properties (e.g. #711→#139) are mapped via '
            'analytics.dim_map_recap_finincials_property.<br>'
            '<strong>Same Store mode:</strong> Excludes properties acquired '
            'or sold during the selected month.'
        ),
    },

    'communities': lambda ctx: {
        'title': 'Communities',
        'formula': 'COUNT(DISTINCT property_number) from latest snapshot + recap mapping',
        'models': {
            _tbl(OLTA): _cols(OLTA, ['property_number']),
            _tbl(TUODT): _cols(TUODT, ['community_name']),
        },
        'raw_tables': [RAW_DIM_RECAP],
        'yoy': 'N/A — shows current count',
        'notes': (
            'Number of distinct apartment communities in portfolio. Property '
            'list sourced from total_unit_occupancy_drill_through with recapped '
            'properties added via dim_map_recap_finincials_property.<br>'
            '<strong>Same Store mode:</strong> Excludes properties acquired or '
            'sold during the physical month close period.'
        ),
    },

    'avg_occupancy': lambda ctx: {
        'title': 'Avg Occupancy',
        'formula': 'AVG(percentage_occupacy) where percentage_occupacy > 0',
        'models': {_tbl(OLTA): _cols(OLTA, ['percentage_occupacy', 'snapshotdate', 'property_number'])},
        'raw_tables': [],
        'yoy': 'N/A — shows current average',
        'notes': (
            'Portfolio-wide average occupancy %. Excludes properties with 0% '
            'occupancy (under development / unreported).'
        ),
    },

    'monthly_revenue': lambda ctx: {
        'title': 'Monthly Revenue',
        'formula': 'SUM(total_rental_income) from last complete KPI month',
        'models': {_tbl(OKKTM): _cols(OKKTM, ['total_rental_income', 'enddateofmonth'])},
        'raw_tables': [],
        'yoy': 'N/A — shows current total',
        'notes': (
            'Total gross rental income for the most recent complete month.<br>'
            'Current month typically shows NULL until month-end close. '
            'Falls back to last month with data.'
        ),
    },

    'monthly_expense': lambda ctx: {
        'title': 'Monthly Expense',
        'formula': '(current_expense − prior_year_expense) / prior_year_expense × 100',
        'models': {
            _tbl(OKKTM): _cols(OKKTM, ['total_operating_expense', 'enddateofmonth']),
            _tbl(ISA): _cols(ISA, ['property_code', 'account_name', 'account_code', 'category', 'amount']),
            _tbl(ISS): ['amount', 'period_type'],
        },
        'raw_tables': [],
        'yoy': 'Positive = expenses increased (red). Negative = decreased (green).',
        'notes': (
            'YoY change in total operating expenses. GL drill-through from '
            'income_statement_actual. Prior year fallback from income_statement_summary.'
        ),
    },

    # ── Health cards ─────────────────────────────────────────────────────────

    'renewal_conversion': lambda ctx: {
        'title': 'Renewal Conversion',
        'formula': 'SUM(renewed) / SUM(eligible expirations) × 100',
        'models': {_tbl(FLER): _cols(FLER, ['decision'])},
        'raw_tables': [RAW_FACT_LEASE_REPORT, RAW_VW_FACT_LEASE],
        'yoy': 'Current month vs same month prior year',
        'notes': (
            'Percentage of eligible expiring leases that were renewed.<br><br>'
            '<strong>Eligible lease (denominator):</strong> ActualLeaseEnd ≥ 1st of '
            'ScheduledLeaseEnd month, OR null ActualLeaseEnd with MTM decision.<br>'
            '<strong>Renewed (numerator):</strong> decision = "Renewed" AND '
            'ActualLeaseEnd in same month/year as ScheduledLeaseEnd.'
        ),
    },

    'trade_out': lambda ctx: {
        'title': 'Trade Out',
        'formula': 'AVG("Trade_Out_$"::numeric) — avg dollar diff between current and prior lease',
        'models': {},
        'raw_tables': [RAW_FACT_TRADE_OUT],
        'yoy': 'Same month prior year, same filters, same formula',
        'notes': (
            'Average dollar difference between new lease rent and prior lease rent '
            'on unit turns. Positive = rent increase on turnover.<br><br>'
            '<strong>Blended average</strong> includes both New and Renewal lease '
            'types. New leases often have negative trade out while renewals are '
            'positive — these can offset to near $0.'
        ),
    },

    'exposure': lambda ctx: {
        'title': 'Exposure (8 Weeks)',
        'formula': 'AVG(exposure) × 100',
        'models': {_tbl(OKKTM): _cols(OKKTM, ['exposure', 'enddateofmonth'])},
        'raw_tables': [],
        'yoy': 'Current month vs same month prior year',
        'notes': (
            'Percentage of units projected vacant and unleased within 8 weeks. '
            'Lower is better. Stored as decimal (0.089 = 8.9%).'
        ),
    },

    'delinquency': lambda ctx: {
        'title': 'Delinquency',
        'formula': 'AVG(delinquency) × 100',
        'models': {_tbl(OKKTM): _cols(OKKTM, ['delinquency', 'enddateofmonth'])},
        'raw_tables': [],
        'yoy': 'Current month vs same month prior year',
        'notes': (
            'Percentage of rent past due. Extreme outliers filtered '
            '(negative values, values over 100%).'
        ),
    },

    'service_requests': lambda ctx: {
        'title': 'Service Requests',
        'formula': 'SUM(service_request)',
        'models': {_tbl(OKKTM): _cols(OKKTM, ['service_request', 'enddateofmonth'])},
        'raw_tables': [],
        'yoy': 'Current month total vs same month prior year',
        'notes': 'Total open work orders (maintenance requests) across portfolio.',
    },

    'avg_turn_time': lambda ctx: {
        'title': 'Avg Turn Time',
        'formula': (
            'AVG(turnover_days) from completed turns MTD (analytics.fact_turnover_history)'
            if ctx.get('turn_is_mtd') else
            'Weighted pooled AVG(average_turn_time) across all non-LivCor properties'
        ),
        'models': (
            {}
            if ctx.get('turn_is_mtd') else
            {_tbl(OKKTM): _cols(OKKTM, ['average_turn_time', 'enddateofmonth', 'property_number'])}
        ),
        'raw_tables': (
            [RAW_FACT_TURNOVER]
            if ctx.get('turn_is_mtd') else
            []
        ),
        'yoy': 'Current avg vs same month prior year. Not shown for MTD.',
        'notes': (
            'Average days to make a unit rent-ready after move-out. Target: ≤10 days.<br>'
            '<strong>Current mode: LIVE MTD</strong> — querying analytics.fact_turnover_history.'
            if ctx.get('turn_is_mtd') else
            'Average days to make a unit rent-ready after move-out. Target: ≤10 days.<br>'
            '<strong>Data source:</strong> olympus_lease_kpis_trend_monthly — month-end aggregated.'
        ),
    },

    # ── Trend cards ──────────────────────────────────────────────────────────

    'trend_revenue': lambda ctx: {
        'title': 'Revenue Trend',
        'formula': 'SUM(total_rental_income) / 1,000,000 grouped by month — trailing 12 months',
        'models': {_tbl(OKKTM): _cols(OKKTM, ['enddateofmonth', 'total_rental_income'])},
        'raw_tables': [RAW_DIM_RECAP],
        'yoy': '',
        'notes': 'Monthly gross rental income in millions. Recap-aware join resolves PMS codes.',
    },

    'trend_occupancy': lambda ctx: {
        'title': 'Occupancy Trend',
        'formula': 'AVG(percentage_occupacy) grouped by month — trailing 12, excluding 0% rows',
        'models': {_tbl(OLTA): _cols(OLTA, ['snapshotdate', 'percentage_occupacy'])},
        'raw_tables': [RAW_DIM_RECAP],
        'yoy': '',
        'notes': 'Portfolio-wide average occupancy % per month. Recap-aware join.',
    },

    # ── Regional / state bar charts ──────────────────────────────────────────

    'regional_units': lambda ctx: {
        'title': 'Units by State',
        'formula': 'SUM(snapshot.total_units) per state',
        'models': {_tbl(OLTA): _cols(OLTA, ['total_units', 'property_number'])},
        'raw_tables': [RAW_VW_SOT, RAW_MAP_RECAP],
        'yoy': '',
        'notes': 'Total unit count per state from snapshot data. Top 10 shown.',
    },

    'regional_properties': lambda ctx: {
        'title': 'Properties by State',
        'formula': 'COUNT(DISTINCT property_code) per state',
        'models': {},
        'raw_tables': [RAW_VW_SOT, RAW_MAP_RECAP],
        'yoy': '',
        'notes': 'Count of active non-LivCor communities per state.',
    },

    'regional_occupancy': lambda ctx: {
        'title': 'Occupancy % by State',
        'formula': 'AVG(percentage_occupacy) per state, excluding 0%',
        'models': {_tbl(OLTA): _cols(OLTA, ['percentage_occupacy', 'snapshotdate'])},
        'raw_tables': [RAW_VW_SOT, RAW_MAP_RECAP],
        'yoy': '',
        'notes': 'Average occupancy % per state at the selected snapshot date.',
    },

    'regional_revenue': lambda ctx: {
        'title': 'Revenue ($M) by State',
        'formula': (
            'SUM(income_statement_actual.amount) / 1M per state'
            if ctx.get('is_current_month') else
            'SUM(kpi.total_rental_income) / 1M per state'
        ),
        'models': (
            {_tbl(ISA): _cols(ISA, ['amount', 'property_code'])}
            if ctx.get('is_current_month') else
            {_tbl(OKKTM): _cols(OKKTM, ['total_rental_income', 'enddateofmonth'])}
        ),
        'raw_tables': [RAW_VW_SOT],
        'yoy': '',
        'notes': (
            'Current month revenue from income_statement_actual.'
            if ctx.get('is_current_month') else
            'Historical revenue from KPI table.'
        ),
    },

    # ── Heat map cards ───────────────────────────────────────────────────────

    'heatmap_occupancy': lambda ctx: {
        'title': 'Heat Map — Avg Occupancy %',
        'formula': 'AVG(percentage_occupacy) per state, excluding 0%',
        'models': {_tbl(OLTA): _cols(OLTA, ['percentage_occupacy', 'snapshotdate'])},
        'raw_tables': [RAW_VW_SOT, RAW_MAP_RECAP],
        'yoy': '',
        'notes': 'Same data as Units by State. Color scale: light → dark green.',
    },

    'heatmap_revenue': lambda ctx: {
        'title': 'Heat Map — Revenue ($M)',
        'formula': (
            'SUM(ISA.amount) / 1M per state'
            if ctx.get('is_current_month') else
            'SUM(kpi.total_rental_income) / 1M per state'
        ),
        'models': (
            {_tbl(ISA): _cols(ISA, ['amount', 'property_code'])}
            if ctx.get('is_current_month') else
            {_tbl(OKKTM): _cols(OKKTM, ['total_rental_income'])}
        ),
        'raw_tables': [RAW_VW_SOT, RAW_MAP_RECAP],
        'yoy': '',
        'notes': 'Revenue per state. Color scale: light → dark blue.',
    },

    'heatmap_delinquency': lambda ctx: {
        'title': 'Heat Map — Avg Delinquency %',
        'formula': 'AVG(delinquency × 100) per state, WHERE 0 ≤ delinquency ≤ 1',
        'models': {_tbl(OKKTM): _cols(OKKTM, ['delinquency', 'enddateofmonth'])},
        'raw_tables': [RAW_VW_SOT, RAW_MAP_RECAP],
        'yoy': '',
        'notes': 'Delinquency rate per state. Color scale: yellow → red.',
    },

    'heatmap_exposure': lambda ctx: {
        'title': 'Heat Map — Avg Exposure %',
        'formula': 'AVG(exposure × 100) per state, WHERE 0 ≤ exposure ≤ 1',
        'models': {_tbl(OKKTM): _cols(OKKTM, ['exposure', 'enddateofmonth'])},
        'raw_tables': [RAW_VW_SOT, RAW_MAP_RECAP],
        'yoy': '',
        'notes': 'Exposure % per state. Color scale: light orange → amber.',
    },

    'heatmap_concessions': lambda ctx: {
        'title': 'Heat Map — Avg Concessions ($)',
        'formula': 'AVG("Current lease Concession"::numeric) per state',
        'models': {_tbl(TODT): ['community_name']},
        'raw_tables': [RAW_VW_SOT],
        'yoy': '',
        'notes': 'Average concession dollar value per state. Color scale: light → dark pink.',
    },

    'heatmap_properties': lambda ctx: {
        'title': 'Heat Map — Property Count',
        'formula': 'COUNT(DISTINCT property_code) per state',
        'models': {},
        'raw_tables': [RAW_VW_SOT, RAW_MAP_RECAP],
        'yoy': '',
        'notes': 'Number of active communities per state. Color scale: teal → navy.',
    },
}


# ═════════════════════════════════════════════════════════════════════════════
#  PERFORMANCE / RANKING CARDS  (opened from the Rankings section gear icons)
# ═════════════════════════════════════════════════════════════════════════════

PERF_CARDS = {

    'occupancy': lambda ctx: {
        'title': 'Occupancy Ranking',
        'formula': '(occupied_units / total_units) × 100',
        'models': {_tbl(OLTA): _cols(OLTA, ['occupied_units', 'total_units', 'snapshotdate'])},
        'raw_tables': [],
        'yoy': (
            'Current occupancy % minus occupancy % at closest snapshot ~1 year ago '
            '(same table).'
        ),
        'notes': 'Percentage of units occupied per property. Ranked highest to lowest.',
    },

    'exposure': lambda ctx: {
        'title': 'Exposure (8 Weeks) Ranking',
        'formula': '((Vacant Not Leased + NTV Not Leased) / total units) × 100',
        'models': {_tbl(TUODT): _cols(TUODT, ['community_name', 'type', 'move_out_date'])},
        'raw_tables': [],
        'yoy': 'Not available — no prior year exposure data enriched into ranking rows.',
        'notes': 'Units at risk of being vacant and unleased within 8 weeks. Lower is better.',
    },

    'renewal_conversion': lambda ctx: {
        'title': 'Renewal Conversion Ranking',
        'formula': 'COUNT(renewed) / COUNT(scheduled expirations) × 100',
        'models': {_tbl(OKKTM): _cols(OKKTM, ['renewel_conversion', 'expirations', 'renewed', 'enddateofmonth'])},
        'raw_tables': [RAW_FACT_LEASE_REPORT, RAW_VW_FACT_LEASE],
        'yoy': 'Current month renewal % vs prior year closest month.',
        'notes': (
            'Percentage of eligible expiring leases renewed. '
            'Primary: fact_lease_report + vw_fact_lease. '
            'Fallback: KPI table renewel_conversion.'
        ),
    },

    'trade_out': lambda ctx: {
        'title': 'Trade Out Ranking',
        'formula': 'AVG("Trade Out $"::numeric) GROUP BY community — rolling 12-month window',
        'models': {_tbl(TODT): ['community_name']},
        'raw_tables': [],
        'yoy': (
            'Not a YoY value — the ▲ shown is AVG("Trade Out %"), '
            'the average % rent difference within the 12-month window.'
        ),
        'notes': (
            'Average dollar difference between new and prior lease rent per '
            'property over the rolling 12-month window. Higher is better.'
        ),
    },

    'service_requests': lambda ctx: {
        'title': 'Service Requests Ranking',
        'formula': "AVG(days_open) WHERE status NOT IN ('Complete','Canceled') AND days_open > 0",
        'models': {_tbl(SRDT): _cols(SRDT, ['days_open', 'status', 'created_date', 'community_name'])},
        'raw_tables': [],
        'yoy': 'Prior year window: avg days_open for requests created 1-2 years ago.',
        'notes': 'Average days open for outstanding service requests per property. Lower is better.',
    },

    'avg_turn_time': lambda ctx: {
        'title': 'Avg Turn Time Ranking',
        'formula': 'AVG(turn_time_measure_second) per property',
        'models': {
            _tbl(ATTDT): _cols(ATTDT, ['turn_time_measure_second', 'community_name']),
            _tbl(OKKTM): _cols(OKKTM, ['average_turn_time']),
        },
        'raw_tables': [],
        'yoy': 'Current avg minus prior year avg (from KPI table). Positive = slower (bad).',
        'notes': (
            'Per-property average days to make a unit rent-ready. Lower is better.<br>'
            'Green ≤10, Amber 10-14, Red >14.'
        ),
    },

    'delinquency': lambda ctx: {
        'title': 'Delinquency Ranking',
        'formula': 'SUM(total_delinquent::numeric) WHERE total_delinquent > 0',
        'models': {_tbl(DDT): _cols(DDT, ['total_delinquent', 'unit_number', 'community_name'])},
        'raw_tables': [],
        'yoy': 'Not available — no prior year data enriched into ranking rows.',
        'notes': 'Total delinquent balance per property for the latest fiscal period. Lower is better.',
    },

    'executed_rent_yoy': lambda ctx: {
        'title': 'Executed Rent YoY Ranking',
        'formula': 'executed_rent_yoy — direct column value from finance_kpi_scorecard',
        'models': {
            _tbl(FKS): _cols(FKS, ['executed_rent_yoy', 'community_name', 'property_code', 'month_end_date']),
            _tbl(OLTA): _cols(OLTA, ['effective_rent']),
        },
        'raw_tables': [],
        'yoy': 'The rank value IS the YoY % itself (executed_rent_yoy_percent).',
        'notes': 'Year-over-year % change in executed (effective) rent. Card shows current avg rent and $ change.',
    },

    'in_place_rent_per_sqft': lambda ctx: {
        'title': 'In-Place Rent / SqFt Ranking',
        'formula': 'in_place_rent_per_sqft — direct column value ($/sqft)',
        'models': {_tbl(FKS): _cols(FKS, ['in_place_rent_per_sqft', 'community_name', 'property_code', 'month_end_date'])},
        'raw_tables': [],
        'yoy': 'YoY % change: (current − prior year) / prior year × 100.',
        'notes': 'Current in-place rent divided by unit square footage ($/sqft). Higher is better.',
    },

    'yoy_operating_revenue': lambda ctx: {
        'title': 'YoY Operating Revenue Ranking',
        'formula': 'yoy_operating_revenue — direct column value (as %)',
        'models': {_tbl(FKS): _cols(FKS, ['yoy_operating_revenue', 'community_name', 'property_code', 'month_end_date'])},
        'raw_tables': [],
        'yoy': 'This metric IS the YoY change — no further calc applied.',
        'notes': 'Year-over-year % change in total operating revenue per property. Higher is better.',
    },

    'yoy_expense': lambda ctx: {
        'title': 'YoY Expense',
        'formula': '(current − prior) / prior × 100. Primary: finance_kpi_scorecard. Fallback: KPI table.',
        'models': {
            _tbl(FKS): _cols(FKS, ['yoy_operating_expense', 'property_code']),
            _tbl(OKKTM): _cols(OKKTM, ['total_operating_expense', 'enddateofmonth']),
            _tbl(ISA): _cols(ISA, ['account_name', 'account_code', 'category', 'amount']),
        },
        'raw_tables': [],
        'yoy': 'Positive = expenses increased (bad). Negative = decreased (good).',
        'notes': (
            'YoY % change in total operating expenses per property. Lower is better. '
            'Drill-through shows GL account breakdown from income_statement_actual.'
        ),
    },

    'noi_percent_revenue': lambda ctx: {
        'title': 'NOI as % of Revenue Ranking',
        'formula': 'noi_as_%_of_revenue — direct column value',
        'models': {_tbl(FKS): _cols(FKS, ['noi_percent_revenue', 'community_name', 'property_code', 'month_end_date'])},
        'raw_tables': [],
        'yoy': 'Current NOI% minus prior year NOI% (~1 year prior).',
        'notes': 'Net Operating Income as % of total revenue. Higher is better.',
    },
}


# ═════════════════════════════════════════════════════════════════════════════
#  Public API
# ═════════════════════════════════════════════════════════════════════════════

def get_card(key, card_type='kpi', context=None):
    """Build and return service-card metadata for *key*.

    card_type: 'kpi' for OV_SERVICE_CARDS, 'perf' for OV_PERF_CARDS
    context:   dict with runtime flags (is_current_month, turn_is_mtd, …)

    Returns a dict ready for JSON serialisation, or None if key not found.
    """
    registry = KPI_CARDS if card_type == 'kpi' else PERF_CARDS
    builder = registry.get(key)
    if builder is None:
        return None

    ctx = context or {}
    card = builder(ctx)

    # ── Resolve tables ───────────────────────────────────────────────────
    # Model-backed tables are always correct (introspected from Meta).
    # Raw tables are verified against the live database.
    raw_names = card.get('raw_tables', [])
    verified = _verify_tables(raw_names) if raw_names else {}

    tables = []
    for tbl_name, fields in card.get('models', {}).items():
        tables.append({
            'name': tbl_name,
            'fields': fields,
            'source': 'model',
            'verified': True,
        })
    for name in raw_names:
        tables.append({
            'name': name,
            'fields': [],
            'source': 'raw_sql',
            'verified': verified.get(name),
        })

    return {
        'title': card['title'],
        'formula': card['formula'],
        'tables': tables,
        'yoy': card.get('yoy', ''),
        'notes': card.get('notes', ''),
    }
