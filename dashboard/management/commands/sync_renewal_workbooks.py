"""Daily sync: pull SharePoint renewal workbooks for registered properties,
parse them via dashboard.renewal_workbook_parsers, and upsert per-unit rows
into web_ai.renewal_workbook_row.

Phase 1 covers 4 properties (Cedar Park, Canyon Falls, Aiya, Odyssey Lake).
New properties are added by writing a Parser subclass + registering it in
PROPERTY_PARSER_REGISTRY — no changes to this command needed.

Run manually:
    ./venv/Scripts/python.exe manage.py sync_renewal_workbooks
    ./venv/Scripts/python.exe manage.py sync_renewal_workbooks --property "Aiya"
    ./venv/Scripts/python.exe manage.py sync_renewal_workbooks --dry-run
    ./venv/Scripts/python.exe manage.py sync_renewal_workbooks --backfill-months 24
"""
from __future__ import annotations

import io
import logging
import traceback
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime, timedelta
from typing import Optional

from django.conf import settings
from django.core.management.base import BaseCommand
from django.db import connection, transaction


logger = logging.getLogger(__name__)


INSERT_SQL = """
INSERT INTO web_ai.renewal_workbook_row (
    property_name, property_number, year, month, apt, resident_name,
    floorplan, sqft, move_in_date, lease_start_date, lease_end_date,
    override_offer, override_pct, contact_1, contact_2, contact_3, contact_4,
    actual_offer, term_chosen, concession, notes, renewal_decision,
    agent_assigned, source_file, source_sheet, source_row,
    source_row_hash, parser_class
) VALUES (
    %s, %s, %s, %s, %s, %s,
    %s, %s, %s, %s, %s,
    %s, %s, %s, %s, %s, %s,
    %s, %s, %s, %s, %s,
    %s, %s, %s, %s,
    %s, %s
)
ON CONFLICT (source_file, source_sheet, source_row_hash) DO NOTHING
"""

UPSERT_STATE_SQL = """
INSERT INTO web_ai.renewal_workbook_sync_state
  (source_file, property_name, last_sync_at, rows_read, rows_inserted, last_error)
VALUES (%s, %s, NOW(), %s, %s, %s)
ON CONFLICT (source_file) DO UPDATE SET
  property_name = EXCLUDED.property_name,
  last_sync_at  = NOW(),
  rows_read     = web_ai.renewal_workbook_sync_state.rows_read + EXCLUDED.rows_read,
  rows_inserted = web_ai.renewal_workbook_sync_state.rows_inserted + EXCLUDED.rows_inserted,
  last_error    = EXCLUDED.last_error
"""


