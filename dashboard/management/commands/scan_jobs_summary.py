r"""
Scan Z:\HR\Jobs Summary Weekly\ for new weekly job report xlsx files and load
them into web_ai.jobs_summary_weekly.

Usage:
    python manage.py scan_jobs_summary                           # default dir
    python manage.py scan_jobs_summary --dir "Z:/path"           # custom dir
    python manage.py scan_jobs_summary --file "Z:/path/file.xlsx"  # single file
    python manage.py scan_jobs_summary --dry-run                 # parse only
    python manage.py scan_jobs_summary --no-move                 # don't move file after load

Filename pattern (report_date parsed from filename):
    "...Report_MM.DD.YYYY.xlsx"  ->  report_date = YYYY-MM-DD

Sheet used: '#Paste New Data Here#' (16 columns, raw job-board export).
After successful load, file is moved to Z:\HR\Jobs Summary Weekly\Processed\.
"""

import os
import re
import shutil
from datetime import datetime, date

from django.core.management.base import BaseCommand, CommandError
from django.db import connection

DEFAULT_DIR = r"Z:\HR\Jobs Summary Weekly"
PROCESSED_SUBDIR = "Processed"
# Sheet names we'll accept (in priority order). The manual workbook uses
# '#Paste New Data Here#'; the raw job-board export uses 'Data'.
RAW_SHEET_NAMES = ("#Paste New Data Here#", "Data")
# Optional enriched sheet — when present, its 'Open Role' column ('x' marks
# HR's editorial decision of what counts as a real, currently-recruiting role)
# is the source of truth for is_official_open. Falls back to is_non_property_role
# when the workbook doesn't include this sheet (raw 'Data'-only export).
MAPPED_SHEET_NAME = "Mapped Data"

# Filename date patterns we accept:
#   "...05.19.2026.xlsx"    -> MM.DD.YYYY (canonical Olympus HR format)
#   "...05-19-2026.xlsx"    -> MM-DD-YYYY
#   "...05_19_2026.xlsx"    -> MM_DD_YYYY
#   "...2026-05-19.xlsx"    -> YYYY-MM-DD (ISO; the new export format)
_DATE_RE_MDY = re.compile(r'(\d{1,2})[._-](\d{1,2})[._-](\d{4})')
_DATE_RE_YMD = re.compile(r'(\d{4})[._-](\d{1,2})[._-](\d{1,2})')

# Source columns (in order) from RAW_SHEET_NAME
EXPECTED_HEADERS = [
    'Job Name', 'Job ID', 'Open Date (Job)', 'Days Open (Job)',
    'Close Date (Job)', 'Job Board Status', 'Candidates Added',
    'Active Candidates', 'Candidates Rejected', 'Hiring Managers',
    'Department', 'Offices', 'Offers Created', 'Offers Accepted',
    'Offers Extended', 'Offers Rejected',
]


def _int(v):
    if v in (None, '', ' '):
        return None
    try:
        return int(float(v))
    except (ValueError, TypeError):
        return None


def _str(v):
    if v is None:
        return None
    s = str(v).strip()
    return s or None


def _date(v):
    if v in (None, '', ' '):
        return None
    if isinstance(v, datetime):
        return v.date()
    if isinstance(v, date):
        return v
    for fmt in ('%Y-%m-%d', '%m/%d/%Y', '%m-%d-%Y'):
        try:
            return datetime.strptime(str(v).strip(), fmt).date()
        except (ValueError, TypeError):
            continue
    return None


def _extract_title(job_name):
    """'Maintenance Technician - Riata' -> 'Maintenance Technician'.
    Mirrors the workbook's 'Title Before The Hyphen' helper column."""
    if not job_name:
        return ''
    s = str(job_name).strip()
    # Match the workbook: take everything up to the first hyphen-separator
    parts = re.split(r'(?:\s+-\s*|\s*-\s+|-)', s, maxsplit=1)
    return parts[0].strip()


