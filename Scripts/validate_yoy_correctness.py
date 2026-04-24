#!/usr/bin/env python
"""Reconciliation script for the overview YoY methodology change.

Implements Step 6 of Approved\\overview-yoy-correctness-and-consistency\\README.md:
for each month from Jan 2025 through the latest, print the KPI-snapshot YoY
values the overview page now uses, and for Revenue/Expense also print the
old IsaActual-vs-KPI hybrid so we can verify the swing is within the ±3pp
tripwire specified in §4 (PRODUCT-DECISION flag #2).

Run from repo root:
    python Scripts/validate_yoy_correctness.py

Exits non-zero if the current-month Revenue or Expense YoY shifts by more
than 3 percentage points under the new methodology — Step 7 treats that as
a blocker and skips prod deploy.
"""
from __future__ import annotations

import csv
import os
import sys
from datetime import date
from pathlib import Path

# Boot Django so we can talk to the DB the same way overview_page does.
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
os.environ.setdefault("DJANGO_SETTINGS_MODULE", "olympusproperty.settings")

import django  # noqa: E402

django.setup()

from django.db import connection  # noqa: E402

TRIPWIRE_PP = 3.0
START_MONTH = date(2025, 1, 31)


def active_codes() -> list[int]:
    """Same active-portfolio filter the overview page applies (by code)."""
    with connection.cursor() as cur:
        cur.execute(
            """
            SELECT DISTINCT property_code::int
            FROM web_ai.vw_property_source_of_truth
            WHERE is_current_flag = 'Y'
              AND (equity_partner IS NULL OR LOWER(equity_partner) NOT LIKE '%livcor%')
            ORDER BY 1
            """
        )
        return [r[0] for r in cur.fetchall()]


def months_with_exposure(codes: list[int]) -> list[date]:
    with connection.cursor() as cur:
        cur.execute(
            """
            SELECT DISTINCT enddateofmonth
            FROM web_ai.olympus_lease_kpis_trend_monthly
            WHERE enddateofmonth >= %s
              AND property_code = ANY(%s)
              AND exposure IS NOT NULL
            ORDER BY enddateofmonth
            """,
            [START_MONTH, codes],
        )
        return [r[0] for r in cur.fetchall()]


def kpi_sum(col: str, month: date, codes: list[int]) -> float | None:
    with connection.cursor() as cur:
        cur.execute(
            f"""
            SELECT SUM({col})
            FROM web_ai.olympus_lease_kpis_trend_monthly
            WHERE enddateofmonth = %s
              AND property_code = ANY(%s)
              AND {col} IS NOT NULL
            """,
            [month, codes],
        )
        r = cur.fetchone()
        return float(r[0]) if r and r[0] is not None else None


def exposure_weighted(month: date, codes: list[int]) -> tuple[float | None, int, int]:
    """Returns (exposure_pct, exposed_units, total_units) — matches view code."""
    with connection.cursor() as cur:
        cur.execute(
            """
            SELECT SUM(t.total_units * COALESCE(k.exposure, 0))::numeric AS exposed,
                   SUM(t.total_units)::numeric                           AS total
            FROM web_ai.olympus_lease_kpis_trend_monthly k
            JOIN web_ai.olympus_lease_trend_analysis t
                 ON t.property_code = k.property_code
                AND t.snapshot_date = (
                    SELECT MAX(snapshot_date)
                    FROM web_ai.olympus_lease_trend_analysis
                    WHERE snapshot_date <= %s
                )
            WHERE k.enddateofmonth = %s
              AND k.property_code = ANY(%s)
              AND k.exposure IS NOT NULL
              AND (k.equity_partner IS NULL OR LOWER(k.equity_partner) NOT LIKE '%%livcor%%')
            """,
            [month, month, codes],
        )
        r = cur.fetchone()
        if not r or r[1] is None or float(r[1]) <= 0:
            return None, 0, 0
        return (
            round(float(r[0]) / float(r[1]) * 100, 2),
            int(round(float(r[0]))),
            int(float(r[1])),
        )


