"""Create web_ai.card_spend_digest_subscriber + grants + seed.

Mirrors 0052/0053 (portfolio_digest_subscriber). CreateModel doesn't emit GRANTs,
so the app role (olympus_ai, member of web_ai_schema_admins) would get
"permission denied" without the explicit grant — same pattern as
portfolio_digest_subscriber. See memory rule feedback_db_create_table_role.

Seeds the current weekly Card Spend recipients so the email keeps going to the
same people the moment recipient-resolution switches to this table.
"""
from django.db import migrations, models


INITIAL_SUBSCRIBERS = (
    'chandler@olympusproperty.com',
    'Wade.Madden@olympusproperty.com',
    'Lisa.Clark@olympusproperty.com',
)


def seed_initial_subscribers(apps, schema_editor):
    Sub = apps.get_model('dashboard', 'CardSpendDigestSubscriber')
    for email in INITIAL_SUBSCRIBERS:
        Sub.objects.get_or_create(
            email=email.strip().lower(),
            defaults={'added_by': 'migration:0066_card_spend_digest_subscriber'},
        )


def unseed(apps, schema_editor):
    Sub = apps.get_model('dashboard', 'CardSpendDigestSubscriber')
    Sub.objects.filter(added_by='migration:0066_card_spend_digest_subscriber').delete()


SQL_GRANT = """
GRANT SELECT, INSERT, UPDATE, DELETE, REFERENCES, TRIGGER, TRUNCATE
    ON web_ai.card_spend_digest_subscriber
    TO web_ai_schema_admins;
GRANT USAGE, SELECT
    ON SEQUENCE web_ai.card_spend_digest_subscriber_id_seq
    TO web_ai_schema_admins;
"""

SQL_REVOKE = """
REVOKE SELECT, INSERT, UPDATE, DELETE, REFERENCES, TRIGGER, TRUNCATE
    ON web_ai.card_spend_digest_subscriber
    FROM web_ai_schema_admins;
REVOKE USAGE, SELECT
    ON SEQUENCE web_ai.card_spend_digest_subscriber_id_seq
    FROM web_ai_schema_admins;
"""


class Migration(migrations.Migration):

    dependencies = [
        ('dashboard', '0065_daily_focus_agenda_emailed'),
    ]

    operations = [
        migrations.CreateModel(
            name='CardSpendDigestSubscriber',
            fields=[
                ('id', models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name='ID')),
                ('email', models.EmailField(db_index=True, max_length=254, unique=True)),
                ('added_by', models.CharField(blank=True, max_length=254)),
                ('added_ts', models.DateTimeField(auto_now_add=True)),
                ('removed_ts', models.DateTimeField(blank=True, null=True)),
                ('is_active', models.BooleanField(default=True)),
            ],
            options={
                'db_table': '"web_ai"."card_spend_digest_subscriber"',
                'ordering': ['email'],
            },
        ),
        migrations.RunSQL(SQL_GRANT, reverse_sql=SQL_REVOKE),
        migrations.RunPython(seed_initial_subscribers, reverse_code=unseed),
    ]
