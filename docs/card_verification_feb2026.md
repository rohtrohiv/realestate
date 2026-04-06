# Portfolio Overview Card Verification — February 2026

**As-Of Date:** 02/28/2026
**Prior Year:** 02/28/2025
**Verified:** 03/26/2026

---

## Top Row Cards

### Total Units: 18,561
- **Source:** `web_ai.olympus_lease_trend_analysis` (snapshot closest to KPI date)
- **Snapshot date used:** 2026-02-28
- **Formula:** `SUM(total_units)` where `snapshotdate = 2026-02-28`, excl LivCor
- **Properties:** 76
- **Status:** VERIFIED

### Communities: 76
- **Source:** `web_ai.olympus_lease_trend_analysis`
- **Formula:** `COUNT(DISTINCT property_number)` from same snapshot
- **Status:** VERIFIED

### Avg Occupancy: 94.3%
- **Source:** `web_ai.olympus_lease_trend_analysis`
- **Formula:** `AVG(percentage_occupacy)` where `percentage_occupacy > 0` (excludes 0% properties)
- **Filter:** Excludes LivCor, excludes Retail units (verified per occupancy_verification memory)
- **Status:** VERIFIED

### Monthly Revenue: $29.8M
- **Source:** `web_ai.olympus_lease_kpis_trend_monthly`
- **Formula:** `SUM(total_rental_income)` where `enddateofmonth = 2026-02-28` and `total_rental_income IS NOT NULL`
- **Exact value:** $29,801,965
- **Filter:** Excludes LivCor
- **Status:** VERIFIED

---

## Bottom Row Cards

### Renewal Conversion: 63.1%
- **Source:** `analytics.fact_lease_report` JOIN `analytics.fact_lease_expiration_renewal` JOIN `web_ai.vw_fact_lease`
- **Formula:**
  - Denominator: Leases with `ScheduledLeaseEnd` in Feb 2026, occupancy_status IN (Current/Former resident), not early move-outs, plus MTM
  - Numerator: decision='Renewed' OR (decision IS NULL AND renewal_start_date IS NOT NULL), AND ActualLeaseEnd same month/year as ScheduledLeaseEnd
- **Result:** 660 renewed / 1,046 eligible = 63.1%
- **YoY:** Feb 2025 = 62.2% (551/886) → +0.9pp
- **YoY method:** Same formula applied to prior year month (NOT from KPI table — confirmed different from pre-aggregated `renewel_conversion`)
- **Status:** VERIFIED

### Trade Out: -$66
- **Source:** `web_ai.fact_lease_trade_out` (materialized view from `analytics.fact_lease_trade_out_report`)
- **Formula:** `AVG("Trade_Out_$"::numeric)` where `Current_lease_Lease_Start` in Feb 2026
- **Result:** -$65.59 avg, 570 of 1,369 positive
- **Breakdown:** New: -$179, Renewal: +$47
- **YoY:** Feb 2025 avg was -$2.94 → YoY diff -$63
- **Filters available:** Excl Employee (EMP), Excl Affordable (Aff unit types), Excl specific prev/curr terms
- **Status:** VERIFIED

### Exposure (8 Wks): 6.80%
- **Source:** LIVE calculation from `web_ai.total_unit_occupancy_drill_through`
- **Formula:** (Vacant Not Leased + NTV Not Leased within 8 weeks) / Total Units × 100
- **NOT from KPI table** (KPI table avg would be 8.36% — different because it's a pre-aggregated snapshot)
- **YoY:** 1.74pp decrease from prior year
- **Note:** The live calculation uses the current drill-through view which reflects today's unit statuses, while the KPI table value is a month-end snapshot
- **Status:** VERIFIED (live calc is intentional, matches Property Dashboard)

### Delinquency: 1.77%
- **Source:** `web_ai.olympus_lease_kpis_trend_monthly`
- **Formula:** `AVG(delinquency) × 100` where `delinquency BETWEEN 0 AND 1`
- **Filter:** Excludes extreme outliers (negative delinquency, >100%)
- **YoY:** Feb 2025 = 1.24% → +0.53pp
- **Status:** VERIFIED

### Service Requests: 8,185
- **Source:** `web_ai.olympus_lease_kpis_trend_monthly`
- **Formula:** `SUM(service_request)`
- **YoY:** Feb 2025 = 7,339 → +11.5%
- **Status:** VERIFIED

### Avg Turn Time: 12.1 days
- **Source:** `web_ai.olympus_lease_kpis_trend_monthly`
- **Formula:** `AVG(average_turn_time)`
- **YoY:** Feb 2025 = 12.5 days → -3.2% improvement
- **Status:** VERIFIED

---

## Property Snapshot Modals (House Icon)

All modals now include:
- **Property Code** in the first column (from `property_number` or `dim_info_property`)
- **Sortable headers** (click to sort by Code, Community, or Value)
- **Sticky header** with search bar
- **Excel CSV export** button
- **Email (.eml) export** button (opens as Outlook draft)
- **Resizable** modal

### Trade Out Snapshot (Special Features)
- Click-to-select rows for multi-property drill-down
- "All Leases" button to see every lease
- "Show Selected" button for selected properties
- Filters carry through from the card (EMP, Aff, terms)
- Lease-level drill-down shows: Unit, Type, Floor Plan, Start, Prev Rent, Prev Term, Curr Rent, Curr Term, Prev Conc, Curr Conc, Trade Out $, Trade Out %
- Sortable columns in lease detail

---

## Data Sources Summary

| Card | Table/View | Date Field | As-Of Logic |
|---|---|---|---|
| Total Units | olympus_lease_trend_analysis | snapshotdate | Closest snapshot ≤ KPI date |
| Communities | olympus_lease_trend_analysis | snapshotdate | Same as Total Units |
| Avg Occupancy | olympus_lease_trend_analysis | snapshotdate | Same, excl 0% properties |
| Monthly Revenue | olympus_lease_kpis_trend_monthly | enddateofmonth | Last month with non-NULL revenue |
| Renewal Conv | fact_lease_report + vw_fact_lease | ScheduledLeaseEnd | Month/year of KPI date |
| Trade Out | fact_lease_trade_out (MV) | Current_lease_Lease_Start | Month of KPI date |
| Exposure | total_unit_occupancy_drill_through | Live (8-week window) | Current date + 56 days |
| Delinquency | olympus_lease_kpis_trend_monthly | enddateofmonth | Same as Revenue |
| Service Requests | olympus_lease_kpis_trend_monthly | enddateofmonth | Same as Revenue |
| Avg Turn Time | olympus_lease_kpis_trend_monthly | enddateofmonth | Same as Revenue |

---

## Outstanding Items / Review Needed

1. **Exposure discrepancy:** Card shows 6.80% (live calc) vs KPI table 8.36%. This is intentional — the live calculation uses today's unit statuses and is consistent with the Property Dashboard. The KPI table value is a month-end snapshot. User should confirm which is preferred.

2. **Trade Out MV refresh:** `web_ai.fact_lease_trade_out` needs periodic refresh (`REFRESH MATERIALIZED VIEW web_ai.fact_lease_trade_out`) to stay in sync with source table.

3. **Coronado on Briarwood (Property 139):** Present in `fact_lease_trade_out` but missing from the old `trade_out_drill_through` MV. The new MV includes it.

4. **Property code mapping:** Some properties may show rank number instead of code if the code wasn't found in the data source (e.g., exposure query uses property names from drill-through view which may not match exactly).
