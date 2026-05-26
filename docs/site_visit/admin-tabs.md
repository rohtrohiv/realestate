# Admin Tabs

Four admin tabs surface inside `/site-visit/`. Per Theresa (2026-05-07), anyone with page access can edit them — no separate `site_visit_admins` group. The page-level access policy in `GroupAccessPolicy` is the only gate.

| Tab | Endpoint | Writes |
|---|---|---|
| Cadence Rules | `/api/site-visit/cadence-rules/` | `site_visit_cadence_rule` + audit |
| Red List | `/api/site-visit/red-list/` | `site_visit_red_list` + audit |
| Unmatched Events | `/api/site-visit/unmatched/` + `/<id>/alias/` | `site_visit_alias` + `site_visit_unmatched` (delete) + `site_visit` |
| Sync Status | `/api/site-visit/sync-status/` | read-only |

## Cadence Rules tab

Editable grid of the 8 cadence rules (4 roles × 2 statuses). Click in any field, change the value, click **Save**. Changes are immediate — the matrix recomputes on its next reload.

Save flow:
1. POST `/api/site-visit/cadence-rules/` with `{role, status, expectation, period_days, expected_count|portfolio_pct, notes}`.
2. CHECK constraint enforces exactly-one-of-(`expected_count`, `portfolio_pct`).
3. Audit row written to `site_visit_cadence_audit` with before/after JSON.

**Common operations:**
- Tightening RM cadence from bi-weekly to weekly: change `RM/standard` `period_days` from 14 → 7.
- Doubling annual SVP cadence: change `SVP/standard` `expected_count` from 1 → 2.
- Disabling a role temporarily: set `expected_count` to a very high number (no rule deletion supported via UI).

## Red List tab

Add a property:
1. Type property number, optionally pick effective-from date and a note.
2. Click **Add** → POST `/api/site-visit/red-list/` `{action: 'add', property_code, effective_from, source_note}`.
3. Audit row recorded.

Expire a property:
1. Click **Expire** in the row.
2. POST `/api/site-visit/red-list/` `{action: 'expire', id}`.
3. `effective_to` is set to today; row stays for history.

The matrix re-evaluates Red status on next reload. Per-property red-list status is checked at end-of-window when computing each month's dot.

## Unmatched Events tab

Lists events whose subject couldn't auto-match. Each row shows event date, RM email, raw subject. Type the property # in the input, click **Resolve** → server:
1. Normalizes the subject ("Site Visit - " stripped, lowercased, trimmed) → `alias_text`.
2. Inserts (or updates) `site_visit_alias` mapping `alias_text` → `property_code`.
3. Re-runs matcher to confirm.
4. Upserts `site_visit` row using the unmatched row's existing `outlook_event_id`.
5. Rebuilds `site_visit_day` rows.
6. Deletes the `site_visit_unmatched` row.

**Future syncs** auto-resolve subjects matching the same normalized text via the alias map.

Sortable columns: Event Date, RM, Subject. Default sort: Event Date desc.

## Sync Status tab

Read-only per-mailbox status. One row per mailbox the puller has scanned:
- **Last Sync** — timestamp of the most recent scan
- **Events Ingested** — cumulative count across all runs
- **Last Error** — non-null when the most recent scan failed (Graph 4xx/5xx, throttle, etc.)

Use this to spot:
- Mailboxes with no recent sync (puller stopped / mailbox vanished from SOT)
- Recurring errors (permission revoked, mailbox license issue)
- Total ingestion volume per RM

## Permissions today

```python
def _is_site_visit_admin(request) -> bool:
    return bool(request.user and request.user.is_authenticated)
```

Set in `dashboard/views.py`. Anyone authenticated and with page access (granted by `GroupAccessPolicy` for `/site-visit/`) can edit. To lock down further:
1. Restore the group check (revert to `_get_user_group_slugs(request) & {'site_visit_admins'}`).
2. Have Quinton create the AD group.
3. Add the group to `AZURE_GROUP_UUID_MAP` in settings.py.
4. Add a `GroupAccessPolicy` row.

## Audit log queries

```sql
-- Recent cadence rule changes
SELECT changed_at, changed_by, before_json, after_json
  FROM web_ai.site_visit_cadence_audit
 ORDER BY changed_at DESC LIMIT 20;

-- Red List timeline for a property
SELECT changed_at, action, changed_by, after_json
  FROM web_ai.site_visit_red_list_audit a
  JOIN web_ai.site_visit_red_list r ON a.red_list_id = r.id
 WHERE r.property_code = 138
 ORDER BY a.changed_at DESC;

-- All aliases ever created
SELECT changed_at, changed_by, after_json->>'alias_text' AS alias,
       after_json->>'property_code' AS property
  FROM web_ai.site_visit_alias_audit
 WHERE action = 'create'
 ORDER BY changed_at DESC;
```
