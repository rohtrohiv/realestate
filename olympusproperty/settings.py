from pathlib import Path
import os
import json
from dotenv import load_dotenv

BASE_DIR = Path(__file__).resolve().parent.parent

# Load .env
load_dotenv(BASE_DIR / ".env", interpolate=False, override=True)

# ======================
# CORE SETTINGS
# ======================
SECRET_KEY = os.getenv("DJANGO_SECRET_KEY")
ANTHROPIC_API_KEY = os.getenv("ANTHROPIC_API_KEY", "")
# Single source of truth for the Claude model used by all AI features (Olly chat,
# voice greeting, image analysis, web-search assistant, incident-email summaries).
# Anthropic retires dated model versions on a schedule; keep this on a stable
# alias and change it here (or via the ANTHROPIC_MODEL env var) when migrating —
# never hardcode a model string in views.py again. The check_claude_model
# management command pings this model and alerts if it stops responding.
ANTHROPIC_MODEL = os.getenv("ANTHROPIC_MODEL", "claude-opus-4-8")
# DEV-only: when DEBUG and this is set, ALL Spend Smart emails redirect to this
# address (with a banner showing the real recipient) so a developer can test the
# full submit/approve/request-info loop from one inbox without emailing real
# employees. Ignored entirely when DEBUG is False.
DEV_EXPENSE_NOTIFY_OVERRIDE = os.getenv("DEV_EXPENSE_NOTIFY_OVERRIDE", "")
OPENAI_API_KEY = os.getenv("OPENAI_API_KEY", "")
AZURE_TENANT_ID = os.getenv("AZURE_TENANT_ID", "")
AZURE_CLIENT_ID = os.getenv("AZURE_CLIENT_ID", "")
AZURE_CLIENT_SECRET = os.getenv("AZURE_CLIENT_SECRET", "")
BOT_APP_ID = os.getenv("BOT_APP_ID", os.getenv("AZURE_CLIENT_ID", ""))
BOT_APP_SECRET = os.getenv("BOT_APP_SECRET", os.getenv("AZURE_CLIENT_SECRET", ""))
WORKFLOW_OWNER_EMAILS = os.getenv("WORKFLOW_OWNER_EMAILS", "theresa.morgan@olympusproperty.com")
PERPLEXITY_API_KEY = os.getenv("PERPLEXITY_API_KEY", "")
GOOGLE_MAPS_API_KEY = os.getenv("GOOGLE_MAPS_API_KEY", "")
GOOGLE_VISION_API_KEY = os.getenv("GOOGLE_VISION_API_KEY", "AIzaSyBimoWN5qsx4n8tTDX0pw_HR-pdTfKFPIc")
GSA_API_KEY = os.getenv("GSA_API_KEY", "n88UXdJ7TbDgF4ReumrFYXePnuL4bK6xeCdTC0WP")
HAPPYFOX_API_KEY = os.getenv("HAPPYFOX_API_KEY", "")
HAPPYFOX_AUTH_CODE = os.getenv("HAPPYFOX_AUTH_CODE", "")
HAPPYFOX_SUBDOMAIN = os.getenv("HAPPYFOX_SUBDOMAIN", "olympusproperty")

# SharePoint – Home Office Information
SHAREPOINT_SITE_HOST  = os.getenv("SHAREPOINT_SITE_HOST", "")
SHAREPOINT_SITE_PATH  = os.getenv("SHAREPOINT_SITE_PATH", "")
SHAREPOINT_LIBRARY    = os.getenv("SHAREPOINT_LIBRARY", "")
SHAREPOINT_FILE_PATH  = os.getenv("SHAREPOINT_FILE_PATH", "")

