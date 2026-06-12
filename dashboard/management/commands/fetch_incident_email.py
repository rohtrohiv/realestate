"""Fetch Critical Incident Report attachment from Outlook and import into DB.

Monitors the Outlook Inbox subfolder "Critical Incident Reporting" for the
latest unread email, saves the .xlsx attachment to Z:\\Critical Incident Reporting
(overwriting any existing file), then runs the incident import logic.

Usage:
    python manage.py fetch_incident_email
    python manage.py fetch_incident_email --dry-run
    python manage.py fetch_incident_email --folder "Critical Incident Reporting"

Schedule via Windows Task Scheduler to run every Tuesday at 9:20 AM CT.
"""
import os
import shutil
from datetime import date, timedelta

from django.core.management.base import BaseCommand

DEST_FOLDER = r'Z:\Critical Incident Reporting'


class Command(BaseCommand):
    help = 'Fetch incident report from Outlook email and import into database'

    def add_arguments(self, parser):
        parser.add_argument(
            '--folder', default='Critical Incident Reporting',
            help='Outlook Inbox subfolder name (default: "Critical Incident Reporting")',
        )
        parser.add_argument(
            '--dry-run', action='store_true',
            help='Download attachment but do not import into database',
        )
        parser.add_argument(
            '--skip-download', action='store_true',
            help='Skip Outlook check; just import the file already in Z: drive',
        )

    def handle(self, *args, **options):
        folder_name = options['folder']
        dry_run = options['dry_run']
        skip_download = options['skip_download']

        if not skip_download:
            saved_path = self._fetch_from_outlook(folder_name)
            if not saved_path:
                return
        else:
            # Find the xlsx file already in the destination folder
            saved_path = self._find_existing_file()
            if not saved_path:
                self.stderr.write('No .xlsx file found in ' + DEST_FOLDER)
                return

        if dry_run:
            self.stdout.write(f'[DRY RUN] Would import: {saved_path}')
            return

        self._import_file(saved_path)

    def _fetch_from_outlook(self, folder_name):
        """Connect to Outlook, find the subfolder, get latest email attachment."""
        try:
            import win32com.client
        except ImportError:
            self.stderr.write('pywin32 is required: pip install pywin32')
            return None

        self.stdout.write('Connecting to Outlook...')
        try:
            outlook = win32com.client.Dispatch('Outlook.Application')
            mapi = outlook.GetNamespace('MAPI')
        except Exception as e:
            self.stderr.write(f'Could not connect to Outlook: {e}')
            return None

        # Get Inbox (folder type 6)
        try:
            inbox = mapi.GetDefaultFolder(6)
        except Exception as e:
            self.stderr.write(f'Could not access Inbox: {e}')
            return None

        # Find the subfolder
        target_folder = None
        for f in inbox.Folders:
            if f.Name == folder_name:
                target_folder = f
                break

        if not target_folder:
            self.stderr.write(
                f'Folder "{folder_name}" not found under Inbox. '
                f'Available: {[f.Name for f in inbox.Folders]}'
            )
            return None

        # Get messages sorted by received time (newest first)
        messages = target_folder.Items
        messages.Sort('[ReceivedTime]', True)  # descending

        if messages.Count == 0:
            self.stderr.write(f'No emails in "{folder_name}"')
            return None

        # Get the most recent email
        latest = messages.GetFirst()
        self.stdout.write(
            f'Latest email: "{latest.Subject}" received {latest.ReceivedTime}'
        )

        # Find .xlsx attachment
        attachment = None
        for i in range(1, latest.Attachments.Count + 1):
            att = latest.Attachments.Item(i)
            if att.FileName.endswith(('.xlsx', '.xls')):
                attachment = att
                break

        if not attachment:
            self.stderr.write('No Excel attachment found in the latest email')
            return None

        # Ensure destination folder exists
        os.makedirs(DEST_FOLDER, exist_ok=True)

        # Save attachment (overwrite existing)
        dest_path = os.path.join(DEST_FOLDER, attachment.FileName)
        self.stdout.write(f'Saving attachment: {attachment.FileName} -> {dest_path}')
        attachment.SaveAsFile(dest_path)

        self.stdout.write(self.style.SUCCESS(f'Attachment saved: {dest_path}'))
        return dest_path

    def _find_existing_file(self):
        """Find the most recent .xlsx file in the destination folder."""
        if not os.path.isdir(DEST_FOLDER):
            return None
        xlsx_files = [
            os.path.join(DEST_FOLDER, f)
            for f in os.listdir(DEST_FOLDER)
            if f.endswith(('.xlsx', '.xls'))
        ]
        if not xlsx_files:
            return None
        # Return most recently modified
        return max(xlsx_files, key=os.path.getmtime)

    def _import_file(self, file_path):
        """Import the Excel file into CriticalIncident table."""
        import openpyxl
        from dashboard.management.commands.import_incidents import (
            build_column_map, clamp_field_lengths, empty_fields,
            parse_datetime_str, parse_date_str, clean_text, parse_state,
        )
        from dashboard.models import CriticalIncident

        self.stdout.write(f'Importing {file_path}...')

        wb = openpyxl.load_workbook(file_path, read_only=True, data_only=True)
        ws = wb.worksheets[0]

        # Auto-detect header row
        header_row = 8
        for r in range(1, 15):
            val = ws.cell(r, 1).value
            if val and str(val).strip().lower() == 'portfolio':
                header_row = r
                break

        data_start = header_row + 1
        batch_id = date.today().isoformat()
        column_map = build_column_map(ws, header_row)
        today = date.today()
        cutoff = today - timedelta(days=7)

        created = 0
        updated = 0
        skipped = 0

        for row in ws.iter_rows(min_row=data_start, max_col=25, values_only=True):
            if not row or not any(row):
                skipped += 1
                continue

            fields = empty_fields()
            for col_idx, field_name in column_map.items():
                val = row[col_idx - 1] if col_idx <= len(row) else None
                if field_name in ('incident_datetime', 'reported_datetime'):
                    fields[field_name] = parse_datetime_str(val)
                elif field_name == 'date_resolved':
                    fields[field_name] = parse_date_str(val)
                else:
                    fields[field_name] = clean_text(val)

            if not fields.get('property_name') or not fields.get('incident_datetime'):
                skipped += 1
                continue

            fields['is_resolved'] = fields['date_resolved'] is not None
            fields['state'] = parse_state(fields.get('property_address', ''))
            fields['combined_details'] = '; '.join(filter(None, [
                fields.get('description', ''),
                fields.get('other_services', ''),
                fields.get('resolution_details', ''),
            ]))
            fields['is_critical_final'] = (
                fields.get('is_critical_user', '').strip().lower() == 'yes'
            )
            fields['import_batch'] = batch_id
            clamp_field_lengths(fields)

            # Duplicate check: match on property address + datetime + issue type
            lookup = {
                'property_address': fields['property_address'],
                'incident_datetime': fields['incident_datetime'],
                'critical_issue_type': fields.get('critical_issue_type', ''),
            }
            # Layouts without an address column (LivCor) need the property
            # name in the match key or same-time incidents would collide
            if not fields['property_address']:
                lookup['property_name'] = fields['property_name']
            inc_dt = fields.get('incident_datetime')
            fields['is_new'] = bool(inc_dt and inc_dt.date() >= cutoff)

            existing = CriticalIncident.objects.filter(**lookup).first()
            if existing:
                for k, v in fields.items():
                    if k not in ('property_address', 'incident_datetime', 'description'):
                        setattr(existing, k, v)
                existing.save()
                updated += 1
            else:
                CriticalIncident.objects.create(**fields)
                created += 1

        wb.close()
        self.stdout.write(self.style.SUCCESS(
            f'Done: {created} created, {updated} updated, {skipped} skipped'
        ))
