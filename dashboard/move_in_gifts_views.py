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
    """Read Yardi/LivCor resident directory file and return new move-ins.

    Returns (residents, transfers, meta) where meta describes the freshness
    of the source files for display: {directory_path (basename),
    directory_mtime (ISO 'YYYY-MM-DD HH:MM'), directory_is_stale (bool,
    True if dir mtime is older than 7 days), activity_path, activity_mtime}.
    Empty dict when no files are found.
    """
    import openpyxl

    _YARDI_DIR = r'Z:\app\Loop & Tie\Yardi Uploads' if os.name == 'nt' else '/media/azure-report-storage/app/Loop & Tie/Yardi Uploads'

    # Static filename: ResidentDirectory.xlsx (overwritten by the daily Selenium
    # export). Falls back to legacy Resident_Directory_*.xlsx glob for backward
    # compatibility during the transition.
    static_dir = os.path.join(_YARDI_DIR, 'ResidentDirectory.xlsx')
    if os.path.exists(static_dir):
        dir_files = [static_dir]
    else:
        dir_files = sorted(glob.glob(os.path.join(_YARDI_DIR, 'Resident_Directory_*.xlsx')), key=os.path.getmtime, reverse=True)
    if not dir_files:
        print('[LOOP_TIE] No Yardi Resident Directory files found')
        return [], set(), {}

    yardi_file = dir_files[0]
    print(f'[LOOP_TIE] Reading Yardi file: {yardi_file}')

    residents = []
    try:
        wb = openpyxl.load_workbook(yardi_file, read_only=True, data_only=True)
        ws = wb[wb.sheetnames[0]]

        # Find the header row (contains "Unit", "Code", "Resident")
        header_row = None
        headers = {}
        current_property = ''
        current_property_code = ''
        cutoff = last_batch_date

        for i, row in enumerate(ws.iter_rows(values_only=True), start=1):
            vals = [str(v).strip() if v else '' for v in row]

            # Detect header row
            if 'Unit' in vals and 'Code' in vals and 'Resident' in vals:
                headers = {v: idx for idx, v in enumerate(vals) if v}
                header_row = i
                continue

            if not header_row or i <= header_row:
                continue

            # Detect property section header (has property name in first cell, rest empty)
            first_val = vals[0] if vals else ''
            # Property headers look like "The Guild North Hollywood (120650)"
            prop_match = re.match(r'^(.+?)\s*\((\d+)\)', first_val)
            if prop_match and all(v == '' for v in vals[1:5]):
                current_property = prop_match.group(1).strip()
                current_property_code = prop_match.group(2).strip()
                continue

            # Skip "Total" rows
            if first_val.lower().startswith('total'):
                continue

            # Skip empty rows
            unit = vals[headers.get('Unit', 0)] if 'Unit' in headers else ''
            if not unit or not unit.strip():
                continue

            # Extract data
            code = vals[headers.get('Code', 1)] if 'Code' in headers else ''
            resident = vals[headers.get('Resident', 2)] if 'Resident' in headers else ''
            move_in_str = vals[headers.get('Move In', 9)] if 'Move In' in headers else ''
            email = vals[headers.get('Email', 14)] if 'Email' in headers else ''
            phone_mobile = vals[headers.get('Tel Num(Mobile)', 13)] if 'Tel Num(Mobile)' in headers else ''
            phone_home = vals[headers.get('Tel Num(Home)', 12)] if 'Tel Num(Home)' in headers else ''
            status = vals[headers.get('Status', 6)] if 'Status' in headers else ''

            # Only current residents
            if status.lower() != 'current':
                continue

            # Parse move-in date
            move_in = None
            try:
                move_in = datetime.strptime(move_in_str[:10], '%Y-%m-%d').date()
            except:
                try:
                    move_in = datetime.strptime(move_in_str[:10], '%m/%d/%Y').date()
                except:
                    pass

            if not move_in or move_in <= cutoff:
                continue

            # Split resident name
            name_parts = resident.strip().split()
            first_name = name_parts[0] if name_parts else ''
            last_name = name_parts[-1] if len(name_parts) > 1 else ''

            # Clean unit (remove NONRES)
            unit_clean = re.sub(r'[^A-Za-z]', '', unit).upper()
            if 'NONRES' in unit_clean:
                continue

            prop_name_clean = re.sub(r'\s*\(\d+\)\s*$', '', current_property).strip()

            residents.append({
                'property_name': prop_name_clean or current_property,
                'property_number': code,  # Yardi tenant code (used for history dedup)
                'yardi_property_code': current_property_code,  # numeric property code (used for transfer + SOT filter)
                'unit': unit.strip(),
                'member_id': code,
                'first_name': first_name,
                'last_name': last_name,
                'email': email,
                'phone': phone_mobile or phone_home,
                'move_in': str(move_in) if move_in else '',
                'status': 'Head of household',  # Yardi directory is one row per unit
                'source': 'yardi',
            })

        wb.close()
    except Exception as e:
        print(f'[LOOP_TIE] Yardi file error: {e}')
        import traceback; traceback.print_exc()

    # Load transfer filter from Activity Detail (static filename, falls back
    # to legacy Resident_Activity_Detail_*.xlsx glob)
    transfers = set()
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

    print(f'[LOOP_TIE] Yardi residents found: {len(residents)}, transfers: {len(transfers)}')

    # Build freshness metadata for the template caption
    now = datetime.now()
    dir_mtime_dt = datetime.fromtimestamp(os.path.getmtime(yardi_file))
    meta = {
        'directory_path': os.path.basename(yardi_file),
        'directory_mtime': dir_mtime_dt.strftime('%m/%d/%Y %H:%M'),
        'directory_is_stale': (now - dir_mtime_dt) > timedelta(days=7),
    }
    if act_files:
        act_mtime_dt = datetime.fromtimestamp(os.path.getmtime(act_files[0]))
        meta['activity_path'] = os.path.basename(act_files[0])
        meta['activity_mtime'] = act_mtime_dt.strftime('%m/%d/%Y %H:%M')

    return residents, transfers, meta