def is_non_property_role(job_name, community, offices=None):
    """True if this row should be excluded from the official open-roles count.

    Mirrors HR's 'Open Role = x' filter:
      - Job title (before the hyphen) must match settings.HR_OPEN_ROLE_TITLES
        (prefix-match so 'Business Manager (Property Manager)' counts as
        'Business Manager').
      - Office must not contain any settings.HR_EXCLUDE_OFFICE_PATTERNS
        substring (DRAFT templates, Future Growth, HQ, pre-launch properties).
    """
    from django.conf import settings as _s

    title = _extract_title(job_name)
    if not title:
        return True
    title_l = title.lower()
    # Internship roles share a prefix with valid titles
    # (e.g., 'Leasing Consultant Internship'); exclude by substring before prefix match.
    if 'intern' in title_l:
        return True
    if not any(title_l.startswith(t.lower()) for t in _s.HR_OPEN_ROLE_TITLES):
        return True

    office_str = (offices or community or '').lower()
    for pattern in _s.HR_EXCLUDE_OFFICE_PATTERNS:
        if pattern.lower() in office_str:
            return True
    return False


def parse_community_from_job_name(job_name, offices=None):
    """Parse community from job_name; fall back to offices column.

    job_name shapes we accept:
      'Role - Community'   (canonical)
      'Role -Community'    (missing space after hyphen)
      'Role- Community'    (missing space before hyphen)
      'Role-Community'     (no spaces)  — only attempted as fallback via offices,
                                          since 'Make-Ready Technician' looks identical
    offices shape (preferred fallback):
      'Community - City, ST'  -> takes the part before ' - '.

    Returns None for corporate/HQ roles with no community signal in either field.
    """
    # First try job_name with whitespace-bounded hyphen (safe split)
    if job_name:
        s = str(job_name).strip()
        parts = re.split(r'(?:\s+-\s*|\s*-\s+)', s, maxsplit=1)
        if len(parts) == 2:
            community = parts[1].strip()
            if community:
                return community

    # Fallback: offices column ('Community - City, ST')
    if offices:
        o = str(offices).strip()
        # Use the same split — offices uses ' - ' canonically
        parts = re.split(r'\s+-\s+', o, maxsplit=1)
        if len(parts) == 2:
            community = parts[0].strip()
            if community:
                return community

    return None


def parse_report_date_from_filename(fname):
    """Extract report_date from the filename. Accepts MM.DD.YYYY (and . - _ variants)
    or ISO YYYY-MM-DD. Tries ISO first because '...2026-05-20...' would otherwise
    match MM-DD-YYYY against '26-05-20' if we weren't careful."""
    m = _DATE_RE_YMD.search(fname)
    if m:
        yyyy, mm, dd = m.groups()
        try:
            return date(int(yyyy), int(mm), int(dd))
        except ValueError:
            pass
    m = _DATE_RE_MDY.search(fname)
    if m:
        mm, dd, yyyy = m.groups()
        try:
            return date(int(yyyy), int(mm), int(dd))
        except ValueError:
            pass
    return None


