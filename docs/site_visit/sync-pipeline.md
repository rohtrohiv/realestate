# Sync Pipeline

The Outlook → DB pipeline. Runs every 15 minutes via `Z:\app\scheduler` and ingests RM/VP calendar events into `web_ai.site_visit`.

## Entry points

| File | Role |
|---|---|
| `Z:\app\scheduler\runners\sync_site_visits.py` | Tiny runner the scheduler invokes |
| `dashboard/management/commands/sync_site_visits.py` | The actual command class |
| `dashboard/site_visit_matcher.py` | Subject → property_code resolver |

Scheduler entry in `Z:\app\scheduler\tasks.json`:

```json
{
  "name": "Site Visit - Outlook Calendar Sync",
  "script": "Z:\\app\\scheduler\\runners\\sync_site_visits.py",
  "schedule": "every 15m 00:00-23:59",
  "enabled": false,
  "timeout": 1800
}
```

`enabled` is false by default until launch (so you can populate manually first via `python manage.py sync_site_visits`).

## Mailbox roster

`Command._get_sync_emails()` builds the mailbox list each run:

1. Distinct `regional_area_manager` and `regional_vp_sr_vp` names from `vw_property_source_of_truth WHERE is_current_flag='Y'`.
2. Each name → email via `OllyEmployee` (preferring Active status), falling back to derived `firstname.lastname@olympusproperty.com`.
3. **Excluded** (per Theresa, 2026-05-07): President (Lisa Clark) + all BMs.

Only ~20 mailboxes scanned in steady state.

## Per-mailbox flow

For each email, the command does:

```
calendar_view = list_user_events(email, days=90)   # Graph API, ±90 days
                                                    # Full pagination via @odata.nextLink
                                                    # Exponential backoff on 429

seen_event_ids = set()
for event in calendar_view:
    seen_event_ids.add(event.id)
    upsert_event(email, event)  # see below

if pagination_succeeded:
    tombstone_unseen_in_window(email, seen_event_ids)
```

### upsert_event subject filtering

```python
subject = event.subject.lower()
if 'site visit' not in subject:        # silent skip — not a visit
    return 'skipped'

if matches_NOT_A_VISIT_PATTERN(subject):  # REMINDER:, Weekly Site Visit Plan, recap, etc.
    return 'skipped'

property_code, name, debug = match_property(subject)
if property_code:
    upsert_site_visit(...)              # single match
    rebuild_days(...)
    return 'matched'

multi = match_multi_properties(subject, mailbox_email)
if len(multi) >= 2:
    for code, name, _ in multi:
        synth_id = f"{event.id}::p{code}"  # synthesized per-property event_id
        upsert_site_visit(synth_id, ...)
        rebuild_days(...)
    return 'matched'

upsert_unmatched(...)
return 'unmatched'
```

## Subject parser (`site_visit_matcher.py`)

RM subject formatting in production:

| Format | Example | Resolution path |
|---|---|---|
| Code first | `Site Visit - 138` | strict regex `\b(\d{2,4})\b` → SOT lookup |
| Name after | `Site Visit - Carrington` | strip prefix → fuzzy match |
| Name BEFORE (most common) | `Tessera Site Visit` | strip "Site Visit" → fuzzy + substring |
| Trailing space | `Ocio Site visit ` | normalize |
| RM name first | `Andrew Kim/Seattle Site Visits` | substring against SOT |
| Multi-property | `Montair, Stonepointe and 207 Site Visits` | `match_multi_properties` |

### Resolution order

```
match_property(subject):
  1. Strict code regex   →  SOT property_code lookup
  2. Stored alias        →  web_ai.site_visit_alias (normalized payload)
  3. Fuzzy match         →  difflib.get_close_matches(SOT names, cutoff=0.80)
  4. Substring match     →  payload IN community_name (longest-name wins)
  5. Return None         →  caller logs to site_visit_unmatched
```

### Caching

SOT and alias maps are cached in-process for 5 min. `invalidate_caches()` is called on every alias create.

