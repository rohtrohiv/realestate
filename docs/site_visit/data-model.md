# Data Model

All tables live in the `web_ai` PostgreSQL schema. Owner is `web_ai_schema_admins`.

## Relationship overview

```
                                  ┌───────────────────────────┐
                                  │   web_ai.site_visit       │  ◄── one row per Outlook event (or manual form)
                                  │                           │
                                  │   outlook_event_id UNIQUE │
                                  └─────────────┬─────────────┘
                                                │  1
                                                │
                                                ▼  N
                                  ┌───────────────────────────┐
                                  │   web_ai.site_visit_day   │  ◄── one row per (RM, property, date)
                                  │                           │      derived; rebuilt on each sync
                                  │   UNIQUE(rm, prop, date)  │
                                  └───────────────────────────┘

 Standalone tables (admin / triage):
   web_ai.site_visit_red_list      + audit
   web_ai.site_visit_alias         + audit
   web_ai.site_visit_cadence_rule  + audit
   web_ai.site_visit_unmatched
   web_ai.site_visit_sync_state
```

## site_visit (the core fact)

One row per Outlook calendar event or manual-form entry. The dashboard reads this for the calendar + drill-down + days-visited stats.

```
id                       BIGINT PK
property_number          INT NOT NULL          -- SOT property_code
property_name            VARCHAR(255)          -- canonical SOT name at write time
visit_date               TIMESTAMPTZ NOT NULL  -- start of the calendar event
visit_end_date           TIMESTAMPTZ NULL      -- end (only set for multi-day)
is_all_day               BOOL DEFAULT FALSE    -- Outlook all-day flag
visit_type               VARCHAR(30) DEFAULT 'Routine'
notes                    TEXT
regional_manager         VARCHAR(255)          -- display name (NOT canonical — see _lookup_display_name)
regional_manager_email   VARCHAR(255)          -- the mailbox the event came from
outlook_event_id         VARCHAR(512) UNIQUE   -- Microsoft Graph event ID
                                                 — for multi-property events, suffixed `::p<code>`
source                   VARCHAR(20)           -- 'outlook_pull' | 'manual_form'
last_synced_at           TIMESTAMPTZ
deleted_in_outlook       BOOL DEFAULT FALSE    -- tombstone flag (event removed from calendar)
created_at               TIMESTAMPTZ
created_by_id            BIGINT NULL FK auth_user

INDEX (regional_manager_email, visit_date)
```

**Notes:**
- `outlook_event_id` is UNIQUE because the puller upserts on it. NULL is allowed (manual rows that failed to push to Outlook).
- For **multi-property events**: one Outlook event becomes N rows, each with `outlook_event_id = '<base_id>::p<property_code>'`. The base ID is never stored alone in that case.
- `deleted_in_outlook=TRUE` rows are filtered out by the page UI but kept in the DB for audit.

## site_visit_day (derived per-day fact)

Rebuilt by the puller on every event ingest. Powers cadence counters and the "Days in Field" stat. Cascade-deletes when its parent `site_visit` is deleted.

```
id                       BIGINT PK
visit_id                 BIGINT FK site_visit ON DELETE CASCADE
regional_manager_email   VARCHAR(255)
property_code            INT
visit_date_only          DATE

UNIQUE (regional_manager_email, property_code, visit_date_only)
INDEX (property_code, visit_date_only)
INDEX (regional_manager_email, visit_date_only)
```

A 3-day Outlook event creates 3 rows; same email visiting same property twice in one day creates only 1 row (UNIQUE deduplicates).

## site_visit_red_list + audit

Wade's "Red Property List" — properties on elevated cadence. Effective-dated for historical compliance reconstruction.

```
site_visit_red_list:
  id, property_code, effective_from, effective_to (null = active),
  added_by, source_note, created_at

site_visit_red_list_audit:
  id, red_list_id, action ('add'|'expire'|'update'), changed_by,
  changed_at, before_json, after_json
```

Cadence engine queries this with `is_red_property(code, on_date)`.

## site_visit_alias + audit

Maps free-text subject fragments to property codes. Populated when an admin clicks "Resolve" on an unmatched event.

