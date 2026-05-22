"""Seed Theresa Morgan's AccountingUserRole row.

Idempotent: uses ``get_or_create`` keyed on user, so re-running the migration
(or applying it to an environment where the row already exists) is harmless.
"""
from django.db import migrations

THERESA_EMAIL = "theresa.morgan@olympusproperty.com"


def seed_theresa(apps, schema_editor):
    User = apps.get_model("auth", "User")
    AccountingUserRole = apps.get_model("accounting", "AccountingUserRole")

    user = User.objects.filter(email__iexact=THERESA_EMAIL).first()
    if not user:
        # No user row yet (first-ever deploy on a fresh DB) — nothing to seed.
        # Theresa's user row gets created automatically on her first SSO login;
        # an admin can grant her role later via the Django admin.
        return

    AccountingUserRole.objects.get_or_create(
        user=user,
        defaults={"role": "admin"},
    )


def unseed_theresa(apps, schema_editor):
    User = apps.get_model("auth", "User")
    AccountingUserRole = apps.get_model("accounting", "AccountingUserRole")
    user = User.objects.filter(email__iexact=THERESA_EMAIL).first()
    if user:
        AccountingUserRole.objects.filter(user=user).delete()


class Migration(migrations.Migration):

    dependencies = [
        ("accounting", "0001_initial"),
    ]

    operations = [
        migrations.RunPython(seed_theresa, unseed_theresa),
    ]