def parse_file(path, report_date):
    """Read the raw sheet and return list of row dicts."""
    try:
        import openpyxl
    except ImportError:
        raise CommandError("openpyxl is required: pip install openpyxl")

    wb = openpyxl.load_workbook(path, read_only=True, data_only=True)
    sheet_name = next((s for s in RAW_SHEET_NAMES if s in wb.sheetnames), None)
    if not sheet_name:
        raise CommandError(f"None of the expected raw-data sheets {RAW_SHEET_NAMES} "
                           f"found in {path}. Found: {wb.sheetnames}")
    ws = wb[sheet_name]

    # Build editorial 'Open Role' lookup from Mapped Data tab when present.
    # Maps job_id -> True if HR flagged 'x', False if flagged blank, None if absent.
    editorial_open_by_id = {}
    if MAPPED_SHEET_NAME in wb.sheetnames:
        mws = wb[MAPPED_SHEET_NAME]
        m_iter = mws.iter_rows(values_only=True)
        m_header = next(m_iter, None)
        if m_header:
            try:
                mid_idx = m_header.index('Job ID')
                or_idx  = m_header.index('Open Role')
            except ValueError:
                mid_idx = or_idx = None
            if mid_idx is not None and or_idx is not None:
                for mrow in m_iter:
                    if not mrow or mrow[mid_idx] is None:
                        continue
                    try:
                        jid = int(mrow[mid_idx])
                    except (TypeError, ValueError):
                        continue
                    val = mrow[or_idx]
                    editorial_open_by_id[jid] = (str(val).strip().lower() == 'x') if val else False

    rows_iter = ws.iter_rows(values_only=True)
    header = next(rows_iter, None)
    if not header:
        raise CommandError(f"{path}: header row is empty")

    header_norm = [str(h).strip() if h else '' for h in header]
    if header_norm[:len(EXPECTED_HEADERS)] != EXPECTED_HEADERS:
        raise CommandError(
            f"{path}: unexpected headers.\n  expected: {EXPECTED_HEADERS}\n  got:      {header_norm}"
        )

    records = []
    for row in rows_iter:
        if not row or all(c in (None, '', ' ') for c in row):
            continue
        job_id = _int(row[1])
        if job_id is None:
            continue
        job_name = _str(row[0])
        offices  = _str(row[11])
        days_open_val = _int(row[3])
        close_date_val = _date(row[4])

        community_val = parse_community_from_job_name(job_name, offices)

        # Determine is_official_open:
        #   - If the workbook has the Mapped Data tab, use HR's editorial 'x' flag.
        #   - Otherwise (raw 'Data'-only export), derive from is_non_property_role.
        if editorial_open_by_id:
            is_official = editorial_open_by_id.get(job_id, False)
        else:
            is_official = (close_date_val is None and
                           not is_non_property_role(job_name, community_val, offices))

        # Skip garbage rows (only when the job is still open in source):
        #   - job_name ends in '-' (placeholder template, no community)
        #   - days_open > 365 (stale or corrupt Excel value)
        # Closed jobs (close_date IS NOT NULL) are kept for close-history.
        # We intentionally KEEP rows that fail is_non_property_role here — they
        # land with is_official_open=False so the view can show/filter on demand.
        if close_date_val is None:
            if job_name and job_name.rstrip().endswith('-'):
                continue
            if days_open_val is not None and days_open_val > 365:
                continue

        records.append({
            'report_date':         report_date,
            'job_name':            job_name,
            'community':           community_val,
            'is_official_open':    is_official,
            'job_id':              job_id,
            'open_date':           _date(row[2]),
            'days_open':           _int(row[3]),
            'close_date':          _date(row[4]),
            'job_board_status':    _str(row[5]),
            'candidates_added':    _int(row[6]),
            'active_candidates':   _int(row[7]),
            'candidates_rejected': _int(row[8]),
            'hiring_managers':     _str(row[9]),
            'department':          _str(row[10]),
            'offices':             _str(row[11]),
            'offers_created':      _int(row[12]),
            'offers_accepted':     _int(row[13]),
            'offers_extended':     _int(row[14]),
            'offers_rejected':     _int(row[15]),
        })
    return records


def upsert_records(records, dry_run=False):
    """Upsert into web_ai.jobs_summary_weekly. Returns count loaded."""
    if not records:
        return 0
    if dry_run:
        return len(records)

    sql = '''
        INSERT INTO web_ai.jobs_summary_weekly (
            report_date, job_name, community, job_id, open_date, days_open, close_date,
            job_board_status, candidates_added, active_candidates,
            candidates_rejected, hiring_managers, department, offices,
            offers_created, offers_accepted, offers_extended, offers_rejected,
            is_official_open, loaded_at
        ) VALUES (
            %s, %s, %s, %s, %s, %s, %s,
            %s, %s, %s,
            %s, %s, %s, %s,
            %s, %s, %s, %s,
            %s, NOW()
        )
        ON CONFLICT (report_date, job_id) DO UPDATE SET
            job_name            = EXCLUDED.job_name,
            community           = EXCLUDED.community,
            open_date           = EXCLUDED.open_date,
            days_open           = EXCLUDED.days_open,
            close_date          = EXCLUDED.close_date,
            job_board_status    = EXCLUDED.job_board_status,
            candidates_added    = EXCLUDED.candidates_added,
            active_candidates   = EXCLUDED.active_candidates,
            candidates_rejected = EXCLUDED.candidates_rejected,
            hiring_managers     = EXCLUDED.hiring_managers,
            department          = EXCLUDED.department,
            offices             = EXCLUDED.offices,
            offers_created      = EXCLUDED.offers_created,
            offers_accepted     = EXCLUDED.offers_accepted,
            offers_extended     = EXCLUDED.offers_extended,
            offers_rejected     = EXCLUDED.offers_rejected,
            is_official_open    = EXCLUDED.is_official_open,
            loaded_at           = NOW()
    '''
    params = [
        (
            r['report_date'], r['job_name'], r['community'], r['job_id'],
            r['open_date'], r['days_open'], r['close_date'],
            r['job_board_status'], r['candidates_added'], r['active_candidates'],
            r['candidates_rejected'], r['hiring_managers'], r['department'], r['offices'],
            r['offers_created'], r['offers_accepted'],
            r['offers_extended'], r['offers_rejected'],
            r['is_official_open'],
        )
        for r in records
    ]
    with connection.cursor() as cursor:
        cursor.executemany(sql, params)
    return len(records)


