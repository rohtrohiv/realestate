# Site Visit Intelligence — Developer Docs

`/site-visit/` is the dashboard executives use to see whether their RMs / RVPs / SVPs are visiting properties on cadence. It's a read-model on top of Outlook calendars, plus a small admin surface for editing the rules and triaging events that fail to auto-match.

This `docs/site_visit/` folder is the source of truth for how the system works. Read these in order if you're new to it.

## Reading order

1. **[data-model.md](data-model.md)** — every table in `web_ai.site_visit*`, what it stores, and how it's keyed.
2. **[sync-pipeline.md](sync-pipeline.md)** — the recurring puller: which mailboxes get scanned, the subject parser, the multi-property matcher, the unmatched bucket, the tombstone-safety rules.
3. **[cadence-engine.md](cadence-engine.md)** — the rule shapes (count-based vs portfolio-pct), per-month evaluation, multi-month aggregation, and how role assignments resolve from SOT.
4. **[admin-tabs.md](admin-tabs.md)** — Cadence Rules / Red List / Unmatched Events / Sync Status: what each tab does, who can edit, what writes audit rows.
5. **[troubleshooting.md](troubleshooting.md)** — common problems and their fixes (with greppable error messages).
6. **[ip-based-detection.md](ip-based-detection.md)** — the second, evidence-based source: detecting visits from Entra sign-in IPs (`source='ip_match'`), running alongside the Outlook puller.

## 30-second overview

```
RM Outlook calendars
        │
        ▼  (every 15 min, Z:\app\scheduler\runners\sync_site_visits.py)
Microsoft Graph API  ──► dashboard/management/commands/sync_site_visits.py
        │
        ▼ subject filter, dedupe, multi-property split
dashboard/site_visit_matcher.py  (regex + alias map + fuzzy)
        │
        ▼  upsert
web_ai.site_visit  ◄──► web_ai.site_visit_day  (per-RM-per-property-per-day fact)
        │
        ▼
dashboard/site_visit_cadence.py  (per-month compliance dots)
        │
        ▼
GET /api/site-visit/compliance-matrix/  ──►  /site-visit/ Phase 3 UI
GET /api/site-visit/drilldown/         ──►  drill-down modal
```

## Key files (single source of truth)

| Concern | File |
|---|---|
| Models | `dashboard/models.py` (search for `class SiteVisit*`) |
| Schema migrations | `dashboard/migrations/0019_site_visit.py`, `0048_site_visit_phase2.py`, `0049_split_svp_rvp_cadence.py` |
| Outlook puller | `dashboard/management/commands/sync_site_visits.py` |
| Subject matcher | `dashboard/site_visit_matcher.py` |
| Cadence engine | `dashboard/site_visit_cadence.py` |
| API endpoints | `dashboard/views.py` (search `site_visit_*_api`) |
| URL routes | `dashboard/urls.py` (search `site-visit`) |
| Frontend | `templates/dashboard/site_visit.html` |
| Scheduler runner | `Z:\app\scheduler\runners\sync_site_visits.py` |
| Scheduler config | `Z:\app\scheduler\tasks.json` (search "Site Visit") |

## Audience

- **Wade Madden (President)** — primary consumer of the matrix; reviews cadence in quarterly meetings.
- **Lisa Clark (President, Apt Ops)** — same as Wade but with the President-level portfolio-coverage KPI on the header card.
- **Theresa Morgan** — primary admin (cadence rules, red list, unmatched triage). Has full access via `spdeveloper` group.
- **Regional Managers / RVPs / SVPs** — DO NOT have page access. The page exists *about* them, not *for* them. Page-level access policy in `GroupAccessPolicy` is locked down to executives + developers.

## Lineage

- **Phase 1** (2026-03-24, commit `00a34a9`): Initial PWA + manual create form + 65 seeded rows from a one-shot Outlook pull.
- **Phase 2** (2026-05-06, commit `a18551e`): Recurring puller, cadence engine, admin tabs, multi-property matcher, tombstone-safety rules.
- **Phase 3** (2026-05-07): Compliance Matrix as primary view, multi-month picker, drill-down modal with summary + gap list, calendar moved to a collapsible `<details>`.
