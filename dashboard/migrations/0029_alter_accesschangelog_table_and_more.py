# Hand-written migration to replace the auto-generated one.
# Django's AlterModelTable generates invalid SQL for cross-schema moves
# ("ALTER TABLE x RENAME TO schema.y" is not valid PostgreSQL).
# The correct PostgreSQL syntax is "ALTER TABLE x SET SCHEMA schema".

from django.db import migrations


_TABLES = [
    'access_change_log',
    'budget_builder_entry',
    'budget_line_item',
    'comparative_balance_sheet',
    'critical_incident',
    'elise_ai_metrics',
    'expense',
    'expense_attachment',
    'expense_audit_log',
    'expense_comment',
    'expense_report',
    'expense_template',
    'expense_user_role',
    'group_access_policy',
    'income_statement_actual',
    'income_statement_summary',
    'market_rent_research',
    'olly_access_tier',
    'olly_conversation',
    'olly_employee',
    'olly_knowledge',
    'olly_message',
    'olly_user_profile',
    'property_master',
    'renewal_tracking_override',
    'site_visit',
    'user_access_override',
]

# Move each table from public to web_ai schema, skipping if already there.
_FORWARD_SQL = '\n'.join(
    f"""DO $$ BEGIN
  ALTER TABLE IF EXISTS public."{t}" SET SCHEMA web_ai;
EXCEPTION WHEN duplicate_table THEN NULL;
END $$;"""
    for t in _TABLES
)

# Reverse: move back to public schema
_REVERSE_SQL = '\n'.join(
    f"""DO $$ BEGIN
  ALTER TABLE IF EXISTS web_ai."{t}" SET SCHEMA public;
EXCEPTION WHEN duplicate_table THEN NULL;
END $$;"""
    for t in _TABLES
)


class Migration(migrations.Migration):

    dependencies = [
        ('dashboard', '0028_merge_20260330_2046'),
    ]

    operations = [
        migrations.SeparateDatabaseAndState(
            database_operations=[
                migrations.RunSQL(sql=_FORWARD_SQL, reverse_sql=_REVERSE_SQL),
            ],
            state_operations=[
                migrations.AlterModelTable(name='accesschangelog', table='"web_ai"."access_change_log"'),
                migrations.AlterModelTable(name='budgetbuilderentry', table='"web_ai"."budget_builder_entry"'),
                migrations.AlterModelTable(name='budgetlineitem', table='"web_ai"."budget_line_item"'),
                migrations.AlterModelTable(name='comparativebalancesheet', table='"web_ai"."comparative_balance_sheet"'),
                migrations.AlterModelTable(name='criticalincident', table='"web_ai"."critical_incident"'),
                migrations.AlterModelTable(name='eliseaimetrics', table='"web_ai"."elise_ai_metrics"'),
                migrations.AlterModelTable(name='expense', table='"web_ai"."expense"'),
                migrations.AlterModelTable(name='expenseattachment', table='"web_ai"."expense_attachment"'),
                migrations.AlterModelTable(name='expenseauditlog', table='"web_ai"."expense_audit_log"'),
                migrations.AlterModelTable(name='expensecomment', table='"web_ai"."expense_comment"'),
                migrations.AlterModelTable(name='expensereport', table='"web_ai"."expense_report"'),
                migrations.AlterModelTable(name='expensetemplate', table='"web_ai"."expense_template"'),
                migrations.AlterModelTable(name='expenseuserrole', table='"web_ai"."expense_user_role"'),
                migrations.AlterModelTable(name='groupaccesspolicy', table='"web_ai"."group_access_policy"'),
                migrations.AlterModelTable(name='incomestatementactual', table='"web_ai"."income_statement_actual"'),
                migrations.AlterModelTable(name='incomestatementsummary', table='"web_ai"."income_statement_summary"'),
                migrations.AlterModelTable(name='marketrentresearch', table='"web_ai"."market_rent_research"'),
                migrations.AlterModelTable(name='ollyaccesstier', table='"web_ai"."olly_access_tier"'),
                migrations.AlterModelTable(name='ollyconversation', table='"web_ai"."olly_conversation"'),
                migrations.AlterModelTable(name='ollyemployee', table='"web_ai"."olly_employee"'),
                migrations.AlterModelTable(name='ollyknowledge', table='"web_ai"."olly_knowledge"'),
                migrations.AlterModelTable(name='ollymessage', table='"web_ai"."olly_message"'),
                migrations.AlterModelTable(name='ollyuserprofile', table='"web_ai"."olly_user_profile"'),
                migrations.AlterModelTable(name='propertymaster', table='"web_ai"."property_master"'),
                migrations.AlterModelTable(name='renewaltrackingoverride', table='"web_ai"."renewal_tracking_override"'),
                migrations.AlterModelTable(name='sitevisit', table='"web_ai"."site_visit"'),
                migrations.AlterModelTable(name='useraccessoverride', table='"web_ai"."user_access_override"'),
            ],
        ),
    ]