def move_to_processed(path, processed_dir):
    """Move file to Processed subdir, appending timestamp if a collision occurs."""
    os.makedirs(processed_dir, exist_ok=True)
    base = os.path.basename(path)
    dest = os.path.join(processed_dir, base)
    if os.path.exists(dest):
        stem, ext = os.path.splitext(base)
        stamp = datetime.now().strftime('%Y%m%d%H%M%S')
        dest = os.path.join(processed_dir, f"{stem}__{stamp}{ext}")
    shutil.move(path, dest)
    return dest


def process_file(path, dry_run=False, move=True, stdout=None):
    """Parse + upsert one file. Returns (report_date, rows_loaded). Raises on error."""
    fname = os.path.basename(path)
    report_date = parse_report_date_from_filename(fname)
    if not report_date:
        raise CommandError(f"{fname}: cannot parse date from filename "
                           f"(expected '...MM.DD.YYYY.xlsx')")

    records = parse_file(path, report_date)
    n = upsert_records(records, dry_run=dry_run)

    if not dry_run and move:
        processed_dir = os.path.join(os.path.dirname(path), PROCESSED_SUBDIR)
        try:
            new_path = move_to_processed(path, processed_dir)
            if stdout:
                stdout.write(f"  moved -> {new_path}")
        except PermissionError as e:
            # File is locked (typically open in Excel). Rows are already in the
            # DB; surface a clear message and let the next run move it.
            if stdout:
                stdout.write(f"  WARN: rows loaded but file is locked (close Excel?): {e}")

    return report_date, n


def scan_and_load(directory=DEFAULT_DIR, dry_run=False, move=True, stdout=None):
    """
    Scan directory for unprocessed .xlsx files and load them.
    Returns dict: {'files': int, 'rows': int, 'errors': [(fname, msg), ...]}.
    Safe to call from a web request (catches per-file errors).
    """
    result = {'files': 0, 'rows': 0, 'errors': []}
    if not os.path.isdir(directory):
        return result

    files = sorted(
        os.path.join(directory, f) for f in os.listdir(directory)
        if f.lower().endswith('.xlsx') and not f.startswith('~$')
    )
    for path in files:
        fname = os.path.basename(path)
        try:
            report_date, n = process_file(path, dry_run=dry_run, move=move, stdout=stdout)
            result['files'] += 1
            result['rows'] += n
            if stdout:
                verb = 'would load' if dry_run else 'loaded'
                stdout.write(f"  {fname}: report_date={report_date}  =>  {n} rows {verb}")
        except Exception as e:
            result['errors'].append((fname, str(e)))
            if stdout:
                stdout.write(f"  {fname}: ERROR — {e}")
    return result


class Command(BaseCommand):
    help = 'Scan Z:\\HR\\Jobs Summary Weekly\\ and load new weekly job report files.'

    def add_arguments(self, parser):
        parser.add_argument('--dir',  default=DEFAULT_DIR, help='Folder to scan')
        parser.add_argument('--file', default=None,        help='Process a single file')
        parser.add_argument('--dry-run', action='store_true', help='Parse only; do not write or move')
        parser.add_argument('--no-move', action='store_true', help='Skip moving file to Processed/')

    def handle(self, *args, **opts):
        dry_run = opts['dry_run']
        move    = not opts['no_move']

        if opts['file']:
            try:
                report_date, n = process_file(opts['file'], dry_run=dry_run, move=move, stdout=self.stdout)
                self.stdout.write(self.style.SUCCESS(
                    f"  {os.path.basename(opts['file'])}: report_date={report_date}  =>  {n} rows"
                ))
            except Exception as e:
                raise CommandError(str(e))
            return

        d = opts['dir']
        if not os.path.isdir(d):
            raise CommandError(f"Directory not found: {d}")

        result = scan_and_load(directory=d, dry_run=dry_run, move=move, stdout=self.stdout)
        verb = 'Would load' if dry_run else 'Loaded'
        self.stdout.write(self.style.SUCCESS(
            f"\n{verb} {result['rows']} rows from {result['files']} file(s). "
            f"Errors: {len(result['errors'])}"
        ))