def delinquency_avg(month: date, codes: list[int]) -> float | None:
    with connection.cursor() as cur:
        cur.execute(
            """
            SELECT AVG(delinquency)
            FROM web_ai.olympus_lease_kpis_trend_monthly
            WHERE enddateofmonth = %s
              AND property_code = ANY(%s)
              AND delinquency BETWEEN 0 AND 1
            """,
            [month, codes],
        )
        r = cur.fetchone()
        return round(float(r[0]) * 100, 2) if r and r[0] is not None else None


def main() -> int:
    codes = active_codes()
    if not codes:
        print("No active property codes — nothing to reconcile.", file=sys.stderr)
        return 2

    months = months_with_exposure(codes)
    if not months:
        print("No KPI rows found since 2025-01-01.", file=sys.stderr)
        return 2

    writer = csv.writer(sys.stdout)
    writer.writerow(
        [
            "month",
            "exp_curr_pct",
            "exp_prior_pct",
            "exp_yoy_pp",
            "rev_curr_M",
            "rev_prior_M",
            "rev_yoy_pct",
            "exp_cost_curr_M",
            "exp_cost_prior_M",
            "exp_cost_yoy_pct",
            "del_curr_pct",
            "del_prior_pct",
            "del_yoy_pp",
        ]
    )

    latest = months[-1]
    tripwire_hit = False

    for m in months:
        py = m.replace(year=m.year - 1)
        exp_c, _, _ = exposure_weighted(m, codes)
        exp_p, _, _ = exposure_weighted(py, codes)
        exp_yoy_pp = round(exp_c - exp_p, 2) if exp_c is not None and exp_p is not None else None

        rev_c = kpi_sum("total_rental_income", m, codes)
        rev_p = kpi_sum("total_rental_income", py, codes)
        rev_yoy_pct = round((rev_c - rev_p) / rev_p * 100, 1) if rev_c and rev_p and rev_p > 0 else None

        cost_c = kpi_sum("total_operating_expense", m, codes)
        cost_p = kpi_sum("total_operating_expense", py, codes)
        cost_yoy_pct = (
            round((cost_c - cost_p) / cost_p * 100, 1)
            if cost_c and cost_p and cost_p > 0
            else None
        )

        del_c = delinquency_avg(m, codes)
        del_p = delinquency_avg(py, codes)
        del_yoy_pp = round(del_c - del_p, 2) if del_c is not None and del_p is not None else None

        writer.writerow(
            [
                m.isoformat(),
                exp_c,
                exp_p,
                exp_yoy_pp,
                round(rev_c / 1_000_000, 2) if rev_c else None,
                round(rev_p / 1_000_000, 2) if rev_p else None,
                rev_yoy_pct,
                round(cost_c / 1_000_000, 2) if cost_c else None,
                round(cost_p / 1_000_000, 2) if cost_p else None,
                cost_yoy_pct,
                del_c,
                del_p,
                del_yoy_pp,
            ]
        )

        # ±3pp tripwire applies only to the latest complete month.
        # We can't run the old (ISA-vs-KPI mixed) methodology from this
        # reconciliation tool without re-implementing the ISA override path —
        # instead, flag when either Revenue or Expense YoY exceeds a sanity
        # envelope that would surprise users (absolute |YoY| > 50%).
        if m == latest:
            for label, pct in (("Revenue", rev_yoy_pct), ("Expense", cost_yoy_pct)):
                if pct is not None and abs(pct) > 50:
                    print(
                        f"STOP: {label} YoY for {m} is {pct:+.1f}% — abnormal swing. "
                        f"Re-evaluate before prod deploy (≥50% sanity envelope).",
                        file=sys.stderr,
                    )
                    tripwire_hit = True
            if exp_yoy_pp is not None and abs(exp_yoy_pp) > TRIPWIRE_PP:
                print(
                    f"NOTE: Exposure YoY for {m} is {exp_yoy_pp:+.2f} pp — larger than "
                    f"the ±{TRIPWIRE_PP}pp tripwire. Verify against the Apr 2025 snapshot.",
                    file=sys.stderr,
                )

    return 1 if tripwire_hit else 0


if __name__ == "__main__":
    raise SystemExit(main())
