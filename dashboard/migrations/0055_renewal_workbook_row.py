"""Creates web_ai.renewal_workbook_row + sync_state for the daily SharePoint
renewal-workbook loader. Phase 1 covers 4 properties (Cedar Park, Canyon
Falls, Aiya, Odyssey Lake) via per-property parser classes; the table is
the shared landing point regardless of which parser produced the row."""
from django.db import migrations, models


CREATE_SQL = """
SET ROLE web_ai_schema_admins;

CREATE TABLE IF NOT EXISTS web_ai.renewal_workbook_row (
    id                  bigserial PRIMARY KEY,
    property_name       varchar(255) NOT NULL,
    property_number     integer,                     -- Olympus property_number, resolved at load
    year                integer      NOT NULL,
    month               integer      NOT NULL,       -- 1-12
    apt                 varchar(50)  NOT NULL DEFAULT '',
    resident_name       varchar(200) NOT NULL DEFAULT '',
    floorplan           varchar(50)  NOT NULL DEFAULT '',
    sqft                integer,
    move_in_date        date,
    lease_start_date    date,
    lease_end_date      date,
    override_offer      numeric(10,2),
    override_pct        numeric(6,2),
    contact_1           varchar(255) NOT NULL DEFAULT '',
    contact_2           varchar(255) NOT NULL DEFAULT '',
    contact_3           varchar(255) NOT NULL DEFAULT '',
    contact_4           varchar(255) NOT NULL DEFAULT '',
    actual_offer        numeric(10,2),
    term_chosen         varchar(20)  NOT NULL DEFAULT '',
    concession          text         NOT NULL DEFAULT '',
    notes               text         NOT NULL DEFAULT '',
    renewal_decision    varchar(30)  NOT NULL DEFAULT '',
    agent_assigned      varchar(150) NOT NULL DEFAULT '',
    source_file         varchar(512) NOT NULL,       -- SharePoint path
    source_sheet        varchar(100) NOT NULL DEFAULT '',
    source_row          integer,                     -- 1-indexed row in the sheet
    source_row_hash     varchar(64)  NOT NULL,
    parser_class        varchar(80)  NOT NULL DEFAULT '',
    loaded_at           timestamptz  NOT NULL DEFAULT now(),
    CONSTRAINT renewal_workbook_row_dedup UNIQUE (source_file, source_sheet, source_row_hash)
);

CREATE INDEX IF NOT EXISTS renewal_workbook_row_prop_idx
    ON web_ai.renewal_workbook_row (property_name, year, month);
CREATE INDEX IF NOT EXISTS renewal_workbook_row_unit_idx
    ON web_ai.renewal_workbook_row (property_name, apt);
CREATE INDEX IF NOT EXISTS renewal_workbook_row_prop_num_idx
    ON web_ai.renewal_workbook_row (property_number, year, month);

CREATE TABLE IF NOT EXISTS web_ai.renewal_workbook_sync_state (
    source_file     varchar(512) PRIMARY KEY,
    property_name   varchar(255) NOT NULL DEFAULT '',
    last_sync_at    timestamptz,
    rows_read       integer NOT NULL DEFAULT 0,
    rows_inserted   integer NOT NULL DEFAULT 0,
    last_error      text
);

RESET ROLE;
"""

DROP_SQL = """
SET ROLE web_ai_schema_admins;
DROP TABLE IF EXISTS web_ai.renewal_workbook_sync_state;
DROP TABLE IF EXISTS web_ai.renewal_workbook_row;
RESET ROLE;
"""


class Migration(migrations.Migration):

    dependencies = [
        ('dashboard', '0054_merge_0052_realpage_activity_report_0053_portfolio_digest_subscriber_grants'),
    ]

    operations = [
        migrations.RunSQL(sql=CREATE_SQL, reverse_sql=DROP_SQL),
        migrations.CreateModel(
            name='RenewalWorkbookRow',
            fields=[
                ('id', models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name='ID')),
                ('property_name', models.CharField(max_length=255)),
                ('property_number', models.IntegerField(blank=True, null=True)),
                ('year', models.IntegerField()),
                ('month', models.IntegerField()),
                ('apt', models.CharField(blank=True, default='', max_length=50)),
                ('resident_name', models.CharField(blank=True, default='', max_length=200)),
                ('floorplan', models.CharField(blank=True, default='', max_length=50)),
                ('sqft', models.IntegerField(blank=True, null=True)),
                ('move_in_date', models.DateField(blank=True, null=True)),
                ('lease_start_date', models.DateField(blank=True, null=True)),
                ('lease_end_date', models.DateField(blank=True, null=True)),
                ('override_offer', models.DecimalField(blank=True, decimal_places=2, max_digits=10, null=True)),
                ('override_pct', models.DecimalField(blank=True, decimal_places=2, max_digits=6, null=True)),
                ('contact_1', models.CharField(blank=True, default='', max_length=255)),
                ('contact_2', models.CharField(blank=True, default='', max_length=255)),
                ('contact_3', models.CharField(blank=True, default='', max_length=255)),
                ('contact_4', models.CharField(blank=True, default='', max_length=255)),
                ('actual_offer', models.DecimalField(blank=True, decimal_places=2, max_digits=10, null=True)),
                ('term_chosen', models.CharField(blank=True, default='', max_length=20)),
                ('concession', models.TextField(blank=True, default='')),
                ('notes', models.TextField(blank=True, default='')),
                ('renewal_decision', models.CharField(blank=True, default='', max_length=30)),
                ('agent_assigned', models.CharField(blank=True, default='', max_length=150)),
                ('source_file', models.CharField(max_length=512)),
                ('source_sheet', models.CharField(blank=True, default='', max_length=100)),
                ('source_row', models.IntegerField(blank=True, null=True)),
                ('source_row_hash', models.CharField(max_length=64)),
                ('parser_class', models.CharField(blank=True, default='', max_length=80)),
                ('loaded_at', models.DateTimeField(auto_now_add=True)),
            ],
            options={
                'db_table': '"web_ai"."renewal_workbook_row"',
                'managed': False,
            },
        ),
        migrations.CreateModel(
            name='RenewalWorkbookSyncState',
            fields=[
                ('source_file', models.CharField(max_length=512, primary_key=True, serialize=False)),
                ('property_name', models.CharField(blank=True, default='', max_length=255)),
                ('last_sync_at', models.DateTimeField(blank=True, null=True)),
                ('rows_read', models.IntegerField(default=0)),
                ('rows_inserted', models.IntegerField(default=0)),
                ('last_error', models.TextField(blank=True, null=True)),
            ],
            options={
                'db_table': '"web_ai"."renewal_workbook_sync_state"',
                'managed': False,
            },
        ),
    ]