# SharePoint – Renewal Tracker monthly workbooks.
# Each property is its own SharePoint subsite under /MyProperties/<slug>/, so
# we resolve a different drive per property at request time.
#
# RENEWAL_WORKBOOK_SITE_HOST       host (e.g. "olympusproperty.sharepoint.com")
# RENEWAL_WORKBOOK_SITE_PATH_TEMPLATE  server-relative site path; supports {slug}
#                                  (e.g. "/MyProperties/{slug}")
# RENEWAL_WORKBOOK_LIBRARY         document-library name within each subsite
#                                  (blank = first library found, usually "Documents")
# RENEWAL_WORKBOOK_PATH_TEMPLATE   path WITHIN the library; supports {property},
#                                  {year}, {month}, {month_name}, {month_short}
# RENEWAL_WORKBOOK_SLUG_OVERRIDES  JSON dict for property-name → slug exceptions,
#                                  e.g. {"1818 Church": "1818"}
RENEWAL_WORKBOOK_SITE_HOST          = os.getenv("RENEWAL_WORKBOOK_SITE_HOST", "olympusproperty.sharepoint.com")
RENEWAL_WORKBOOK_SITE_PATH_TEMPLATE = os.getenv("RENEWAL_WORKBOOK_SITE_PATH_TEMPLATE", "/MyProperties/{slug}")
RENEWAL_WORKBOOK_LIBRARY            = os.getenv("RENEWAL_WORKBOOK_LIBRARY", "Reports")
RENEWAL_WORKBOOK_PATH_TEMPLATE      = os.getenv(
    "RENEWAL_WORKBOOK_PATH_TEMPLATE",
    # Path WITHIN the "Reports" document library on each property subsite:
    # /MyProperties/<Slug>/Reports/Renewals/<YYYY>/<MM>_<Property> <MonthName> <YYYY> Renewals.xlsx
    "Renewals/{year}/{month}_{property} {month_name} {year} Renewals.xlsx",
)
try:
    import json as _json_overrides
    RENEWAL_WORKBOOK_SLUG_OVERRIDES = _json_overrides.loads(
        os.getenv("RENEWAL_WORKBOOK_SLUG_OVERRIDES", "{}")
    )
except Exception:
    RENEWAL_WORKBOOK_SLUG_OVERRIDES = {}
# Add exceptions inline here too (survives env-var typos). Keys are the property
# name as it appears in the dashboard dropdown.
#
# Most properties resolve automatically: dashboard/views.py:_resolve_renewal_slug
# does an exact normalized-name match against the live /MyProperties subsite list
# (e.g. "The Enclave" -> enclave, "Olympus Falcon Landing" -> falconlanding).
# The entries below cover the ~20 properties whose subsite uses a shorthand /
# marketing slug that can't be derived from the dashboard name. Each was verified
# against the renewal files actually stored in that subsite (so a workbook is
# never created in the wrong property's site). Verified 2026-06-25.
_RENEWAL_VERIFIED_SLUGS = {
    "1818 Church": "1818",
    "Canopy at Citrus Park": "citruspark",
    "Capital Crest at Godley Station": "capitalcrest",
    "Mirador": "MiradorRiverCity",
    "Nova North Valley": "novanorth",
    "Olympus at Arroyo Verde": "arroyo",
    "Olympus Chandler at the Park": "chandleratthepark",
    "Olympus de Santa Fe": "olympussantafe",
    "Olympus Encantada - San Pedro": "olympusencantada",
    "Olympus Encantada - Santa Monica": "olympusencantada",
    "Primrose at Santa Rosa Beach": "primrose",
    "Stovall": "StovallRiverCity",
    "Tacara at Westover Hills": "Tacara",
    "The Guild North Hollywood": "northhollywood",
    "The Legends at White Oak": "legendsatwhiteoak",
    "The Lock at Flatirons": "flatirons",
    "The Tessera": "encoretessera",
    # ── Flagged: evidence-verified but worth a human sanity-check ──
    # zolympusalameda has a "z" prefix (Olympus convention for archived sites);
    # confirm new workbooks should still be created there vs a live subsite.
    "Olympus Alameda - Phase l": "zolympusalameda",
    "Olympus Alameda - Phase ll": "zolympusalameda",
    # Two "tradewinds" subsites exist (tradewindsmid, TradewindsWillowbrook);
    # tradewindsmid had the matching renewal files for this property.
    "Tradewinds Apartments": "tradewindsmid",
    # Slug "townlantana" (likely a prior name) — its renewal files reference
    # both "Oceanside" and "Lantana", so it's this property's site.
    "Oceanside Lantana": "townlantana",
}
for _ren_prop, _ren_slug in _RENEWAL_VERIFIED_SLUGS.items():
    RENEWAL_WORKBOOK_SLUG_OVERRIDES.setdefault(_ren_prop, _ren_slug)
