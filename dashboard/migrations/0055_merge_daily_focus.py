from django.db import migrations


class Migration(migrations.Migration):
    """Merge migration: bridges the two 0051_* branches into the main chain.

    On feature/ui-improvements the migration sequence was 0050 -> 0051_alter_budgetbuilderentry -> 0052_* -> 0053_* -> 0054_merge_*.

    The daily-focus feature branched off 0050 and added 0051_daily_focus, leaving
    that node orphaned from the main chain once daily-focus is merged back.

    This empty migration depends on both leaves so the graph linearises again.
    """

    dependencies = [
        ('dashboard', '0051_daily_focus'),
        ('dashboard', '0054_merge_0052_realpage_activity_report_0053_portfolio_digest_subscriber_grants'),
    ]

    operations = []