## NOT-a-visit patterns (false-positive filter)

Subjects that mention "site visit" but aren't actual visits — admin reminders, planning rituals, recaps. Compiled at module level:

```python
_NOT_A_VISIT_PATTERNS = [
    r"^\s*(reminder|fyi|note)[\s:]+",
    r"weekly\s+site\s+visit\s+plan",
    r"site\s+visit\s+(plan|recap|debrief|review|report|summary|notes?)\b",
    r"site\s+visit\s+(prep|preparation|template|form|checklist)\b",
    r"\bsubmit\s+.*site\s+visit",
]
```

If any matches, the event is silently skipped. Adding patterns: edit `_NOT_A_VISIT_PATTERNS` in `sync_site_visits.py` and bulk-delete from `site_visit_unmatched` if pre-existing rows already leaked through.

## Multi-property matcher

Triggered when single-property match fails AND the subject has separators (`,`, `&`, `+`, `/`, `and`).

```python
match_multi_properties(subject, rm_email):
  1. Strip "Site Visit(s)" + tail "with X" / "by Y" clauses
  2. Split on , & + / and
  3. For each fragment:
       a. Strict code if numeric
       b. Match against RM's portfolio first (narrower, higher confidence)
       c. Fall back to all SOT (broader)
  4. Return [(code, name, debug), ...] only if ≥2 distinct matches
```

The RM portfolio narrows candidates dramatically — RMs only visit properties they own, so matching "Montair" against Lindsay's 12 properties is much more reliable than against all 184.

## Tombstone safety rules

The single highest-risk part of the pipeline. Wrong tombstones mark live events as deleted.

### Rules

1. **Track pagination success.** `seen_event_ids` only used after the *complete* Graph pagination loop returns without error. If any page fetch raises, abort tombstone for that RM.
2. **Tombstone only within the window.** A 90-day pull tombstones only rows whose `visit_date` falls in `[now-90d, now+90d]`. Older history is never touched.
3. **Tombstone only `source='outlook_pull'` rows.** Manual-form rows are owned by the create API.
4. **Multi-property synth IDs.** `seen_event_ids` includes the synth IDs (e.g. `<base>::p138`) returned from `_upsert_event`, so tombstoning doesn't kill multi-rows.
5. **Same-transaction `site_visit_day` cleanup.** When a row is tombstoned, its day-children are deleted in the same transaction so cadence counts stay consistent.

### Recovery

Tombstoned rows are *soft* — `deleted_in_outlook=TRUE` keeps the row in the DB. If the RM re-creates the event, the next sync sees the same `outlook_event_id`, upserts, and resets `deleted_in_outlook=FALSE`.

## Throttling / backoff

Microsoft Graph imposes per-app and per-mailbox limits (~10K req/10min per app). At 20 mailboxes × 1 call per 15 min, we're well under quota. The first backfill could hit per-mailbox throttle on a heavy calendar — handled by:

```python
for attempt in range(3):
    try: return list_user_events(email, days)
    except 429: sleep(min(retry_after, 30)); backoff *= 2
```

Persistent 429 → log to `site_visit_sync_state.last_error`, skip the RM, do NOT tombstone.

## Manual-create / puller dedup

`site_visit_create_api` (the manual form) creates an Outlook event via Graph and persists the returned event ID to `outlook_event_id`. The UNIQUE constraint then makes the puller's upsert a no-op when it later sees the same event.

If Graph create fails (4xx/5xx), the API now **returns 502 and deletes the visit row** rather than persisting a NULL-id row that the puller could later duplicate.

## Manual run (local debugging)

```
# Dry run, all mailboxes
python manage.py sync_site_visits --days 90 --dry-run

# Single mailbox
python manage.py sync_site_visits --rm-email michael.rogers@olympusproperty.com --days 90

# Real, all mailboxes (writes DB)
python manage.py sync_site_visits --days 90
```

Dry run prints `would_ingest` / `would_unmatched` counts per mailbox. Real run writes rows + updates `site_visit_sync_state`.
