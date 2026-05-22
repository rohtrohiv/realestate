"""Insert a GroupAccessPolicy row for /accounting/.

spdeveloper users bypass policy checks entirely (AccessControlMiddleware
short-circuits before reading the DB), so this row is only consulted for
non-spdeveloper, non-superuser users — for whom the per-view
``accounting_user_required`` decorator is the real gate. The row mostly
exists so the Access Management UI shows the page and an admin can grant
access from there if needed in the future.

Idempotent via ``update_or_create``.
"""
from django.db import migrations


PAGE_SLUG = "accounting"
PAGE_LABEL = "AccountKeeper"
PAGE_PREFIX = "/accounting/"


def seed_policy(apps, schema_editor):
    GroupAccessPolicy = apps.get_model("dashboard", "GroupAccessPolicy")
    GroupAccessPolicy.objects.update_or_create(
        group_name="spdeveloper",
        page_slug=PAGE_SLUG,
        defaults={
            "page_label": PAGE_LABEL,
            "page_url_prefix": PAGE_PREFIX,
            "is_allowed": True,
        },
    )


def unseed_policy(apps, schema_editor):
    GroupAccessPolicy = apps.get_model("dashboard", "GroupAccessPolicy")
    GroupAccessPolicy.objects.filter(
        group_name="spdeveloper", page_slug=PAGE_SLUG
    ).delete()


class Migration(migrations.Migration):

    dependencies = [
        ("accounting", "0002_seed_theresa"),
        ("dashboard", "0009_add_access_management_models"),
    ]

    operations = [
        migrations.RunPython(seed_policy, unseed_policy),
    ]
