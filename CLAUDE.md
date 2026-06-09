# Olympus Dashboard - Claude Code Instructions

## Project Overview

Django web application for Olympus Property's portfolio analytics dashboard.
- **Framework**: Django 5.x, PostgreSQL, WhiteNoise for static files
- **Auth**: Azure AD SSO via `django-auth-adfs` + Django ModelBackend for dev access
- **Frontend**: Server-rendered templates with Chart.js, custom CSS (no Bootstrap/Tailwind)
- **Design tokens**: DM Sans font, navy `#1C2C4A`, aqua `#59E6F6`, background `#FDFCFA`

## Git Workflow

### Branch structure
```
feature/ui-improvements    <- deployed to test & prod servers
  └── your-feature-branch  <- short-lived, branched off ui-improvements
```

### Creating a feature branch
```bash
git checkout feature/ui-improvements
git pull origin feature/ui-improvements
git checkout -b my-feature-name
```

### Before merging - rebase onto latest ui-improvements
```bash
git fetch origin
git rebase origin/feature/ui-improvements
# If conflicts: fix files, git add <files>, git rebase --continue
```

### Merge and push
```bash
git checkout feature/ui-improvements
git pull origin feature/ui-improvements
git merge my-feature-name
git push origin feature/ui-improvements
```

### Rules
- Never push directly to `feature/ui-improvements` - always use a feature branch
- Always rebase before merging
- Always pull ui-improvements before merging
- Check before pushing: `python manage.py makemigrations --check` and `python manage.py collectstatic --dry-run`

### Switching branches with unfinished work (WIP commit pattern)

When you need to leave the current feature branch temporarily and come back to it later — but your work isn't ready to commit cleanly — use a **WIP commit** instead of stash. Stash drops untracked files unless you remember `-u`, and new migrations / new modules are easy to lose that way.

```bash
# 1. Snapshot everything on the current branch (tracked + untracked)
git add -A
git commit -m "WIP: <slug> session <YYYY-MM-DD> (do not push)"

# 2. Switch wherever you need to work
git checkout <other-branch>
# ...do the other work, commit normally on that branch...

# 3. Come back when ready
git checkout <wip-branch>
# Your WIP commit is sitting at HEAD - keep working
```

When you're ready to finalize the branch (clean per-feature commits, push, deploy), un-commit the WIP without losing the changes:

```bash
git reset --soft HEAD~1   # un-commit, keep everything staged
git reset                  # un-stage so you can pick what goes in each commit
# now make proper per-feature commits
```

**Rules for WIP commits:**
- Subject line MUST start with `WIP:` so it's never mistaken for a real commit.
- Include the phrase `(do not push)` in the message.
- Never run `deploy.py` (test or prod) while a WIP commit is at HEAD.
- Never push a WIP commit upstream. If you must push to back it up, force-rename the message first.
- Don't stack multiple WIP commits — `git commit --amend -a` to update the existing one instead.

**When to use stash instead:** small, single-file, tracked-only edits you'll undo in <10 minutes. For anything multi-file, multi-day, or involving new files, prefer WIP commit.

## Project Structure

- `olympusproperty/settings.py` - Django settings, middleware stack, auth backends
- `dashboard/views.py` - All view functions (large file ~46k lines)
- `dashboard/middleware.py` - DatabaseHealthMiddleware, IdleTimeoutMiddleware, AccessControlMiddleware
- `dashboard/signals.py` - SSO login signal handlers, group name resolution at login
- `dashboard/models.py` - Django models
- `dashboard/urls.py` - URL routing
- `templates/` - Django templates (base.html, dashboard/, registration/)
- `static/` - Static assets (logos, JS libraries)

## Key Architecture

### Authentication
- Azure AD SSO is the primary login method (`django-auth-adfs`)
- Group names are resolved via Microsoft Graph API **once at login** (in `signals.py`), not per page load
- Session stores `sso_claims`, `sso_group_names`, `_sso_groups_resolved`
- Dev login: Ctrl+Alt+D on login page (uses Django ModelBackend)

### Middleware Stack (order matters)
1. SecurityMiddleware
2. WhiteNoiseMiddleware (static files)
3. **DatabaseHealthMiddleware** (catches DB errors, returns 503 page)
4. SessionMiddleware
5. CommonMiddleware
6. CsrfViewMiddleware
7. AuthenticationMiddleware
8. MessageMiddleware
9. XFrameOptionsMiddleware
10. IdleTimeoutMiddleware (session idle expiry)
11. AccessControlMiddleware (page-level access via GroupAccessPolicy)

### Access Control
- Groups: `spdeveloper` (full access), `spcorporate`, `spregionalmanager`, `spbusinessmanagers`
- Group UUIDs mapped in `AZURE_GROUP_UUID_MAP` in settings.py
- `AccessControlMiddleware` reads policy directly from DB each request
- `/health/` endpoint is exempt from auth (for load balancer monitoring)

### Database
- PostgreSQL with schemas: `public`, `web_ai`, `analytics`
- All DB config via environment variables (`.env` file)
- DB connectivity errors show a branded 503 page (`templates/503.html`)

## Common Tasks

### Running locally
```bash
python manage.py runserver
```

### Checking for issues before push
```bash
python manage.py makemigrations --check --dry-run
python manage.py collectstatic --dry-run
python -c "import py_compile; py_compile.compile('dashboard/views.py', doraise=True)"
```

### Resetting a superuser password
```bash
python manage.py shell -c "
from django.contrib.auth import get_user_model
User = get_user_model()
u = User.objects.get(username='admin')
u.set_password('new-password-here')
u.save()
"
```

## Conventions

- Commit messages follow: `area: short description` (e.g., `graph_api: resolve group names once at login`)
- Templates use inline styles matching CSS variables from `base.html` `:root` block
- Error pages (403, 503) must be self-contained - no DB dependencies, no `{% extends "base.html" %}`
- Views use `_apply_sso_context()` to populate SSO data in template context
- Guard `float()` / `int()` calls on DB query results against `None` values
