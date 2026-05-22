"""Test settings: swap PostgreSQL for an in-memory SQLite DB.

The shared dev/prod Postgres DB does not allow ``CREATE DATABASE``, which
``manage.py test`` needs by default. This module is intended ONLY for
``manage.py test --settings=olympusproperty.test_settings``.

The ``"<schema>"."<table>"`` Postgres-flavoured db_table values used across
the project trip up SQLite's parser. We strip the embedded schema in the
project's Apps.ready() hook by mutating each model's ``_meta.db_table``
before any DDL runs.
"""
from .settings import *  # noqa: F401,F403

DATABASES = {
    "default": {
        "ENGINE": "django.db.backends.sqlite3",
        "NAME": ":memory:",
    }
}

# Mark this module as test-mode so dashboard/accounting AppConfig hooks can
# normalize db_table identifiers to plain table names that SQLite accepts.
TESTING_SQLITE = True

# Stub out every app's migrations under test — we let Django create tables
# directly from model definitions. This bypasses dashboard migrations that
# contain raw Postgres DDL (SET ROLE, schema-qualified GRANTs, etc.).
class _DisableMigrations:
    def __contains__(self, item):
        return True
    def __getitem__(self, item):
        return None


MIGRATION_MODULES = _DisableMigrations()

# The dashboard / workflow / mypipeline apps' models use
# ``"<schema>"."<table>"`` db_tables that SQLite cannot parse. The accounting
# tests don't need those apps, so we drop them from INSTALLED_APPS for the
# test run. (TEMPLATES context_processors are stripped to match.)
INSTALLED_APPS = [
    'django.contrib.admin',
    'django.contrib.auth',
    'django.contrib.contenttypes',
    'django.contrib.sessions',
    'django.contrib.messages',
    'django.contrib.staticfiles',
    'django.contrib.humanize',
    'accounting',
]

# Strip dashboard middleware (AccessControlMiddleware etc.) — they import
# dashboard models which aren't installed under test.
MIDDLEWARE = [
    'django.middleware.security.SecurityMiddleware',
    'whitenoise.middleware.WhiteNoiseMiddleware',
    'django.contrib.sessions.middleware.SessionMiddleware',
    'django.middleware.common.CommonMiddleware',
    'django.middleware.csrf.CsrfViewMiddleware',
    'django.contrib.auth.middleware.AuthenticationMiddleware',
    'django.contrib.messages.middleware.MessageMiddleware',
]

# Strip dashboard context processors too.
TEMPLATES[0]['OPTIONS']['context_processors'] = [
    'django.template.context_processors.request',
    'django.contrib.auth.context_processors.auth',
    'django.contrib.messages.context_processors.messages',
]

# The project's root URLconf includes dashboard/workflow/mypipeline urls; swap
# it for a minimal one that only exposes /accounting/ + auth.
ROOT_URLCONF = 'olympusproperty.test_urls'