# Still unresolved (no SharePoint subsite found, or genuinely ambiguous): the
# Create/Open modal returns a clear "no site configured" message for these until
# a subsite is set up (or an override is added):
#   No subsite at all : 207 East, Edgewater at the Cove, Eterno, Lirio,
#                       Olympus Emerald Coast, Solay Fort Worth
#   Ambiguous (pick the right subsite, then add above): Canyon Falls,
#                       Lakeline at Bartram Park, The Preserve at Greenway Park,
#                       University Commons
if not SECRET_KEY:
    raise RuntimeError("DJANGO_SECRET_KEY is not set")

DEBUG = os.getenv("DJANGO_DEBUG", "False") == "True"

ENV = os.getenv("DJANGO_ENV", "production")

ALLOWED_HOSTS = os.getenv("DJANGO_ALLOWED_HOSTS", "").split(",")

# Allow larger POST bodies for chart image uploads (base64 PNGs)
DATA_UPLOAD_MAX_MEMORY_SIZE = 10 * 1024 * 1024  # 10 MB

# CSRF_TRUSTED_ORIGINS = os.getenv("DJANGO_CSRF_TRUSTED_ORIGINS", "").split(",")

CSRF_TRUSTED_ORIGINS = [
    origin for origin in os.getenv("DJANGO_CSRF_TRUSTED_ORIGINS", "").split(",") if origin
]


if ENV == "production":
    CSRF_COOKIE_SECURE = True
    SESSION_COOKIE_SECURE = True
    SECURE_PROXY_SSL_HEADER = ('HTTP_X_FORWARDED_PROTO', 'https')
    USE_X_FORWARDED_HOST = True
else:
    # test / local
    CSRF_COOKIE_SECURE = False
    SESSION_COOKIE_SECURE = False
    SECURE_PROXY_SSL_HEADER = None
    USE_X_FORWARDED_HOST = False
# ======================
# APPLICATIONS
# ======================
INSTALLED_APPS = [
    'django.contrib.admin',
    'django.contrib.auth',
    'django.contrib.contenttypes',
    'django.contrib.sessions',
    'django.contrib.messages',
    'django.contrib.staticfiles',
    'django.contrib.humanize',
    'dashboard',
    'workflow',
    'mypipeline',
    'django_extensions',
]

MIDDLEWARE = [
    'django.middleware.security.SecurityMiddleware',
    'whitenoise.middleware.WhiteNoiseMiddleware',
    # GZipMiddleware sits AFTER WhiteNoise (which serves its own pre-compressed
    # static files via CompressedManifestStaticFilesStorage and short-circuits
    # those requests) so it only compresses dynamic view responses. Django's
    # GZipMiddleware skips responses that already have Content-Encoding set,
    # so WhiteNoise's pre-compressed assets pass through untouched.
    'django.middleware.gzip.GZipMiddleware',
    'dashboard.middleware.DatabaseHealthMiddleware',
    'django.contrib.sessions.middleware.SessionMiddleware',
    'django.middleware.common.CommonMiddleware',
    'django.middleware.csrf.CsrfViewMiddleware',
    'django.contrib.auth.middleware.AuthenticationMiddleware',
    'django.contrib.messages.middleware.MessageMiddleware',
    'django.middleware.clickjacking.XFrameOptionsMiddleware',
    # ImpersonationMiddleware sits AFTER AuthenticationMiddleware (so request.user
    # is set) and BEFORE IdleTimeoutMiddleware + AccessControlMiddleware (so RLS
    # / page-access checks evaluate against the OVERRIDDEN target user, not the
    # impersonator). See dashboard/impersonation.py.
    'dashboard.impersonation.ImpersonationMiddleware',
    'dashboard.middleware.IdleTimeoutMiddleware',
    'dashboard.middleware.AccessControlMiddleware',
]


