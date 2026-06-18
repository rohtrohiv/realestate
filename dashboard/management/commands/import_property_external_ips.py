"""Import the weekly System Information Report into web_ai.property_external_ip.

Each property's workstations egress through a known External IP Address. This
importer parses the report, resolves each `Site Name` to a numeric
`property_code` via the existing site-visit matcher, and reloads the table.

It is a FULL SNAPSHOT: the table is TRUNCATEd and reloaded each run (the raw
device rows have no stable natural key), so there is no upsert.

Usage:
    python manage.py import_property_external_ips ["path\\to\\file.csv"] [--dry-run]

Default file path is the weekly landing location on the Z: share.
"""
from __future__ import annotations

import csv
from datetime import datetime

from django.core.management.base import BaseCommand, CommandError
from django.db import connection, transaction
from django.utils import timezone as dj_tz

from dashboard.models import PropertyExternalIP
from dashboard.site_visit_ip import track_run

DEFAULT_FILE = r"Z:\BI_Reports\System Information\System Information Report_Olympus.csv"

# Site-name → property_code overrides for cases the fuzzy matcher gets wrong
# (e.g. a bare/ambiguous site name that collides with a different property).
# Keys are lower-cased, stripped site names. Add pairs here as they're found.
#   "Tradewinds" (Midland, Tyler McCoy, IP 75.111.136.53) → 138 Tradewinds Apartments,
#   NOT 154 Tradewinds at Willowbrook (Houston) which fuzzy-match picked.
SITE_NAME_OVERRIDES = {
    "tradewinds": 138,
    # CPACFT = the shared Twin Falls leasing office (workstations CEDARPARK-*).
    # Resolve to Cedar Park (451); the matcher's CO_SITED group also credits
    # Canyon Falls (452) for sign-ins here (one office, two communities).
    "cpacft": 451,
    # CCAGS = Capital Crest at Godley Station (344, Tania Lopez, Savannah).
    "ccags": 344,
    # Bare "Carrington" fuzzy-matched to 180 Carrington Oaks (Buda) but is really
    # 345 Olympus Carrington (Pooler, Lu Hall). Pin both so they don't collide.
    "carrington": 345,
    "carrington oaks": 180,
    # "The Terra" fuzzy-matched to 358 "The Tessera" (Phoenix) — wrong. It's
    # 810 The Terra Apartment Homes (Louisville, Tracey Lohman).
    "the terra": 810,
    # "Avana North Hollywood" = 706 The Guild North Hollywood (same city; rename).
    "avana north hollywood": 706,
}


def _parse_check_date(raw: str):
    """'06/09/2026 09:09 am' → date(2026, 6, 9). Returns None on any failure."""
    raw = (raw or '').strip()
    if not raw:
        return None
    # Upper-case the am/pm so %p matches regardless of source casing.
    raw_up = raw.upper()
    for fmt in ('%m/%d/%Y %I:%M %p', '%m/%d/%Y'):
        try:
            return datetime.strptime(raw_up, fmt).date()
        except ValueError:
            continue
    return None


class Command(BaseCommand):
    help = "Import the weekly System Information Report into web_ai.property_external_ip"

    def add_arguments(self, parser):
        parser.add_argument('file', nargs='?', default=DEFAULT_FILE,
                            help=f'Path to the System Information Report CSV (default: {DEFAULT_FILE})')
        parser.add_argument('--dry-run', action='store_true',
                            help='Parse and report; do not write to the database.')

    def handle(self, *args, **opts):
        path = opts['file']
        dry = opts['dry_run']

        try:
            f = open(path, newline='', encoding='utf-8-sig')
        except FileNotFoundError:
            raise CommandError(f"File not found: {path}")

        # Resolve each distinct site name once (names repeat across many devices).
        from dashboard.site_visit_matcher import resolve_property
        site_cache: dict[str, int | None] = {}

        def resolve(site_name: str):
            key = (site_name or '').strip()
            if key not in site_cache:
                override = SITE_NAME_OVERRIDES.get(key.lower())
                if override is not None:
                    site_cache[key] = override
                else:
                    code, _name, _dbg = resolve_property('', key)
                    site_cache[key] = code
            return site_cache[key]

        batch = dj_tz.now().strftime('%Y%m%d%H%M%S')
        rows: list[PropertyExternalIP] = []
        unmatched_sites: set[str] = set()
        total = 0

        with f:
            reader = csv.DictReader(f)
            for r in reader:
                total += 1
                site = (r.get('Site Name') or '').strip()
                code = resolve(site)
                if code is None and site:
                    unmatched_sites.add(site)
                rows.append(PropertyExternalIP(
                    device_name=(r.get('Name') or '').strip()[:255],
                    site_name=site[:255],
                    property_code=code,
                    internal_ip=(r.get('IP Address') or '').strip()[:128],
                    external_ip=(r.get('External IP Address') or '').strip()[:64],
                    system_domain_role=(r.get('System Domain Role') or '').strip()[:128],
                    last_check_date=_parse_check_date(r.get('Last Check Date')),
                    import_batch=batch,
                ))

        matched = sum(1 for x in rows if x.property_code is not None)
        distinct_ext_ips = len({x.external_ip for x in rows if x.external_ip})

        self.stdout.write(
            f"Parsed {total} device rows | {matched} resolved to a property | "
            f"{distinct_ext_ips} distinct external IPs | "
            f"{len(unmatched_sites)} unmatched site name(s)"
        )
        if unmatched_sites:
            self.stdout.write("Unmatched site names (need a matcher alias / SOT name):")
            for s in sorted(unmatched_sites):
                self.stdout.write(f"  - {s}")

        if dry:
            self.stdout.write(self.style.WARNING("[dry-run] No rows written."))
            return

        with track_run('import_property_external_ips') as run:
            with transaction.atomic():
                # Full snapshot: truncate then reload in one transaction.
                with connection.cursor() as c:
                    c.execute("TRUNCATE TABLE web_ai.property_external_ip RESTART IDENTITY")
                PropertyExternalIP.objects.bulk_create(rows, batch_size=1000)
            run['rows'] = len(rows)

        self.stdout.write(self.style.SUCCESS(f"Loaded {len(rows)} rows (batch {batch})."))
