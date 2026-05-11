"""
Export the property Source of Truth view to a CSV file.

Reads web_ai.vw_property_source_of_truth and writes every (non-composite)
column to a CSV at --output. Composite ROW columns in the view (e.g. the
embedded `reop` record) are skipped to keep the CSV clean.

Usage:
    python manage.py export_sot
    python manage.py export_sot --output "Z:\\Charlotte\\SOT\\sot.csv"
"""
import csv
import os
import sys
import time
from pathlib import Path

from django.core.management.base import BaseCommand
from django.db import connection


DEFAULT_OUTPUT = r"Z:\Charlotte\SOT\property_source_of_truth.csv"
VIEW_SCHEMA = "web_ai"
VIEW_NAME = "vw_property_source_of_truth"


def get_scalar_columns(cur):
    cur.execute(
        """
        SELECT column_name, data_type
        FROM information_schema.columns
        WHERE table_schema = %s AND table_name = %s
        ORDER BY ordinal_position
        """,
        [VIEW_SCHEMA, VIEW_NAME],
    )
    rows = cur.fetchall()
    if not rows:
        raise RuntimeError(
            f"View {VIEW_SCHEMA}.{VIEW_NAME} not found or has no columns visible "
            "to this DB role."
        )
    # USER-DEFINED covers composite ROW types like the embedded `reop` record.
    return [name for (name, data_type) in rows if data_type != "USER-DEFINED"]


class Command(BaseCommand):
    help = "Export web_ai.vw_property_source_of_truth to a CSV file."

    def add_arguments(self, parser):
        parser.add_argument(
            "--output",
            default=DEFAULT_OUTPUT,
            help=f"Destination CSV path. Default: {DEFAULT_OUTPUT}",
        )

    def handle(self, *args, **options):
        output_path = Path(options["output"])
        start = time.time()

        cur = connection.cursor()
        columns = get_scalar_columns(cur)
        col_list = ", ".join(f'"{c}"' for c in columns)
        query = f'SELECT {col_list} FROM {VIEW_SCHEMA}.{VIEW_NAME}'

        self.stdout.write(f"Querying {VIEW_SCHEMA}.{VIEW_NAME} ({len(columns)} columns)...")
        cur.execute(query)
        rows = cur.fetchall()

        output_path.parent.mkdir(parents=True, exist_ok=True)
        # Atomic-ish overwrite: write to .tmp, then replace.
        tmp_path = output_path.with_suffix(output_path.suffix + ".tmp")
        with open(tmp_path, "w", newline="", encoding="utf-8-sig") as fh:
            writer = csv.writer(fh)
            writer.writerow(columns)
            writer.writerows(rows)
        os.replace(tmp_path, output_path)

        elapsed = time.time() - start
        self.stdout.write(
            self.style.SUCCESS(
                f"Wrote {len(rows)} rows to {output_path} in {elapsed:.2f}s"
            )
        )
