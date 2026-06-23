"""Shared helpers for the Entra sign-in IP → site-visit inference pipeline.

Three management commands build on this module:
  * import_property_external_ips  — loads the weekly System Information Report
                                    into web_ai.property_external_ip
  * sync_entra_signins            — pulls Graph /auditLogs/signIns for the
                                    current RM/RVP/SVP roster into
                                    web_ai.entra_signin_log
  * sync_site_visits_from_ip      — joins the two and writes source='ip_match'
                                    SiteVisit rows

Design notes (approved item site-visit-detection-via-entra-signin-ip):
  * Strict rule: a sign-in counts as a visit ONLY if its external IP maps to
    EXACTLY ONE property. Shared/NAT/corporate/VPN IPs are dropped.
  * The corp-HQ / VPN exclusion list is configurable via the
    SITE_VISIT_IP_EXCLUDE env var / setting (comma-separated IPs).
"""
from __future__ import annotations

import contextlib
import socket
from datetime import datetime, timezone
from typing import Iterable, Optional

from django.conf import settings
from django.db import connection


# ── Persistent state dir (IP-report markers + last CSV) ───────────────────────

def get_ip_state_dir() -> str:
    """Writable dir for the property-IP-report state (dedup + alert markers and
    the last-downloaded CSV).

    OS-portable so the jobs run on the Linux prod app server (cron) as well as
    the Windows workstation:
      1. ``SITE_VISIT_IP_STATE_DIR`` env/setting if set;
      2. else the Windows ``Z:\\BI_Reports\\System Information`` share if it
         exists (workstation — preserves existing markers);
      3. else ``<BASE_DIR>/var/site_visit_ip`` (prod — survives git-pull deploys
         since these files are untracked).
    """
    import os
    from django.conf import settings

    d = getattr(settings, 'SITE_VISIT_IP_STATE_DIR', '') or os.environ.get('SITE_VISIT_IP_STATE_DIR', '')
    if not d:
        z = r'Z:\BI_Reports\System Information'
        d = z if os.path.isdir(z) else os.path.join(str(settings.BASE_DIR), 'var', 'site_visit_ip')
    os.makedirs(d, exist_ok=True)
    return d


# ── Tracked-leader roster ─────────────────────────────────────────────────────

def get_tracked_leader_emails() -> set[str]:
    """RM + RVP + SVP emails for the current portfolio.

    Same roster the Outlook sync uses (sync_site_visits._get_sync_emails):
    reads the separate "Regional VP" / "Senior VP" columns from the SOT,
    resolves names → emails via OllyEmployee, and drops the President mailbox.
    """
    from dashboard.site_visit_cadence import _find_email_by_full_name, get_president_email

    out: set[str] = set()
    with connection.cursor() as c:
        c.execute(
            '''
            SELECT DISTINCT regional_area_manager, "Regional VP", "Senior VP"
              FROM web_ai.vw_property_source_of_truth
             WHERE is_current_flag = 'Y'
            '''
        )
        for rm, rvp, svp in c.fetchall():
            for nm in (rm, rvp, svp):
                em = _find_email_by_full_name(nm) if nm else None
                if em:
                    out.add(em.lower())
    pres = get_president_email()
    if pres:
        out.discard(pres.lower())
    return out


# ── Excluded IPs (corp HQ / VPN / datacenter egress) ──────────────────────────

def get_excluded_ips() -> set[str]:
    """IPs that must never be attributed to a single property even if they
    happen to appear in the System Information Report (corp office, VPN, etc.).
    Configured via SITE_VISIT_IP_EXCLUDE (comma-separated)."""
    raw = getattr(settings, 'SITE_VISIT_IP_EXCLUDE', '') or ''
    return {ip.strip() for ip in raw.split(',') if ip.strip()}


def get_corporate_ips() -> set[str]:
    """External IPs whose report rows are ENTIRELY corporate/infra/unassigned
    (never tied to a real property) — corporate offices and VPN egress that must
    never count as a property visit. Computed dynamically each run from the site
    names, so it self-updates on every weekly import (no hardcoded IP list).

    Uses bool_and so an IP that ALSO appears on a real property row (a stray
    corp/unassigned device sharing a property's office IP) is NOT excluded — that
    IP legitimately belongs to the property."""
    with connection.cursor() as c:
        c.execute(
            r'''
            SELECT external_ip
              FROM web_ai.property_external_ip
             WHERE COALESCE(external_ip, '') <> ''
             GROUP BY external_ip
            HAVING bool_and(site_name ~* '^(corp|infra|unassigned)')
            '''
        )
        return {r[0].strip() for r in c.fetchall() if r[0]}


