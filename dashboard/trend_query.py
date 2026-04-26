"""Shared trend-query helpers for /api/kpi-trends/ and /api/overview-trends/.

V1 caching strategy: one TrendChartCache row per (endpoint, request-shape).

`request-shape` = (rls_hash, state_filter, as_of, months_param). The full
endpoint response payload lives in `value`. The `month_end` column anchors
each row to the last month covered by the request (deterministic without
running the live compute) so the unique key is well-formed.

This is coarser than the README §2 design (one row per metric per month
per context) but ships a substantial speedup with a tiny refactor footprint.
A future iteration can split rows per-month for incremental refresh.

Provides:
- compute_rls_hash(request) / compute_rls_hash_from_scope(nums, names)
  matching dashboard/views.py:24396-24405 byte-for-byte (admin = 'N:*|M:*').
- TrendChartCache I/O: cache_read_payload / cache_write_payload.
- cache_anchor_month_end(as_of): deterministic anchor month_end given
  the as_of param ('' → today's month-end, 'YYYY-MM-DD' → that date's
  month-end). No DB query needed.

Reference: Z:/app/Approved/slow-trend-charts/README.md
Deviations from README §5: see notes/execution_deviations_20260424.md.
"""
from __future__ import annotations

import hashlib
import logging
from calendar import monthrange
from datetime import date, datetime

from django.utils import timezone

from dashboard.models import TrendChartCache

log = logging.getLogger(__name__)

KPI_METRIC = "kpi_payload_v1"
OVERVIEW_METRIC = "overview_payload_v1"


# ── RLS hash ──────────────────────────────────────────────────────────
def compute_rls_hash(request) -> str:
    """12-char MD5 prefix matching dashboard/views.py:24396-24405.

    Admin (allowed_*=None) collapses to 'N:*' / 'M:*' sentinels; otherwise
    it's the sorted comma-joined list of property numbers/names.
    """
    from dashboard.views import _get_user_property_access
    nums, names = _get_user_property_access(request)
    return compute_rls_hash_from_scope(nums, names)


def compute_rls_hash_from_scope(nums, names) -> str:
    """For the refresh command. nums=None / names=None means admin."""
    parts = []
    if nums is None:
        parts.append("N:*")
    else:
        parts.append("N:" + ",".join(str(n) for n in sorted(nums)))
    if names is None:
        parts.append("M:*")
    else:
        parts.append("M:" + ",".join(sorted(names)))
    return hashlib.md5("|".join(parts).encode()).hexdigest()[:12]


# ── Anchor month-end (deterministic, no DB query) ─────────────────────
def cache_anchor_month_end(as_of: str | None) -> date:
    """Return the month-end date used as the cache row's anchor.

    Empty/invalid as_of → today's month-end. as_of='YYYY-MM-DD' → that
    date's month-end. The anchor is deterministic so cache reads don't
    need a DB query first.
    """
    today = timezone.localdate()
    if as_of:
        try:
            today = datetime.strptime(as_of, "%Y-%m-%d").date()
        except (ValueError, TypeError):
            pass
    return date(today.year, today.month, monthrange(today.year, today.month)[1])


def build_as_of_mode(
    as_of: str | None,
    months_param: str | None,
    metric: str | None = None,
) -> str:
    """Stable cache-key fragment encoding the as_of, months, and (optional)
    metric params. Backward-compatible: when `metric` is empty/None the output
    matches the pre-metric implementation, so existing cache rows continue to
    serve full-mode reads.
    """
    months = (months_param or "").strip() or "_default"
    base = f"asof-{as_of}__m={months}" if as_of else f"current__m={months}"
    metric = (metric or "").strip().lower()
    return f"{base}__metric={metric}" if metric else base


# ── Cache I/O ────────────────────────────────────────────────────────
def cache_read_payload(
    metric: str,
    rls_hash: str,
    state_filter: str,
    as_of_mode: str,
    anchor_month_end: date,
    max_age_seconds: int | None = None,
):
    """Return the cached value dict, or None if no row / stale / error.

    Best-effort: any exception → None and the caller falls through to
    live compute.
    """
    try:
        row = TrendChartCache.objects.filter(
            metric=metric,
            rls_hash=rls_hash,
            state_filter=state_filter,
            as_of_mode=as_of_mode,
            month_end=anchor_month_end,
        ).only("value", "refreshed_ts").first()
        if row is None:
            return None
        if max_age_seconds is not None and row.refreshed_ts is not None:
            age = (timezone.now() - row.refreshed_ts).total_seconds()
            if age > max_age_seconds:
                return None
        return row.value
    except Exception as e:  # pragma: no cover — best-effort
        log.warning("cache_read_payload(%s) failed: %s", metric, e)
        return None


def cache_write_payload(
    metric: str,
    rls_hash: str,
    state_filter: str,
    as_of_mode: str,
    anchor_month_end: date,
    payload: dict,
    property_numbers,
    property_names,
    is_final: bool = False,
) -> bool:
    """Upsert one cache row. Returns True on success. Best-effort."""
    try:
        TrendChartCache.objects.update_or_create(
            metric=metric,
            month_end=anchor_month_end,
            rls_hash=rls_hash,
            state_filter=state_filter,
            as_of_mode=as_of_mode,
            defaults={
                "property_numbers": list(property_numbers or []),
                "property_names": list(property_names or []),
                "value": payload,
                "is_final": bool(is_final),
            },
        )
        return True
    except Exception as e:  # pragma: no cover — best-effort
        log.warning("cache_write_payload(%s) failed: %s", metric, e)
        return False