# ======================
# SESSION TIMEOUT
# ======================
SESSION_EXPIRE_AT_BROWSER_CLOSE = True   # Cookie deleted when browser closes
SESSION_COOKIE_AGE = 28800               # 8-hour hard maximum (seconds)
SESSION_SAVE_EVERY_REQUEST = False       # IdleTimeoutMiddleware explicitly sets session['last_activity'] when needed
IDLE_SESSION_TIMEOUT = 3600             # 1-hour idle timeout (seconds)

ROOT_URLCONF = 'olympusproperty.urls'

TEMPLATES = [
    {
        'BACKEND': 'django.template.backends.django.DjangoTemplates',
        'DIRS': [BASE_DIR / 'templates'],
        'APP_DIRS': True,
        'OPTIONS': {
            'context_processors': [
                'django.template.context_processors.request',
                'django.contrib.auth.context_processors.auth',
                'django.contrib.messages.context_processors.messages',
                'dashboard.context_processors.sso_profile_context',
                'dashboard.context_processors.nav_permissions',
                'dashboard.impersonation.impersonation_banner_ctx',
            ],
        },
    },
]

WSGI_APPLICATION = 'olympusproperty.wsgi.application'

# ======================
# DATABASE
# ======================
DATABASES = {
    'default': {
        'ENGINE': os.getenv("DB_ENGINE"),
        'NAME': os.getenv("DB_NAME"),
        'USER': os.getenv("DB_USER"),
        'PASSWORD': os.getenv("DB_PASSWORD"),
        'HOST': os.getenv("DB_HOST"),
        'PORT': os.getenv("DB_PORT"),
        'OPTIONS': {
            'options': f"-c search_path={os.getenv('DB_SCHEMA', 'public')}"
        },
        'CONN_MAX_AGE': int(os.getenv("DB_CONN_MAX_AGE", 600)),
        'CONN_HEALTH_CHECKS': True,
    }
}

# ======================
# PASSWORD VALIDATION
# ======================
AUTH_PASSWORD_VALIDATORS = [
    {'NAME': 'django.contrib.auth.password_validation.UserAttributeSimilarityValidator'},
    {'NAME': 'django.contrib.auth.password_validation.MinimumLengthValidator'},
    {'NAME': 'django.contrib.auth.password_validation.CommonPasswordValidator'},
    {'NAME': 'django.contrib.auth.password_validation.NumericPasswordValidator'},
]

# ======================
# AUTHENTICATION
# ======================
# LOGIN_URL = '/accounts/login/'
LOGIN_URL = '/login/'
LOGIN_REDIRECT_URL = '/'
LOGOUT_REDIRECT_URL = '/login/'

# ======================
# I18N
# ======================
LANGUAGE_CODE = 'en-us'
TIME_ZONE = 'UTC'
USE_I18N = True
USE_TZ = True

# ======================
# STATIC FILES
# ======================
STATIC_URL = '/static/'
STATICFILES_DIRS = [BASE_DIR / 'static']
STATIC_ROOT = BASE_DIR / 'staticfiles'
STATICFILES_STORAGE = 'whitenoise.storage.CompressedManifestStaticFilesStorage'

# ======================
# MEDIA FILES (expense receipts, etc.)
# ======================
MEDIA_URL = '/media/'
MEDIA_ROOT = BASE_DIR / 'media'

DEFAULT_AUTO_FIELD = 'django.db.models.BigAutoField'

