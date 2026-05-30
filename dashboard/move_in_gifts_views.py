"""
Move-In Gift Fulfillment (Loop & Tie) Views
============================================
Helper functions for the move-in gifts page.
"""
import os
import glob
import re
from datetime import datetime, timedelta


def _move_in_gifts_get_new_residents(last_batch_date):
    """Query new move-ins from RealPage since last batch date."""
    from django.db import connection
    new_residents = []
    try:
        with connection.cursor() as cur:
            cur.execute("""
                SELECT c.first_name, c.last_name, c.email, c.home_phone,
                       c.resident_member_id, c.unit_number, c.property_name,
                       c.relationship_household_status, c.resident_since,
                       c.site_id_property_unit_number
                FROM analytics.dim_contact_level_details c
                WHERE c.contact_level_status = 'Current Resident'
                AND c.relationship_household_status = 'Head of household'
                AND c.resident_since > %s
                AND c.resident_since IS NOT NULL
                ORDER BY c.resident_since DESC, c.property_name
            """, [last_batch_date])
            cols = [d[0] for d in cur.description]
            # Dedup on resident_member_id: RealPage replicates the same
            # resident under multiple internal site-block codes
            # (e.g., 4792391-354-2047 vs 4792391-357-2047 at Olympus
            # Alameda Phase II) for building-level reporting, so a single
            # head-of-household can land twice with identical name/email/
            # move-in. Keep the first row per member_id.
            seen_member_ids = set()
            for row in cur.fetchall():
                d = dict(zip(cols, row))
                member_id = d['resident_member_id']
                if member_id is not None and member_id in seen_member_ids:
                    continue
                if member_id is not None:
                    seen_member_ids.add(member_id)
                site_parts = (d['site_id_property_unit_number'] or '').split('-')
                onesite_id = site_parts[0] if site_parts else ''
                new_residents.append({
                    'property_name': d['property_name'] or '',
                    'property_number': onesite_id,
                    'unit': d['unit_number'] or '',
                    'member_id': str(d['resident_member_id'] or ''),
                    'first_name': (d['first_name'] or '').strip(),
                    'last_name': (d['last_name'] or '').strip(),
                    'email': d['email'] or '',
                    'phone': d['home_phone'] or '',
                    'move_in': str(d['resident_since'] or ''),
                    'status': d['relationship_household_status'] or '',
                    'source': 'realpage',
                })
    except Exception as e:
        print(f'[LOOP_TIE] RealPage query error: {e}')
    return new_residents


