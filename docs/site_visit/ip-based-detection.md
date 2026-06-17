# IP-Based Site-Visit Detection (Entra sign-ins)

A **second, evidence-based** source for the Site Visit system, running **alongside**
the Outlook calendar puller. Where Outlook captures *intent* (a leader's
self-reported weekly plan), this captures *attendance*: when a leader signs into
M365 / Yardi from a property's known external IP, that is strong evidence they
were physically on-site that day.

Inferred visits land as `SiteVisit(source='ip_match')`. Nothing about the
existing `outlook_pull` / `manual_form` rows is touched — this is purely
additive and fully reversible (see Rollback below).

## 30-second overview

```
Entra ID sign-in logs (RM/RVP/SVP)        System Information Report CSV
        │                                          │
        ▼ daily                                    ▼ weekly
sync_entra_signins                          import_property_external_ips
        │                                          │
        ▼ upsert on signIn.id                      ▼ TRUNCATE+insert snapshot
web_ai.entra_signin_log                     web_ai.property_external_ip
        │                                          │
        └──────────────┬───────────────────────────┘
                        ▼ daily   (external_ip → exactly one property_code)
                sync_site_visits_from_ip
                        │ upsert on  ip:{email}:{code}:{date}
                        ▼
        web_ai.site_visit (source='ip_match')  ◄──► web_ai.site_visit_day
                        │
                        ▼
        existing /site-visit/ UI + cadence engine (unchanged)
```

## Tables

| Table | Keyed on | Loaded by |
|---|---|---|
| `web_ai.entra_signin_log` | `sign_in_id` (Graph `signIn.id` GUID) | `sync_entra_signins` (daily, incremental) |
| `web_ai.property_external_ip` | full-replace snapshot (no natural key) | `import_property_external_ips` (weekly) |

See `dashboard/models.py` (`EntraSignInLog`, `PropertyExternalIP`) and
migration `0064_entra_signin_property_external_ip` (creates both tables, alters
the `SiteVisit.source` choices, and issues the role GRANTs in one migration).
Shared helpers (roster, unambiguous IP map, ProcessRun tracking) live in
`dashboard/site_visit_ip.py`.

## Commands

### `import_property_external_ips [file] [--dry-run]`
Parses the weekly **System Information Report** CSV. Keys off the
**`External IP Address`** column (not the internal `IP Address` column), resolves
each `Site Name` → `property_code` via `site_visit_matcher.resolve_property`
(fuzzy, cutoff 0.80), and writes a full snapshot (TRUNCATE-then-insert). Unmatched
site names are logged for review. Default path:
`Z:\BI_Reports\System Information\System Information Report_Olympus.csv`
(confirm/override as the first argument).

### `sync_entra_signins [--email X] [--since YYYY-MM-DD] [--dry-run]`
Pulls Graph `auditLogs/signIns` for the current RM/RVP/SVP roster (same roster
shape as `sync_site_visits`, minus the President mailbox). Incremental per user:
the watermark is `max(signin_datetime)` already stored for that user; first run
backfills `--since` days (default 30 — the Graph sign-in retention ceiling).
Upserts on the Graph `signIn.id`.

> **Dependency (RESOLVED 2026-06-17):** requires the **`AuditLog.Read.All`**
> application permission with Entra **admin consent** on the app behind
> `AZURE_CLIENT_ID` ("Olympus Olly AI"). This was granted + admin-consented on
> 2026-06-17 and a live pull was verified, so the command writes normally. If the
> grant is ever revoked the pull returns HTTP 403.

### `sync_site_visits_from_ip [--dry-run]`
Builds the **unambiguous map** (`external_ip → property_code`, keeping only IPs
that resolve to exactly one property, minus the configured corp-HQ/VPN exclusion
list), joins successful interactive sign-ins to it, and upserts one
`SiteVisit(source='ip_match')` per (leader, property, business-day). Idempotent —
re-running upserts the same rows. Inferred visits are evidence of something that
actually happened, so they are **not** tombstoned (the 30-day Graph retention
must not retract real past visits); teardown is the bulk delete in Rollback.

**Strict match rule (per Theresa):** a sign-in counts only if its external IP
maps to exactly one property. Shared/NAT, corporate-HQ, VPN, and
mobile/residential IPs are excluded — no ambiguous attributions.

## Configuration

`SITE_VISIT_IP_EXCLUDE` (env var / setting) — corp-HQ / VPN egress IPs to drop
from the unambiguous map. Comma-separated string; defaults to empty. Read by
`dashboard/site_visit_ip.get_excluded_ips()`. Populate it with the
corporate-office and VPN public IPs so they are never attributed to a single
property (candidate seen in the report: `65.155.59.194`, a corp laptop at "207 East").

## Scheduling

`sync_site_visits` itself is **not** run from the `Z:\app\scheduler` host
anymore — that runner is disabled (the hardcoded OneDrive path doesn't resolve on
`CCPOLYRM01`). It now runs **web-triggered**: an hourly auto-trigger on
`/site-visit/` page load plus the admin "Sync Now" button
(`site_visit_run_sync_api`). The three new jobs must run on that **same project
host**, not the no-Django scheduler.

Wire-up is **deferred until** `AuditLog.Read.All` consent is granted and the
weekly CSV is dropping at a confirmed path (until then both data sources are
empty/403). When ready, register on the project host:

- **Daily:** `sync_entra_signins` → then `sync_site_visits_from_ip`.
- **Weekly:** `import_property_external_ips`.

Either follow the existing web-trigger pattern (background-thread `call_command`,
mirroring `site_visit_run_sync_api`) or, if the project becomes reachable from the
scheduler host, add tiny runners under `Z:\app\scheduler\runners\` and enable the
corresponding `tasks.json` entries.

## Rollback

Fully reversible:
- Stop the new jobs (don't register / disable the schedulers). Outlook sync is
  untouched and keeps running.
- Remove inferred data: `DELETE FROM web_ai.site_visit WHERE source='ip_match';`
  then rebuild / delete the corresponding `site_visit_day` rows.
- Full teardown: revert the feature commit and run the down-migrations (drops the
  two new tables and reverts the `SiteVisit.source` choice).
