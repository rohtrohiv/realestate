# Exposure (8 Weeks) — Point-in-Time Calculation

**Updated:** 03/28/2026

---

## Formula

```
Exposure % = Exposed Units / Total Units × 100

Exposed Units = Vacant + NTV + Expiring
Exposure Window = AsOfDate through AsOfDate + 56 days (8 weeks)
```

## Unit Classification (as of AsOfDate)

| Status | Definition | Counts as Exposed? |
|---|---|---|
| **Occupied** | `move_in_date <= AsOfDate` AND (`moved_out_date IS NULL` OR `moved_out_date > AsOfDate`) AND no notice given | No |
| **NTV** | Occupied (above) AND `notice_given_date IS NOT NULL` AND `notice_given_date <= AsOfDate` | Yes |
| **Expiring** | Occupied (above) AND `lease_end_date > AsOfDate` AND `lease_end_date <= ExposureEndDate` AND no notice given | Yes |
| **Vacant** | No active lease on AsOfDate (either no lease found, or `moved_out_date <= AsOfDate`) | Yes |

## Source Tables

| Table | Role |
|---|---|
| `analytics.dim_unit` | Full unit inventory (denominator). ~35,370 units across all properties. |
| `web_ai.vw_fact_lease` | Lease history. Each unit may have multiple leases. The query finds the most recent lease with `move_in_date <= AsOfDate` per unit. |

## SQL Logic

```sql
-- For each unit, find the most recent lease active as of the date
LEFT JOIN LATERAL (
    SELECT fl2.*
    FROM web_ai.vw_fact_lease fl2
    WHERE fl2.site_id_property_unit_number = d.site_id_property_unit_number
      AND fl2.occupancy_status IN ('Current resident', 'Former resident')
      AND fl2.move_in_date IS NOT NULL
      AND fl2.move_in_date <= AsOfDate
    ORDER BY fl2.move_in_date DESC, fl2.lease_start_date DESC
    LIMIT 1
) fl ON fl.moved_out_date IS NULL OR fl.moved_out_date > AsOfDate
```

The `ON` clause filters to only keep the lease if the resident hadn't moved out by AsOfDate.
If no lease matches → unit is Vacant.

## Historical vs Current Month

| Path | When | Source | Notes |
|---|---|---|---|
| **PIT (point-in-time)** | `as_of` is before the current month | `dim_unit + vw_fact_lease` | Full reconstruction from lease history |
| **Live** | Current month (no `as_of` or current month selected) | `web_ai.total_unit_occupancy_drill_through` | Live view with current unit statuses |

Both paths use the same definition:
- Exposed = Vacant + NTV + (NTV Not Leased for live, Expiring for PIT)
- The live view already categorizes units into types (Vacant Not Leased Ready/Not Ready, NTV Leased/Not Leased)

## Components Using This Calculation

| Component | Data Source | Notes |
|---|---|---|
| Exposure card value | PIT SQL (historical) / live calc (current) | Single portfolio-wide % |
| Exposure card unit count | Same | Shows exposed unit count |
| Rankings (Top/Bottom) | `property_snapshots_api` → PIT per-property | Shows vacant / NTV / expiring / total per card |
| Exposure snapshot modal | Same per-property rows | Community-level table |
| Exposure detail drill-through | `/api/exposure-pit/` | Unit-level: shows ONLY exposed units |

## API Endpoints

### `/api/exposure-pit/`
- **Params:** `as_of=YYYY-MM-DD`, `property_name=...` (optional)
- **Returns:** Unit-level exposed units with status, lease dates, notice dates, days until vacancy, rent
- **Also returns:** `totals` dict with total unit count per property for % calculation

## Validation Example: 1818 Church as of 12/31/2025

```
Window: 12/31/2025 through 02/25/2026

Vacant:   35 units (no active lease)
NTV:      12 units (notice given before 12/31)
Expiring:  0 units (no lease ends within window without notice)
─────────
Exposed:  47 units
Total:   142 units
Exposure: 33.1%
```

## Known Differences

- **PIT vs KPI table:** The KPI table stores a pre-aggregated `exposure` decimal per property per month.
  This value was calculated at month-end using the live drill-through at that time. The PIT
  reconstruction may differ slightly because lease data can be back-dated or updated after the
  snapshot was captured. Typical variance: 0-3 percentage points.

- **Expiring category:** The live view doesn't have an explicit "Expiring" type — it only shows
  Vacant and NTV. The PIT calculation adds this category to capture leases ending within the
  8-week window that don't yet have NTV status. This provides more forward-looking exposure detail.