# ======================
# EMAIL (expense notifications)
# ======================
EMAIL_BACKEND = os.getenv('EMAIL_BACKEND', 'django.core.mail.backends.smtp.EmailBackend')
EMAIL_HOST = os.getenv('EMAIL_HOST', 'smtp.office365.com')
EMAIL_PORT = int(os.getenv('EMAIL_PORT', 587))
EMAIL_USE_TLS = True
EMAIL_HOST_USER = os.getenv('EMAIL_HOST_USER', '')
EMAIL_HOST_PASSWORD = os.getenv('EMAIL_HOST_PASSWORD', '')
DEFAULT_FROM_EMAIL = os.getenv('DEFAULT_FROM_EMAIL', 'Olympus Expenses <noreply@olympusproperty.com>')

# ======================
# CACHING
# ======================
CACHES = {
    # TEMP 2026-04-20: swapped default from DatabaseCache → LocMemCache because
    # olympus_ai lacks perms on django_cache table. To revert: uncomment the
    # DatabaseCache block below and delete this LocMemCache block.
    'default': {
        'BACKEND': 'django.core.cache.backends.locmem.LocMemCache',
        'LOCATION': 'default-locmem-cache',
        'OPTIONS': {'MAX_ENTRIES': 2000},
        'TIMEOUT': 1800,
    },
    # 'default': {
    #     'BACKEND': 'django.core.cache.backends.db.DatabaseCache',
    #     'LOCATION': 'django_cache',
    #     'OPTIONS': {'MAX_ENTRIES': 2000},
    #     'TIMEOUT': 1800,
    # },
    # Fast process-local cache for hot-path lookups (Graph group names, etc.)
    'locmem': {
        'BACKEND': 'django.core.cache.backends.locmem.LocMemCache',
        'LOCATION': 'fast-local-cache',
        'OPTIONS': {'MAX_ENTRIES': 500},
    },
}

AUTHENTICATION_BACKENDS = [
    "django_auth_adfs.backend.AdfsAuthCodeBackend",
    "django.contrib.auth.backends.ModelBackend",
    'django_auth_adfs.backend.AdfsAccessTokenBackend',
]

client_id = os.getenv("client_id")
client_secret = os.getenv("client_secret")
tenant_id = os.getenv("tenant_id")
 
 
AUTH_ADFS = {
    'AUDIENCE': client_id,
    'CLIENT_ID': client_id,
    'CLIENT_SECRET': client_secret,
    'CLAIM_MAPPING': {'first_name': 'given_name',
                      'last_name': 'family_name',
                      'email': 'upn'},
    'USERNAME_CLAIM': 'unique_name',
    'GROUPS_CLAIM': 'groups',
    'MIRROR_GROUPS': True,
    # 'USERNAME_CLAIM': 'upn',
    'TENANT_ID': tenant_id,
    'RELYING_PARTY_ID': client_id,
}

# ======================
# AZURE AD GROUP UUID MAP
# ======================
# Maps Azure AD group Object IDs (UUIDs) to internal slug names used for
# access control. Required when MIRROR_GROUPS=True because django-auth-adfs
# stores Django group names as the raw UUIDs from the JWT 'groups' claim.
#
# How to find UUIDs:
#   Azure Portal → Azure Active Directory → Groups → [select group] → Overview → Object ID
#
# Leave empty: access control falls back to Graph-resolved display names.
# Populate: access decisions work instantly on first login, even if Graph API is down.
AZURE_GROUP_UUID_MAP = {
    '254c88e9-f5b9-4d2e-beb8-bd3287be42b1': 'spcorporate',
    '56824eaa-7dea-4d96-a7fa-c53dacdf7399': 'spdeveloper',
    '8b637945-45fd-4cc4-a787-ae0a7ed6c99f': 'spbusinessmanagers',
    '854a3437-cb4c-4c68-8989-78a176c747c5': 'spregionalmanager',
}

