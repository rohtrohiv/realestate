"""Grant table privileges on web_ai.portfolio_digest_subscriber.

0052 created the table but Django CreateModel doesn't emit GRANT statements.
Without these grants the table is only accessible to its owner (rohit_kumar
on the test server) and any role that inherits the owner's privileges. The
app role (olympus_ai) connects as a member of web_ai_schema_admins, so we
grant the parent role and rely on Postgres role inheritance — same pattern
as web_ai.impersonation_log (introduced in dashboard.0047_impersonationlog).

Caught when the local olympus_ai connection got "permission denied for table
portfolio_digest_subscriber" 2026-05-27 after the round-1 deploy. See memory
rule feedback_db_create_table_role.
"""
from django.db import migrations


SQL_GRANT = """
GRANT SELECT, INSERT, UPDATE, DELETE, REFERENCES, TRIGGER, TRUNCATE
    ON web_ai.portfolio_digest_subscriber
    TO web_ai_schema_admins;
GRANT USAGE, SELECT
    ON SEQUENCE web_ai.portfolio_digest_subscriber_id_seq
    TO web_ai_schema_admins;
"""

SQL_REVOKE = """
REVOKE SELECT, INSERT, UPDATE, DELETE, REFERENCES, TRIGGER, TRUNCATE
    ON web_ai.portfolio_digest_subscriber
    FROM web_ai_schema_admins;
REVOKE USAGE, SELECT
    ON SEQUENCE web_ai.portfolio_digest_subscriber_id_seq
    FROM web_ai_schema_admins;
"""


class Migration(migrations.Migration):

    dependencies = [
        ('dashboard', '0052_portfolio_digest_subscriber'),
    ]

    operations = [
        migrations.RunSQL(SQL_GRANT, reverse_sql=SQL_REVOKE),
    ]