class Command(BaseCommand):
    help = "Sync SharePoint renewal workbooks into web_ai.renewal_workbook_row"

    def add_arguments(self, parser):
        parser.add_argument(
            '--property', default=None,
            help='Sync one property only (must be registered in '
                 'PROPERTY_PARSER_REGISTRY). Default: all registered.',
        )
        parser.add_argument(
            '--backfill-months', type=int, default=12,
            help='How many months back to scan files for (default 12). '
                 'Files outside this window are still candidates if their '
                 'last-modified date is within the window.',
        )
        parser.add_argument(
            '--dry-run', action='store_true',
            help='Parse files but do not write to the DB.',
        )

    def handle(self, *args, **opts):
        from dashboard.renewal_workbook_parsers import (
            PROPERTY_PARSER_REGISTRY, get_parser,
        )
        from dashboard import graph_api as gx
        from dashboard.views import _renewal_workbook_site_path

        dry = opts['dry_run']
        only_prop = opts.get('property')
        backfill_months = int(opts['backfill_months'])

        site_host = getattr(settings, 'RENEWAL_WORKBOOK_SITE_HOST', '')
        library = getattr(settings, 'RENEWAL_WORKBOOK_LIBRARY', '')
        if not site_host or not library:
            self.stderr.write(self.style.ERROR(
                'RENEWAL_WORKBOOK_SITE_HOST / RENEWAL_WORKBOOK_LIBRARY not configured.'
            ))
            return

        # CedarCanyonParser handles 2 properties from the same file —
        # dedupe so we only process the file once.
        seen_parsers: set[type] = set()
        plan: list[tuple[str, type]] = []
        for prop_name, parser_cls in PROPERTY_PARSER_REGISTRY.items():
            if only_prop and prop_name.lower() != only_prop.lower():
                continue
            if parser_cls in seen_parsers:
                continue
            seen_parsers.add(parser_cls)
            # Use the FIRST property name on the class for SharePoint path resolution.
            primary = parser_cls.properties[0] if parser_cls.properties else prop_name
            plan.append((primary, parser_cls))

        if not plan:
            self.stdout.write('No registered properties matched the filter.')
            return

        self.stdout.write(
            f"Plan: {len(plan)} parser run(s). dry_run={dry} backfill_months={backfill_months}"
        )

        cutoff = datetime.utcnow() - timedelta(days=30 * backfill_months)
        totals = {'files_ok': 0, 'files_failed': 0, 'rows_read': 0, 'rows_inserted': 0}

        for primary_name, parser_cls in plan:
            self.stdout.write(f"\n-- {primary_name} ({parser_cls.__name__}) --")
            storage = getattr(parser_cls, 'storage_type', 'sharepoint')

            if storage == 'local':
                # Filesystem source (e.g. The Enclave on P drive)
                local_root = getattr(parser_cls, 'local_root', None)
                if not local_root:
                    self.stderr.write(self.style.ERROR(
                        f"  Parser {parser_cls.__name__} has storage_type='local' "
                        f"but no local_root set; skipping."
                    ))
                    continue
                files = self._find_candidate_files_local(local_root, parser_cls, cutoff)
                self.stdout.write(f"  Candidate files: {len(files)} (local: {local_root})")
                if not files:
                    continue
                parser = parser_cls()
                for f in files:
                    file_path = f.get('path') or f.get('name', '')
                    try:
                        r_read, r_ins = self._process_file_local(
                            f, parser, parser_cls, dry=dry,
                        )
                        totals['files_ok'] += 1
                        totals['rows_read'] += r_read
                        totals['rows_inserted'] += r_ins
                        self.stdout.write(
                            f"  OK  {f.get('name')}: read={r_read} inserted={r_ins}"
                        )
                    except Exception as exc:
                        totals['files_failed'] += 1
                        err_msg = f"{type(exc).__name__}: {exc}"[:500]
                        self.stderr.write(self.style.ERROR(
                            f"  FAIL {f.get('name')}: {err_msg}"
                        ))
                        logger.exception("Workbook parse failed: %s", file_path)
                        if not dry:
                            self._record_state(file_path, primary_name, 0, 0, err_msg)
                continue

            # SharePoint source (default)
            site_path = _renewal_workbook_site_path(primary_name)
            drive_id = gx.resolve_drive_id(site_host, site_path, library)
            if not drive_id:
                self.stderr.write(self.style.ERROR(
                    f"  Inaccessible: {site_path}. Add to "
                    f"RENEWAL_WORKBOOK_SLUG_OVERRIDES if the slug is non-default."
                ))
                continue

            files = self._find_candidate_files(drive_id, parser_cls, cutoff)
            self.stdout.write(f"  Candidate files: {len(files)}")
            if not files:
                continue

            parser = parser_cls()
            for f in files:
                file_path = f.get('path') or f.get('name', '')
                try:
                    r_read, r_ins = self._process_file(
                        drive_id, f, parser, parser_cls, dry=dry,
                    )
                    totals['files_ok'] += 1
                    totals['rows_read'] += r_read
                    totals['rows_inserted'] += r_ins
                    self.stdout.write(
                        f"  OK  {f.get('name')}: read={r_read} inserted={r_ins}"
                    )
                except Exception as exc:
                    totals['files_failed'] += 1
                    err_msg = f"{type(exc).__name__}: {exc}"[:500]
                    self.stderr.write(self.style.ERROR(
                        f"  FAIL {f.get('name')}: {err_msg}"
                    ))
                    logger.exception("Workbook parse failed: %s", file_path)
                    if not dry:
                        self._record_state(file_path, primary_name, 0, 0, err_msg)

        self.stdout.write(self.style.SUCCESS(
            f"\nDone. files_ok={totals['files_ok']} "
            f"files_failed={totals['files_failed']} "
            f"rows_read={totals['rows_read']} "
            f"rows_inserted={totals['rows_inserted']}"
        ))

    # ── file discovery (local filesystem) ──────────────────────────────────

    def _find_candidate_files_local(self, root_path: str, parser_cls, cutoff: datetime) -> list[dict]:
        """Walk a local filesystem path (e.g. P drive) for files the parser's
        filename_matches accepts. Filter by mtime within the backfill window.
        Returns dicts shaped like the Graph-API path (name/path/lastModified)
        so the rest of the pipeline doesn't care which source."""
        import os as _os
        if not _os.path.isdir(root_path):
            self.stderr.write(self.style.ERROR(
                f"  local_root not accessible: {root_path}"
            ))
            return []
        parser = parser_cls()
        out: list[dict] = []
        for dirpath, _dirs, files in _os.walk(root_path):
            for name in files:
                if not parser.filename_matches(name):
                    continue
                full = _os.path.join(dirpath, name)
                try:
                    mtime = datetime.utcfromtimestamp(_os.path.getmtime(full))
                except OSError:
                    continue
                if cutoff and mtime < cutoff:
                    continue
                out.append({
                    'name': name,
                    'path': full,   # absolute path — used as source_file identifier
                    'mtime': mtime,
                })
        # Sort newest-first for deterministic order
        out.sort(key=lambda d: d['mtime'], reverse=True)
        return out

    def _process_file_local(self, file_item: dict, parser, parser_cls, *, dry: bool) -> tuple[int, int]:
        """Local-filesystem analog of _process_file. Reads bytes directly,
        parses, upserts. source_file is the absolute path."""
        import openpyxl

        source_file = file_item.get('path') or ''
        with open(source_file, 'rb') as fh:
            raw = fh.read()
        wb = openpyxl.load_workbook(io.BytesIO(raw), data_only=True, read_only=False)

        rows_read = 0
        rows_to_insert: list[tuple] = []
        for prow in parser.parse(wb, source_file):
            rows_read += 1
            row_hash = prow.row_hash()
            rows_to_insert.append((
                prow.property_name, None, prow.year, prow.month,
                prow.apt, prow.resident_name, prow.floorplan,
                prow.sqft, prow.move_in_date, prow.lease_start_date, prow.lease_end_date,
                prow.override_offer, prow.override_pct,
                prow.contact_1, prow.contact_2, prow.contact_3, prow.contact_4,
                prow.actual_offer, prow.term_chosen, prow.concession,
                prow.notes, prow.renewal_decision, prow.agent_assigned,
                source_file, prow.source_sheet, prow.source_row,
                row_hash, parser_cls.__name__,
            ))

        if dry or not rows_to_insert:
            return rows_read, 0

        inserted = 0
        with transaction.atomic():
            with connection.cursor() as c:
                c.execute(
                    "SELECT COUNT(*) FROM web_ai.renewal_workbook_row WHERE source_file = %s",
                    [source_file],
                )
                before = int(c.fetchone()[0] or 0)
                c.executemany(INSERT_SQL, rows_to_insert)
                c.execute(
                    "SELECT COUNT(*) FROM web_ai.renewal_workbook_row WHERE source_file = %s",
                    [source_file],
                )
                after = int(c.fetchone()[0] or 0)
                inserted = max(0, after - before)
            primary_name = parser_cls.properties[0] if parser_cls.properties else ''
            self._record_state(source_file, primary_name, rows_read, inserted, None)

        return rows_read, inserted

    # ── file discovery (SharePoint) ────────────────────────────────────────

    def _find_candidate_files(self, drive_id: str, parser_cls, cutoff: datetime) -> list[dict]:
        """Walk the property's library for files the parser's filename_matches
        accepts. Filter to files modified within the backfill window."""
        from dashboard import graph_api as gx

        try:
            root_items = gx.list_library(drive_id, '')
        except Exception:
            return []
        # Find any folder containing 'renewal' to start the walk
        renewal_roots = [
            it.get('name', '') for it in root_items
            if 'folder' in it and 'renewal' in (it.get('name') or '').lower()
        ] or ['']

        all_files: list[dict] = []
        for root in renewal_roots:
            try:
                items = gx.list_drive_folder_recursive(
                    drive_id, root, max_depth=4, max_items=300,
                )
            except Exception:
                continue
            for it in items:
                name = it.get('name') or ''
                if not parser_cls().filename_matches(name):
                    continue
                # last-modified filter
                lm = it.get('lastModified') or it.get('lastModifiedDateTime') or ''
                if lm and cutoff:
                    try:
                        # Graph returns ISO 8601 like '2026-05-31T16:42:33Z'
                        mod_dt = datetime.fromisoformat(lm.replace('Z', '+00:00')).replace(tzinfo=None)
                        if mod_dt < cutoff:
                            continue
                    except (ValueError, TypeError):
                        pass
                full_path = (root + '/' + (it.get('path') or '')).strip('/') if root else (it.get('path') or '')
                it_with_path = dict(it)
                it_with_path['path'] = full_path or name
                all_files.append(it_with_path)
        return all_files

    # ── per-file ───────────────────────────────────────────────────────────

    def _process_file(self, drive_id: str, file_item: dict, parser, parser_cls,
                      *, dry: bool) -> tuple[int, int]:
        """Download → openpyxl → parser.parse → upsert. Returns (read, inserted)."""
        import openpyxl
        from dashboard import graph_api as gx

        item_id = file_item.get('id') or ''
        source_file = file_item.get('path') or file_item.get('name') or ''
        if not item_id:
            raise ValueError(f"No item id for {source_file}")

        raw = self._download_bytes(drive_id, item_id)
        wb = openpyxl.load_workbook(io.BytesIO(raw), data_only=True, read_only=False)

        rows_read = 0
        rows_to_insert: list[tuple] = []
        for prow in parser.parse(wb, source_file):
            rows_read += 1
            row_hash = prow.row_hash()
            rows_to_insert.append((
                prow.property_name, None, prow.year, prow.month,
                prow.apt, prow.resident_name, prow.floorplan,
                prow.sqft, prow.move_in_date, prow.lease_start_date, prow.lease_end_date,
                prow.override_offer, prow.override_pct,
                prow.contact_1, prow.contact_2, prow.contact_3, prow.contact_4,
                prow.actual_offer, prow.term_chosen, prow.concession,
                prow.notes, prow.renewal_decision, prow.agent_assigned,
                source_file, prow.source_sheet, prow.source_row,
                row_hash, parser_cls.__name__,
            ))

        if dry or not rows_to_insert:
            return rows_read, 0

        inserted = 0
        with transaction.atomic():
            with connection.cursor() as c:
                c.execute(
                    "SELECT COUNT(*) FROM web_ai.renewal_workbook_row WHERE source_file = %s",
                    [source_file],
                )
                before = int(c.fetchone()[0] or 0)
                c.executemany(INSERT_SQL, rows_to_insert)
                c.execute(
                    "SELECT COUNT(*) FROM web_ai.renewal_workbook_row WHERE source_file = %s",
                    [source_file],
                )
                after = int(c.fetchone()[0] or 0)
                inserted = max(0, after - before)
            primary_name = parser_cls.properties[0] if parser_cls.properties else ''
            self._record_state(source_file, primary_name, rows_read, inserted, None)

        return rows_read, inserted

    @staticmethod
    def _download_bytes(drive_id: str, item_id: str) -> bytes:
        """Fetch the file's raw bytes via Graph API."""
        from dashboard import graph_api as gx
        token = gx.get_access_token()
        if not token:
            raise RuntimeError('Graph token unavailable')
        url = f'{gx.GRAPH_BASE}/drives/{drive_id}/items/{urllib.parse.quote(item_id)}/content'
        req = urllib.request.Request(url, headers={'Authorization': f'Bearer {token}'})
        with urllib.request.urlopen(req, timeout=60) as resp:
            return resp.read()

    @staticmethod
    def _record_state(source_file: str, property_name: str,
                       rows_read: int, rows_inserted: int,
                       error: Optional[str]) -> None:
        with connection.cursor() as c:
            c.execute(
                UPSERT_STATE_SQL,
                [source_file, property_name, rows_read, rows_inserted, error],
            )
