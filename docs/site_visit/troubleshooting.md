# Troubleshooting

Common problems with greppable error messages.

## Migration: "must be owner of table site_visit"

**Symptom:** `python manage.py migrate dashboard 0048_site_visit_phase2` fails with:
```
django.db.utils.ProgrammingError: must be owner of table site_visit
```

**Cause:** PostgreSQL ownership. The original `web_ai.site_visit` table was owned by `rohit_kumar` (whoever ran the 0019 migration). Your DB user (`olympus_ai`) is a member of `web_ai_schema_admins` but neither owns the table directly nor is a member of `rohit_kumar`.

**Fix (one-time):**
```sql
-- Run as postgres superuser OR as rohit_kumar
ALTER TABLE web_ai.site_visit OWNER TO web_ai_schema_admins;
```

This was done 2026-05-06. Future tables created by these migrations are already owned by `web_ai_schema_admins`, so they shouldn't hit this.

## Migration: 'role "olympus_developer" does not exist'

**Symptom:** Migration fails with `psycopg.errors.UndefinedObject: role "olympus_developer" does not exist`.

**Cause:** Stale role name in a GRANT statement. The actual end-user role on this DB is `developers` (plural).

**Fix:** Edit the migration's RunSQL block, change `TO olympus_developer` → `TO developers`. The 0048 migration was patched on 2026-05-06.

## RM shows up under wrong name on the calendar

**Symptom:** A visit shows "Billy Anderson" but the email column says `tracey.lohman@olympusproperty.com`. Tracey is a real person; Billy is not the RM.

**Cause:** `OllyEmployee` has duplicate-email rows. Several terminated employees share an email row with active ones (Tracey Lohman has 6 rows total — 5 terminated, 1 active). The legacy `_lookup_display_name()` picked the first match without filtering by status.

**Fix:** Already in code — `_lookup_display_name` now filters by `employment_status='Active'` first. To backfill existing rows:
```python
from django.db import connection
from dashboard.models import OllyEmployee
with connection.cursor() as c:
    c.execute("SELECT DISTINCT lower(regional_manager_email) FROM web_ai.site_visit WHERE source='outlook_pull'")
    emails = [r[0] for r in c.fetchall()]
for email in emails:
    qs = OllyEmployee.objects.filter(email__iexact=email)
    e = qs.filter(employment_status__iexact='Active').first() or qs.first()
    if e:
        name = f"{e.first_name} {e.last_name}".strip()
        with connection.cursor() as c:
            c.execute("UPDATE web_ai.site_visit SET regional_manager=%s WHERE source='outlook_pull' AND lower(regional_manager_email)=%s", [name, email])
```

## "All dots are red — did the puller run?"

**Diagnosis:**
1. Open Sync Status admin tab. Are there recent `last_sync_at` timestamps? If empty → puller has never run.
2. Check `Z:\app\scheduler\tasks.json` — is the `Site Visit - Outlook Calendar Sync` task `enabled: true`?
3. Run manually: `python manage.py sync_site_visits --days 90`. Watch for errors.
4. Check `web_ai.site_visit_sync_state.last_error` for any rows.

**If errors are 401/403:** Graph permissions issue. Verify `Calendars.Read` (application permission, admin-consented). Coordinate with Quinton.

**If errors are 429:** Throttling. The retry/backoff in `_fetch_calendar_view` should recover; rerun.

## "Why is property X showing as red when the RM visited yesterday?"

**Diagnosis:**
1. Check the unmatched tab — is yesterday's visit there? Then the matcher couldn't resolve the subject.
2. Click into the drill-down on the property. Is the RM's email correct? If not — `_lookup_display_name` issue (see above).
3. Verify `web_ai.site_visit_day` has the row: `SELECT * FROM web_ai.site_visit_day WHERE property_code = X AND visit_date_only = '2026-05-06'`. If missing, the puller didn't ingest it; check `site_visit` for the parent row.

**Common cause:** subject doesn't match the regex. RM wrote "Property X tour" or "X check-in" instead of "Site Visit - X". Either:
- Ask the RM to rename the entry, or
- Resolve it from the Unmatched tab (creates an alias for future events).

## "All RVP names are missing from the matrix"

**Cause:** `_classify_vp_tier` defaults to `RVP` only when `OllyEmployee.job_title` is set. If OllyEmployee has no row at all for the VP, the cadence engine still returns `RVP` via the default — so the row should populate.

**If it doesn't populate:** the VP's name in SOT (`regional_vp_sr_vp`) doesn't have at least 2 space-separated parts. Check the SOT row.

## Migration 0049 fails with "duplicate key value violates unique constraint"

**Symptom:** Re-running 0049 after a partial apply gives "duplicate key value (role, status)=(SVP, standard)".

**Cause:** Migration partially applied; `SVP`/`RVP` rows exist but Django hasn't recorded the migration as complete.

**Fix:** Run reverse-then-forward:
```
python manage.py migrate dashboard 0048_site_visit_phase2
python manage.py migrate dashboard 0049_split_svp_rvp_cadence
```

## "Multi-property events created multiple rows but I only see one"

**Verify:**
```sql
SELECT property_number, property_name, outlook_event_id
  FROM web_ai.site_visit
 WHERE outlook_event_id LIKE 'AAMk...::p%'
 ORDER BY visit_date DESC;
```

Multi-property rows have `::p<code>` suffix on `outlook_event_id`. If only one row exists, `match_multi_properties()` only resolved one fragment — the others fell through.

To debug:
```python
from dashboard.site_visit_matcher import match_multi_properties
match_multi_properties("Montair, Stonepointe and 207 Site Visits with LivCor", "lindsay.jacobs@olympusproperty.com")
```
Should return 2-3 tuples. If fewer, the unmatched fragments need an alias OR the SOT name doesn't have a close enough fuzzy match (cutoff 0.80 for SOT, 0.75 for RM portfolio).

## "Reminder events ('REMINDER: Submit Weekly Site Visit Plan') are showing up"

**Fix:** Already filtered. Patterns in `_NOT_A_VISIT_PATTERNS` (in `sync_site_visits.py`) skip these. If you see new ones leaking through, add a pattern there + bulk-clean:
```sql
DELETE FROM web_ai.site_visit_unmatched
 WHERE raw_subject ~* '^reminder|weekly site visit plan|...';
```

## "Calendar collapsed — how do I open it?"

It's a `<details>` block. Click the **Calendar View** header text. It expands inline.

## "President Portfolio Coverage card shows 0%"

Per Theresa 2026-05-07: Lisa Clark's mailbox is intentionally excluded from the puller. The card will read 0% / 0 of N until that decision is reversed.

To re-enable: edit `Command._get_sync_emails()` in `sync_site_visits.py`, replace the `out.discard(pres)` block with `if pres: out.add(pres)`.