```
site_visit_alias:
  id, alias_text VARCHAR(255) UNIQUE,  -- normalized (lowercased, trimmed)
  property_code, created_by, created_at

site_visit_alias_audit: (same shape as red_list_audit)
```

Matcher consults this between strict-code and fuzzy-name. In-process cache (TTL 5 min) is invalidated on insert.

## site_visit_cadence_rule + audit

The 2026 Travel & Site Visit Expectations matrix — editable from the in-page admin tab.

```
site_visit_cadence_rule:
  id, role VARCHAR(50)  -- 'President' | 'SVP' | 'RVP' | 'RM' | 'BM'
  status VARCHAR(20)    -- 'standard' | 'red'
  expectation VARCHAR(100)
  period_days INT NOT NULL
  expected_count INT NULL          -- count-based rule
  portfolio_pct NUMERIC(5,2) NULL  -- portfolio-pct rule (President only)
  notes TEXT
  updated_by, updated_at
  UNIQUE (role, status)
  CHECK (exactly one of expected_count/portfolio_pct is NOT NULL)
```

Seeded rows (after migration 0049):

| role | status | expectation | period_days | expected_count | portfolio_pct |
|---|---|---|---|---|---|
| President | standard | 50% of Portfolio | 365 | NULL | 50.00 |
| President | red | 2x Annually | 365 | 2 | NULL |
| SVP | standard | 1x Annually | 365 | 1 | NULL |
| SVP | red | 4x Annually | 365 | 4 | NULL |
| RVP | standard | 1x Annually | 365 | 1 | NULL |
| RVP | red | 4x Annually | 365 | 4 | NULL |
| RM | standard | Bi-Weekly | 14 | 1 | NULL |
| RM | red | Weekly | 7 | 1 | NULL (notes: "Onsite minimum 3-4 days/week with 1-2 admin days") |

## site_visit_unmatched

Calendar events whose subject couldn't be auto-matched to a property. Surfaces in the admin Unmatched Events tab.

```
id, outlook_event_id UNIQUE, regional_manager_email,
raw_subject, start_dt, end_dt, last_seen_at
```

Resolving an unmatched row creates an alias + a `site_visit` row + day rows + deletes the unmatched row.

## site_visit_sync_state

One row per mailbox the puller scans. Powers the Sync Status admin tab.

```
regional_manager_email   VARCHAR(255) PK
last_sync_at             TIMESTAMPTZ
events_ingested          INT (cumulative)
last_error               TEXT NULL
```

Updated on every sync run (success → clears last_error, failure → records error, no tombstone).

## Existing data quirks (real-world)

- **OllyEmployee duplicate-email rows.** Several real RMs share an email row with terminated employees (Tracey Lohman has 6 rows, 5 terminated). `_lookup_display_name` filters by `employment_status='Active'` first.
- **OllyEmployee gaps.** Some current RMs aren't in OllyEmployee at all (Nicole Harris, Aiza Kelley, Kathy Ball). `_find_email_by_full_name` falls back to deriving `firstname.lastname@olympusproperty.com` from the SOT name.
- **65 pre-existing rows** from the one-shot 3/24 pull — all carry `outlook_event_id`, all `created_by IS NULL`. They're indistinguishable from puller-created rows after Phase 2 (same `source='outlook_pull'`).
- **Property #160 (Everett at Ally Village)** — sold 2025-12-12, has historical visits but `is_current_flag='N'`. Excluded from active matrix queries.

## Schema migrations

| File | What |
|---|---|
| `0019_site_visit.py` | Initial `SiteVisit` model + `web_ai.site_visit` table (Phase 1) |
| `0048_site_visit_phase2.py` | + 5 fields on SiteVisit, + 8 sibling tables, + cadence rule seed, CHECK constraint |
| `0049_split_svp_rvp_cadence.py` | Splits combined `SVP_RVP` rule into separate `SVP` + `RVP` rules |

Migrations require `SET ROLE web_ai_schema_admins` because the `site_visit` table is owned by the schema-admin role (transferred from `rohit_kumar` on 2026-05-06).
