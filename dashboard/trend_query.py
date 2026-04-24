"""Trend-chart cache I/O helpers.

Row-level cache for kpi_trends_api and overview_trends_api to turn ~60s
cold loads into ~1-3s. See approved pipeline item slow-trend-charts and
notes/execution_deviations_20260424.md for the minimally-invasive pattern:
keep existing endpoint live-query logic intact, add a read-front-door at
the top and a write-after-compute hook before the final return.

revenue_trend_api is intentionally NOT cached here (per deviation D4 —
per-property endpoint, different cache dimensionality needed; follow-up
item will tackle it).
"""
from __future__ import annotations

import hashlib
import logging
from calendar import monthrange
from datetime import date, datetime
from typing import Iterable

from django.utils import timezone

from dashboard.models import TrendChartCache

log = logging.getLogger(__name__)

METRICS_BY_PREFIX = {
    "kpi_": [
        "kpi_occupancy", "kpi_revenue", "kpi_expense", "kpi_renewal",
        "kpi_trade_out", "kpi_exposure", "kpi_delinquency",
        "kpi_service_req", "kpi_turn_time",
    ],
    "overview_": [
        "overview_revenue", "overview_occupancy", "overview_rent_analysis",
    ],
}


def compute_rls_hash(allowed_property_numbers, allowed_property_names) -> str:
    """Match the endpoint's own `_rls_hash` exactly.

    Admin users have allowed_property_numbers=None and allowed_property_names=None
    → hash of 'N:*|M:*'. Scoped users get sorted lists. See
    dashboard/views.py:24396-24405 (kpi_trends_api) for the canonical source.
    """
    parts = []
    if allowed_property_numbers is not None:
        parts.append('N:' + ','.join(str(n) for n in sorted(allowed_property_numbers)))
    else:
        parts.append('N:*')
    if allowed_property_names is not None:
        parts.append('M:' + ','.join(sorted(allowed_property_names)))
    else:
        parts.append('M:*')
    return hashlib.md5('|'.join(parts).encode()).hexdigest()[:12]


def month_end_list(as_of: str | None, months: int) -> list[date]:
    """Last `months` month-end dates ending at as_of (or today). Central TZ."""
    today = timezone.localdate()
    if as_of:
        try:
            today = datetime.strptime(as_of, "%Y-%m-%d").date()
        except ValueError:
            pass
    y, m = today.year, today.month
    out: list[date] = []
    for _ in range(months):
        out.append(date(y, m, monthrange(y, m)[1]))
        y, m = (y - 1, 12) if m == 1 else (y, m - 1)
    return sorted(out)


def cache_read(metric_prefix: str, rls_hash: str, state_filter: str,
               as_of_mode: str, month_ends: list[date]) -> dict:
    """{month_end: {metric: value_dict}}. Empty on errors."""
    try:
        rows = TrendChartCache.objects.filter(
            metric__startswith=metric_prefix,
            rls_hash=rls_hash,
            state_filter=state_filter,
            as_of_mode=as_of_mode,
            month_end__in=month_ends,
        ).values("metric", "month_end", "value")
        out: dict = {}
        for r in rows:
            out.setdefault(r["month_end"], {})[r["metric"]] = r["value"]
        return out
    except Exception as e:
        log.warning("trend_query.cache_read failed: %s", e)
        return {}


def cache_write(rows: list[dict]) -> None:
    """Upsert. Each row: metric, month_end, rls_hash, state_filter, as_of_mode,
    value, is_final, property_numbers, property_names. Best-effort — never
    raises into caller."""
    if not rows:
        return
    try:
        TrendChartCache.objects.bulk_create(
            [TrendChartCache(**r) for r in rows],
            update_conflicts=True,
            update_fields=[
                "value", "refreshed_ts", "is_final",
                "property_numbers", "property_names",
            ],
            unique_fields=["metric", "month_end", "rls_hash",
                           "state_filter", "as_of_mode"],
        )
    except Exception as e:
        log.warning("trend_query.cache_write failed: %s", e)


def fully_cached(cached_by_month: dict, month_ends: list[date], prefix: str) -> bool:
    expected = set(METRICS_BY_PREFIX[prefix])
    return all(
        set(cached_by_month.get(m, {}).keys()) >= expected
        for m in month_ends
    )


# ── KPI response ↔ rows ──────────────────────────────────────────────────────
# kpi_trends_api returns:
#   {labels:[str], series:{<short>:[{...},...]}, as_of:str, is_partial_month:bool, partial_through:str|None}
# where series keys drop the 'kpi_' prefix.

