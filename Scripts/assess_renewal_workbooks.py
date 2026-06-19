"""One-off assessment: walk every active property's SharePoint subsite and
categorize how (or whether) it keeps renewal workbooks. Read-only, no DB
writes, no SharePoint mutations. Run from project root:

    ./venv/Scripts/python.exe manage.py shell -c "exec(open('scripts/assess_renewal_workbooks.py').read())"

Output: prints a structured CSV-style table + summary counts to stdout.
"""
from __future__ import annotations

import calendar
import os
import re
import sys
import django

# Ensure Django is set up — works both when imported via `manage.py shell`
# and when invoked as a plain script (`python scripts/assess_renewal_workbooks.py`).
if not django.apps.apps.ready:
    os.environ.setdefault('DJANGO_SETTINGS_MODULE', 'olympusproperty.settings')
    django.setup()

from django.conf import settings
from django.db import connection

from dashboard import graph_api as gx
from dashboard.views import _renewal_workbook_site_path


SITE_HOST = getattr(settings, 'RENEWAL_WORKBOOK_SITE_HOST', '')
LIBRARY = getattr(settings, 'RENEWAL_WORKBOOK_LIBRARY', '')


def active_properties() -> list[tuple[int, str, int]]:
    """Return (None, name, property_number) for the ~75 properties currently
    producing RealPage LER data — that's the working portfolio universe.
    """
    out: list[tuple[int, str, int]] = []
    with connection.cursor() as c:
        c.execute(
            """
            SELECT DISTINCT
                   SPLIT_PART(ler.site_id_property_unit_number, '-', 2)::int AS prop_num,
                   dip.property_name
              FROM web_ai.vw_fact_lease_expiration_renewal ler
              LEFT JOIN analytics.dim_info_property dip
                ON dip.property_number = SPLIT_PART(ler.site_id_property_unit_number, '-', 2)::int
             WHERE ler.import_type = 'Current'
               AND dip.property_name IS NOT NULL
             ORDER BY dip.property_name
            """
        )
        for code, name in c.fetchall():
            out.append((None, name, code))
    return out


def find_renewal_folders(drive_id: str) -> list[dict]:
    """Find any top-level folder in the library whose name contains 'renewal'.
    Returns list of dicts with name + id."""
    if not drive_id:
        return []
    try:
        items = gx.list_library(drive_id, '')
    except Exception:
        return []
    return [
        it for it in items
        if 'folder' in it and 'renewal' in (it.get('name') or '').lower()
    ]


def walk_folder(drive_id: str, root_path: str, max_items: int = 100) -> list[dict]:
    """Walk a folder tree returning all FILE items (not folders)."""
    try:
        return gx.list_drive_folder_recursive(
            drive_id, root_path, max_depth=4, max_items=max_items
        )
    except Exception:
        return []


def categorize(files: list[dict]) -> dict:
    """Given a list of files under a property's Renewals folder, categorize
    the layout. Returns dict with category + sample paths."""
    # Drop temp/lock files and non-xlsx
    real_files = [
        f for f in files
        if (f.get('name') or '').lower().endswith('.xlsx')
        and not (f.get('name') or '').startswith('~$')
    ]
    if not real_files:
        return {'category': 'empty', 'file_count': 0, 'samples': []}

    monthly_re = re.compile(r'\b(0?[1-9]|1[0-2])[._-]?(20\d\d)\b|\b(20\d\d)[._-]?(0?[1-9]|1[0-2])\b')
    month_name_re = re.compile(
        r'\b(jan|feb|mar|apr|may|jun|jul|aug|sep|oct|nov|dec|'
        r'january|february|march|april|june|july|august|september|october|november|december)\b',
        re.IGNORECASE,
    )

    monthly_hits = 0
    yearly_hits = 0
    for f in real_files:
        name = (f.get('name') or '').lower()
        has_month_token = bool(month_name_re.search(name)) or bool(monthly_re.search(name))
        # "Yearly" workbook: name has a year but no month token
        has_year = bool(re.search(r'20\d\d', name))
        if has_month_token:
            monthly_hits += 1
        elif has_year:
            yearly_hits += 1

    samples = sorted(
        [(f.get('name') or '', f.get('lastModified', '')) for f in real_files],
        key=lambda x: x[1] or '',
        reverse=True,
    )[:5]

    total = len(real_files)
    if monthly_hits >= total * 0.5:
        cat = 'monthly_files'
    elif yearly_hits >= 1 and monthly_hits == 0:
        cat = 'yearly_workbook'   # likely one file per year, months as sheets
    elif total == 1:
        cat = 'single_file'
    else:
        cat = 'nonstandard'

    return {
        'category': cat,
        'file_count': total,
        'samples': samples,
    }