# IPs the report shows under multiple property codes but which we've confirmed
# belong to ONE property (the other codes are stray/lone devices on the same
# egress). Forces attribution despite the ambiguity. Add pairs as confirmed.
#   162.236.183.33 → 183 Olympus 7th Street Station (1 stray Forena Revelstoke
#   device shares this Fort Worth egress; 7 of 8 devices are 7th Street).
FORCED_IP_TO_CODE = {
    "162.236.183.33": 183,
}


# ── Unambiguous external-IP → property_code map ───────────────────────────────

def build_unambiguous_ip_map() -> dict[str, int]:
    """external_ip → property_code, keeping ONLY IPs that resolve to exactly one
    property (the strict rule), minus the configured exclusion list.

    An IP shared by two+ properties (NAT collision, shared ISP egress) is
    dropped — we never guess which property a sign-in belongs to — UNLESS it's
    in FORCED_IP_TO_CODE (a confirmed single-property attribution).

    Pure corporate/infra/unassigned IPs are always excluded.
    """
    excluded = get_excluded_ips() | get_corporate_ips()
    ip_to_codes: dict[str, set[int]] = {}
    with connection.cursor() as c:
        c.execute(
            '''
            SELECT external_ip, property_code
              FROM web_ai.property_external_ip
             WHERE property_code IS NOT NULL
               AND COALESCE(external_ip, '') <> ''
            '''
        )
        for ip, code in c.fetchall():
            ip = (ip or '').strip()
            if not ip or ip in excluded:
                continue
            ip_to_codes.setdefault(ip, set()).add(int(code))
    result = {ip: next(iter(codes)) for ip, codes in ip_to_codes.items() if len(codes) == 1}
    # Apply confirmed forced attributions (override ambiguity), unless excluded.
    for ip, code in FORCED_IP_TO_CODE.items():
        if ip not in excluded and ip in ip_to_codes:
            result[ip] = code
    return result


def ip_map_diagnostics() -> dict:
    """Counts for the verification step: how many IPs are unique vs. ambiguous
    vs. excluded. Read-only."""
    excluded = get_excluded_ips()
    ip_to_codes: dict[str, set[int]] = {}
    with connection.cursor() as c:
        c.execute(
            '''
            SELECT external_ip, property_code
              FROM web_ai.property_external_ip
             WHERE property_code IS NOT NULL AND COALESCE(external_ip, '') <> ''
            '''
        )
        for ip, code in c.fetchall():
            ip = (ip or '').strip()
            if ip:
                ip_to_codes.setdefault(ip, set()).add(int(code))
    unique = sum(1 for codes in ip_to_codes.values() if len(codes) == 1)
    ambiguous = sum(1 for codes in ip_to_codes.values() if len(codes) > 1)
    excluded_hits = sum(1 for ip in ip_to_codes if ip in excluded)
    return {
        'total_distinct_ips': len(ip_to_codes),
        'unique_ips': unique,
        'ambiguous_ips': ambiguous,
        'excluded_ips_configured': len(excluded),
        'excluded_ips_present_in_report': excluded_hits,
    }


# ── Lightweight ProcessRun tracking (Django side) ─────────────────────────────

@contextlib.contextmanager
def track_run(process_name: str, *, group: str = 'Site Visit',
              triggered_by: str = 'scheduler'):
    """Record a row in web_ai.process_run for the ETL monitor. Best-effort:
    tracking never breaks the wrapped job. Mirrors Scripts/process_tracker.py
    but uses the Django ORM since these run inside management commands.

    Usage:
        with track_run('sync_entra_signins') as run:
            ...
            run['rows'] = n
    """
    from dashboard.models import ProcessRun

    started = datetime.now(timezone.utc)
    state = {'rows': None}
    row: Optional[ProcessRun] = None
    try:
        row = ProcessRun.objects.create(
            process_name=process_name, process_group=group, status='running',
            started_at=started, triggered_by=triggered_by, host=socket.gethostname(),
        )
    except Exception:
        row = None  # tracking is best-effort

    try:
        yield state
    except Exception:
        # Capture the full traceback (not just str(exc)) so the ETL monitor shows
        # why the run failed, not just the exception's one-line message.
        import traceback
        _finish_run(row, started, 'failed', state.get('rows'),
                    traceback.format_exc()[-6000:])
        raise
    else:
        _finish_run(row, started, 'success', state.get('rows'), None)


def _finish_run(row, started, status, rows, error):
    if row is None:
        return
    try:
        finished = datetime.now(timezone.utc)
        row.status = status
        row.finished_at = finished
        row.duration_secs = (finished - started).total_seconds()
        row.rows_affected = rows
        row.exit_code = 0 if status == 'success' else 1
        row.error_message = error
        row.save(update_fields=[
            'status', 'finished_at', 'duration_secs', 'rows_affected',
            'exit_code', 'error_message',
        ])
    except Exception:
        pass  # best-effort
