# Cadence Engine

The cadence engine answers: *"Has this property been visited often enough by the right people in this time window?"*

Source file: `dashboard/site_visit_cadence.py`.

## Two rule shapes

The `web_ai.site_visit_cadence_rule` table supports two distinct rule shapes, enforced by a DB CHECK constraint:

### 1. Count-based — "N visits per period_days for THIS property"

Used for RM, RVP, SVP, BM, and President-Red. Per-property, per-role.

| Rule | period_days | expected_count | meaning |
|---|---|---|---|
| RM standard | 14 | 1 | 1 visit every 14 days = bi-weekly |
| RM red | 7 | 1 | 1 visit every 7 days = weekly |
| RVP / SVP standard | 365 | 1 | 1 visit per year |
| RVP / SVP red | 365 | 4 | 4 visits per year |
| President red | 365 | 2 | 2 visits per year (only when property is red-listed) |

### 2. Portfolio-percent — "Visit ≥X% of all active properties"

Used **only** for President-Standard. Portfolio-level KPI shown on the page header card, NOT per-property.

| Rule | period_days | portfolio_pct | meaning |
|---|---|---|---|
| President standard | 365 | 50.00 | Visit at least 50% of active properties annually |

Computed by `compute_president_portfolio_coverage()`. Result shows up as the "President Portfolio Coverage" stat card.

## Role assignment (who's responsible for which property)

All role assignments come from `web_ai.vw_property_source_of_truth`:

| Role | SOT column | Notes |
|---|---|---|
| President | (constant) | Lisa Clark — hardcoded; resolved via `OllyEmployee.first_name='Lisa', last_name='Clark'` or env `SITE_VISIT_PRESIDENT_EMAIL` |
| SVP | `regional_vp_sr_vp` (when `OllyEmployee.job_title` contains "Senior VP" / "Sr VP" / "SVP") | Same column as RVP — split by job title at lookup time |
| RVP | `regional_vp_sr_vp` (default tier when title is "Regional VP" or unrecognized) | Defaults to RVP if title lookup fails |
| RM | `regional_area_manager` | |
| BM | `business_manager` (+ `bm_email_address`) | NOT pulled by sync per Theresa 2026-05-07 |

`_classify_vp_tier(name)` does the SVP-vs-RVP split. If `OllyEmployee.job_title` is missing for the person, defaults to `RVP` (the more common tier).

## Per-property compliance (legacy `compute_property_compliance`)

Called by the All Communities table (collapsed legacy view). Returns:

```python
{
  'red': bool,                       # red-listed today?
  'rm_status':  'green'|'yellow'|'red'|None,
  'rm_email': str|None,
  'rm_name': str|None,
  'rvp_status': ..., 'rvp_email': ..., 'rvp_name': ...,
  'svp_status': ..., 'svp_email': ..., 'svp_name': ...,
  'president_red_status': ...,       # only when red=True
  'rm_last_visit': date|None,
  ...
}
```

For each role, dot color is computed by `_compute_dot()` over the rule's full `period_days` window from today backward:

```
window_start = on_date - period_days
actual = COUNT(*) FROM site_visit_day WHERE rm_email matches AND date in [window_start, on_date]
        AND deleted_in_outlook = FALSE

if actual == 0:                                          → red
if actual >= expected and last_visit > period_days/2:    → yellow (drifting even though count met)
if actual >= expected:                                   → green
otherwise:                                               → yellow
```

## Phase 3: multi-month matrix

`compute_property_matrix_window(property_code, months, on_date)` is the Phase 3 entry point. Powers the Cadence Compliance Matrix on `/site-visit/`.

### Input
- `months`: list of `(year, month)` tuples (`[(2026, 5), (2026, 6)]`).
- `on_date`: today (default).

### Per-month evaluation
For each selected month independently:

```
win_start, win_end = first/last day of month
status_base = 'red' if property is red-listed at win_end else 'standard'
rule = get_count_rule(role, status_base)
actual    = visits in [win_start, today] within window
scheduled = visits in (today, win_end] within window  # future visits count!
combined  = actual + scheduled

month_status =
    'green'  if combined >= expected
    'yellow' if combined > 0 and combined*2 >= expected
    'red'    otherwise
```

### Aggregate (across selected months)

Per Theresa's "each month must independently pass" rule (decided 2026-05-07):

```
aggregate_status =
    'red'    if ANY month is red
    'yellow' if ANY month is yellow (and no red)
    'green'  only if ALL months are green
```

Returned shape:

```python
{
  'red_now': bool,
  'rm':  {'name': ..., 'email': ..., 'aggregate': 'green'|'yellow'|'red'|None,
          'by_month': {'2026-05': 'green', '2026-06': 'red'}},
  'rvp': { ... same shape ... },
  'svp': { ... same shape ... },  # only one of svp/rvp populated per property
}
```

## Drill-down detail (`compute_property_gaps`)

Called by `GET /api/site-visit/drilldown/`. Returns the data the modal renders:

```python
{
  'person': {'name', 'email', 'role'},
  'rule':   {'expectation', 'expected_count', 'period_days'},
  'counts': {'actual', 'scheduled', 'missing'},
  'last_visit': isoformat str | None,
  'days_ago': int | None,
  'missing_slots': ['No visits 5/15-5/28', 'Last visit: 5/3 (4 days ago)', ...],
  'status_word':  'ON TRACK' | 'DRIFTING' | 'BEHIND',
  'status_color': 'green' | 'yellow' | 'red',
  'visit_dates':  ['2026-05-03', ...],   # for the mini-calendar
  'month_label':  'May 2026',
}
```

`_missing_slots()` walks 14-day slots within the month for bi-weekly/weekly rules and flags any slot without a visit. Annual/quarterly rules just show "X visit(s) still needed before Y".

## Key constants / tunables

- **Yellow threshold**: combined ≥ half expected (`combined * 2 >= expected`).
- **President fallback**: env var `SITE_VISIT_PRESIDENT_EMAIL` if `OllyEmployee` lookup fails.
- **Default month**: `(today.year, today.month)` if `months` is empty.
- **VP-tier default**: `RVP` if `OllyEmployee.job_title` is null/unrecognized.

## Adding a new role

1. Add the role to `SiteVisitCadenceRule.ROLE_CHOICES` (in `models.py`).
2. Insert seed rules via a migration (one per status: `standard` and `red`).
3. Update `compute_property_matrix_window` to populate the new role's column.
4. Update the matrix UI template to render it.
5. Update SOT to expose the new role's name column (or add a name resolver).