# ── Daily Focus Meeting ───────────────────────────────────────────────────────
DAILY_FOCUS_MEETING_SUBJECT = 'Daily Focus Meeting'
DAILY_FOCUS_ORGANIZER_EMAIL = os.getenv('DAILY_FOCUS_ORGANIZER_EMAIL', 'theresa.morgan@olympusproperty.com')
DAILY_FOCUS_BASE_URL = os.getenv('DAILY_FOCUS_BASE_URL', 'https://10.200.155.11')  # CTA host for email links
DAILY_FOCUS_SUBMISSION_CUTOFF_MINUTES_BEFORE = 5
DAILY_FOCUS_ATTENDEES = json.loads(os.getenv('DAILY_FOCUS_ATTENDEES', json.dumps([
    {'name': 'Theresa Morgan',  'email': 'theresa.morgan@olympusproperty.com',  'role': 'organizer'},
    {'name': 'Morgan Smith',    'email': 'morgan.smith@olympusproperty.com',    'role': 'required'},
    {'name': 'Nehal Patel',     'email': 'nehal.patel@olympusproperty.com',     'role': 'required'},
    {'name': 'Julia Lawhorne',  'email': 'julia.lawhorne@olympusproperty.com',  'role': 'optional'},
])))
# Intake auto-rebind: when the bound meeting is cancelled in Outlook, the intake
# view hops the submission to the next scheduled Daily Focus and copies notes
# across. Flag governs both the intake-time check and any future poller.
DAILY_FOCUS_REBIND_ENABLED = os.getenv('DAILY_FOCUS_REBIND_ENABLED', 'true').lower() == 'true'
DAILY_FOCUS_REBIND_LOOKAHEAD_DAYS = 14
DAILY_FOCUS_REBIND_GRAPH_CACHE_SECONDS = 60

LOGGING = {
    "version": 1,
    "disable_existing_loggers": False,
    "handlers": {
        "console": {"class": "logging.StreamHandler"},
    },
    "loggers": {
        "django_auth_adfs": {
            "handlers": ["console"],
            "level": "DEBUG",   # <-- already prints debug logs
            "propagate": True,
        },
        "adfs_groups": {   # optional custom logger for group IDs
            "handlers": ["console"],
            "level": "DEBUG",
        },
        "dashboard.renewal_tracking": {
            "handlers": ["console"],
            "level": "WARNING",
            "propagate": False,
        },
        # Route unhandled 500 tracebacks to the console (→ systemd journal) so
        # production errors are diagnosable. Without this, django.request errors
        # under DEBUG=False go nowhere and a 500 leaves no trace.
        "django.request": {
            "handlers": ["console"],
            "level": "ERROR",
            "propagate": False,
        },
    },
}

# ─────────────────────────────────────────────────────────────────────────────
# Pipeline Launch Fan-out — /my-pipeline/ click-driven parallel agent spawn
# ─────────────────────────────────────────────────────────────────────────────
# Feature flag for the /launch-agent/<slug>/ endpoint that spawns background
# `claude -p` processes in isolated git worktrees. Default OFF — Theresa
# flips PIPELINE_FANOUT_ENABLED=1 after the smoke test in README §6.
PIPELINE_FANOUT_ENABLED = os.environ.get("PIPELINE_FANOUT_ENABLED", "0").strip() in ("1", "true", "True")
PIPELINE_FANOUT_MAX_PARALLEL = int(os.environ.get("PIPELINE_FANOUT_MAX_PARALLEL", "3"))
PIPELINE_FANOUT_WORKTREE_ROOT = Path(os.environ.get("PIPELINE_FANOUT_WORKTREE_ROOT", r"C:\pipeline-worktrees"))
PIPELINE_FANOUT_AGENT_TIMEOUT_SEC = int(os.environ.get("PIPELINE_FANOUT_AGENT_TIMEOUT_SEC", str(8 * 60 * 60)))
PIPELINE_FANOUT_DEPLOY_LOCK = Path(os.environ.get("PIPELINE_FANOUT_DEPLOY_LOCK", r"Z:\app\.deploy_test.lock"))