def _move_in_gifts_get_yardi_residents(last_batch_date):
    """Get Yardi/LivCor new move-ins from web_ai.yardi_resident_directory.

    The daily Selenium export overwrites ResidentDirectory.xlsx, but the
    DB import UPSERTs into web_ai.yardi_resident_directory, so the DB has
    the full historical roster — including residents whose move-in dates
    have fallen outside the rolling Yardi report window. Reading the DB
    means a resident who moved in 60 days ago but hasn't received a gift
    yet still surfaces.

    Returns (residents, transfers, meta) where meta describes the
    freshness of the source for display: {directory_path (label),
    directory_mtime (last-seen-ts of most recent row),
    directory_is_stale (bool, True if last-seen >7 days ago),
    activity_path, activity_mtime} when available.
    """
    from django.db import connection as _conn

    residents = []
    try:
        with _conn.cursor() as cur:
            # Per Theresa 2026-05-30: any Current resident that hasn't been
            # gifted yet stays on the page — no rolling move-in cutoff. The
            # cutoff is intentionally just the seed-data boundary so we don't
            # surface backfilled historical rows that pre-date Loop & Tie.
            # Status check is on the latest upserted value — when a resident
            # moves out, the next daily file flips their status to Notice/Past
            # and they drop off automatically. LoopTieHistory dedup downstream
            # handles already-sent residents.
            cur.execute(
                """
                SELECT property_code, property_name, tenant_code, unit,
                       first_name, last_name, email,
                       COALESCE(NULLIF(phone_mobile, ''), phone_home) AS phone,
                       move_in_date, status, last_seen_ts
                FROM web_ai.yardi_resident_directory
                WHERE LOWER(status) = 'current'
                  AND move_in_date >= %s
                ORDER BY move_in_date DESC, property_name
                """,
                ['2026-04-01'],  # Per Theresa 2026-05-30: no March move-ins
            )
            rows = cur.fetchall()
            latest_seen = None
            for prop_code, prop_name, tcode, unit, first, last, email, phone, mi, status, last_seen in rows:
                # Skip non-residential units that occasionally leak through.
                unit_letters_only = re.sub(r'[^A-Za-z]', '', unit or '').upper()
                if 'NONRES' in unit_letters_only:
                    continue
                if last_seen and (latest_seen is None or last_seen > latest_seen):
                    latest_seen = last_seen
                residents.append({
                    'property_name': (prop_name or '').strip(),
                    'property_number': str(tcode or ''),       # tenant code (history dedup key)
                    'yardi_property_code': str(prop_code or ''),  # numeric Yardi property code (matching key)
                    'unit': (unit or '').strip(),
                    'member_id': str(tcode or ''),
                    'first_name': (first or '').strip(),
                    'last_name': (last or '').strip(),
                    'email': email or '',
                    'phone': phone or '',
                    'move_in': str(mi) if mi else '',
                    'status': 'Head of household',
                    'source': 'yardi',
                })
            print(f'[LOOP_TIE] Yardi residents from DB: {len(residents)} (cutoff={last_batch_date})')
    except Exception as e:
        print(f'[LOOP_TIE] DB query error: {e}')
        import traceback; traceback.print_exc()
        latest_seen = None

    # Transfers still come from the Activity Detail xlsx — it's not in the
    # DB yet and the daily Selenium upload is the only source.
    transfers, activity_meta = _move_in_gifts_load_transfers()

    now = datetime.now()
    meta = {
        'directory_path': 'web_ai.yardi_resident_directory (DB)',
        'directory_mtime': latest_seen.strftime('%m/%d/%Y %H:%M') if latest_seen else '—',
        'directory_is_stale': bool(latest_seen and (now - latest_seen.replace(tzinfo=None)).days > 7),
    }
    meta.update(activity_meta)
    return residents, transfers, meta


def _move_in_gifts_load_transfers():
    """Load transfers from Activity Detail xlsx (still file-based)."""
    import openpyxl

    _YARDI_DIR = r'Z:\app\Loop & Tie\Yardi Uploads' if os.name == 'nt' else '/media/azure-report-storage/app/Loop & Tie/Yardi Uploads'

    transfers = set()
    activity_meta = {}
    static_act = os.path.join(_YARDI_DIR, 'ResidentActivityDetail.xlsx')
    if os.path.exists(static_act):
        act_files = [static_act]
    else:
        act_files = sorted(glob.glob(os.path.join(_YARDI_DIR, 'Resident_Activity_Detail_*.xlsx')), key=os.path.getmtime, reverse=True)
    if act_files:
        try:
            wb2 = openpyxl.load_workbook(act_files[0], read_only=True, data_only=True)
            ws2 = wb2[wb2.sheetnames[0]]
            act_header = None
            act_headers = {}
            for i, row in enumerate(ws2.iter_rows(values_only=True), start=1):
                vals = [str(v).strip() if v else '' for v in row]
                if 'Property' in vals and 'Unit' in vals and 'Move In' in vals:
                    act_headers = {v: idx for idx, v in enumerate(vals) if v}
                    act_header = i
                    continue
                if not act_header or i <= act_header:
                    continue
                status = vals[act_headers.get('Status', 5)] if 'Status' in act_headers else ''
                if 'transfer' in status.lower():
                    prop = vals[act_headers.get('Property', 0)] if 'Property' in act_headers else ''
                    unit = vals[act_headers.get('Unit', 2)] if 'Unit' in act_headers else ''
                    mi = vals[act_headers.get('Move In', 13)] if 'Move In' in act_headers else ''
                    transfers.add((prop.strip(), unit.strip(), mi[:10]))
            wb2.close()
            print(f'[LOOP_TIE] Loaded {len(transfers)} transfers from Activity Detail')
        except Exception as e:
            print(f'[LOOP_TIE] Activity Detail error: {e}')
        act_mtime_dt = datetime.fromtimestamp(os.path.getmtime(act_files[0]))
        activity_meta = {
            'activity_path': os.path.basename(act_files[0]),
            'activity_mtime': act_mtime_dt.strftime('%m/%d/%Y %H:%M'),
        }
    return transfers, activity_meta
