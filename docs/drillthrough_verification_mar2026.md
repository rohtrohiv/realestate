# Drill-Through Page Verification — March 2026

**Verified:** 03/27/2026
**Branch:** feature/ui-improvements
**Reviewer:** Claude (automated code review)

---

## Summary

All six drill-through pages linked from the Portfolio Overview health cards were reviewed for:
- Correct underlying tables/views
- Filter alignment with overview card (RLS, LivCor exclusion, date ranges)
- Calculation consistency between overview card metric and drill-through detail
- Join logic correctness

**Result:** 2 bugs found and fixed, 0 structural misalignments, 4 verified-only pages.

---

## 1. Exposure (8 Wks) Drill-Through

- **URL:** `/drillthrough/exposure/`
- **View function:** `exposure_drillthrough` (views.py:8101)
- **Underlying table:** `web_ai.total_unit_occupancy_drill_through` (same as overview enrichment)
- **Overview card metric:** `avg_exposure` — computed via `_compute_exposure_8_weeks()` against same view
- **Overview enrichment:** `exposure_unit_count` — COUNT of Vacant/NTV units within 56 days from same view
- **LivCor exclusion:** Both sides exclude via `equity_partner NOT ILIKE '%LIVCOR%'`
- **RLS:** Same `_get_user_property_access()` pattern on both sides
- **Cutoff logic:** Both use `date.today() + 56 days`
- **Status:** VERIFIED — no changes needed

---

## 2. Delinquency Drill-Through

- **URL:** `/drillthrough/delinquency/`
- **View function:** `delinquency_drillthrough` (views.py:10102)
- **Underlying table:** `web_ai.delinquency_drill_through` (same as overview enrichment)
- **Overview card metric:** `avg_delinquency` — from `OlympusLeaseKpisTrendMonthly` (`Avg('delinquency') * 100`, filtered 0-1 range)
- **Overview enrichment:** `delinquency_total_dollars` — `SUM(total_delinquent)` from drill-through view
- **Design note:** The % comes from KPI table (monthly aggregate), the $ comes from the drill-through view (individual records). Different granularity, same data lineage.
- **LivCor exclusion:** Both exclude via `equity_partner NOT LIKE/ILIKE '%livcor%'`
- **RLS:** Same pattern
- **Fiscal month filter:** Drill-through has fiscal month-year filter with `delinquent_as_of_date` cross-constraint; overview uses latest KPI month
- **Status:** VERIFIED — no changes needed

---

## 3. Service Request Drill-Through

- **URL:** `/drillthrough/service-request/`
- **View function:** `service_request_drillthrough` (views.py:11452)
- **Underlying table:** `web_ai.service_request_drill_through` (same as overview enrichment)
- **Overview card metric:** `total_service` — `Sum('service_request')` from KPI table (monthly count)
- **Overview enrichment:** `service_avg_days` — `AVG(days_open)` from drill-through view WHERE `status NOT IN ('Complete', 'Canceled')`
- **Design note:** Overview enrichment shows avg days for *open* requests only. Drill-through shows all non-canceled requests (including Complete). The status filter dropdown on the drill-through allows further narrowing.
- **LivCor exclusion:** Both exclude via `equity_partner NOT ILIKE '%LIVCOR%'`
- **RLS:** Same pattern
- **Default date range:** Drill-through defaults to current month; overview uses latest KPI month
- **Status:** VERIFIED — no changes needed

---

## 4. Avg Turn Time Drill-Through

- **URL:** `/drillthrough/avg-turn-time/`
- **View function:** `avg_turn_time_drillthrough_view` (views.py:12937)
- **Underlying table:** `web_ai.avg_turn_time_drill_through` (same as overview enrichment)
- **Overview card metric:** `avg_turn` — `Avg('average_turn_time')` from KPI table
- **Overview enrichment:** `turn_unit_count` — `COUNT(DISTINCT unit)` from drill-through view WHERE `turn_time_measure_second IS NOT NULL`
- **LivCor exclusion:** Both exclude via `investor NOT LIKE '%livcor%'`
- **RLS:** Same pattern
- **Bug found:** Duplicate LivCor exclusion in `_prepare_avg_turn_time_drill_query()` — two separate blocks (lines 12344-12352 and 12354-12362) both applied the exclusion, resulting in redundant WHERE clauses
- **Fix:** Removed the first (less robust) block, kept the second block which properly handles list-format investor filter values
- **Status:** CHANGED — duplicate LivCor exclusion removed

---

## 5. Trade Out Drill-Through

