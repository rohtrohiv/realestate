# Olympus Property Database Analysis

**Database:** Olympus_Property
**Engine:** PostgreSQL 15
**Host:** 10.200.155.5:5432
**Total:** 54,052,290 rows across 113 tables + 3 materialized views
**Schemas:** `web_ai`, `analytics`, `public`
**Last Updated:** March 20, 2026

---

## Table of Contents

1. [Database Overview](#database-overview)
2. [Table Inventory by Size](#table-inventory-by-size)
3. [Data Domains](#data-domains)
4. [Materialized Views](#materialized-views)
5. [Source Systems & Data Flow](#source-systems--data-flow)
6. [Key Relationships & Joins](#key-relationships--joins)
7. [Known Data Quirks](#known-data-quirks)
8. [Empty / Unused Tables](#empty--unused-tables)

---

## Database Overview

The Olympus Property database supports a Django-based property management dashboard serving 75 active non-LivCor apartment communities (31,000+ units) across the United States. Data flows primarily from RealPage (PMS), supplemented by Knock CRM, Ellis KPI feeds, Google Reviews, and manual Excel imports.

| Metric | Value |
|--------|-------|
| Active Properties | 75 (non-LivCor) |
| Total Properties (incl. sold) | 180 |
| Total Units | 18,177 |
| Portfolio Occupancy | 94.5% |
| Monthly Revenue | ~$29M |
| Database Size | 54M+ rows |

---

## Table Inventory by Size

### Tier 1: Large Tables (1M+ rows)

| Schema | Table | Rows | Key Fields | Description |
|--------|-------|------|------------|-------------|
| analytics | `fact_delinquent_history` | 16,109,550 | site_id_property_unit_number, net_balance, insert_date | Resident-level delinquency records. Largest table. |
| analytics | `fact_income_statement` | 9,970,389 | property_code, account_code, amount, year, month | Income statement line items from RealPage |
| analytics | `fact_lease_activity_detail` | 4,922,641 | lease_id, activity_type, activity_date | Lease activity events (applications, move-ins, move-outs) |
| analytics | `fact_lease_activity_detail_new` | 4,861,990 | (same structure, updated feed) | Updated version of lease activity detail |
| analytics | `fact_budget_statement` | 4,104,040 | property_code, account_code, amount | Budget statement line items |
| analytics | `fact_availability_history` | 2,277,519 | unit_id, available_date, status | Historical unit availability tracking |
| analytics | `fact_availability_history_snapshot` | 2,199,552 | (point-in-time snapshots) | Periodic availability snapshots |
| analytics | `fact_unit_renewel_offer_analysis_snapshot` | 1,612,481 | unit, offer_amount, renewal_status | Renewal offer analysis snapshots |
| web_ai | `budget_line_item` | 1,337,208 | property_code, year, month, account_code, amount | Per-property per-month budget forecasts (2025-2026) |

### Tier 2: Medium Tables (10K-1M rows)

| Schema | Table | Rows | Description |
|--------|-------|------|-------------|
| analytics | `fact_unit_type_market_rates` | 910,914 | Unit type market rate benchmarks |
| analytics | `fact_turnover_history` | 893,914 | Unit turnover/vacancy records |
| analytics | `dim_requests` | 709,758 | Service/maintenance requests |
| analytics | `dim_requests_new` | 543,939 | Updated service request feed |
| analytics | `fact_knock_activity_feed_stage` | 418,277 | Prospect activity from Knock CRM |
| analytics | `fact_lease_expiration_renewal` | 366,820 | Lease expiration and renewal tracking |
| web_ai | `income_statement_actual` | 261,685 | Trailing 12-month P&L actuals (174 properties) |
| analytics | `fact_lease_report` | 244,474 | Lease summary reports |
| analytics | `fact_delinquent_history_fiscal_end` | 209,432 | Fiscal month-end delinquency snapshots |
| analytics | `fact_lease_trade_out_report` | 203,823 | Trade-out analysis (new vs prior lease rent) |
| analytics | `fact_lease` | 188,722 | Full lease records with dates and amounts |
| analytics | `olympus_lease_trend_analysis` | 162,902 | Daily occupancy/rent snapshots (analytics copy) |
| analytics | `dim_unit_amenties_hist` | 157,343 | Unit amenity history |
| web_ai | `olympus_lease_trend_analysis` | 151,057 | Daily occupancy/rent snapshots (app copy) |
| analytics | `fact_knock_conversion_feed_stage` | 132,189 | Prospect conversion funnel from Knock |
| analytics | `fact_unit_turn_standard_report_cdc` | 131,528 | Standard unit turn costs (CDC version) |
| analytics | `fact_unit_turn_capx_report_cdc` | 112,340 | CapEx turn costs (CDC version) |
| analytics | `fact_unit_turn_standard_report` | 93,271 | Standard unit turn costs |
| analytics | `fact_unit_turn_capx_report` | 72,586 | CapEx turn costs |
| analytics | `fact_unit_renewel_offer_analysis` | 68,287 | Renewal offer details |
| analytics | `fact_lease_expiration_renewal_hist` | 41,961 | Historical lease expiration/renewal |
| analytics | `dim_unit` | 35,154 | Unit master data |
| analytics | `fact_lease_all_units` | 35,149 | Current unit-level lease status |
| analytics | `olympus_lease_moveout_reasons_trend_monthly` | 33,862 | Monthly move-out reason trends |
| analytics | `fact_soci_review_feed_details` | 32,039 | Social media review details |
| web_ai | `olympus_lease_moveout_reasons_trend_monthly` | 30,450 | Move-out reasons (app copy) |
| analytics | `fact_knock_activity_feed_stage_weekly` | 29,802 | Weekly Knock activity |
| analytics | `fact_ellis_kpi_feed_stage_weekly` | 27,905 | Weekly Ellis KPI feed |
| analytics | `fact_weekly_report` | 26,126 | Weekly operational reports |
| web_ai | `income_statement_summary` | 23,858 | YoY annual totals per property (2019-2025) |
| analytics | `fact_unit_turn_rehab_report_cdc` | 20,201 | Rehab turn costs (CDC version) |
| analytics | `dimdate` | 18,628 | Date dimension table |
| analytics | `fact_knock_engagement_feed` | 16,858 | Knock engagement metrics |
| analytics | `fact_ellis_kpi_feed_stage_monthly` | 15,734 | Monthly Ellis KPI feed |
| analytics | `fact_bi_ellis_loyality_feed_stage_weekly` | 15,606 | Weekly Ellis loyalty feed |
| analytics | `fact_unit_turn_rehab_report` | 13,741 | Rehab turn costs |
| analytics | `property_google_review` | 10,674 | Google review data per property |

### Tier 3: Small Tables (100-10K rows)

| Schema | Table | Rows | Description |
|--------|-------|------|-------------|
| web_ai | `dashboard_userpropertymapping` | 8,524 | User-to-property access mappings (RLS) |
| analytics | `olympus_lease_kpis_trend_monthly` | 5,468 | Monthly KPIs (analytics copy) |
| web_ai | `olympus_lease_kpis_trend_monthly` | 5,071 | Monthly KPIs (app copy) |
| analytics | `fact_bi_ellis_loyality_feed_stage_monthly` | 4,771 | Monthly Ellis loyalty |
| analytics | `dim_employee_listing` | 3,428 | Employee directory |
| analytics | `fact_weekly_rent_grata_report` | 3,403 | Weekly RentGrata referral data |
| analytics | `fact_monthly_rent_grata_report_history` | 3,120 | Monthly RentGrata history |
| web_ai | `critical_incident` | 2,249 | Critical incident reports |
| web_ai | `private_rental_income_property` | 2,064 | Private rental income |
| analytics | `dim_move_out_reason_category` | 1,560 | Move-out reason categories |
| analytics | `dim_income_budget_category` | 1,374 | Income/budget categories |
| analytics | `dim_info_property` | 455 | **Property master directory** |
| web_ai | `real_estate_owned_managed_property_stage` | 220 | Property acquisition/disposition stages |
| web_ai | `property_master` | 125 | Simplified property list |

### Tier 4: Configuration Tables (<100 rows)

| Schema | Table | Rows | Purpose |
|--------|-------|------|---------|
| web_ai | `auth_group` | 81 | Azure AD group UUIDs |
| web_ai | `group_access_policy` | 68 | Row-level security policies |
| web_ai | `market_rent_research` | 59 | AI market rent competitor research |
| web_ai | `django_content_type` | 51 | Django content types |
| web_ai | `dim_map_recap_finincials_property` | 32 | Recap code → property mapping |
| web_ai | `auth_user` | 20 | Django user accounts |
| web_ai | `dashboard_accessrole` | 3 | Access role definitions |

---

## Data Domains

### 1. Lease & Occupancy

**Primary data source:** RealPage PMS

| Table | Schema | Rows | Key Fields | Refresh |
|-------|--------|------|------------|---------|
| `olympus_lease_trend_analysis` | web_ai | 151K | snapshotdate, property_number, total_units, occupied_units, percentage_occupacy, effective_rent, market_rent | Daily |
| `olympus_lease_kpis_trend_monthly` | web_ai | 5K | enddateofmonth, property_number, exposure, delinquency, average_turn_time, service_request, renewel_conversion, total_rental_income | Monthly |
| `fact_lease` | analytics | 189K | lease_id, unit, move_in_date, move_out_date, lease_start, lease_end | Daily |
| `fact_lease_all_units` | analytics | 35K | unit, lease_status, occupancy_status | Daily |
| `dim_unit` | analytics | 35K | unit_id, property_id, bedroom_count, sq_ft | Static |

**Key metrics derived:**
- Portfolio occupancy: AVG(percentage_occupacy) where > 0, excl. LivCor
- Effective rent: AVG(effective_rent) from latest snapshot
- Exposure: AVG(exposure) × 100 from KPI monthly
- Turn time: AVG(average_turn_time) from KPI monthly

### 2. Financial

**Primary data source:** RealPage, Excel imports

| Table | Schema | Rows | Key Fields | Refresh |
|-------|--------|------|------------|---------|
| `fact_income_statement` | analytics | 10M | property_code, account_code, amount, year, month | Daily |
| `budget_line_item` | web_ai | 1.34M | property_code, year, month, account_code, category, amount | Quarterly import |
| `income_statement_actual` | web_ai | 262K | property_code, year, month, account_name, category, amount, as_of_date | Daily import |
| `income_statement_summary` | web_ai | 24K | property_code, account_name, year, period_type, amount, period_diff | Periodic import |
| `fact_budget_statement` | analytics | 4.1M | property_code, account_code, amount | Periodic |

**Key metrics derived:**
- YoY Operating Revenue: from finance_kpi_scorecard materialized view
- YoY Expense: from finance_kpi_scorecard
- NOI as % of Revenue: from finance_kpi_scorecard
- In-Place Rent/SqFt: from finance_kpi_scorecard or portfolio avg

### 3. Delinquency

**Primary data source:** RealPage

| Table | Schema | Rows | Key Fields | Refresh |
|-------|--------|------|------------|---------|
| `fact_delinquent_history` | analytics | 16.1M | site_id_property_unit_number, total_delinquent, net_balance, d0_30, d30_60, d60_90, insert_date | Daily |
| `fact_delinquent_history_fiscal_end` | analytics | 209K | fiscal_period, fiscal_as_of, property_name, net_balance | Fiscal month-end |

**Key metrics derived:**
- Delinquency %: AVG(delinquency) × 100, filtered >= 0 AND <= 1
- Delinquency $: SUM(d0_30 + d30_60 + d60_90)

### 4. Leasing & Marketing

**Primary data source:** Knock CRM, Ellis

| Table | Schema | Rows | Key Fields | Refresh |
|-------|--------|------|------------|---------|
| `fact_knock_activity_feed_stage` | analytics | 418K | prospect activity, source, status | Daily |
| `fact_knock_conversion_feed_stage` | analytics | 132K | conversion funnel stages | Daily |
| `fact_knock_engagement_feed` | analytics | 17K | engagement metrics | Daily |
| `fact_lease_trade_out_report` | analytics | 204K | old_rent, new_rent, trade_out_amount | Daily |
| `fact_ellis_kpi_feed_stage_monthly` | analytics | 16K | Ellis KPI metrics | Monthly |

### 5. Maintenance & Turns

**Primary data source:** RealPage

| Table | Schema | Rows | Key Fields | Refresh |
|-------|--------|------|------------|---------|
| `dim_requests` | analytics | 710K | request_type, status, open_date, close_date | Daily |
| `fact_turnover_history` | analytics | 894K | unit, turn_start, turn_end, turn_days | Daily |
| `fact_unit_turn_standard_report` | analytics | 93K | unit, cost, turn_type | Daily |
| `fact_unit_turn_capx_report` | analytics | 73K | unit, capex_cost | Daily |
| `fact_unit_turn_rehab_report` | analytics | 14K | unit, rehab_cost | Daily |

**CDC versions** (`_cdc` suffix): Change data capture versions that track incremental updates.

### 6. Property Master

**Primary data source:** RealPage, manual

| Table | Schema | Rows | Key Fields | Description |
|-------|--------|------|------------|-------------|
| `dim_info_property` | analytics | 455 | property_number, property_name, city, state, street_address, acquisition_date, sold_date, investor, units | **Authoritative property directory.** 180 unique properties. |
| `dim_map_recap_finincials_property` | analytics | 32 | old_property_number, new_property_number | Maps recap code changes (e.g. #131 → #140) |
| `property_master` | web_ai | 125 | property_number, property_name | Simplified property list |

**Property Code Changes (Recaps):**
| Old # | New # | Property |
|-------|-------|----------|
| 131 | 140 | Sundance Creek |
| 142 | 143 | Olympus Falcon Landing |
| 328 | 348 | Olympus Fenwick |
| 329 | 345 | Olympus Carrington |
| 351 | 369 | Ocio Plaza Del Rio |
| 711 | 139 | Coronado on Briarwood |

### 7. Renewals

| Table | Schema | Rows | Key Fields | Refresh |
|-------|--------|------|------------|---------|
| `fact_lease_expiration_renewal` | analytics | 367K | lease_id, expiration_date, renewal_status | Daily |
| `fact_unit_renewel_offer_analysis` | analytics | 68K | unit, offer_amount, accepted | Daily |
| `renewal_tracking_override` | web_ai | 2 | Manual overrides | Manual |

### 8. Access Control & Security

| Table | Schema | Rows | Purpose |
|-------|--------|------|---------|
| `auth_user` | web_ai | 20 | Django user accounts |
| `auth_group` | web_ai | 81 | Azure AD group UUIDs |
| `group_access_policy` | web_ai | 68 | Group → property access rules |
| `dashboard_userpropertymapping` | web_ai | 8,524 | User → property mappings for RLS |
| `access_change_log` | web_ai | 3 | Access change audit trail |

**Key groups:**
- `spcorporate` (UUID: 254c88e9-...) — Full portfolio access
- `spdeveloper` (UUID: 56824eaa-...) — Developer tools access
- `spregionalmanager` — Regional manager access (filtered by assigned properties)

### 9. Dashboard Application

| Table | Schema | Rows | Purpose |
|-------|--------|------|---------|
| `market_rent_research` | web_ai | 59 | AI-generated competitor rent research |
| `critical_incident` | web_ai | 2,249 | Critical incident tracking |
| `ops_property_audit` | web_ai | 151 | Property operational audits |
| `expense` | web_ai | 0 | Expense reimbursement (not yet live) |
| `expense_report` | web_ai | 0 | Expense reports (not yet live) |

---

## Materialized Views

| View | Schema | Description |
|------|--------|-------------|
| `finance_kpi_scorecard` | web_ai | Aggregated financial KPIs per property per month. Sources: income_statement_actual, budget_line_item. Fields: executed_rent_yoy, in_place_rent_per_sqft, yoy_operating_revenue, yoy_operating_expense, noi_percent_revenue |
| `finance_kpi_scorecard_renewal_conv_incrs` | web_ai | Renewal conversion with incremental data |
| `test_finance_kpi_scorecard_renewal_conv_incrs` | web_ai | Test version |

---

## Source Systems & Data Flow

```
RealPage PMS ──────────► analytics schema ──────────► web_ai schema ──────────► Dashboard
  (leases, units,           (raw/staging)              (app-ready)               (Django views)
   occupancy, financials,
   delinquency, service
   requests, turns)

Knock CRM ─────────────► analytics.fact_knock_*
  (prospects, conversions)

Ellis ──────────────────► analytics.fact_ellis_*
  (KPI feeds, loyalty)

Google Reviews ─────────► analytics.property_google_review

RentGrata ──────────────► analytics.fact_*_rent_grata_*
  (referrals, rewards)

Excel Imports ──────────► web_ai.budget_line_item
  (budgets, income          web_ai.income_statement_actual
   statements, portfolio)   web_ai.income_statement_summary

CoStar (planned) ──────► web_ai.costar_* (future)
  (market data, comps)
```

### Refresh Frequency

| Source | Frequency | Tables Affected |
|--------|-----------|-----------------|
| RealPage daily feed | Daily | olympus_lease_trend_analysis, fact_lease*, fact_delinquent_history, dim_requests, fact_turnover_history, fact_availability_history |
| RealPage monthly feed | Monthly (after close) | olympus_lease_kpis_trend_monthly, fact_income_statement |
| Knock CRM | Daily | fact_knock_activity_feed_stage, fact_knock_conversion_feed_stage |
| Ellis | Weekly/Monthly | fact_ellis_kpi_feed_stage_weekly, fact_ellis_kpi_feed_stage_monthly |
| Budget imports | Quarterly | budget_line_item |
| Income statement imports | Daily | income_statement_actual |
| Market rent research | Weekly (Sunday 2AM CT) | market_rent_research |

---

## Key Relationships & Joins

### Property Number as Universal Key

`property_number` (integer) is the primary join key across most tables:

```
analytics.dim_info_property.property_number
  ├── web_ai.olympus_lease_trend_analysis.property_number
  ├── web_ai.olympus_lease_kpis_trend_monthly.property_number
  ├── web_ai.budget_line_item.property_code
  ├── web_ai.income_statement_actual.property_code
  └── web_ai.income_statement_summary.property_code
```

### Site ID Pattern

Many analytics tables use `site_id_property_unit_number` format: `{site_id}-{property_number}-{unit_number}`
- Example: `3184421-324-1101` = site 3184421, property #324 (Odyssey Lake), unit 1101

### Cross-Schema Duplicates

Several tables exist in both `analytics` and `web_ai` schemas:
- `olympus_lease_trend_analysis` — analytics has 163K rows, web_ai has 151K
- `olympus_lease_kpis_trend_monthly` — analytics has 5.5K, web_ai has 5K
- `olympus_lease_moveout_reasons_trend_monthly` — analytics has 34K, web_ai has 30K

The `web_ai` versions are the ones used by the Django application. The `analytics` versions may have additional data or different filtering.

---

## Known Data Quirks

| Issue | Impact | Workaround |
|-------|--------|------------|
| **LivCor PMS migration** (Jun 2025) | All LivCor properties stopped flowing data from RealPage. Revenue dropped ~$52M → $30M | Always filter `investor NOT ILIKE '%livcor%'` |
| **Feb 2026 KPI month** | Latest KPI month with complete financial data. Mar 2026 exists but has NULL revenue | Filter `total_rental_income IS NOT NULL` for last complete month |
| **Delinquency outliers** | Extreme negative values exist in delinquency field | Always filter `delinquency >= 0 AND delinquency <= 1` |
| **percentage_occupacy typo** | Column name is misspelled in olympus_lease_trend_analysis | Use as-is — changing would break all queries |
| **Sundance Creek recap** | Old code #131 → new code #140. Not a sale — same property | Check dim_map_recap_finincials_property for recap mappings |
| **0% occupancy properties** | New/under-development properties show 0% | Filter `percentage_occupacy > 0` for meaningful averages |
| **Manual unit overrides** | #139 Coronado on Briarwood (384 units) not yet in snapshot | Added manually in overview_page view |
| **Backup tables** | Tables ending in `_sav_*` are point-in-time backups | Ignore for application queries |

---

## Empty / Unused Tables

The following tables exist but have 0 rows:

**Analytics schema:**
- `dim_resident_demographics` — Resident demographic data (not yet populated)
- `dim_info_property_history` — Property history tracking (not active)
- `fact_banners_assigned_invoices` — Banner invoice tracking (not active)
- `fact_banners_pending_invoices` — Pending invoices (not active)
- `fact_bi_banner_report` — Banner reports (not active)
- `fact_daily_rent_grata_report` — Daily RentGrata (not active)
- `fact_ellis_survey_report` — Ellis surveys (not active)
- `fact_pending_renewals_history` — Pending renewals (not active)
- `fact_rent_grata_unpaid_rewards` — Unpaid rewards (not active)
- `fact_soci_details_snapshot` — SoCi details (not active)
- `fact_weekly_stats_monday_reports` — Monday reports (not active)

**Web_ai schema:**
- `expense` / `expense_*` — Expense management module (built, not yet live)
- `budget_builder_entry` — Budget builder tool (not yet live)
- `dashboard_accessauditlog` — Access audit logging (not yet active)
- `dashboard_useraccess` / `_extra_pages` — Legacy access tables (replaced by group_access_policy)

---

## Investors

| Investor | Active Properties | Notes |
|----------|-------------------|-------|
| Olympus | ~60 | Primary portfolio |
| Artemis | ~10 | |
| PACLIFE | ~5 | |
| LivCor | 0 active | Migrated to Yardi Jun 2025, excluded from all dashboards |
