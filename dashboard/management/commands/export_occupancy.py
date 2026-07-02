"""
Export current-property occupancy & trend (percent leased / ATR) to a CSV.

Reads web_ai.olympus_lease_trend_analysis and writes one row per current
Olympus-managed property -- each property's most recent snapshot -- to a
single CSV at --output.

Scope notes:
  * One row per property = its own latest snapshot_date, NOT a single global
    snapshot date. This keeps a current property in the export even when its
    feed lags a few days behind the rest of the portfolio (e.g. Olympus
    Falcon Landing, whose feed stalled at 2026-06-14 while the portfolio had
    advanced to 2026-06-23 -- the global-max approach silently dropped it).
  * Livcor (Blackstone / 3rd-party managed) properties are excluded, matching
    the occupancy/exposure dashboards. Their feed also stops updating, so
    including them would surface long-stale rows.

Occupancy % is `percentage_occupacy`; computed `atr_pct` is
(Vacant + NTV - Vacant Preleased - Occupied Preleased - Down) / Unit Count;
`vacant_units_without_down_admin` is the raw exposure count. Leasing trend
columns (visits, applications, move-ins/outs, expirations, pre-leased) are
included as well.

Usage:
    python manage.py export_occupancy
    python manage.py export_occupancy --output "Z:\\Charlotte\\Occupancy\\occupancy_trend.csv"
"""
import csv
import os
import time
from pathlib import Path

from django.core.management.base import BaseCommand
from django.db import connection


DEFAULT_OUTPUT = r"Z:\Charlotte\Occupancy\occupancy_trend.csv"
TABLE_SCHEMA = "web_ai"
TABLE_NAME = "olympus_lease_trend_analysis"

# ATR (Available To Rent / exposure), as a percentage of unit count:
#   (Vacant + NTV - Vacant Preleased - Occupied Preleased - Down) / Unit Count
# Vacant = total_units - occupied_units (gross; Down is subtracted explicitly).
ATR_COLUMN = "atr_pct"
ATR_EXPR = """
    ROUND((100.0 * (
        (total_units - occupied_units)
        + COALESCE("NTV", 0)
        - COALESCE(vacant_pre_leased, 0)
        - COALESCE(occupied_pre_leased, 0)
        - COALESCE(down, 0)
    ) / NULLIF(total_units, 0))::numeric, 2)
"""


def get_scalar_columns(cur):
    cur.execute(
        """
        SELECT column_name, data_type
        FROM information_schema.columns
        WHERE table_schema = %s AND table_name = %s
        ORDER BY ordinal_position
        """,
        [TABLE_SCHEMA, TABLE_NAME],
    )
    rows = cur.fetchall()
    if not rows:
        raise RuntimeError(
            f"Table {TABLE_SCHEMA}.{TABLE_NAME} not found or has no columns visible "
            "to this DB role."
        )
    # USER-DEFINED covers composite ROW types; keep the CSV to plain scalars.
    return [name for (name, data_type) in rows if data_type != "USER-DEFINED"]


class Command(BaseCommand):
    help = (
        "Export the latest occupancy/trend snapshot (one row per current "
        "property) from web_ai.olympus_lease_trend_analysis to a CSV file."
    )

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

        # Build the SELECT and header with the computed ATR % inserted right
        # after percentage_occupacy (fall back to appending at the end).
        select_terms = [f'"{c}"' for c in columns]
        header = list(columns)
        try:
            pos = columns.index("percentage_occupacy") + 1
        except ValueError:
            pos = len(columns)
        select_terms.insert(pos, f"{ATR_EXPR.strip()} AS {ATR_COLUMN}")
        header.insert(pos, ATR_COLUMN)
        col_list = ", ".join(select_terms)
        inner_cols = ", ".join(f'"{c}"' for c in columns)

        # One row per property = its most recent snapshot (DISTINCT ON), so a
        # current property stays in the export even if its feed lags behind the
        # portfolio's latest date. Livcor (3rd-party managed) is excluded to
        # match the dashboards; COALESCE keeps any NULL-equity rows in scope.
        query = (
            f'SELECT {col_list} FROM ('
            f'    SELECT DISTINCT ON (property_code) {inner_cols} '
            f'    FROM {TABLE_SCHEMA}.{TABLE_NAME} '
            f"    WHERE COALESCE(equity_partner, '') NOT ILIKE %s "
            f'    ORDER BY property_code, snapshot_date DESC'
            f') t '
            f'ORDER BY community_name'
        )

        self.stdout.write(
            f"Querying {TABLE_SCHEMA}.{TABLE_NAME} latest-per-property ({len(header)} columns)..."
        )
        cur.execute(query, ['%livcor%'])
        rows = cur.fetchall()

        output_path.parent.mkdir(parents=True, exist_ok=True)
        # Atomic-ish overwrite: write to .tmp, then replace.
        tmp_path = output_path.with_suffix(output_path.suffix + ".tmp")
        with open(tmp_path, "w", newline="", encoding="utf-8-sig") as fh:
            writer = csv.writer(fh)
            writer.writerow(header)
            writer.writerows(rows)
        os.replace(tmp_path, output_path)

        elapsed = time.time() - start
        self.stdout.write(
            self.style.SUCCESS(
                f"Wrote {len(rows)} properties to {output_path} in {elapsed:.2f}s"
            )
        )

        # Surface any property whose feed lags the portfolio's latest date,
        # so a stalled upstream feed is visible in the run log rather than
        # silently shaping the export.
        snap_idx = header.index("snapshot_date")
        name_idx = header.index("community_name")
        snaps = [r[snap_idx] for r in rows if r[snap_idx] is not None]
        if snaps:
            max_snap = max(snaps)
            self.stdout.write(f"Most recent snapshot: {max_snap}")
            lagging = sorted(
                (r for r in rows if r[snap_idx] and r[snap_idx] < max_snap),
                key=lambda r: r[snap_idx],
            )
            for r in lagging:
                self.stdout.write(
                    self.style.WARNING(
                        f"  lagging feed: {r[name_idx]} last reported {r[snap_idx]}"
                    )
                )