def main():
    print(f'site_host={SITE_HOST}, library={LIBRARY}')
    if not SITE_HOST or not LIBRARY:
        print('ERROR: SharePoint settings not configured')
        return

    props = active_properties()
    print(f'\nProperties to assess: {len(props)}')
    print(f'{"="*100}')

    # Aggregates
    counts = {
        'inaccessible': 0,
        'no_renewal_folder': 0,
        'empty': 0,
        'monthly_files': 0,
        'yearly_workbook': 0,
        'single_file': 0,
        'nonstandard': 0,
    }
    rows: list[dict] = []

    for i, (prop_id, name, code) in enumerate(props, 1):
        print(f'[{i:>2}/{len(props)}] {name!r:<45s} ', end='', flush=True)

        site_path = _renewal_workbook_site_path(name)
        drive_id = gx.resolve_drive_id(SITE_HOST, site_path, LIBRARY)

        if not drive_id:
            counts['inaccessible'] += 1
            print(f'INACCESSIBLE  (site_path={site_path})')
            rows.append({
                'name': name, 'code': code, 'category': 'inaccessible',
                'site_path': site_path, 'files': 0, 'samples': [],
            })
            continue

        folders = find_renewal_folders(drive_id)
        if not folders:
            counts['no_renewal_folder'] += 1
            print('NO RENEWAL FOLDER')
            rows.append({
                'name': name, 'code': code, 'category': 'no_renewal_folder',
                'site_path': site_path, 'files': 0, 'samples': [],
            })
            continue

        # Walk all renewal-named folders, accumulate files
        all_files: list[dict] = []
        for fd in folders:
            all_files.extend(walk_folder(drive_id, fd['name'], max_items=80))

        verdict = categorize(all_files)
        counts[verdict['category']] += 1
        sample_str = '; '.join(s[0][:40] for s in verdict['samples'][:2])
        print(f"{verdict['category']:<18s} files={verdict['file_count']:>3}  ex: {sample_str}")

        rows.append({
            'name': name, 'code': code, 'category': verdict['category'],
            'site_path': site_path, 'files': verdict['file_count'],
            'samples': verdict['samples'],
        })

    # Summary
    print(f'\n{"="*100}')
    print('SUMMARY:')
    for k, v in counts.items():
        print(f'  {k:<22s}: {v:>3}')
    print(f'  {"-"*22}    ---')
    print(f'  {"TOTAL":<22s}: {sum(counts.values()):>3}')

    # Save detailed CSV-ish for follow-up (use cwd since __file__ may be unset under exec()).
    out_path = os.path.join(os.getcwd(), 'scripts', 'workbook_assessment_results.tsv')
    with open(out_path, 'w', encoding='utf-8') as f:
        f.write('property_name\tcode\tcategory\tfiles\tsite_path\tsample1\tsample2\n')
        for r in rows:
            s1 = r['samples'][0][0] if r['samples'] else ''
            s2 = r['samples'][1][0] if len(r['samples']) > 1 else ''
            f.write(f"{r['name']}\t{r['code']}\t{r['category']}\t{r['files']}\t{r['site_path']}\t{s1}\t{s2}\n")
    print(f'\nDetail written to: {out_path}')


if __name__ == '__main__':
    main()
else:
    main()
