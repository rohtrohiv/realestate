"""
Create the web_ai.disposition_pipeline table (sell-side equivalent of
web_ai.acquisition_pipeline) that backs the Disposition Pipeline Board on the
Acquisitions page.

The table is unmanaged (no Django model / migration), matching how
acquisition_pipeline is handled.  This command is idempotent — safe to run on
test and prod to provision the table.

Stages (full institutional disposition flow):
    evaluating -> broker -> onmarket -> contract -> diligence -> closing
    (onmarket = "Marketing & Offers")
A deal that closes is set to stage 'sold' (filtered off the active board, like
'closed' on the acquisition side).

Usage:
    python manage.py init_disposition_pipeline
"""

from django.core.management.base import BaseCommand
from django.db import connection


DDL = """
CREATE TABLE IF NOT EXISTS web_ai.disposition_pipeline (
    id              SERIAL PRIMARY KEY,
    name            VARCHAR(255) NOT NULL,
    city            VARCHAR(120),
    state           VARCHAR(40),
    units           INTEGER,
    price           BIGINT,            -- expected / asking sale price
    stage           VARCHAR(40),       -- evaluating|broker|onmarket|contract|diligence|closing|sold
    target          VARCHAR(60),       -- target close, e.g. "Q3 2026"
    type            VARCHAR(60),        -- asset class, e.g. "Class A"
    note            TEXT,
    property_code   INTEGER,            -- links to vw_property_source_of_truth.property_code
    broker          VARCHAR(160),
    buyer           VARCHAR(160),
    list_date       VARCHAR(40),
    earnest_money   BIGINT,
    inspection_days INTEGER,
    source_files    TEXT,
    created_at      TIMESTAMP DEFAULT NOW(),
    updated_at      TIMESTAMP DEFAULT NOW()
);
"""


class Command(BaseCommand):
    help = 'Create the web_ai.disposition_pipeline table (idempotent).'

    def handle(self, *args, **options):
        with connection.cursor() as cur:
            cur.execute(DDL)
        self.stdout.write(self.style.SUCCESS(
            'web_ai.disposition_pipeline is ready.'))
