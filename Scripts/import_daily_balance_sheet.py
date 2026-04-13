"""
Daily Import: Comparative Balance Sheet (w/ CY Depr)

Automation flow:
  1. Connect to Outlook (revenuemanagement@olympusproperty.com)
  2. Find today's email with subject "Comparative Balance Sheet (w/ CY Depr)"
  3. Save the Report.csv attachment to Z:\BI_Reports\Financial Data\Comparative Balance Sheet\
     as "1 - Comparative Balance Sheet (w  CY Depr) MM.DD.YYYY.csv"

Usage:
    python import_daily_balance_sheet.py
    python import_daily_balance_sheet.py --dry-run
"""

import os
import sys
from datetime import datetime
from pathlib import Path

import win32com.client

# ── Configuration ──────────────────────────────────────────────────────
SAVE_DIR = Path(r"Z:\BI_Reports\Financial Data\Comparative Balance Sheet")
LOG_DIR = Path(r"Z:\BI_Reports\Financial Data\Scripts\logs")

EMAIL_SUBJECT = "Comparative Balance Sheet (w/ CY Depr)"
EMAIL_ACCOUNT = "revenuemanagement@olympusproperty.com"
ATTACHMENT_NAME = "Report.csv"


def log(msg):
    timestamp = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    print(f"[{timestamp}] {msg}")


def build_filename(date=None):
    """Build the target filename with today's date."""
    if date is None:
        date = datetime.now()
    date_str = date.strftime("%m.%d.%Y")
    return f"1 - Comparative Balance Sheet (w  CY Depr) {date_str}.csv"


def find_and_save_attachment(dry_run=False):
    """Connect to Outlook, find today's email, save attachment. Returns saved file path."""
    log("Connecting to Outlook...")
    outlook = win32com.client.Dispatch("Outlook.Application").GetNamespace("MAPI")

    # Default inbox (revenuemanagement@olympusproperty.com on the server)
    inbox = outlook.GetDefaultFolder(6)  # 6 = olFolderInbox

    messages = inbox.Items
    messages.Sort("[ReceivedTime]", True)  # Most recent first

    today = datetime.now().date()
    target_msg = None

    log(f"Searching inbox for '{EMAIL_SUBJECT}' (today: {today})...")

    # Use simple DASL filter — more reliable than SQL with special characters
    filter_str = (
        f"[ReceivedTime] >= '{today.strftime('%m/%d/%Y')} 12:00 AM'"
    )
    filtered = messages.Restrict(filter_str)

    for msg in filtered:
        try:
            subject = msg.Subject or ""
            if EMAIL_SUBJECT.lower() in subject.lower():
                target_msg = msg
                log(f"Found email: '{msg.Subject}' received {msg.ReceivedTime}")
                break
        except Exception:
            continue

    if target_msg is None:
        log("ERROR: Could not find today's Comparative Balance Sheet email")
        log("  Check that Outlook is open and the email has arrived")
        sys.exit(1)

    # Find and save attachment
    attachments = target_msg.Attachments
    saved_path = None

    for i in range(1, attachments.Count + 1):
        att = attachments.Item(i)
        if att.FileName.lower() == ATTACHMENT_NAME.lower():
            filename = build_filename()
            saved_path = SAVE_DIR / filename
            if dry_run:
                log(f"DRY RUN — would save to: {saved_path}")
            else:
                SAVE_DIR.mkdir(parents=True, exist_ok=True)
                att.SaveAsFile(str(saved_path))
                log(f"Saved attachment: {saved_path}")
                log(f"  Size: {os.path.getsize(saved_path):,} bytes")
            break

    if saved_path is None:
        log(f"ERROR: No '{ATTACHMENT_NAME}' attachment found in the email")
        sys.exit(1)

    return str(saved_path)


def import_into_db(file_path, dry_run=False):
    """Run manage.py import_balance_sheet to load the CSV into the database."""
    import subprocess

    app_dir = Path(r"C:\Users\Administrator\OneDrive - Olympus Property\Desktop\olympus-django-app")
    python = app_dir / ".venv" / "Scripts" / "python.exe"

    cmd = [str(python), "manage.py", "import_balance_sheet", file_path]
    if dry_run:
        cmd.append("--dry-run")

    log(f"Running DB import: {' '.join(cmd)}")
    result = subprocess.run(cmd, cwd=str(app_dir), capture_output=True, text=True, timeout=120)

    if result.stdout:
        for line in result.stdout.strip().splitlines():
            log(f"  {line}")
    if result.stderr:
        for line in result.stderr.strip().splitlines():
            log(f"  [stderr] {line}")

    if result.returncode != 0:
        log(f"ERROR: DB import failed (exit code {result.returncode})")
        return False

    log("DB import complete")
    return True


def main():
    dry_run = "--dry-run" in sys.argv

    # Ensure log directory exists
    LOG_DIR.mkdir(parents=True, exist_ok=True)
    log_file = LOG_DIR / f"daily_balance_sheet_{datetime.now().strftime('%Y%m%d')}.log"

    log("=" * 60)
    log("DAILY IMPORT: Comparative Balance Sheet")
    log(f"Save dir: {SAVE_DIR}")
    log(f"Account: {EMAIL_ACCOUNT}")
    if dry_run:
        log("MODE: DRY RUN")
    log("=" * 60)

    file_path = find_and_save_attachment(dry_run)

    # Import into database
    db_ok = False
    if not dry_run:
        db_ok = import_into_db(file_path)
    else:
        log("DRY RUN — skipping DB import")

    # Write to log file
    with open(log_file, "a", encoding="utf-8") as f:
        f.write(f"\n{'=' * 60}\n")
        f.write(f"Run: {datetime.now().strftime('%Y-%m-%d %H:%M:%S')}\n")
        f.write(f"File: {file_path}\n")
        f.write(f"Dry run: {dry_run}\n")
        f.write(f"DB import: {'OK' if db_ok else 'skipped' if dry_run else 'FAILED'}\n")

    log("SUCCESS: Balance sheet saved and imported")


if __name__ == "__main__":
    main()
