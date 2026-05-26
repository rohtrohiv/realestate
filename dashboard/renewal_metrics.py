"""
Authoritative renewal-conversion calculation, shared by the Portfolio Overview
and the Renewal Tracker pages.

Single source of truth
-----------------------
`web_ai.vw_fact_lease_expiration_renewal` filtered to `import_type = 'Current'` —
the daily mirror of RealPage's "Lease Expiration Renewal Detail" report. Verified
on 2026-05-26 to match the RealPage report files for 69 of 75 properties exactly
(72/75 within +/-1; the remaining 3 are combined-property name mappings). The
underlying table `web_ai.fact_lease_expiration_renewal` and this view return
identical rows.

Why this module exists
----------------------
Before this, every page rolled its own renewal SQL and they disagreed. For May
2026 the Renewal Tracker counted renewals only over the ROAR offer snapshot
(~21% of expiring units) -> 148 renewed / 40.7%, while the Overview's LER-based
count gave 846 / 58.1% for the same month. Routing both pages through this one
function guarantees they count renewals the same way.

Rec 3 policy levers (deferred)
------------------------------
`EXCLUDE_EARLY_MOVEOUTS_DEFAULT` and the date range a caller passes are the two
business-rule knobs still open (early-move-out handling and reporting window).
They are parameters here precisely so that, once decided, the change is a single
edit rather than a rewrite across pages.
"""
from django.db import connection as _default_connection

# Whether a lease that physically moved out BEFORE the start of its scheduled
# expiration month still counts as an expiration ("Theresa rule").
#   True  -> exclude such early move-outs from the denominator (raises the rate;
#            this is the Portfolio Overview's current behavior).
#   False -> count every scheduled expiration (matches raw RealPage / LER).
EXCLUDE_EARLY_MOVEOUTS_DEFAULT = True

# Canonical source. Table and view are identical; the view is what the Tracker
# and Pipeline already query and what was verified against the RealPage files.
LER_SOURCE = "web_ai.vw_fact_lease_expiration_renewal"


def renewal_conversion(prop_codes, start_date, end_date, *,
                       exclude_early_moveouts=EXCLUDE_EARLY_MOVEOUTS_DEFAULT,
                       kpi_fallback=None, vfl_fallback=True,
                       recap_map=None, conn=None):
    """Renewal conversion (expirations, renewed, rate) over a lease-end date range.

    Args:
        prop_codes: iterable of property_code ints. The caller is responsible for
            Livcor/RLS exclusion and any recap-code expansion of this list.
        start_date, end_date: inclusive `lease_end_date` bounds (``date`` objects
            or ``'YYYY-MM-DD'`` strings).
        exclude_early_moveouts: see ``EXCLUDE_EARLY_MOVEOUTS_DEFAULT``.
        kpi_fallback: optional ``{property_code: (expirations, renewed)}`` used
            only for codes the LER feed has no rows for (reproduces the Overview's
            current-month KPI-table fallback). Keys are taken as-is (already
            recap-mapped by the caller).
        vfl_fallback: when True, for codes with renewed == 0 but expirations > 0,
            recover signed renewals from ``vw_fact_lease.renewal_start_date``.
        recap_map: optional ``{old_code: new_code}`` to fold old recap codes into
            new ones. Applied to LER and vw_fact_lease rows; does not change totals.
        conn: optional DB connection (defaults to ``django.db.connection``).

    Returns:
        ``{'expirations': int, 'renewed': int, 'rate': float,
           'per_prop': {code: (exp, ren)}}``
    """
    codes = sorted({int(c) for c in (prop_codes or [])})
    if not codes:
        return {'expirations': 0, 'renewed': 0, 'rate': 0.0, 'per_prop': {}}
    conn = conn or _default_connection
    recap_map = recap_map or {}
    ph = ','.join(['%s'] * len(codes))

    # ── 1. Authoritative LER decision counts ──
    if exclude_early_moveouts:
        early_join = f"""
            LEFT JOIN web_ai.fact_lease_report lr
                ON lr.site_id_property_unit_number = ler.site_id_property_unit_number
                AND lr."ScheduledLeaseEnd"::date = ler.lease_end_date
        """
        early_where = """
            AND (lr."ActualLeaseEnd" IS NULL
                 OR lr."ActualLeaseEnd"::date >= DATE_TRUNC('month', ler.lease_end_date))
        """
    else:
        early_join = ""
        early_where = ""

    sql = f"""
        SELECT SPLIT_PART(ler.site_id_property_unit_number, '-', 2)::int AS prop_code,
               COUNT(*) AS expirations,
               COUNT(*) FILTER (WHERE ler.decision = 'Renewed') AS renewed
        FROM {LER_SOURCE} ler
        {early_join}
        WHERE ler.import_type = 'Current'
          AND ler.lease_end_date >= %s AND ler.lease_end_date <= %s
          AND SPLIT_PART(ler.site_id_property_unit_number, '-', 2)::int IN ({ph})
          {early_where}
        GROUP BY prop_code
    """
    per_prop = {}
    with conn.cursor() as cur:
        cur.execute(sql, [start_date, end_date] + codes)
        for code, exp, ren in cur.fetchall():
            code = recap_map.get(int(code), int(code))
            e0, r0 = per_prop.get(code, (0, 0))
            per_prop[code] = (e0 + int(exp), r0 + int(ren))

    # ── 2. KPI fallback for codes the LER feed has no rows for ──
    if kpi_fallback:
        for code, (kexp, kren) in kpi_fallback.items():
            code = int(code)
            if per_prop.get(code, (0, 0))[0] == 0 and kexp:
                per_prop[code] = (int(kexp), int(kren))

    # ── 3. vw_fact_lease fallback: recover renewals the decision feed missed ──
    if vfl_fallback:
        zero_codes = [c for c, (e, r) in per_prop.items() if r == 0 and e > 0]
        if zero_codes:
            rev = {v: k for k, v in recap_map.items()}
            lookup = list(zero_codes)
            for c in zero_codes:
                oc = rev.get(c)
                if oc and oc not in lookup:
                    lookup.append(oc)
            vph = ','.join(['%s'] * len(lookup))
            try:
                with conn.cursor() as cur:
                    cur.execute(f"""
                        SELECT SPLIT_PART(site_id_property_unit_number, '-', 2)::int AS prop_code,
                               COUNT(*) AS ren_count
                        FROM web_ai.vw_fact_lease
                        WHERE SPLIT_PART(site_id_property_unit_number, '-', 2)::int IN ({vph})
                          AND lease_end_date >= %s AND lease_end_date <= %s
                          AND renewal_start_date IS NOT NULL
                          AND occupancy_status IN ('Current resident', 'Former resident')
                          AND (moved_out_date IS NULL OR moved_out_date >= %s)
                        GROUP BY prop_code
                    """, lookup + [start_date, end_date, start_date])
                    for code, rc in cur.fetchall():
                        code = recap_map.get(int(code), int(code))
                        if code in per_prop and per_prop[code][1] == 0:
                            per_prop[code] = (per_prop[code][0], int(rc))
            except Exception:
                # Fallback is best-effort; never let it break the primary count.
                pass

    expirations = sum(e for e, r in per_prop.values())
    renewed = sum(r for e, r in per_prop.values())
    rate = round(renewed / expirations * 100, 1) if expirations else 0.0
    return {'expirations': expirations, 'renewed': renewed,
            'rate': rate, 'per_prop': per_prop}
