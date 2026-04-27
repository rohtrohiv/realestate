"""
import_property_market_submarket
--------------------------------
Seed the property_market_submarket table from the Unique tab of:
    C:/Users/CharlotteRamirez/OneDrive - Olympus Property/Reports/Asset Management/Comp Averages.xlsx

This is an interim data source until the RealPage Market Analytics scraper
lands. When that's wired up, it writes to the same table and this command
becomes a fallback / reimport utility.

Usage:
    python manage.py import_property_market_submarket
    python manage.py import_property_market_submarket --file "C:/path/to/Comp Averages.xlsx"
    python manage.py import_property_market_submarket --sheet "Unique"
"""

import os
import shutil
import tempfile

from django.core.management.base import BaseCommand, CommandError

try:
    import openpyxl
except ImportError:
    openpyxl = None

from dashboard.models import PropertyMarketSubmarket


DEFAULT_FILE = (
    r"C:/Users/CharlotteRamirez/OneDrive - Olympus Property/"
    r"Reports/Asset Management/Comp Averages.xlsx"
)
DEFAULT_SHEET = "Unique"


class Command(BaseCommand):
    help = "Seed PropertyMarketSubmarket from the Comp Averages.xlsx 'Unique' tab."

    def add_arguments(self, parser):
        parser.add_argument('--file', default=DEFAULT_FILE,
                            help=f'Path to the workbook (default: {DEFAULT_FILE})')
        parser.add_argument('--sheet', default=DEFAULT_SHEET,
                            help=f'Sheet name (default: {DEFAULT_SHEET})')

    def handle(self, *args, **options):
        if openpyxl is None:
            raise CommandError("openpyxl is not installed.")

        src = options['file']
        sheet = options['sheet']
        if not os.path.isfile(src):
            raise CommandError(f"File not found: {src}")

        # OneDrive files can be locked by sync; copy to a temp path first
        tmp = os.path.join(
            tempfile.gettempdir(),
            f"_import_pms_{os.getpid()}.xlsx",
        )
        shutil.copy2(src, tmp)

        try:
            wb = openpyxl.load_workbook(tmp, data_only=True, read_only=True)
        except Exception as exc:
            raise CommandError(f"Could not open workbook: {exc}")

        if sheet not in wb.sheetnames:
            raise CommandError(f"Sheet '{sheet}' not found. Available: {wb.sheetnames}")

        ws = wb[sheet]
        rows = ws.iter_rows(values_only=True)
        header = next(rows, None)
        if not header:
            raise CommandError(f"Sheet '{sheet}' is empty.")

        self.stdout.write(f"Reading {src} :: {sheet}")
        self.stdout.write(f"Header row: {header}")

        created = updated = skipped = 0
        for raw in rows:
            if not raw:
                continue
            name      = (raw[0] or '').strip() if raw[0] is not None else ''
            market    = (raw[1] or '').strip() if len(raw) > 1 and raw[1] is not None else ''
            submarket = (raw[2] or '').strip() if len(raw) > 2 and raw[2] is not None else ''

            if not name:
                continue
            # Skip #N/A rows
            if market.upper() == '#N/A':
                market = ''
            if submarket.upper() == '#N/A':
                submarket = ''

            obj, was_created = PropertyMarketSubmarket.objects.update_or_create(
                asset_name=name,
                defaults={'market': market or None, 'submarket': submarket or None},
            )
            if was_created:
                created += 1
            else:
                updated += 1

        try:
            os.unlink(tmp)
        except Exception:
            pass

        self.stdout.write(self.style.SUCCESS(
            f"Done. {created} created, {updated} updated, {skipped} skipped."
        ))
