"""Creates web_ai.realpage_activity_report + sync_state tables for the
daily RealPage Activity Report CSV loader. Real DDL runs via RunSQL with
SET ROLE; the CreateModel ops are managed=False so Django tracks the
models in its migration graph without trying to issue its own DDL."""
from django.db import migrations, models


CREATE_SQL = """
SET ROLE web_ai_schema_admins;

CREATE TABLE IF NOT EXISTS web_ai.realpage_activity_report (
    id                  bigserial PRIMARY KEY,
    property_id         integer      NOT NULL,
    property_name       varchar(255) NOT NULL,
    section             varchar(20)  NOT NULL DEFAULT '',
    gcard_id            bigint,
    occ_status          varchar(50)  NOT NULL DEFAULT '',
    unit                varchar(50)  NOT NULL DEFAULT '',
    occupant_name       varchar(200) NOT NULL DEFAULT '',
    occ_address         text         NOT NULL DEFAULT '',
    letter_description  text         NOT NULL DEFAULT '',
    activity_type       varchar(100) NOT NULL DEFAULT '',
    priority            varchar(50)  NOT NULL DEFAULT '',
    activity_date       date,
    created_by          varchar(150) NOT NULL DEFAULT '',
    notes               text         NOT NULL DEFAULT '',
    sort_section        integer,
    column1             integer,
    source_file         varchar(255) NOT NULL,
    source_row_hash     varchar(64)  NOT NULL,
    loaded_at           timestamptz  NOT NULL DEFAULT now(),
    CONSTRAINT realpage_activity_report_dedup UNIQUE (source_file, source_row_hash)
);

CREATE INDEX IF NOT EXISTS realpage_activity_report_prop_date_idx
    ON web_ai.realpage_activity_report (property_id, activity_date);
CREATE INDEX IF NOT EXISTS realpage_activity_report_unit_idx
    ON web_ai.realpage_activity_report (property_id, unit, activity_date);
CREATE INDEX IF NOT EXISTS realpage_activity_report_retention_idx
    ON web_ai.realpage_activity_report (property_id, unit, activity_date)
    WHERE activity_type = 'Resident Retention';

CREATE TABLE IF NOT EXISTS web_ai.realpage_activity_report_sync_state (
    source_file     varchar(255) PRIMARY KEY,
    last_sync_at    timestamptz,
    rows_read       integer NOT NULL DEFAULT 0,
    rows_inserted   integer NOT NULL DEFAULT 0,
    last_error      text
);

RESET ROLE;
"""

DROP_SQL = """
SET ROLE web_ai_schema_admins;
DROP TABLE IF EXISTS web_ai.realpage_activity_report_sync_state;
DROP TABLE IF EXISTS web_ai.realpage_activity_report;
RESET ROLE;
"""


class Migration(migrations.Migration):

    dependencies = [
        ('dashboard', '0051_alter_budgetbuilderentry_property_code'),
    ]

    operations = [
        migrations.RunSQL(sql=CREATE_SQL, reverse_sql=DROP_SQL),
        # CreateModel ops are managed=False so Django records the models in
        # its state graph but issues no DDL of its own (RunSQL above already
        # built the real tables).
        migrations.CreateModel(
            name='RealpageActivityReport',
            fields=[
                ('id', models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name='ID')),
                ('property_id', models.IntegerField()),
                ('property_name', models.CharField(max_length=255)),
                ('section', models.CharField(blank=True, default='', max_length=20)),
                ('gcard_id', models.BigIntegerField(blank=True, null=True)),
                ('occ_status', models.CharField(blank=True, default='', max_length=50)),
                ('unit', models.CharField(blank=True, default='', max_length=50)),
                ('occupant_name', models.CharField(blank=True, default='', max_length=200)),
                ('occ_address', models.TextField(blank=True, default='')),
                ('letter_description', models.TextField(blank=True, default='')),
                ('activity_type', models.CharField(blank=True, default='', max_length=100)),
                ('priority', models.CharField(blank=True, default='', max_length=50)),
                ('activity_date', models.DateField(blank=True, null=True)),
                ('created_by', models.CharField(blank=True, default='', max_length=150)),
                ('notes', models.TextField(blank=True, default='')),
                ('sort_section', models.IntegerField(blank=True, null=True)),
                ('column1', models.IntegerField(blank=True, null=True)),
                ('source_file', models.CharField(max_length=255)),
                ('source_row_hash', models.CharField(max_length=64)),
                ('loaded_at', models.DateTimeField(auto_now_add=True)),
            ],
            options={
                'db_table': '"web_ai"."realpage_activity_report"',
                'managed': False,
            },
        ),
        migrations.CreateModel(
            name='RealpageActivityReportSyncState',
            fields=[
                ('source_file', models.CharField(max_length=255, primary_key=True, serialize=False)),
                ('last_sync_at', models.DateTimeField(blank=True, null=True)),
                ('rows_read', models.IntegerField(default=0)),
                ('rows_inserted', models.IntegerField(default=0)),
                ('last_error', models.TextField(blank=True, null=True)),
            ],
            options={
                'db_table': '"web_ai"."realpage_activity_report_sync_state"',
                'managed': False,
            },
        ),
    ]