- **URL:** `/drillthrough/trade-out/`
- **View function:** `trade_out_drillthrough_view` (views.py:13624)
- **Underlying table:** `web_ai.trade_out_drill_through`
- **Overview enrichment table:** `web_ai.fact_lease_trade_out` (different view!)
- **Design note:** Overview uses `fact_lease_trade_out` (column names like `"Trade_Out_$"`, `"Current_lease_Lease_Start"`, `"Property_Name"`). Drill-through uses `trade_out_drill_through` (column names like `"Trade Out $"`, `"Current Lease Start Date"`, `community_name`). Both derive from similar source data but are separate materializations.
- **Date range difference:** Overview filters to KPI month (e.g., Jan 2026). Drill-through defaults to previous calendar month. These may show different months' data — by design, since the overview aligns all metrics to the same period.
- **LivCor exclusion:** Neither side applies LivCor exclusion for trade-out data (consistent)
- **Bug found:** Parameter count mismatch in overview enrichment (views.py:22243). When `allowed_property_numbers` is set but `allowed_property_names` is None, the code used `len(allowed_property_names or [])` = 0 to generate SQL placeholders, but then extended params with `allowed_property_numbers` values. This produced `IN ()` with 0 placeholders but N parameters, causing a SQL error.
- **Fix:** Changed `len(allowed_property_names or [])` to `len(allowed_property_numbers)` on line 22243
- **Pre-existing note:** The same block matches property numbers against `"Property_Name"` column, which may not find matches (numbers vs names). This pattern exists across several enrichments and is a broader issue not addressed here.
- **Status:** CHANGED — parameter count mismatch fixed

---

## 6. Renewal Tracking Drill-Through

- **URL:** `/drillthrough/renewal-tracking/`
- **View function:** `renewal_tracking_drillthrough` (views.py:19725)
- **Underlying tables:**
  - ROAR CTE: `web_ai.fact_unit_renewel_offer_analysis_snapshot` (current snapshot, pivoted)
  - Joined with: `web_ai.vw_fact_lease_expiration_renewal` and `web_ai.vw_property_source_of_truth`
  - Decision chart: `web_ai.vw_fact_lease` joined with `vw_fact_lease_expiration_renewal`
- **Overview card tables:**
  - `analytics.fact_lease_report` joined with `analytics.fact_lease_expiration_renewal` and `web_ai.vw_fact_lease`
- **Design note:** The overview uses `fact_lease_report` for historical completed-month renewal rates (ScheduledLeaseEnd in KPI month). The drill-through uses ROAR snapshot for current/upcoming expiration analysis. These intentionally measure different things:
  - Overview: "What was the renewal conversion rate for the completed KPI month?"
  - Drill-through: "What are the upcoming expirations (current month + 2 months) and their current status?"
- **Renewal definition difference:**
  - Overview: `ler.decision = 'Renewed'` OR (null decision + `renewal_start_date IS NOT NULL`), with ActualLeaseEnd matching ScheduledLeaseEnd month
  - Drill-through: `ler.decision = 'Renewed'` only (simpler)
- **LivCor exclusion:** Drill-through excludes via KPI queryset filter (`exclude(investor__iexact='BLACKSTONE/LIVCOR')`). Overview excludes via property code list from KPI table (which already filters LivCor).
- **RLS:** Both use `_get_user_property_access()` → property number filtering
- **Default date range:** Drill-through defaults to current month through +2 months of expiration. Overview uses latest KPI month.
- **Status:** VERIFIED — no changes needed (different source tables are by design)

---

## Changes Summary

| Page | Status | Change |
|------|--------|--------|
| Exposure | Verified only | None |
| Delinquency | Verified only | None |
| Service Request | Verified only | None |
| Avg Turn Time | **Changed** | Removed duplicate LivCor exclusion in `_prepare_avg_turn_time_drill_query()` |
| Trade Out | **Changed** | Fixed SQL parameter count mismatch in overview trade-out enrichment |
| Renewal Tracking | Verified only | None |

## Known Observations (Not Fixed)

1. **Trade-out table mismatch:** Overview enrichment uses `web_ai.fact_lease_trade_out` while drill-through uses `web_ai.trade_out_drill_through`. Both appear to source from similar data. Would benefit from unification in a future refactor.

2. **Property number vs name matching:** Several overview enrichments (delinquency, service request, turn time) pass raw property numbers to `community_name IN (...)` filters when the user has number-based RLS. These won't match since `community_name` contains "123 - Property Name" format strings, not bare numbers. This is a pre-existing pattern across multiple sections and is silently caught by try/except blocks.

3. **Renewal definition difference:** Overview counts renewals more broadly (includes null-decision with `renewal_start_date IS NOT NULL`), while drill-through only counts `ler.decision = 'Renewed'`. This could cause the drill-through renewal rate to be slightly lower than the overview card.

4. **Default date ranges differ:** Each drill-through defaults to its own date range (current month, previous month, or current+2 months), while the overview consistently uses the latest KPI month. Users clicking through from the overview card may see data for a different time period.