def kpi_response_to_rows(response: dict, month_ends: list[date],
                         rls_hash: str, state_filter: str, as_of_mode: str,
                         property_numbers: list, property_names: list) -> list[dict]:
    """Decompose a kpi_trends_api JSON response into cache rows."""
    series = response.get("series") or {}
    rows = []
    # Pair each month_end with its index into the response labels (same order,
    # sorted oldest-first by month_end_list convention).
    for idx, me in enumerate(month_ends):
        for short_name in [m[len("kpi_"):] for m in METRICS_BY_PREFIX["kpi_"]]:
            metric = "kpi_" + short_name
            arr = series.get(short_name) or []
            if idx >= len(arr):
                continue
            value = arr[idx]
            if value is None:
                value = {}
            # Enrich last month's kpi_revenue with partial flags so assemble
                # can reconstruct as_of / partial_through.
            if metric == "kpi_revenue" and idx == len(month_ends) - 1:
                if isinstance(value, dict):
                    value = {
                        **value,
                        "is_partial": bool(response.get("is_partial_month")),
                        "as_of_date": response.get("as_of") or "",
                    }
            rows.append({
                "metric": metric,
                "month_end": me,
                "rls_hash": rls_hash,
                "state_filter": state_filter,
                "as_of_mode": as_of_mode,
                "value": value,
                "is_final": False,
                "property_numbers": property_numbers or [],
                "property_names": property_names or [],
            })
    return rows


def assemble_kpi_response(cached_by_month: dict, month_ends: list[date]) -> dict:
    labels = [me.strftime("%b %Y") for me in month_ends]
    series: dict = {}
    for metric in METRICS_BY_PREFIX["kpi_"]:
        short = metric[len("kpi_"):]
        series[short] = [cached_by_month.get(me, {}).get(metric, {}) for me in month_ends]
    last_rev = (cached_by_month.get(month_ends[-1], {}).get("kpi_revenue", {})
                if month_ends else {})
    is_partial = bool(last_rev.get("is_partial", False))
    as_of_date = last_rev.get("as_of_date") or (
        month_ends[-1].strftime("%m-%d-%Y") if month_ends else ""
    )
    return {
        "labels": labels,
        "series": series,
        "as_of": as_of_date,
        "is_partial_month": is_partial,
        "partial_through": as_of_date if is_partial else None,
    }


# ── Overview response ↔ rows ─────────────────────────────────────────────────
# overview_trends_api returns:
#   {revenue_trend:{labels:[str],data:[float]}, occupancy_trend:{labels:[str],data:[float]},
#    rent_analysis:{labels:[str],effective_rent:[float],gross_rent:[float],vacancy_cost:[float],concessions:[float]},
#    months:[str]}

def overview_response_to_rows(response: dict, month_ends: list[date],
                              rls_hash: str, state_filter: str, as_of_mode: str,
                              property_numbers: list, property_names: list) -> list[dict]:
    rev = (response.get("revenue_trend") or {}).get("data") or []
    occ = (response.get("occupancy_trend") or {}).get("data") or []
    ra = response.get("rent_analysis") or {}
    eff = ra.get("effective_rent") or []
    gross = ra.get("gross_rent") or []
    vac = ra.get("vacancy_cost") or []
    conc = ra.get("concessions") or []
    rows = []
    for idx, me in enumerate(month_ends):
        base = {
            "rls_hash": rls_hash,
            "state_filter": state_filter,
            "as_of_mode": as_of_mode,
            "is_final": False,
            "property_numbers": property_numbers or [],
            "property_names": property_names or [],
            "month_end": me,
        }
        if idx < len(rev):
            rows.append({**base, "metric": "overview_revenue",
                         "value": {"total": float(rev[idx] or 0)}})
        if idx < len(occ):
            rows.append({**base, "metric": "overview_occupancy",
                         "value": {"pct": float(occ[idx] or 0)}})
        rows.append({**base, "metric": "overview_rent_analysis", "value": {
            "effective_rent": float(eff[idx]) if idx < len(eff) else 0,
            "gross_rent": float(gross[idx]) if idx < len(gross) else 0,
            "vacancy_cost": float(vac[idx]) if idx < len(vac) else 0,
            "concessions": float(conc[idx]) if idx < len(conc) else 0,
        }})
    return rows


def assemble_overview_response(cached_by_month: dict, month_ends: list[date]) -> dict:
    labels = [me.strftime("%b %Y") for me in month_ends]
    rev_data = [float(cached_by_month.get(me, {}).get("overview_revenue", {}).get("total", 0))
                for me in month_ends]
    occ_data = [float(cached_by_month.get(me, {}).get("overview_occupancy", {}).get("pct", 0))
                for me in month_ends]
    rent_vals = [cached_by_month.get(me, {}).get("overview_rent_analysis", {})
                 for me in month_ends]
    return {
        "revenue_trend":   {"labels": labels, "data": rev_data},
        "occupancy_trend": {"labels": labels, "data": occ_data},
        "rent_analysis": {
            "labels": labels,
            "effective_rent": [float(r.get("effective_rent", 0)) for r in rent_vals],
            "gross_rent":     [float(r.get("gross_rent", 0)) for r in rent_vals],
            "vacancy_cost":   [float(r.get("vacancy_cost", 0)) for r in rent_vals],
            "concessions":    [float(r.get("concessions", 0)) for r in rent_vals],
        },
        "months": labels,
    }