# Auto-relaunch on QA reject — spawns a new agent when a tester rejects,
# with the rejection reason injected into the prompt. Default OFF.
PIPELINE_AUTO_RELAUNCH_ON_REJECT = os.environ.get(
    "PIPELINE_AUTO_RELAUNCH_ON_REJECT", "0"
).strip() in ("1", "true", "True")
# In-process pipeline back-half tick (mypipeline.apps). Drives tester-approved
# merges + fan-out reconcile from inside the WORKSTATION web process, because
# the remote Z:\app scheduler is on another machine that can't import this
# project or reach this runserver. Default OFF — enabled ONLY in the
# workstation .env so it never spawns on the test/prod app servers.
PIPELINE_INPROCESS_TICK_ENABLED = os.environ.get(
    "PIPELINE_INPROCESS_TICK_ENABLED", "0"
).strip() in ("1", "true", "True")
PIPELINE_INPROCESS_TICK_SECONDS = int(os.environ.get("PIPELINE_INPROCESS_TICK_SECONDS", "120"))
# qa-flow-for-pipeline-tooling-items (2026-06-14): canonical test-server host
# for tooling-item QA links. Same env var + same default the Z:\app
# submit_for_qa.py script reads, but Django can't import from Z:\ so it lives
# here too. Default confirmed against deploy.py --test output.
PIPELINE_TEST_HOST = os.environ.get(
    "PIPELINE_TEST_HOST", "https://10.200.155.15:8000"
)
PIPELINE_MAX_REVISION_ROUNDS = int(
    os.environ.get("PIPELINE_MAX_REVISION_ROUNDS", "3")
)
PIPELINE_NEEDS_HUMAN_REVIEW_EMAIL = os.environ.get(
    "PIPELINE_NEEDS_HUMAN_REVIEW_EMAIL",
    "theresa.morgan@olympusproperty.com",
)

# ─────────────────────────────────────────────────────────────────────────────
# HR Jobs Summary — what counts as an "official" open role
# ─────────────────────────────────────────────────────────────────────────────
# Mirrors the 'Open Role = x' flag HR maintains in the workbook's Mapped Data
# tab. A scanned row is treated as an open role for the /hr/jobs/ dashboard
# only if its job title matches one of HR_OPEN_ROLE_TITLES AND its office
# string does not match any of HR_EXCLUDE_OFFICE_PATTERNS.
#
# The list is derived from the workbook's "Data Reference" tab → "*All Open
# Positions" column. Aliases (e.g. "Business Manager (Property Manager)")
# normalize to the same canonical title via prefix match in the scanner.
HR_OPEN_ROLE_TITLES = [
    'Assistant Manager',
    'Business Manager',                  # also matches "Business Manager (Property Manager)"
    'Concierge',
    'Facilities Manager',
    'Groundskeeper',
    'Housekeeper',
    'Lead Maintenance Technician',
    'Leasing Consultant',
    'Leasing Manager',
    'Maintenance Technician',
    'Make Ready Technician',
    'Make Ready',
]
# Substring patterns (case-insensitive) — office strings containing any of
# these are excluded from the open-roles count. Kept conservative: structural
# exclusions only (templates, HQ). HR's actual 'Open Role = x' flag in the
# workbook is editorial (manual per-row), so a rule-based filter can only
# approximate it — typically ~47 vs HR's hand-curated ~37.
HR_EXCLUDE_OFFICE_PATTERNS = [
    'DRAFT Template',
    'Future Growth',
    'Home Office',
    'Acquisition Office',
]

# Local-only overrides (not tracked by git) — MUST be at the very end
try:
    from pathlib import Path as _P
    _local = _P(__file__).with_name('local_settings.py')
    if _local.exists():
        exec(_local.read_text(), globals())
except Exception as _local_err:
    print(f'[LOCAL_SETTINGS] Failed to load: {_local_err}')
