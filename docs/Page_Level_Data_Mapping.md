# Olympus AI — Page-Level Data Mapping Document

> **Purpose:** Troubleshoot data issues and validate reporting accuracy.
> **Generated:** 2026-03-17
> **Codebase:** `dashboard/views.py`, `dashboard/financial_data_builder.py`, `dashboard/models.py`, `dashboard/report_verifier.py`

---

## Table of Contents

1. [Portfolio Overview](#1-portfolio-overview)
2. [Property Dashboard](#2-property-dashboard)
3. [Financial Reporting](#3-financial-reporting)
4. [Acquisitions](#4-acquisitions)
5. [Market Rent](#5-market-rent)
6. [Verification (Data Verification)](#6-verification-data-verification)
7. [Dashboard Verification](#7-dashboard-verification)
8. [Corporate Card](#8-corporate-card)
9. [Demographics](#9-demographics)
10. [Critical Incidents](#10-critical-incidents)
11. [Expenses](#11-expenses)
12. [Drillthrough Pages](#12-drillthrough-pages)
13. [Renewal Tracking Drillthrough](#13-renewal-tracking-drillthrough)
14. [Advanced Analytics](#14-advanced-analytics)
15. [Access Management](#15-access-management)
16. [Processes](#16-processes)
17. [Global Business Rules](#17-global-business-rules)
18. [Property Code Reference](#18-property-code-reference)

---

## 1. Portfolio Overview

**URL:** `/overview/`
**View:** `overview_page()` — `views.py:19528`
**Template:** `templates/dashboard/overview.html`

### 1.1 KPI Cards — Occupancy

| Page Name | Property Name | Property # | Naming Convention | Data Category | Data Source System | Table / View / File | Key Fields | Join Logic | Filters / Business Rules | Refresh Frequency | Notes |
|-----------|--------------|------------|-------------------|---------------|-------------------|---------------------|------------|------------|--------------------------|-------------------|-------|
| Portfolio Overview | All Non-LivCor | `property_number` | `OlympusLeaseTrendAnalysis.property_name` | Current | PostgreSQL | `olympus_lease_trend_analysis` | `snapshotdate`, `property_number`, `property_name`, `percentage_occupacy`, `total_units`, `occupied_units` | Single table; latest `snapshotdate` per property | `exclude(investor__iexact='Livcor')`, `percentage_occupacy__gt=0` for avg | Daily snapshot | 119 properties total; only 73 have occupancy > 0 |

### 1.2 KPI Cards — Revenue

| Page Name | Property Name | Property # | Naming Convention | Data Category | Data Source System | Table / View / File | Key Fields | Join Logic | Filters / Business Rules | Refresh Frequency | Notes |
|-----------|--------------|------------|-------------------|---------------|-------------------|---------------------|------------|------------|--------------------------|-------------------|-------|
| Portfolio Overview | All Non-LivCor | `property_number` | `OlympusLeaseKpisTrendMonthly.property_name` | Current (latest complete month) | PostgreSQL | `web_ai.olympus_lease_kpis_trend_monthly` | `enddateofmonth`, `property_number`, `total_rental_income` | Single table; latest month where `total_rental_income IS NOT NULL` | `exclude(investor__iexact='Livcor')`, skip months with NULL revenue | Monthly | Feb 2026 exists but has NULL revenue; Jan 2026 is last complete |

### 1.3 KPI Cards — Exposure

| Page Name | Property Name | Property # | Naming Convention | Data Category | Data Source System | Table / View / File | Key Fields | Join Logic | Filters / Business Rules | Refresh Frequency | Notes |
|-----------|--------------|------------|-------------------|---------------|-------------------|---------------------|------------|------------|--------------------------|-------------------|-------|
| Portfolio Overview | All Non-LivCor | `property_number` | KPI table name | Current | PostgreSQL | `web_ai.olympus_lease_kpis_trend_monthly` | `exposure` (decimal 0-1) | Single table; Avg across properties | Multiply by 100 for %; exclude LivCor | Monthly | KPI-based average; overridden by live drill-through calc |
| Portfolio Overview | All Non-LivCor | `property_name` | Drill-through name | Current (live override) | PostgreSQL | `web_ai.total_unit_occupancy_drill_through` | `type`, `move_out_date` | Raw SQL; COUNT units with move_out <= today+56 days | Type IN ('Vacant Not Leased Not Ready', 'Vacant Not Leased Ready') OR 'NTV Not Leased'; exclude LivCor | Real-time (materialized view) | 8-week forward-looking exposure |

### 1.4 KPI Cards — Delinquency

| Page Name | Property Name | Property # | Naming Convention | Data Category | Data Source System | Table / View / File | Key Fields | Join Logic | Filters / Business Rules | Refresh Frequency | Notes |
|-----------|--------------|------------|-------------------|---------------|-------------------|---------------------|------------|------------|--------------------------|-------------------|-------|
| Portfolio Overview | All Non-LivCor | `property_number` | KPI table name | Current | PostgreSQL | `web_ai.olympus_lease_kpis_trend_monthly` | `delinquency` (decimal 0-1) | Single table; Avg across properties | `delinquency >= 0 AND delinquency <= 1` (filter outliers); multiply by 100 | Monthly | Extreme negative outliers exist in raw data |
| Portfolio Overview | All Non-LivCor | `property_name` | Drill-through name | Current (enrichment) | PostgreSQL | `web_ai.delinquency_drill_through` | `total_delinquent` | Raw SQL; SUM(total_delinquent) | Exclude LivCor; `total_delinquent IS NOT NULL` | Daily | Dollar amount enrichment for KPI card |

### 1.5 KPI Cards — Service Requests, Turn Time, Renewal Conversion

| Page Name | Property Name | Property # | Naming Convention | Data Category | Data Source System | Table / View / File | Key Fields | Join Logic | Filters / Business Rules | Refresh Frequency | Notes |
|-----------|--------------|------------|-------------------|---------------|-------------------|---------------------|------------|------------|--------------------------|-------------------|-------|
| Portfolio Overview | All Non-LivCor | `property_number` | KPI table name | Current | PostgreSQL | `web_ai.olympus_lease_kpis_trend_monthly` | `service_request`, `average_turn_time`, `renewel_conversion`, `expirations`, `renewed` | Single table; SUM/AVG across latest complete month | Exclude LivCor; `renewel_conversion` stored as fraction (multiply by 100) | Monthly | Note typo: `renewel_conversion` |
| Portfolio Overview | All Non-LivCor | `property_name` | Drill-through name | Current (enrichment) | PostgreSQL | `web_ai.service_request_drill_through` | `days_open` | Raw SQL; AVG(days_open) | `status NOT IN ('Complete', 'Canceled')` AND `days_open > 0`; exclude LivCor | Real-time | Avg days open for open requests |
| Portfolio Overview | All Non-LivCor | `property_name` | Drill-through name | Current (enrichment) | PostgreSQL | `web_ai.avg_turn_time_drill_through` | `unit` (DISTINCT) | Raw SQL; COUNT(DISTINCT unit) | `turn_time_measure_second IS NOT NULL`; exclude LivCor | Real-time | Count of units in turn |

### 1.6 KPI Cards — Trade Out

| Page Name | Property Name | Property # | Naming Convention | Data Category | Data Source System | Table / View / File | Key Fields | Join Logic | Filters / Business Rules | Refresh Frequency | Notes |
|-----------|--------------|------------|-------------------|---------------|-------------------|---------------------|------------|------------|--------------------------|-------------------|-------|
| Portfolio Overview | All Non-LivCor | `property_name` | Drill-through name | Current | PostgreSQL | `web_ai.trade_out_drill_through` | `"Trade Out $"` | Raw SQL; AVG, COUNT, SUM(positive) | Exclude LivCor; `"Trade Out $" IS NOT NULL` | Daily | Also pulls concessions via `"Current lease Concession"` |

### 1.7 Trend Charts (12-Month)

| Page Name | Property Name | Property # | Naming Convention | Data Category | Data Source System | Table / View / File | Key Fields | Join Logic | Filters / Business Rules | Refresh Frequency | Notes |
|-----------|--------------|------------|-------------------|---------------|-------------------|---------------------|------------|------------|--------------------------|-------------------|-------|
| Portfolio Overview | All Non-LivCor | `property_number` | KPI table name | Past (12 months) | PostgreSQL | `web_ai.olympus_lease_kpis_trend_monthly` | `enddateofmonth`, `total_rental_income` | Grouped by year/month; SUM(total_rental_income) | `total_rental_income IS NOT NULL`; exclude LivCor; 12 months from latest complete | Monthly | Revenue trend chart |
| Portfolio Overview | All Non-LivCor | `property_number` | Snapshot table name | Past (12 months) | PostgreSQL | `olympus_lease_trend_analysis` | `snapshotdate`, `percentage_occupacy` | Grouped by year/month; AVG(percentage_occupacy) | `percentage_occupacy > 0`; exclude LivCor; 12 months from latest snapshot | Daily | Occupancy trend chart |

### 1.8 State/Regional Breakdown

| Page Name | Property Name | Property # | Naming Convention | Data Category | Data Source System | Table / View / File | Key Fields | Join Logic | Filters / Business Rules | Refresh Frequency | Notes |
|-----------|--------------|------------|-------------------|---------------|-------------------|---------------------|------------|------------|--------------------------|-------------------|-------|
| Portfolio Overview | All Non-LivCor | `property_number` | Hardcoded `_PROPERTY_STATE_MAP` | Current | PostgreSQL + Hardcoded | `olympus_lease_trend_analysis` + `olympus_lease_kpis_trend_monthly` + `trade_out_drill_through` | `property_name` → state (via map); units, occ, revenue, delinquency, exposure | Property name mapped to state via `_PROPERTY_STATE_MAP` (119 entries); KPI data joined by property_number | Exclude LivCor; occ > 0 for occupancy avg; delinquency 0-1 range | Daily/Monthly | State map is hardcoded in views.py:19238-19358 |

### 1.9 Activity Feed

| Page Name | Property Name | Property # | Naming Convention | Data Category | Data Source System | Table / View / File | Key Fields | Join Logic | Filters / Business Rules | Refresh Frequency | Notes |
|-----------|--------------|------------|-------------------|---------------|-------------------|---------------------|------------|------------|--------------------------|-------------------|-------|
| Portfolio Overview | All Non-LivCor | `property_number` (via split) | `dim_info_property.property_name` | Current (±7 days) | PostgreSQL | `analytics.fact_lease_report` + `analytics.dim_info_property` | `ActualMoveInDate`, `actual_move_out_date`, `site_id_property_unit_number` | `dip.property_number = SPLIT_PART(flr.site_id_property_unit_number, '-', 2)::int` | `investor NOT ILIKE 'Livcor'`; ±7 day window; TOP 5 by count | Daily | Move-ins and move-outs |
| Portfolio Overview | All Non-LivCor | `property_name` | ORM model name | Current (±7 days) | PostgreSQL | `web_ai.service_request_drill_through` | `created_date`, `status`, `property_name` | ORM filter; GROUP BY property_name | `status = 'Complete'` for past; `status != 'Complete'` for future; exclude LivCor | Real-time | Service request activity |

### 1.10 Property List & Units

| Page Name | Property Name | Property # | Naming Convention | Data Category | Data Source System | Table / View / File | Key Fields | Join Logic | Filters / Business Rules | Refresh Frequency | Notes |
|-----------|--------------|------------|-------------------|---------------|-------------------|---------------------|------------|------------|--------------------------|-------------------|-------|
| Portfolio Overview | All Non-LivCor | `property_name` | Drill-through name | Current | PostgreSQL | `web_ai.total_unit_occupancy_drill_through` | `property_name`, `COUNT(*)` as unit_count | Raw SQL; GROUP BY property_name | Exclude blank/null names | Real-time | Unit count per property |
| Portfolio Overview | Manual Properties | 139, 810, 804 | Hardcoded `_OVERVIEW_MANUAL_UNITS` | Current | Hardcoded | `_OVERVIEW_MANUAL_UNITS` dict | property_number → (name, units) | Added if not in drill-through results | 139=Coronado on Briarwood (384), 810=Terra (291), 804=WCW Bozeman (216) | N/A | Properties not yet in snapshot feed |

### 1.11 Rankings / Property Snapshots

| Page Name | Property Name | Property # | Naming Convention | Data Category | Data Source System | Table / View / File | Key Fields | Join Logic | Filters / Business Rules | Refresh Frequency | Notes |
|-----------|--------------|------------|-------------------|---------------|-------------------|---------------------|------------|------------|--------------------------|-------------------|-------|
| Portfolio Overview | All Non-LivCor | Multiple | Multiple drill-throughs | Current | PostgreSQL | `property_snapshots_api()` → multiple drill-through views | exposure, delinquency, renewal_conversion, service_requests, avg_turn_time per property | Each metric queried separately by property | Exclude LivCor; standard metric rules | Real-time | Embedded inline JSON for Rankings tab |

---

## 2. Property Dashboard

**URL:** `/dashboard/`
**View:** `dashboard()` — `views.py:13862`
**Template:** `templates/dashboard/dashboard.html`

### 2.1 Primary KPI Data

| Page Name | Property Name | Property # | Naming Convention | Data Category | Data Source System | Table / View / File | Key Fields | Join Logic | Filters / Business Rules | Refresh Frequency | Notes |
|-----------|--------------|------------|-------------------|---------------|-------------------|---------------------|------------|------------|--------------------------|-------------------|-------|
| Property Dashboard | Selected (multi-select) | `property_number` | `OlympusLeaseTrendAnalysis.property_name` | Current | PostgreSQL | `olympus_lease_trend_analysis` | `snapshotdate`, `property_number`, `property_name`, `percentage_occupacy`, `total_units`, `occupied_units`, `effective_rent`, `avg_amount_per_sqft` | Single table; latest snapshot per selected period | Exclude LivCor (default); `percentage_occupacy > 0`; RLS property access filter | Daily | Occupancy, units, effective rent |
| Property Dashboard | Selected (multi-select) | `property_number` | `OlympusLeaseKpisTrendMonthly.property_name` | Current/Past | PostgreSQL | `web_ai.olympus_lease_kpis_trend_monthly` | `enddateofmonth`, `exposure`, `delinquency`, `service_request`, `average_turn_time`, `renewel_conversion`, `expirations`, `renewed`, `controllable_expense`, `non_controllable_expense`, `total_rental_income` | Single table; filtered by period mode (year/quarter/month) | `delinquency >= 0 AND <= 1`; `total_rental_income IS NOT NULL` for complete months; exclude LivCor; RLS | Monthly | Period defaults to previous month |

### 2.2 Financial KPI Enrichment

| Page Name | Property Name | Property # | Naming Convention | Data Category | Data Source System | Table / View / File | Key Fields | Join Logic | Filters / Business Rules | Refresh Frequency | Notes |
|-----------|--------------|------------|-------------------|---------------|-------------------|---------------------|------------|------------|--------------------------|-------------------|-------|
| Property Dashboard | Selected | `property_code` (= `property_number` as string) | `IncomeStatementActual.property_name` | Current | PostgreSQL | `income_statement_actual` | `property_code`, `year`, `month`, `account_name`, `amount`, `is_mtd` | `property_name__in` filter from selected communities | `is_mtd=False`; `account_name IN ('Total Operating Revenue', 'Net Operating Income', 'Total Operating Expenses')` | Daily import | Revenue, NOI, OpEx cards; prior-year comparison |

### 2.3 Renewal Conversion (Primary)

| Page Name | Property Name | Property # | Naming Convention | Data Category | Data Source System | Table / View / File | Key Fields | Join Logic | Filters / Business Rules | Refresh Frequency | Notes |
|-----------|--------------|------------|-------------------|---------------|-------------------|---------------------|------------|------------|--------------------------|-------------------|-------|
| Property Dashboard | Selected | `site_id_property_unit_number` | `fact_lease.site_id_property_unit_number` | Current/Past | PostgreSQL | `analytics.fact_lease` + `analytics.fact_lease_expiration_renewal` | `lease_end_date`, `renewal_start_date`, `decision`, `occupancy_status` | `LEFT JOIN fact_lease_expiration_renewal ON site_id_property_unit_number AND import_type='Current' AND lease_end_date match` | `occupancy_status IN ('Current resident', 'Former resident')`; period filter on `lease_end_date` | Daily | Primary renewal calculation; fallback to KPI table `renewel_conversion` |

### 2.4 Rent Renewal Increase %

| Page Name | Property Name | Property # | Naming Convention | Data Category | Data Source System | Table / View / File | Key Fields | Join Logic | Filters / Business Rules | Refresh Frequency | Notes |
|-----------|--------------|------------|-------------------|---------------|-------------------|---------------------|------------|------------|--------------------------|-------------------|-------|
| Property Dashboard | Selected | `property_number` | KPI table name | Past (trailing 12 months) | PostgreSQL | `web_ai.olympus_lease_kpis_trend_monthly` | `"rent_renewal_increase_%"` | Raw SQL (column name has % which breaks ORM) | Grouped by year/month; AVG across properties | Monthly | Raw SQL required due to column name special character |

### 2.5 Drill-Through Enrichments

| Page Name | Property Name | Property # | Naming Convention | Data Category | Data Source System | Table / View / File | Key Fields | Join Logic | Filters / Business Rules | Refresh Frequency | Notes |
|-----------|--------------|------------|-------------------|---------------|-------------------|---------------------|------------|------------|--------------------------|-------------------|-------|
| Property Dashboard | Selected | `property_name` | Drill-through names | Current | PostgreSQL | `web_ai.delinquency_drill_through` | `total_delinquent`, `unit_number` | Raw SQL; SUM, COUNT DISTINCT | Latest `"Fiscal As Of month Year"` | Daily | Delinquency total $ |
| Property Dashboard | Selected | `property_name` | Drill-through names | Current | PostgreSQL | `web_ai.service_request_drill_through` | `days_open` | Raw SQL; AVG(days_open), COUNT | `status NOT IN ('Complete', 'Canceled')` AND `days_open > 0` | Real-time | Avg days open |
| Property Dashboard | Selected | `property_name` | Drill-through names | Current | PostgreSQL | `web_ai.trade_out_drill_through` | `"Trade Out $"` | Raw SQL; AVG, COUNT, COUNT(positive) | `"Trade Out $" IS NOT NULL` | Daily | Trade out metrics |
| Property Dashboard | Selected | `property_name` | Drill-through names | Current | PostgreSQL | `web_ai.avg_turn_time_drill_through` | `unit` (DISTINCT) | Raw SQL; COUNT(DISTINCT unit) | None specific | Real-time | Units in turn count |

### 2.6 Charts — Renewal Conversion Trend

| Page Name | Property Name | Property # | Naming Convention | Data Category | Data Source System | Table / View / File | Key Fields | Join Logic | Filters / Business Rules | Refresh Frequency | Notes |
|-----------|--------------|------------|-------------------|---------------|-------------------|---------------------|------------|------------|--------------------------|-------------------|-------|
| Property Dashboard | Selected | `site_id_property_unit_number` | fact_lease name | Past (14 months) | PostgreSQL | `analytics.fact_lease_expiration_renewal` | `lease_end_date`, `decision` | Raw SQL; GROUP BY month; COUNT total, COUNT FILTER(decision='Renewed') | `lease_end_date >= 14 months ago`; property filters | Daily | Renewal % = Renewed / Total * 100 |

### 2.7 Charts — Move-Out Reasons

| Page Name | Property Name | Property # | Naming Convention | Data Category | Data Source System | Table / View / File | Key Fields | Join Logic | Filters / Business Rules | Refresh Frequency | Notes |
|-----------|--------------|------------|-------------------|---------------|-------------------|---------------------|------------|------------|--------------------------|-------------------|-------|
| Property Dashboard | Selected | `property_number` | KPI table name | Past (6 months) | PostgreSQL | `olympus_lease_moveout_reasons_trend_monthly` | `enddateofmonth`, `moveout_category`, `move_out_count` | Grouped by month/category; SUM(move_out_count) | Top 6 categories by total count; exclude LivCor | Monthly | Stacked bar chart |

### 2.8 LivCor/Blackstone Visibility Rule

| Page Name | Property Name | Property # | Naming Convention | Data Category | Data Source System | Table / View / File | Key Fields | Join Logic | Filters / Business Rules | Refresh Frequency | Notes |
|-----------|--------------|------------|-------------------|---------------|-------------------|---------------------|------------|------------|--------------------------|-------------------|-------|
| Property Dashboard | BLACKSTONE/LIVCOR | N/A | N/A | N/A | Business Rule | N/A | N/A | N/A | **After Jun 2025:** Hide BLACKSTONE/LIVCOR from investor dropdown UNLESS explicitly selected. Month mode: check month > Jun-2025. Quarter mode: check > Q2-2025. Year mode: check > 2025. | N/A | `views.py:14127-14164` and `15421-15466` |

---

## 3. Financial Reporting

**URL:** `/financial-reporting/`
**View:** `financial_reporting()` — `views.py:397`
**Builder:** `dashboard/financial_data_builder.py`
**Template:** `templates/dashboard/financial_reporting.html` (React SPA with Recharts)

### 3.1 Income Statement Actuals (Trailing 12-Month P&L)

| Page Name | Property Name | Property # | Naming Convention | Data Category | Data Source System | Table / View / File | Key Fields | Join Logic | Filters / Business Rules | Refresh Frequency | Notes |
|-----------|--------------|------------|-------------------|---------------|-------------------|---------------------|------------|------------|--------------------------|-------------------|-------|
| Financial Reporting | All Non-LivCor (78 props) | `property_code` | `IncomeStatementActual.property_name` | Current/Past (T-12) | PostgreSQL (imported CSV) | `income_statement_actual` | `property_code`, `year`, `month`, `account_code`, `account_name`, `category`, `subcategory`, `is_summary_line`, `amount`, `is_mtd` | Indexed by `property_code`; unique on `(property_code, year, month, account_code, is_mtd)` | `is_mtd=False` (full month only); exclude LivCor via `prop_meta.investor`; exclude disposed properties | Daily import from CSV | Source: `Z:\BI_Reports\Financial Data\NP - Power BI - Income Statement Trend (Oly.ai) - 12 Month Offset.csv` |

### 3.2 Income Statement Summary (Year-Over-Year)

| Page Name | Property Name | Property # | Naming Convention | Data Category | Data Source System | Table / View / File | Key Fields | Join Logic | Filters / Business Rules | Refresh Frequency | Notes |
|-----------|--------------|------------|-------------------|---------------|-------------------|---------------------|------------|------------|--------------------------|-------------------|-------|
| Financial Reporting | All Non-LivCor | `property_code` | `IncomeStatementSummary.property_name` | Past (annual 2019-2025) | PostgreSQL (imported CSV) | `income_statement_summary` | `property_code`, `account_name`, `category`, `year`, `period_type` (annual/ytd/prior_ytd), `amount` | Indexed by `property_code`; grouped by `year` + `period_type` | Exclude LivCor; `period_type` determines annual vs YTD comparison | As-needed (monthly/quarterly) | 23,858 rows; 183 properties |
| Financial Reporting | All Non-LivCor | `property_code` | Same | Current (YTD) | PostgreSQL | `income_statement_summary` | Same + `period_type='ytd'` vs `'prior_ytd'` | Same | Compares current YTD vs prior YTD for variance | Same | YTD comparison tab |

### 3.3 Budget (2026 Forecast)

| Page Name | Property Name | Property # | Naming Convention | Data Category | Data Source System | Table / View / File | Key Fields | Join Logic | Filters / Business Rules | Refresh Frequency | Notes |
|-----------|--------------|------------|-------------------|---------------|-------------------|---------------------|------------|------------|--------------------------|-------------------|-------|
| Financial Reporting | All Non-LivCor | `property_code` | `BudgetLineItem.property_name` | Future (2026) | PostgreSQL (imported CSV) | `budget_line_item` | `property_code`, `year`, `month`, `account_code`, `account_name`, `category`, `subcategory`, `is_summary_line`, `amount` | Unique on `(property_code, year, month, account_code)` | `year=2026`; exclude LivCor; 2025 baseline from `income_statement_summary(period_type='annual', year=2025)` | Quarterly updates | 161,040 rows for 2026 |

### 3.4 Community Breakdown (Finance Drill-Through)

| Page Name | Property Name | Property # | Naming Convention | Data Category | Data Source System | Table / View / File | Key Fields | Join Logic | Filters / Business Rules | Refresh Frequency | Notes |
|-----------|--------------|------------|-------------------|---------------|-------------------|---------------------|------------|------------|--------------------------|-------------------|-------|
| Financial Reporting | Selected (multi-select) | Via `community` field | `FinanceDrillThrough.community` | Current/Past | PostgreSQL | `web_ai.finance_drill_through` (materialized view) | `community`, `month_end_date`, `parent_category_name`, `sub_category_name`, `sub_sub_category_name`, `actual` (VARCHAR!), `per_unit`, variance fields | Single view; `month_end_date IN (selected_dates)` | Exclude LivCor (default); investor/regional_manager/community multi-select filters; RLS property access | Daily (MV refresh) | Hierarchy: Parent → Sub → Item; quarterly vs monthly fields |

### 3.5 Balance Sheet

| Page Name | Property Name | Property # | Naming Convention | Data Category | Data Source System | Table / View / File | Key Fields | Join Logic | Filters / Business Rules | Refresh Frequency | Notes |
|-----------|--------------|------------|-------------------|---------------|-------------------|---------------------|------------|------------|--------------------------|-------------------|-------|
| Financial Reporting | All | Matched by slugified name | CSV property name | Current | File System (CSV) | `Z:\BI_Reports\Financial Data\1 - Comparative Balance Sheet (w CY Depr).csv` | Property name, as_of_date, sections (Assets, Liabilities, Equity), current/prior values | Property matched to D object via `_slugify(property_name)` | Parsed on-demand from CSV; sections ordered: Assets → Liabilities → Equity | Monthly (as file updated) | Balance sheet tab in property detail |

### 3.6 Property Metadata (for Financial Reporting)

| Page Name | Property Name | Property # | Naming Convention | Data Category | Data Source System | Table / View / File | Key Fields | Join Logic | Filters / Business Rules | Refresh Frequency | Notes |
|-----------|--------------|------------|-------------------|---------------|-------------------|---------------------|------------|------------|--------------------------|-------------------|-------|
| Financial Reporting | All | `property_number` → `property_code` (string) | `OlympusLeaseTrendAnalysis.property_name` | Current | PostgreSQL | `olympus_lease_trend_analysis` | `property_number`, `property_name`, `investor`, `regional_area_manager`, `total_units`, `occupied_units`, `percentage_occupacy` | Latest `snapshotdate`; `prop_meta[str(property_number)]` | Used for investor exclusion, occupancy %, unit counts; manual overrides for 139/810/804 | Daily | Also uses `_RECAP_CODE_MAP` for recapitalized property codes (348→328, 369→351, 345→329, 140→131, 143→142) |

### 3.7 Caching

| Cache Key | TTL | Content |
|-----------|-----|---------|
| `financial_reporting_d_object_{year}` | 30 min | Full D object JSON (3.2MB, 78 properties) |
| `financial_reporting_investors` | 1 hour | Distinct investor list (top 50) |
| `financial_reporting_managers` | 1 hour | Distinct regional_area_manager list |
| `financial_reporting_communities` | 1 hour | Distinct community list (top 100) |
| `financial_reporting_month_options` | 1 hour | Available months |
| `financial_reporting_period_options` | 1 hour | Year/quarter structure |
| `?rebuild=1` | Clears cache | Forces D object rebuild |

> **Note:** Caching disabled when RLS is active (per-user data not cacheable).

---

## 4. Acquisitions

**URL:** `/acquisitions/`
**View:** `acquisitions_dashboard()` — `views.py:22781`
**Loader:** `_load_acquisitions_excel()` — `views.py:22329`
**Template:** `templates/dashboard/acquisitions.html`

### 4.1 Portfolio Sheet (Active Properties)

| Page Name | Property Name | Property # | Naming Convention | Data Category | Data Source System | Table / View / File | Key Fields | Join Logic | Filters / Business Rules | Refresh Frequency | Notes |
|-----------|--------------|------------|-------------------|---------------|-------------------|---------------------|------------|------------|--------------------------|-------------------|-------|
| Acquisitions | All Properties | Col A (Property Number) | Col B (Asset Name) | Current (active) | Excel File | `Olympus Portfolio of Real Estate Owned and Managed.xlsx` → Sheet "Portfolio" | Col B=Asset Name, C=City, D=State, E=Year Built, F=Units, G=Acq Date, I=Purchase Price, J=PPU, O=Equity Partner, P=Lender, Q=LTV, R=Initial Loan, S=Current Loan, T=Est Value, X=Net Equity | **Join to Loan List:** `Portfolio.Asset Name (Col B) = Loan List.Asset Name (Col B)` (string match, stripped) | `Col AA (Disposition Date) IS NULL` = active; `Col AA IS NOT NULL` = disposed | On page load (no cache) | File must be in project root |

### 4.2 Portfolio Sheet (Disposed Properties)

| Page Name | Property Name | Property # | Naming Convention | Data Category | Data Source System | Table / View / File | Key Fields | Join Logic | Filters / Business Rules | Refresh Frequency | Notes |
|-----------|--------------|------------|-------------------|---------------|-------------------|---------------------|------------|------------|--------------------------|-------------------|-------|
| Acquisitions | Disposed Properties | Col A | Col B (Asset Name) | Past (disposed) | Excel File | Same Excel → Sheet "Portfolio" | Col B=Name, AB=Sale Price, AC=Sale PPU, AD=Equity Multiple, AE=IRR, AA=Disposition Date, G=Acq Date | Same as above | `Col AA (Disposition Date) IS NOT NULL`; Hold years = `(sale_date - acq_date).days / 365.25` | On page load | Recap marker: Col Y = 'X' |

### 4.3 Loan List Sheet

| Page Name | Property Name | Property # | Naming Convention | Data Category | Data Source System | Table / View / File | Key Fields | Join Logic | Filters / Business Rules | Refresh Frequency | Notes |
|-----------|--------------|------------|-------------------|---------------|-------------------|---------------------|------------|------------|--------------------------|-------------------|-------|
| Acquisitions | All with Loans | Via Asset Name | Col B (Asset Name) | Current | Excel File | Same Excel → Sheet "Loan List" | Col B=Asset Name, D=Lender, E=Orig Loan Amount, F=Interest Rate, G=Maturity Date, H=Term, I=IO Months, K=Current Balance (computed) | `loan_by_name[Asset Name]` grouping; multiple loans per property | Skip if `Col M` (sold flag) is truthy; CUMPRINC formula replicated for Col K current balance | On page load | Current balance replicated: `bal = pv*(1+r)^m - pmt*((1+r)^m - 1)/r` using 360-month amortization |

### 4.4 Florida Comparables

| Page Name | Property Name | Property # | Naming Convention | Data Category | Data Source System | Table / View / File | Key Fields | Join Logic | Filters / Business Rules | Refresh Frequency | Notes |
|-----------|--------------|------------|-------------------|---------------|-------------------|---------------------|------------|------------|--------------------------|-------------------|-------|
| Acquisitions (Acq Model tab) | All Non-LivCor | N/A | Financial data builder name | Current (T-12 actuals) | PostgreSQL (cached) | `financial_data_builder.build_financial_data()` → `IncomeStatementActual` + `OlympusLeaseTrendAnalysis` | `rev_pu`, `opex_pu`, `noi_pu`, `noi_margin`, `vac_pct` per property | From cached D object (`financial_reporting_d_object`) or rebuilt on demand | Exclude LivCor; closest comps hardcoded: `{'Olympus Emerald Coast', 'Primrose at Santa Rosa Beach'}` | 30 min cache | Sorted by state, closest comps first, then rev_pu desc |

### 4.5 Pipeline Deals

| Page Name | Property Name | Property # | Naming Convention | Data Category | Data Source System | Table / View / File | Key Fields | Join Logic | Filters / Business Rules | Refresh Frequency | Notes |
|-----------|--------------|------------|-------------------|---------------|-------------------|---------------------|------------|------------|--------------------------|-------------------|-------|
| Acquisitions (Pipeline tab) | Pipeline Properties | N/A | Hardcoded | Future (pipeline) | Hardcoded in Template | `templates/dashboard/acquisitions.html` lines 1019-1022 | name, city, state, units, price, stage, target, type, note | None (static array) | 6 stages: prospecting → loi → contract → diligence → financing → closing | Manual template edit | Currently 2 deals: Palmilla Apartments (FL) and Ascend by the Sea (DE) |

---

## 5. Market Rent

**URL:** `/market-rent/`
**View:** `market_rent_page()` — `views.py:22064`
**Search API:** `market_rent_search()` — `views.py:22185`

| Page Name | Property Name | Property # | Naming Convention | Data Category | Data Source System | Table / View / File | Key Fields | Join Logic | Filters / Business Rules | Refresh Frequency | Notes |
|-----------|--------------|------------|-------------------|---------------|-------------------|---------------------|------------|------------|--------------------------|-------------------|-------|
| Market Rent | All with occupancy | `property_number` | `OlympusLeaseTrendAnalysis.property_name` | Current | PostgreSQL | `olympus_lease_trend_analysis` | `snapshotdate`, `property_name`, `total_units`, `percentage_occupacy`, `effective_rent`, `market_rent` | Latest snapshot; `percentage_occupacy > 0` | Filter properties with occupancy data only | Daily | Property metadata for location matching |
| Market Rent | All | N/A | Excel property name | Current | Excel (in-memory) | `_load_property_excel_data()` → Portfolio Excel | `property_name`, `city`, `state`, `address` | Property name match to snapshot data | Used for city/state geocoding for search | On page load | Location metadata for competitive analysis |
| Market Rent | Search target | N/A | N/A | Current | External API | Anthropic Claude API with `web_search_20250305` tool | Search query, location, market data | AI-generated competitor analysis | User-initiated search; AI formats results as markdown tables | On demand | Uses Claude web search for live market data |

---

## 6. Verification (Data Verification)

**URL:** `/verification/`
**View:** `data_verification_page()` — `views.py:22828`
**APIs:** Multiple endpoints under `/verification/*`

### 6.1 Occupancy Verification

| Page Name | Property Name | Property # | Naming Convention | Data Category | Data Source System | Table / View / File | Key Fields | Join Logic | Filters / Business Rules | Refresh Frequency | Notes |
|-----------|--------------|------------|-------------------|---------------|-------------------|---------------------|------------|------------|--------------------------|-------------------|-------|
| Verification | Per-property (by OnesiteID) | OnesiteID from filename | Report filename pattern: `{OnesiteID}_{PropertyName}_All Units - Excel.xls` | Current | File System (Excel) | `Z:\BI_Reports\Home Office Groups - BI Reports\{OnesiteID}_{PropertyName}_All Units - Excel.xls` → Sheet 3 (index 2) | Row 9: occupied (col 1), occupied % (col 2), vacant (col 3), total (col 5) | OnesiteID from filename matched to DB `property_number` | Report total vs DB total; match threshold: exact or <5% variance | Daily (report file update) | Module: `dashboard/report_verifier.py` |
| Verification | Per-property | `property_number` | DB property name | Current | PostgreSQL | `olympus_lease_trend_analysis` | `snapshotdate`, `occupied_units`, `total_units`, `percentage_occupacy` | Latest snapshot; `percentage_occupacy > 0` | Compared against report file values | Daily | DB side of comparison |

### 6.2 Exposure Verification

| Page Name | Property Name | Property # | Naming Convention | Data Category | Data Source System | Table / View / File | Key Fields | Join Logic | Filters / Business Rules | Refresh Frequency | Notes |
|-----------|--------------|------------|-------------------|---------------|-------------------|---------------------|------------|------------|--------------------------|-------------------|-------|
| Verification | Per-property | OnesiteID from filename | Report filename | Current | File System (Excel) | `Z:\BI_Reports\Home Office Groups - BI Reports\{OnesiteID}_{PropertyName}_Availability.xls` → Sheet 1 (index 0) | Status counts by group | OnesiteID match | Status aggregation by type | Daily | Module: `dashboard/report_verifier.py` |
| Verification | Per-property | `property_name` | DB property name | Current | PostgreSQL | `web_ai.total_unit_occupancy_drill_through` | `type`, `move_out_date` | Raw SQL; status IN ('Vacant Not Leased Not Ready', 'Vacant Not Leased Ready') + 'NTV Not Leased' within 56 days | Exclude LivCor | Real-time | DB side of comparison |

### 6.3 Renewal Verification

| Page Name | Property Name | Property # | Naming Convention | Data Category | Data Source System | Table / View / File | Key Fields | Join Logic | Filters / Business Rules | Refresh Frequency | Notes |
|-----------|--------------|------------|-------------------|---------------|-------------------|---------------------|------------|------------|--------------------------|-------------------|-------|
| Verification | Per-property | OnesiteID from filename | Report filename | Current/Past | File System (Excel) | `Z:\BI_Reports\...\{OnesiteID}_{PropertyName}_Lease Expiration Renewal Detail - Excel Report.xls` → Sheet "Lease Expiration Detail" | `Lease end Date`, `Decision` (Renewed/Vacating/MTM) | OnesiteID match | Grouped by month/year of lease_end_date; counts per decision type | Daily | Module: `dashboard/renewal_monthly.py` |
| Verification | Per-property | `site_id_property_unit_number` | analytics name | Current/Past | PostgreSQL | `analytics.fact_lease_expiration_renewal` | `lease_end_date`, `decision` | Single table; grouped by month | Match threshold: <5% variance on renewal rate | Daily | DB side |

### 6.4 Turn Time Verification

| Page Name | Property Name | Property # | Naming Convention | Data Category | Data Source System | Table / View / File | Key Fields | Join Logic | Filters / Business Rules | Refresh Frequency | Notes |
|-----------|--------------|------------|-------------------|---------------|-------------------|---------------------|------------|------------|--------------------------|-------------------|-------|
| Verification | Per-property | OnesiteID from filename | Report filename | Past | File System (Excel) | `Z:\BI_Reports\...\{OnesiteID}_{PropertyName}_Unit turnover.xls` | Move-out date, Turnover days, Make ready days | OnesiteID match | Grouped by month/year of move-out; avg make-ready days | Daily | Module: `dashboard/turn_time_monthly.py` |
| Verification | Per-property | `property_number` | KPI table name | Past | PostgreSQL | `web_ai.olympus_lease_kpis_trend_monthly` | `average_turn_time` | Monthly KPI | Match threshold: <2% variance | Monthly | DB side |

### 6.5 Trade Out Verification

| Page Name | Property Name | Property # | Naming Convention | Data Category | Data Source System | Table / View / File | Key Fields | Join Logic | Filters / Business Rules | Refresh Frequency | Notes |
|-----------|--------------|------------|-------------------|---------------|-------------------|---------------------|------------|------------|--------------------------|-------------------|-------|
| Verification | Per-property | `Property Name` col | CSV property name | Past (15 months) | File System (CSV) | `Z:\Reports\PowerBIReportsFile\Reports\LeaseTradeOut\LeaseTradeoutReport.csv` | `Property Name`, `Current Lease Start`, `Trade Out $`, `Trade Out %` | Property name match | CSV `Trade Out %` as percentage (3.65); DB as decimal (0.0365) — **multiply DB by 100** | Daily | Module: `dashboard/trade_out_monthly.py` |
| Verification | Per-property | `property_name` | Drill-through name | Past (15 months) | PostgreSQL | `web_ai.trade_out_drill_through` | `Current Lease Start Date`, `Trade Out $`, `Trade Out %` | Single view; grouped by property/month | Last 15 months only | Daily | DB side |

### 6.6 Delinquency Verification

| Page Name | Property Name | Property # | Naming Convention | Data Category | Data Source System | Table / View / File | Key Fields | Join Logic | Filters / Business Rules | Refresh Frequency | Notes |
|-----------|--------------|------------|-------------------|---------------|-------------------|---------------------|------------|------------|--------------------------|-------------------|-------|
| Verification | Per-property | OnesiteID from filename | Report filename | Current | File System (Excel) | Two sources: (1) `Z:\BI_Reports\BI_Delinquent_Prepaid\{OnesiteID}_{PropertyName}_Delinquent and Prepaid.xls` (2) `Z:\BI_Reports\BI_delinquent_fiscal_month_end\...` | Row 0: Fiscal Period MMYYYY, As Of date; TOTALS row: Col 9=Prepaid, Col 10=Delinquent, Col 13=Net Balance | OnesiteID match; search from bottom up for TOTALS row | Count units where Col 2 (unit) has Col 10 > 0 | Daily | Module: `dashboard/delinquency_monthly.py` |
| Verification | Per-property | `property_name` | Drill-through name | Current | PostgreSQL | `web_ai.delinquency_drill_through` | `property_name`, `fiscal_as_of`, `total_delinquent`, `total_prepaid` | Latest `MAX(fiscal_as_of)` per property | Group by property_name | Daily | DB side |

---

## 7. Dashboard Verification

**URL:** `/overview-verification/`
**View:** `overview_verification_page()` — `views.py:24104`
**API:** `overview_verification_api()` — `views.py:24110`

| Page Name | Property Name | Property # | Naming Convention | Data Category | Data Source System | Table / View / File | Key Fields | Join Logic | Filters / Business Rules | Refresh Frequency | Notes |
|-----------|--------------|------------|-------------------|---------------|-------------------|---------------------|------------|------------|--------------------------|-------------------|-------|
| Dashboard Verification | All Non-LivCor | `property_number` | Snapshot/KPI names | Current (aligned to KPI month) | PostgreSQL | `olympus_lease_trend_analysis` | `snapshotdate`, `percentage_occupacy`, `occupied_units`, `total_units` | Snapshot date aligned to latest complete KPI month (not today) | `percentage_occupacy > 0`; exclude LivCor | Daily/Monthly | Snapshot date ≤ `enddateofmonth` of latest complete KPI month |
| Dashboard Verification | All Non-LivCor | `property_number` | KPI table name | Current | PostgreSQL | `web_ai.olympus_lease_kpis_trend_monthly` | `exposure`, `service_request`, `average_turn_time`, `renewel_conversion`, `expirations`, `renewed` | Latest complete month (`total_rental_income IS NOT NULL`) | Exclude LivCor; exposure/delinquency stored as decimal fractions | Monthly | |
| Dashboard Verification | All Non-LivCor | `property_name` | Drill-through name | Current (lease-based cross-check) | PostgreSQL | `web_ai.total_unit_occupancy_drill_through` | `property_name`, `type` | Raw SQL; GROUP BY property_name | Occupied = `type IS NULL OR type LIKE 'NTV%'`; exclude LivCor | Real-time | Lease-based occupancy cross-check against snapshot |
| Dashboard Verification | Report files | OnesiteID | Report filenames | Current | File System | Multiple report files (All Units, Availability, etc.) | Various per report type | `verify_occupancy()`, `verify_exposure()`, `get_trade_out_from_db()` via ThreadPoolExecutor | Per-report rules (see Verification section) | Daily | Parallel verification of report files vs DB |

---

## 8. Corporate Card

**URL:** `/card-transactions/`
**View:** `card_transactions_analytics()` — `views.py:3592`
**Template:** `templates/dashboard/card_transactions.html`

| Page Name | Property Name | Property # | Naming Convention | Data Category | Data Source System | Table / View / File | Key Fields | Join Logic | Filters / Business Rules | Refresh Frequency | Notes |
|-----------|--------------|------------|-------------------|---------------|-------------------|---------------------|------------|------------|--------------------------|-------------------|-------|
| Corporate Card | N/A (cardholders, not properties) | N/A | N/A | Past (180 days default) | File System (CSV) | `JPM P-Card Spend Data 2024 - 2025.csv` (project root) | `Transaction ID`, `Transaction Amount`, `Transaction Date` (MM/DD/YYYY), `Cardholder First/Last Name`, `Merchant Name`, `Merchant City/State`, `MCC Description` | Deduplicated by Transaction ID | Date range filter (GET: `start`, `end` in YYYY-MM-DD); amounts parsed as Decimal with $/comma handling | File-dependent (no caching) | No database dependency; entirely CSV-driven |

---

## 9. Demographics

**URL:** `/demographics/`
**View:** `demographics_analytics()` — `views.py:16727`
**Template:** `templates/dashboard/demographics.html`

| Page Name | Property Name | Property # | Naming Convention | Data Category | Data Source System | Table / View / File | Key Fields | Join Logic | Filters / Business Rules | Refresh Frequency | Notes |
|-----------|--------------|------------|-------------------|---------------|-------------------|---------------------|------------|------------|--------------------------|-------------------|-------|
| Demographics | Selected (multi-select) | `property_name` filter | `Demographics.property_name` | Current | PostgreSQL | `web_ai.demographics` (materialized view) | `resident_member_id`, `age`, `gender`, `marital_status`, `ethnicity`, `current_employment_estimated_annual_income`, `lease_level_occupancy_status`, `property_name` | ORM; `property_name__in` for RLS | **Test data exclusion:** first_name ILIKE 'support' OR first/last = 'sample/prospect' OR first/last ILIKE 'test/testing' OR name = 'Bee Rosemary'; Age: > 0 AND ≤ 99; Income: > 0 AND ≤ 5,000,000 | MV refresh schedule | Source: RealPage PMS resident data |

---

## 10. Critical Incidents

**URL:** `/critical-incidents/`
**View:** `critical_incidents()` — `views.py:23179`

| Page Name | Property Name | Property # | Naming Convention | Data Category | Data Source System | Table / View / File | Key Fields | Join Logic | Filters / Business Rules | Refresh Frequency | Notes |
|-----------|--------------|------------|-------------------|---------------|-------------------|---------------------|------------|------------|--------------------------|-------------------|-------|
| Critical Incidents | Per-incident property | N/A | `CriticalIncident.property_name` | Current/Past | PostgreSQL (imported from Excel) | `critical_incident` | `portfolio`, `property_name`, `incident_datetime`, `reported_datetime`, `critical_issue_type`, `description`, `is_resolved`, `is_critical_final`, `is_critical_ai` | Single table; auto-imported from Leonardo Excel on Z: drive | Exclude `property_name ILIKE '%test%'`; LivCor detection via `OlympusLeaseTrendAnalysis.investor ILIKE 'livcor'` for owner filter | Auto-import when file changes (checks `.last_import_stamp`) | AI assessment via `_assess_incident_criticality()` |

---

## 11. Expenses

**URL:** `/expenses/`
**View:** `expense_portal()` — `views.py:21935`
**API:** `expense_properties_api()` — `views.py:21927`

| Page Name | Property Name | Property # | Naming Convention | Data Category | Data Source System | Table / View / File | Key Fields | Join Logic | Filters / Business Rules | Refresh Frequency | Notes |
|-----------|--------------|------------|-------------------|---------------|-------------------|---------------------|------------|------------|--------------------------|-------------------|-------|
| Expenses | All | `property_number` | `PropertyMaster.property_name` | Current | PostgreSQL | `web_ai.property_master` | `property_number`, `property_name` | ORM; sorted by `property_number ASC` | None | Real-time | Minimal backend; data loaded via API from JavaScript |

---

## 12. Drillthrough Pages

All drillthroughs follow consistent patterns:
- Query a `web_ai` materialized view via raw SQL
- Apply RLS via `_get_user_property_access(request)`
- Exclude LivCor by default (`investor NOT ILIKE '%LIVCOR%' AND investor NOT ILIKE '%BLACKSTONE/LIVCOR%'`)
- Support multi-select filters and CSV export

### 12.1 Total Units Drillthrough

| Page Name | Property Name | Property # | Naming Convention | Data Category | Data Source System | Table / View / File | Key Fields | Join Logic | Filters / Business Rules | Refresh Frequency | Notes |
|-----------|--------------|------------|-------------------|---------------|-------------------|---------------------|------------|------------|--------------------------|-------------------|-------|
| Total Units Drill | All Non-LivCor | `property_number` (via community field) | `total_unit_occupancy_drill_through.property_name` | Current | PostgreSQL | `web_ai.total_unit_occupancy_drill_through` | `property_name`, `unit_identifier`, `floor_plan`, `beds_baths`, `amenity_value`, `move_in_date`, `lease_start`, `lease_end`, `lease_term`, `resident_name`, `effective_rent`, `market_rent` | Single view; no joins | Exclude LivCor; RLS; page size 500 | Real-time (MV) | ~31K rows; source: OneSite PMS |

### 12.2 Occupancy Drillthrough

| Page Name | Property Name | Property # | Naming Convention | Data Category | Data Source System | Table / View / File | Key Fields | Join Logic | Filters / Business Rules | Refresh Frequency | Notes |
|-----------|--------------|------------|-------------------|---------------|-------------------|---------------------|------------|------------|--------------------------|-------------------|-------|
| Occupancy Drill | All Non-LivCor | `property_number` | Same as Total Units | Current | PostgreSQL | `web_ai.total_unit_occupancy_drill_through` | `property_name`, `type`, `unit`, `floor_plan`, `status`, `leased_not_leased`, `days_on_market`, `market_rent`, `lease_rent` + 20 more | Single view | Exclude LivCor; RLS; excludes "Retail" unit types from count; page size 500 | Real-time (MV) | Chart data: availability + vacant_status dimensions |

### 12.3 Exposure Drillthrough

| Page Name | Property Name | Property # | Naming Convention | Data Category | Data Source System | Table / View / File | Key Fields | Join Logic | Filters / Business Rules | Refresh Frequency | Notes |
|-----------|--------------|------------|-------------------|---------------|-------------------|---------------------|------------|------------|--------------------------|-------------------|-------|
| Exposure Drill | All Non-LivCor | `property_number` | Same as Total Units | Current (8-week forecast) | PostgreSQL | `web_ai.total_unit_occupancy_drill_through` | `property_name`, `unit_condition`, `date_unit_available`, `days_until_vacant`, `move_out_date`, `status`, `market_rent`, `forecasted_trade_out` | Single view | `exposure_8_weeks > 0` pre-filter; exclude LivCor; RLS; page size 500 | Real-time (MV) | Forward-looking exposure forecast |

### 12.4 Delinquency Drillthrough

| Page Name | Property Name | Property # | Naming Convention | Data Category | Data Source System | Table / View / File | Key Fields | Join Logic | Filters / Business Rules | Refresh Frequency | Notes |
|-----------|--------------|------------|-------------------|---------------|-------------------|---------------------|------------|------------|--------------------------|-------------------|-------|
| Delinquency Drill | All Non-LivCor | `property_number` | `delinquency_drill_through.property_name` | Current (fiscal month-end) | PostgreSQL | `web_ai.delinquency_drill_through` | `property_name`, `unit_number`, `total_delinquent`, `total_prepaid`, `days_0_30`, `days_30_60`, `days_60_90`, `days_90_plus`, `fiscal_as_of_month_year`, `is_under_eviction` | Single view; `row_num` as PK | Fiscal month filter via `"Fiscal As Of month Year"`; handles negative amounts (prepaid); exclude LivCor; RLS; page size 200 | Daily | ~28K rows; source: RealPage PMS |

### 12.5 Service Request Drillthrough

| Page Name | Property Name | Property # | Naming Convention | Data Category | Data Source System | Table / View / File | Key Fields | Join Logic | Filters / Business Rules | Refresh Frequency | Notes |
|-----------|--------------|------------|-------------------|---------------|-------------------|---------------------|------------|------------|--------------------------|-------------------|-------|
| Service Request Drill | All Non-LivCor | `property_name` | `service_request_drill_through.property_name` | Current | PostgreSQL | `web_ai.service_request_drill_through` | `request_number` (PK), `property_name`, `unit_number`, `created_date`, `completed_date_time`, `days_open`, `category`, `item`, `status`, `assigned_to` | Single view | Exclude LivCor; RLS; page size 500; drill-data endpoint allows category-level drill-down | Real-time | ~50K/month; source: OneSite work orders |

### 12.6 Avg Turn Time Drillthrough

| Page Name | Property Name | Property # | Naming Convention | Data Category | Data Source System | Table / View / File | Key Fields | Join Logic | Filters / Business Rules | Refresh Frequency | Notes |
|-----------|--------------|------------|-------------------|---------------|-------------------|---------------------|------------|------------|--------------------------|-------------------|-------|
| Avg Turn Time Drill | All Non-LivCor | `property_name` | `avg_turn_time_drill_through.property_name` | Past (completed turns) | PostgreSQL | `web_ai.avg_turn_time_drill_through` | `property_name`, `unit`, `floor_plan`, `previous_lease_move_out`, `make_ready_date`, `turn_time_measure_second` (days), `vacant_days`, `capx_expense`, `rehab_expense`, `standard_expense` | Single view; PK: `onesite_id_property_unit` (db_column: 'OneSiteID-Property-Unit') | `make_ready_date_errored = 0` for valid dates; dedup by unit per turn cycle; exclude LivCor; RLS; page size 500 | Weekly | ~15K rows; source: OneSite + GL invoices |

### 12.7 Vacancy Cost Drillthrough

| Page Name | Property Name | Property # | Naming Convention | Data Category | Data Source System | Table / View / File | Key Fields | Join Logic | Filters / Business Rules | Refresh Frequency | Notes |
|-----------|--------------|------------|-------------------|---------------|-------------------|---------------------|------------|------------|--------------------------|-------------------|-------|
| Vacancy Cost Drill | All Non-LivCor | `property_name` | Same as Turn Time | Current (vacant units) | PostgreSQL | `web_ai.avg_turn_time_drill_through` | `unit`, `floor_plan`, `move_out_date`, `vacant_days`, `capx_expense`, `rehab_expense`, `standard_expense`, `turn_cost` | Single view (re-uses Turn Time MV) | Only units with `move_out_date < today AND move_in_date IS NULL`; ranked by total turn cost DESC | Weekly | Focused on currently vacant units |

### 12.8 Trade-Out Drillthrough

| Page Name | Property Name | Property # | Naming Convention | Data Category | Data Source System | Table / View / File | Key Fields | Join Logic | Filters / Business Rules | Refresh Frequency | Notes |
|-----------|--------------|------------|-------------------|---------------|-------------------|---------------------|------------|------------|--------------------------|-------------------|-------|
| Trade-Out Drill | All Non-LivCor | `property_name` | `trade_out_drill_through.property_name` | Current/Past | PostgreSQL | `web_ai.trade_out_drill_through` | `property_name`, `unit`, `renewal_new_lease`, `current_lease_effective_rent`, `previous_lease_effective_rent`, `trade_out_dollar`, `trade_out_percent`, `current_lease_start_date` | Single view; PK: `onesite_id_property_unit` | Lease type filter (Renewal / New Lease); date range on `current_lease_start_date`; exclude LivCor; RLS | Daily | ~111K rows; source: OneSite lease records |

### 12.9 Move-Out Reasons Drillthrough

| Page Name | Property Name | Property # | Naming Convention | Data Category | Data Source System | Table / View / File | Key Fields | Join Logic | Filters / Business Rules | Refresh Frequency | Notes |
|-----------|--------------|------------|-------------------|---------------|-------------------|---------------------|------------|------------|--------------------------|-------------------|-------|
| Move-Out Reasons Drill | All Non-LivCor | `property_name` | `move_out_reasons_drill_through.property_name` | Past (latest month) | PostgreSQL | `web_ai.move_out_reasons_drill_through` | `property_name`, `unit`, `lease_id`, `move_in_date`, `move_out_date`, `move_out_category`, `move_out_reason` | Single view | Default: latest month; RLS via community/property_name patterns; exclude LivCor | Daily | ~5K/month; source: OneSite PMS |

### 12.10 Occupancy End-of-Month Drillthrough

| Page Name | Property Name | Property # | Naming Convention | Data Category | Data Source System | Table / View / File | Key Fields | Join Logic | Filters / Business Rules | Refresh Frequency | Notes |
|-----------|--------------|------------|-------------------|---------------|-------------------|---------------------|------------|------------|--------------------------|-------------------|-------|
| Occupancy EOM Drill | All Non-LivCor | `property_number` | `OlympusLeaseTrendAnalysis.property_name` | Past (pivot: months × properties) | PostgreSQL | `olympus_lease_trend_analysis` | `snapshotdate`, `property_name`, `property_number`, `percentage_occupacy` | Django ORM with Q() objects for RLS | `exclude(investor__icontains='livcor')`; period mode: monthly/quarterly/yearly aggregation | Daily | **Note:** Uses ORM, not raw SQL. `percentage_occupacy` is misspelled in DB |

---

## 13. Renewal Tracking Drillthrough

**URL:** `/drillthrough/renewal-tracking/`
**View:** `renewal_tracking_drillthrough()` — `views.py:17508`

This is the most complex drillthrough, using multi-table CTEs.

| Page Name | Property Name | Property # | Naming Convention | Data Category | Data Source System | Table / View / File | Key Fields | Join Logic | Filters / Business Rules | Refresh Frequency | Notes |
|-----------|--------------|------------|-------------------|---------------|-------------------|---------------------|------------|------------|--------------------------|-------------------|-------|
| Renewal Tracking | All Non-LivCor | `property_number` (SPLIT_PART from site_id) | `fact_unit_renewel_offer_analysis_snapshot.Property_Name` | Current/Future | PostgreSQL | `analytics.fact_unit_renewel_offer_analysis_snapshot` (ROAR) | `site_id_property_unit_number`, `Property_Name`, `Floor_Plan`, `Unit_Type`, `Current_Lease_Expiration`, `Current_Lease_Effective Rent`, `Current_Lease_Term`, `Renewal_Offers_Rent`, `Term` | **CTE 1:** Latest snapshot from last 7 days (highest unit count). **CTE 2:** `DISTINCT ON (property_number)` from `analytics.dim_info_property`. **CTE 3:** Pivot ROAR by term (12-month, MTM) via CASE WHEN. **Main:** `LEFT JOIN analytics.fact_lease_expiration_renewal ON site_id_property_unit_number AND import_type='Current' AND lease_end_date = Current_Lease_Expiration` | Default expiry range: current month through +2 months; exclude BLACKSTONE/LIVCOR; RLS via property access; page size 100 | Daily/Weekly (ROAR snapshot) | Renewal rate = COUNT(decision='Renewed') / COUNT(*); avg increase = (new_rent - actual_rent) / actual_rent * 100 |
| Renewal Tracking | Same | Same | `fact_lease_expiration_renewal` | Current | PostgreSQL | `analytics.fact_lease_expiration_renewal` | `lease_end_date`, `decision` (Renewed/Not Renewed/Decision Pending), `new_rent`, `actual_rent`, `import_type` | Joined to ROAR via `site_id_property_unit_number` + `lease_end_date` match | `import_type = 'Current'` only | Daily | Decision tracking for each expiring lease |
| Renewal Tracking | Same | `property_number` | `dim_info_property.property_name` | Reference | PostgreSQL | `analytics.dim_info_property` | `property_number`, `property_name`, `modified_date` | `DISTINCT ON (property_number)` ordered by `modified_date DESC NULLS LAST` | Latest record per property | As updated | Property name resolution |

---

## 14. Advanced Analytics

**URL:** `/analytics/`
**View:** `advanced_analytics()` — `views.py:1072`
**API:** `analytics_query()` — `views.py:1221`

| Page Name | Property Name | Property # | Naming Convention | Data Category | Data Source System | Table / View / File | Key Fields | Join Logic | Filters / Business Rules | Refresh Frequency | Notes |
|-----------|--------------|------------|-------------------|---------------|-------------------|---------------------|------------|------------|--------------------------|-------------------|-------|
| Advanced Analytics | All (filter dropdown) | `property_number` | `OlympusLeaseTrendAnalysis.property_name` | Current/Past | PostgreSQL | `olympus_lease_trend_analysis` | `property_name`, `investor`, `regional_area_manager` (for filter dropdowns) + all KPI fields for queries | Single table; mappings built: investor → properties, investor → managers, property → manager | RLS: restricts to allowed properties if active; 1-hour cache on filter options (disabled if RLS active) | Daily | User-defined queries against trend data |

---

## 15. Access Management

**URL:** `/access-management/`
**View:** `access_management()` — `views.py:23972`

| Page Name | Property Name | Property # | Naming Convention | Data Category | Data Source System | Table / View / File | Key Fields | Join Logic | Filters / Business Rules | Refresh Frequency | Notes |
|-----------|--------------|------------|-------------------|---------------|-------------------|---------------------|------------|------------|--------------------------|-------------------|-------|
| Access Management | N/A (user/role management) | N/A | N/A | Current | PostgreSQL | `web_ai.group_access_policy` | `group_name`, `page_slug`, `page_label`, `page_url_prefix`, `is_allowed` | Groups: spcorporate, spregionalmanager, spbusinessmanager (display); spdeveloper (locked full access) | `_require_developer(request)` — spdeveloper group only can access this page | Real-time | Invalidates middleware policy cache on change |
| Access Management | N/A | N/A | N/A | Current | PostgreSQL | `web_ai.user_access_override` | `email`, `page_slug`, `page_label`, `override_type` (grant/deny), `added_by`, `notes` | Per-email, per-page grant/deny | Upsert on add; delete on remove | Real-time | User-level override of group policies |
| Access Management | N/A | N/A | N/A | Past (audit) | PostgreSQL | `web_ai.access_change_log` | `timestamp`, `changed_by`, `action`, `target_type`, `target`, `page_slug`, `details` (JSON) | Ordered by timestamp DESC; LIMIT 200 | Read-only audit trail | Real-time | Tracks all access policy changes |

---

## 16. Processes

**URL:** `/processes/`
**Views:** `processes_page()`, `process_detail()`, `process_detail_delinquency()`, `process_detail_report_grabber()`, `process_detail_service_request()`, `process_detail_spend_management()`

| Page Name | Property Name | Property # | Naming Convention | Data Category | Data Source System | Table / View / File | Key Fields | Join Logic | Filters / Business Rules | Refresh Frequency | Notes |
|-----------|--------------|------------|-------------------|---------------|-------------------|---------------------|------------|------------|--------------------------|-------------------|-------|
| Processes | N/A | N/A | N/A | N/A | Template-only | Templates only (no DB queries) | N/A | N/A | N/A | N/A | Static documentation/process pages; all logic in HTML/JavaScript |

---

## 17. Global Business Rules

### 17.1 LivCor Exclusion
| Rule | Logic | Reason | Applies To |
|------|-------|--------|-----------|
| Default exclude | `investor NOT ILIKE '%livcor%'` AND `NOT ILIKE '%BLACKSTONE/LIVCOR%'` | LivCor migrated from RealPage to Yardi end of Jun 2025; data flow stopped | All pages except when explicitly selected |
| Post-Jun-2025 hide | Hide from investor dropdown for periods after Jun 2025 | Revenue dropped ~$52M → $30M when LivCor data stopped | Property Dashboard investor filter |

### 17.2 Occupancy Threshold
| Rule | Logic | Reason |
|------|-------|--------|
| Exclude zero occupancy | `percentage_occupacy > 0` | New/under-development properties have 0% — skews averages |
| Exclude Retail units | Omit `type` containing 'Retail' from unit counts | Retail units not part of residential occupancy |

### 17.3 Delinquency Outlier Filter
| Rule | Logic | Reason |
|------|-------|--------|
| Range filter | `delinquency >= 0 AND delinquency <= 1` | Extreme negative outliers exist in raw data |

### 17.4 Manual Property Overrides
| Property # | Property Name | Units | Reason |
|-----------|--------------|-------|--------|
| 139 | Coronado on Briarwood | 384 | Acquired Nov 2025; no trend data yet |
| 810 | Terra Apartments | 291 | total_units NULL in actuals |
| 804 | WCW Olympus Bozeman | 216 | Name mismatch in import |

### 17.5 Recapitalized Property Code Mapping
| Old Code | New Code | Property |
|----------|----------|----------|
| 348 | 328 | Olympus Fenwick |
| 369 | 351 | Ocio Plaza Del Rio |
| 345 | 329 | Olympus Carrington |
| 140 | 131 | Sundance Creek |
| 143 | 142 | Olympus Falcon Landing |

### 17.6 Row-Level Security (RLS)
| Pattern | Logic |
|---------|-------|
| Property number filter | `property_number IN (allowed_numbers)` |
| Community code pattern | `TRIM(community) ILIKE '{property_number}-%'` |
| Property name filter | `property_name IN (allowed_names)` |
| No access | `1=0` (returns empty) |
| Full access | No filter applied (allowed_numbers = None) |

---

## 18. Property Code Reference

### 18.1 Key Identifiers Across Systems

| System | Identifier Field | Format | Example | Notes |
|--------|-----------------|--------|---------|-------|
| OlympusLeaseTrendAnalysis | `property_number` | Integer | `324` | Odyssey Lake |
| OlympusLeaseKpisTrendMonthly | `property_number` | Integer | `324` | Same as trend |
| IncomeStatementActual | `property_code` | String | `"324"` | String version of property_number |
| BudgetLineItem | `property_code` | String | `"324"` | Same |
| FinanceDrillThrough | `community` | String | `"324 - Odyssey Lake"` | Pattern: `{property_number} - {property_name}` |
| total_unit_occupancy_drill_through | `property_name` | String | `"Odyssey Lake"` | No property number in some views |
| unit_lease_detail / unit_service_request_history / unit_amenity_details | `site_id_property_unit_number` | String | `"3184421-324-1-8103"` | Pattern: `{site_id}-{property_number}-{unit}`. Replaces deprecated `unit_level_drill_through` (split 2026-04-20 to avoid cross-product row explosion). |
| fact_lease_expiration_renewal | `site_id_property_unit_number` | String | Same | Same pattern |
| Report files | OnesiteID | String | `"3184421"` | Filename: `{OnesiteID}_{PropertyName}_Report.xls` |
| Portfolio Excel | Col A (Property Number) | Varies | N/A | Asset Name (Col B) is join key to Loan List |

### 18.2 Refresh Frequency Summary

| Data Source | Refresh | Method |
|-------------|---------|--------|
| `olympus_lease_trend_analysis` | Daily | External ETL → DB table |
| `olympus_lease_kpis_trend_monthly` | Monthly (month-end) | External ETL → DB table |
| `web_ai.*_drill_through` (all MVs) | Daily / Real-time | Materialized view refresh |
| `analytics.fact_lease*` | Daily | External ETL |
| `analytics.fact_unit_renewel_offer_analysis_snapshot` | Daily/Weekly | ROAR snapshot insert |
| `income_statement_actual` | Daily | `manage.py import_income_statement <csv>` |
| `income_statement_summary` | Monthly/Quarterly | `manage.py import_income_statement_summary <csv>` |
| `budget_line_item` | Quarterly | `manage.py import_budget <csv> --year 2026` |
| Portfolio Excel | Manual | User places file in project root |
| Report files (Z: drive) | Daily | Automated report grabber (.xlsm) |
| Corporate Card CSV | Manual | User places file in project root |
| Critical Incidents Excel | Auto-import | File watcher checks `.last_import_stamp` |
| Balance Sheet CSV | Monthly | Manual CSV drop to Z: drive |

---

*End of Page-Level Data Mapping Document*
