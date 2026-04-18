"""
Pull quarterly "Detailed Qtrly IS w/ Budget" PDF reports from RealPage.

Replaces the VBA macros in Final_Qrtly_Reports.xlsm. Uses the same active
property list from the SOT, downloads each property's quarterly IS PDF,
moves + copies to correct folders, and sends an HTML summary email.

State tracking: Saves progress to Z:\\BI_Reports\\Scripts\\quarterly_state_{YYYY}_Q{N}.json
so it can resume where it left off if interrupted.

Usage:
    python manage.py pull_quarterly_reports                        # Current quarter, headless
    python manage.py pull_quarterly_reports --visible              # Watch it run
    python manage.py pull_quarterly_reports --quarter 1 --year 2026  # Specific quarter
    python manage.py pull_quarterly_reports --property 119         # Single property
    python manage.py pull_quarterly_reports --dry-run              # List properties only
    python manage.py pull_quarterly_reports --reset                # Clear state, start fresh
"""
import json
import os
import re
import sys
import time
import shutil
import tempfile
import logging
from datetime import date, datetime
from calendar import monthrange
from pathlib import Path

from django.core.management.base import BaseCommand
from django.db import connection

# ---------------------------------------------------------------------------
# State file location
# ---------------------------------------------------------------------------
STATE_DIR = Path(r'Z:\BI_Reports\Scripts')

# ---------------------------------------------------------------------------
# Logging
# ---------------------------------------------------------------------------
logger = logging.getLogger('pull_quarterly')

# ---------------------------------------------------------------------------
# Reuse shared functions from pull_finals_reports
# ---------------------------------------------------------------------------
from dashboard.management.commands.pull_finals_reports import (
    get_active_properties,
    create_driver,
    login_to_realpage,
    _find_frame_with_element,
    _is_error,
    _wait_and_switch_new_tab,
    _find_property_accounting_folder,
    ONEDRIVE_ROOT,
)


# ===========================================================================
# 1. Quarter helpers
# ===========================================================================

def get_current_quarter():
    """Return (quarter_number, year) for the current quarter based on prior month."""
    today = date.today()
    prior_month = today.month - 1 if today.month > 1 else 12
    prior_year = today.year if today.month > 1 else today.year - 1
    quarter = (prior_month - 1) // 3 + 1
    return quarter, prior_year


def get_quarter_dates(quarter, year):
    """Return (as_of_date_str, quarter_label, mm_yy, month_folder, year_str).

    as_of_date = end of prior month (for the report parameter)
    quarter_label = "Q1", "Q2", etc.
    mm_yy = prior month in MM.YY format (for filename)
    month_folder = "MM - MonthName" (for Finals folder)
    """
    today = date.today()
    # As-of date is end of prior month
    prior_month = today.month - 1 if today.month > 1 else 12
    prior_year = today.year if today.month > 1 else today.year - 1
    _, last_day = monthrange(prior_year, prior_month)
    as_of = f"{prior_month:02d}/{last_day:02d}/{prior_year}"
    mm_yy = f"{prior_month:02d}.{prior_year % 100:02d}"
    month_name = date(prior_year, prior_month, 1).strftime('%B')
    month_folder = f"{prior_month:02d} - {month_name}"
    quarter_label = f"Q{quarter}"
    return as_of, quarter_label, mm_yy, month_folder, str(prior_year)


def get_reporting_month_year(quarter, year):
    """Return (month, year) to use for active property calculation.

    Uses end of prior month as the reporting period.
    """
    today = date.today()
    prior_month = today.month - 1 if today.month > 1 else 12
    prior_year = today.year if today.month > 1 else today.year - 1
    return prior_month, prior_year


# ===========================================================================
# 2. State file management
# ===========================================================================

def _state_path(year, quarter):
    return STATE_DIR / f'quarterly_state_{year}_Q{quarter}.json'


def load_state(year, quarter, properties):
    path = _state_path(year, quarter)
    if path.exists():
        with open(path, 'r') as f:
            state = json.load(f)
        for code, name in properties:
            key = str(code)
            if key not in state:
                state[key] = {
                    'prop_code': code, 'prop_name': name,
                    'status': 'pending',
                    'filename': '', 'moved_to': '', 'copied_to': '',
                    'moved_ok': False, 'copied_ok': False, 'error': '',
                }
        return state

    state = {}
    for code, name in properties:
        state[str(code)] = {
            'prop_code': code, 'prop_name': name,
            'status': 'pending',
            'filename': '', 'moved_to': '', 'copied_to': '',
            'moved_ok': False, 'copied_ok': False, 'error': '',
        }
    save_state(year, quarter, state)
    return state


def save_state(year, quarter, state):
    path = _state_path(year, quarter)
    with open(path, 'w') as f:
        json.dump(state, f, indent=2)


def clear_state(year, quarter):
    path = _state_path(year, quarter)
    if path.exists():
        path.unlink()


def get_pending_properties(state):
    pending = []
    for key, entry in state.items():
        if entry['status'] == 'pending':
            pending.append((entry['prop_code'], entry['prop_name']))
    return sorted(pending, key=lambda x: x[0])


def get_all_results(state):
    return [entry for entry in state.values()]


# ===========================================================================
# 3. Navigate to the quarterly report template
# ===========================================================================

def navigate_to_quarterly_report(driver, wait):
    """Navigate to Report Center > Financial reports > filter for quarterly IS template.

    Path: Main Menu > Report Center > "Financial reports" link > frame 0 > filter

    Returns True if the report template is found and filtered.
    """
    from selenium.webdriver.common.by import By
    from selenium.webdriver.common.keys import Keys
    from selenium.webdriver.support import expected_conditions as EC

    driver.switch_to.default_content()

    # Click Applications / Main Menu
    logger.info('Opening Main Menu...')
    try:
        el = wait.until(EC.element_to_be_clickable((By.ID, 'main-menu')))
        el.click()
        time.sleep(8)
    except Exception as e:
        logger.error(f'Could not click main-menu: {e}')
        return False

    # Click Report Center
    logger.info('Opening Report Center...')
    try:
        el = wait.until(EC.element_to_be_clickable((By.ID, 'reportcenter')))
        el.click()
        time.sleep(8)
    except Exception as e:
        logger.error(f'Could not click reportcenter: {e}')
        return False

    # Click "Financial reports" link text
    logger.info('Opening Financial reports...')
    try:
        el = driver.find_element(By.LINK_TEXT, 'Financial reports')
        el.click()
    except Exception:
        try:
            el = driver.find_element(
                By.XPATH, "//*[@id='iaam-reportcenter']/div[1]/ul/li[2]/a"
            )
            el.click()
        except Exception:
            logger.error('Could not find Financial reports link')
            return False
    time.sleep(8)

    # Switch to frame 0 (iamain) where the filter element lives
    logger.info('Switching to report list frame...')
    driver.switch_to.default_content()
    try:
        driver.switch_to.frame(0)
        time.sleep(2)
    except Exception:
        pass

    # If filter not found in frame 0, search all frames
    try:
        driver.find_element(By.ID, 'filter')
    except Exception:
        driver.switch_to.default_content()
        if not _find_frame_with_element(driver, 'filter'):
            logger.error('Could not find filter element in any frame')
            return False

    # Type the report name and press Enter
    try:
        filt = driver.find_element(By.ID, 'filter')
        filt.click()
        time.sleep(1)
        filt.clear()
        filt.send_keys('5 - Detailed Qtrly IS w/ Budget')
        time.sleep(1)
        filt.send_keys(Keys.RETURN)
        time.sleep(3)
        logger.info('Filtered for quarterly IS report template.')
        return True
    except Exception as e:
        logger.error(f'Could not filter for quarterly report: {e}')
        return False


# ===========================================================================
# 4. Per-property quarterly report pull
# ===========================================================================

def pull_single_quarterly_report(driver, wait, prop_code, prop_name, as_of_date, download_dir):
    """Pull a single property's quarterly IS w/ Budget PDF.

    Flow:
      1. In the filtered report list, switch to frame and click PDF link
      2. New window opens with a property picker
      3. Switch to picker iframe, click Select, search for property, select it, close
      4. Set as-of date
      5. Click OK — PDF downloads in the original window
      6. Switch back to original window

    Returns path to downloaded file on success, None on failure.
    """
    from selenium.webdriver.common.by import By
    from selenium.webdriver.common.keys import Keys
    from selenium.webdriver.support import expected_conditions as EC

    logger.info(f'--- Property {prop_code} {prop_name} ---')

    # Make sure we're in the right frame with the report list
    driver.switch_to.default_content()
    if not _find_frame_with_element(driver, 'filter'):
        logger.error(f'  [{prop_code}] Could not find report list frame')
        return None

    # Switch one more level into the report content frame
    try:
        driver.switch_to.frame(0)
        time.sleep(0.5)
    except Exception:
        pass

    # Click the PDF link to open the property picker
    original_window = driver.current_window_handle
    handles_before = driver.window_handles

    try:
        pdf_link = driver.find_element(By.LINK_TEXT, 'PDF')
        pdf_link.click()
        time.sleep(8)
    except Exception as e:
        logger.error(f'  [{prop_code}] Could not find PDF link: {e}')
        return None

    # Switch to the new window (property picker)
    if not _wait_and_switch_new_tab(driver, handles_before, timeout=15):
        logger.error(f'  [{prop_code}] Picker window did not open')
        return None
    logger.info(f'  [{prop_code}] Switched to picker window')

    time.sleep(2)

    # Switch to the picker iframe
    try:
        picker_frame = wait.until(EC.presence_of_element_located(
            (By.ID, 'picker_iframe-0')
        ))
        driver.switch_to.frame(picker_frame)
        time.sleep(1)
    except Exception as e:
        logger.error(f'  [{prop_code}] Could not switch to picker iframe: {e}')
        _close_extra_windows(driver, original_window)
        return None

    # Click "Select" link to open the property search
    try:
        driver.execute_script(
            "arguments[0].click();",
            driver.find_element(By.XPATH,
                "//a[contains(@class,'qx-ms-actionlink') and normalize-space()='Select']"
            )
        )
        time.sleep(1)
    except Exception as e:
        logger.error(f'  [{prop_code}] Could not click Select: {e}')
        _close_extra_windows(driver, original_window)
        return None

    # Search for the property
    search_text = f'{prop_code}--{prop_name}'
    try:
        search_input = driver.find_element(
            By.CSS_SELECTOR, "input.qx-header-filter-input[placeholder='Search items']"
        )
        search_input.clear()
        search_input.send_keys(search_text)
        time.sleep(1)
    except Exception as e:
        logger.error(f'  [{prop_code}] Could not search for property: {e}')
        _close_extra_windows(driver, original_window)
        return None

    # Click the first matching item
    try:
        driver.execute_script(
            "arguments[0].click();",
            driver.find_element(By.XPATH,
                "//div[@class='qx-ms-content']//div[contains(@class,'qx-ms-item')][1]"
                "//div[contains(@class,'qx-ms-item-select')]//a"
            )
        )
        time.sleep(0.5)
    except Exception as e:
        logger.error(f'  [{prop_code}] Could not select property from list: {e}')
        _close_extra_windows(driver, original_window)
        return None

    # Click the Close/OK button on the picker
    try:
        driver.execute_script(
            "arguments[0].click();",
            driver.find_element(
                By.CSS_SELECTOR, "button.qx-ms-close.btn.btn-primary.btn-sm"
            )
        )
        time.sleep(1)
    except Exception as e:
        logger.warning(f'  [{prop_code}] Could not click picker close: {e}')

    # Set the as-of date
    try:
        date_field = driver.find_element(By.ID, 'asofdate')
        date_field.click()
        date_field.clear()
        date_field.send_keys(as_of_date)
        time.sleep(0.5)
    except Exception as e:
        logger.error(f'  [{prop_code}] Could not set as-of date: {e}')
        _close_extra_windows(driver, original_window)
        return None

    # Click OK to generate and download the PDF
    try:
        ok_btn = driver.find_element(
            By.XPATH, "//input[@type='button' and @value='OK']"
        )
        ok_btn.click()
        time.sleep(1)
    except Exception as e:
        logger.error(f'  [{prop_code}] Could not click OK: {e}')
        _close_extra_windows(driver, original_window)
        return None

    logger.info(f'  [{prop_code}] Report requested, waiting for download...')

    # Switch back to original window
    driver.switch_to.window(original_window)
    driver.switch_to.default_content()
    time.sleep(2)

    # Wait for the PDF to download
    downloaded_file = _wait_for_download(download_dir, '.pdf', timeout=60)
    if not downloaded_file:
        logger.error(f'  [{prop_code}] PDF download did not complete')
        return None

    logger.info(f'  [{prop_code}] Downloaded: {os.path.basename(downloaded_file)}')

    # Close any extra windows that might still be open
    _close_extra_windows(driver, original_window)

    return downloaded_file


def _wait_for_download(download_dir, extension, timeout=60):
    """Wait for a file with the given extension to appear in download_dir."""
    for _ in range(timeout):
        time.sleep(1)
        files = os.listdir(download_dir)
        target = [f for f in files if f.lower().endswith(extension)
                   and not f.endswith('.crdownload')]
        partial = [f for f in files if f.endswith('.crdownload')]
        if target and not partial:
            return os.path.join(download_dir, target[0])
    return None


def _close_extra_windows(driver, keep_handle):
    """Close all windows except the one we want to keep."""
    try:
        for handle in driver.window_handles:
            if handle != keep_handle:
                driver.switch_to.window(handle)
                driver.close()
        driver.switch_to.window(keep_handle)
        driver.switch_to.default_content()
    except Exception:
        pass


# ===========================================================================
# 5. File move + copy
# ===========================================================================

def move_and_copy_file(source_path, prop_code, prop_name, mm_yy, quarter_label,
                       month_folder, year_str):
    """Move to Financial Reports Finals folder, copy to property accounting folder."""
    filename = f"{mm_yy} - {prop_code} {prop_name} {quarter_label} IS w Budget.pdf"
    result = {
        'filename': filename,
        'moved_to': '',
        'copied_to': '',
        'moved_ok': False,
        'copied_ok': False,
        'error': '',
    }

    # Move destination: same Finals folder structure as monthly
    finals_dir = os.path.join(
        ONEDRIVE_ROOT, 'Accounting', 'Financial Reports',
        f'{year_str} Financials', 'Finals', month_folder
    )
    os.makedirs(finals_dir, exist_ok=True)
    move_dest = os.path.join(finals_dir, filename)
    result['moved_to'] = move_dest

    try:
        if os.path.exists(move_dest):
            logger.warning(f'  [{prop_code}] File already exists, overwriting')
        shutil.move(source_path, move_dest)
        result['moved_ok'] = os.path.exists(move_dest)
    except Exception as e:
        result['error'] = f'Move failed: {e}'
        logger.error(f'  [{prop_code}] Move failed: {e}')

    # Copy to property folder — try it, but if the folder doesn't exist
    # just skip (files can be moved to property folders from the server later)
    acct_folder, use_code_sub = _find_property_accounting_folder(prop_code, prop_name)

    if use_code_sub:
        prop_acct_dir = os.path.join(acct_folder, year_str, str(prop_code))
    else:
        prop_acct_dir = os.path.join(acct_folder, year_str, 'Finals')

    result['copied_to'] = os.path.join(prop_acct_dir, filename)

    # Check if the property accounting folder exists before trying to copy
    # If it doesn't exist, skip the copy — it can be done on the server later
    if os.path.isdir(os.path.dirname(prop_acct_dir)):
        try:
            os.makedirs(prop_acct_dir, exist_ok=True)
            copy_dest = os.path.join(prop_acct_dir, filename)
            if os.path.exists(move_dest):
                shutil.copy2(move_dest, copy_dest)
                result['copied_ok'] = os.path.exists(copy_dest)
                if use_code_sub:
                    logger.info(f'  [{prop_code}] Copied to shared folder with code subfolder')
            else:
                result['error'] += ' Copy skipped (moved file missing).'
        except Exception as e:
            result['error'] += f' Copy failed: {e}'
            logger.error(f'  [{prop_code}] Copy failed: {e}')
    else:
        # Property folder not available on this machine — skip copy
        logger.info(f'  [{prop_code}] Property folder not found locally, skipping copy (will do on server)')
        result['copied_ok'] = False
        result['error'] = 'Copy deferred — property folder not on this machine'

    return result


# ===========================================================================
# 6. Summary email
# ===========================================================================

def send_summary_email(results, period_str):
    """Send HTML summary email via Outlook."""
    import win32com.client as win32

    success = [r for r in results if r['moved_ok'] and r['copied_ok']]
    partial = [r for r in results if r['moved_ok'] != r['copied_ok']]
    failed = [r for r in results if not r['moved_ok'] and not r['copied_ok']]

    html = f"""<html><body style="font-family:Calibri;font-size:11pt;">
<p>Hi Team,</p>
<p>Below is confirmation of {period_str} Quarterly IS w/ Budget PDFs moved to
Financial Reports and copied to each property Accounting folder.</p>
<p><b>Summary:</b> {len(success)} succeeded, {len(partial)} partial, {len(failed)} failed
out of {len(results)} properties.</p>

<h3>Results</h3>
<table border="1" cellspacing="0" cellpadding="5" style="border-collapse:collapse;">
<tr style="background:#4472C4;color:white;">
<th>#</th><th>Code</th><th>Property</th><th>File</th><th>Moved</th><th>Copied</th><th>Status</th>
</tr>
"""
    for i, r in enumerate(results, 1):
        if r['moved_ok'] and r['copied_ok']:
            status, color = 'Moved & Copied', '#E2EFDA'
        elif r['moved_ok']:
            status, color = 'Moved Only', '#FFF2CC'
        elif r['copied_ok']:
            status, color = 'Copied Only', '#FFF2CC'
        else:
            status, color = 'Failed', '#FCE4EC'

        html += f"""<tr style="background:{color};">
<td>{i}</td><td>{r['prop_code']}</td><td>{r['prop_name']}</td>
<td>{r['filename']}</td>
<td>{'Yes' if r['moved_ok'] else 'No'}</td>
<td>{'Yes' if r['copied_ok'] else 'No'}</td>
<td>{status}</td>
</tr>
"""

    html += "</table>"

    if failed or partial:
        html += "<h3>Errors</h3><ul>"
        for r in failed + partial:
            html += f"<li>{r['prop_code']} {r['prop_name']}: {r.get('error', 'Unknown')}</li>"
        html += "</ul>"

    html += """<p>Best,<br>Theresa</p></body></html>"""

    try:
        outlook = win32.Dispatch("Outlook.Application")
        mail = outlook.CreateItem(0)
        mail.To = ("revenuemanagement@olympusproperty.com;"
                    "gillian.armour@olympusproperty.com;"
                    "valerie.lopez@olympusproperty.com;"
                    "rebecca.muir@olympusproperty.com;"
                    "nana.kaur@olympusproperty.com;"
                    "linh.luu@olympusproperty.com")
        mail.Subject = f"{period_str} Quarterly IS w/ Budget PDFs - Move/Copy Confirmation"
        mail.HTMLBody = html
        mail.Send()
        logger.info('Summary email sent via Outlook.')
    except Exception as e:
        logger.error(f'Failed to send email: {e}')
        print(html)


# ===========================================================================
# 7. Management command
# ===========================================================================

class Command(BaseCommand):
    help = 'Pull quarterly IS w/ Budget PDF reports from RealPage for all active properties'

    def add_arguments(self, parser):
        def_quarter, def_year = get_current_quarter()

        parser.add_argument('--quarter', type=int, default=def_quarter,
                            help=f'Quarter number 1-4 (default: {def_quarter})')
        parser.add_argument('--year', type=int, default=def_year,
                            help=f'Reporting year (default: {def_year})')
        parser.add_argument('--property', type=int, default=None,
                            help='Run for a single property code (for testing)')
        parser.add_argument('--dry-run', action='store_true',
                            help='List properties and exit without pulling reports')
        parser.add_argument('--visible', action='store_true',
                            help='Run Chrome in visible mode (for debugging)')
        parser.add_argument('--retries', type=int, default=3,
                            help='Max retries per property (default: 3)')
        parser.add_argument('--reset', action='store_true',
                            help='Clear saved state and start fresh')

    def handle(self, *args, **options):
        from dotenv import load_dotenv
        load_dotenv(Path(__file__).resolve().parent.parent.parent.parent / '.env')

        handler = logging.StreamHandler(sys.stdout)
        handler.setFormatter(logging.Formatter('%(asctime)s %(message)s', '%H:%M:%S'))
        logger.addHandler(handler)
        logger.setLevel(logging.INFO)
        sys.stdout.reconfigure(line_buffering=True)

        quarter = options['quarter']
        year = options['year']
        single_prop = options['property']
        dry_run = options['dry_run']
        visible = options['visible']
        max_retries = options['retries']
        reset = options['reset']

        as_of_date, quarter_label, mm_yy, month_folder, year_str = get_quarter_dates(quarter, year)
        period_str = f"{quarter_label} {year}"
        reporting_month, reporting_year = get_reporting_month_year(quarter, year)

        self.stdout.write(self.style.SUCCESS(
            f'\n=== Quarterly IS w/ Budget Pull: {period_str} ===\n'
            f'As-of date: {as_of_date}\n'
            f'File prefix: {mm_yy}\n'
            f'Quarter label: {quarter_label}\n'
            f'Destination: ...\\{year_str} Financials\\Finals\\{month_folder}\\\n'
        ))

        # Get active properties
        properties = get_active_properties(reporting_year, reporting_month)
        if single_prop:
            properties = [(c, n) for c, n in properties if c == single_prop]
            if not properties:
                self.stdout.write(self.style.ERROR(
                    f'Property {single_prop} not found in active list'
                ))
                return

        self.stdout.write(f'Active properties: {len(properties)}\n')

        if dry_run:
            for i, (code, name) in enumerate(properties, 1):
                self.stdout.write(f'  {i:>3}. {code:>5}  {name}')
            self.stdout.write(self.style.WARNING('\n[DRY RUN] Exiting.'))
            return

        # State tracking
        if single_prop:
            state = None
            to_process = properties
        else:
            if reset:
                clear_state(year, quarter)
                self.stdout.write(self.style.WARNING('State cleared.\n'))

            state = load_state(year, quarter, properties)
            to_process = get_pending_properties(state)

            done = len(properties) - len(to_process)
            if done > 0:
                self.stdout.write(self.style.SUCCESS(
                    f'Resuming: {done} done, {len(to_process)} remaining.\n'
                ))
            self.stdout.write(f'State file: {_state_path(year, quarter)}\n')

        if not to_process:
            self.stdout.write(self.style.SUCCESS('All properties already completed!'))
            if state:
                send_summary_email(get_all_results(state), period_str)
            return

        for i, (code, name) in enumerate(to_process, 1):
            self.stdout.write(f'  {i:>3}. {code:>5}  {name}')

        # Create temp download directory
        download_dir = tempfile.mkdtemp(prefix='quarterly_download_')
        self.stdout.write(f'\nDownload temp dir: {download_dir}\n')

        from selenium.webdriver.support.ui import WebDriverWait

        # ── Outer loop: keep retrying until ALL properties are completed ──
        pass_number = 0
        try:
            while True:
                pass_number += 1

                # Refresh pending list from state (retry failed ones too)
                if state is not None:
                    to_process = get_pending_properties(state)
                    failed_props = [(e['prop_code'], e['prop_name'])
                                    for e in state.values() if e['status'] == 'failed']
                    for fp in failed_props:
                        if fp not in to_process:
                            to_process.append(fp)
                            state[str(fp[0])]['status'] = 'pending'
                    to_process = sorted(to_process, key=lambda x: x[0])
                    save_state(year, quarter, state)

                if not to_process:
                    break  # All done!

                self.stdout.write(self.style.SUCCESS(
                    f'\n=== Pass {pass_number}: {len(to_process)} properties remaining ==='
                ))

                driver = create_driver(headless=not visible, download_dir=download_dir)
                wait = WebDriverWait(driver, 30)

                try:
                    sess = login_to_realpage(driver, wait)
                    if not sess:
                        self.stdout.write(self.style.ERROR('Login failed. Retrying in 30s...'))
                        time.sleep(30)
                        continue

                    if not navigate_to_quarterly_report(driver, wait):
                        self.stdout.write(self.style.ERROR('Could not find report. Retrying in 30s...'))
                        time.sleep(30)
                        continue

                    for i, (prop_code, prop_name) in enumerate(to_process, 1):
                        done_count = sum(1 for s in state.values() if s['status'] == 'completed')
                        self.stdout.write(
                            f'\n[{done_count + 1}/{len(properties)}] '
                            f'Property {prop_code} - {prop_name}'
                        )

                        # Clean download dir
                        for f in os.listdir(download_dir):
                            try:
                                os.remove(os.path.join(download_dir, f))
                            except Exception:
                                pass

                        result = {
                            'prop_code': prop_code, 'prop_name': prop_name,
                            'status': 'pending',
                            'filename': '', 'moved_to': '', 'copied_to': '',
                            'moved_ok': False, 'copied_ok': False, 'error': '',
                        }

                        downloaded = None
                        for attempt in range(1, max_retries + 1):
                            try:
                                downloaded = pull_single_quarterly_report(
                                    driver, wait, prop_code, prop_name,
                                    as_of_date, download_dir
                                )
                                if downloaded:
                                    break
                            except Exception as e:
                                err_msg = str(e)
                                logger.error(f'  [{prop_code}] Attempt {attempt}: {err_msg[:100]}')
                                if 'window' in err_msg.lower() or 'session' in err_msg.lower():
                                    logger.error(f'  [{prop_code}] Browser crashed — will relaunch')
                                    result['status'] = 'pending'
                                    if state is not None:
                                        state[str(prop_code)] = result
                                        save_state(year, quarter, state)
                                    raise
                            if attempt < max_retries:
                                wait_s = 15 * attempt
                                logger.info(f'  [{prop_code}] Retrying in {wait_s}s...')
                                time.sleep(wait_s)

                        if downloaded:
                            file_result = move_and_copy_file(
                                downloaded, prop_code, prop_name,
                                mm_yy, quarter_label, month_folder, year_str
                            )
                            result.update(file_result)
                            result['status'] = 'completed'
                            status_txt = 'OK' if result['moved_ok'] else 'MOVED'
                            self.stdout.write(self.style.SUCCESS(f'  [{prop_code}] {status_txt}'))
                        else:
                            result['error'] = f'Failed after {max_retries} attempts'
                            result['status'] = 'failed'
                            self.stdout.write(self.style.ERROR(
                                f'  [{prop_code}] FAILED — will retry next pass'
                            ))

                        if state is not None:
                            state[str(prop_code)] = result
                            save_state(year, quarter, state)

                except Exception as e:
                    logger.error(f'Browser error: {str(e)[:100]}')
                    self.stdout.write(self.style.WARNING(
                        '\nBrowser crashed. Relaunching in 15s...'
                    ))
                    time.sleep(15)
                finally:
                    try:
                        driver.quit()
                    except Exception:
                        pass

            # ── All done! ──
            if state:
                all_results = get_all_results(state)
            else:
                all_results = [result]

            ok = sum(1 for r in all_results if r.get('moved_ok'))
            self.stdout.write(self.style.SUCCESS(
                f'\n=== ALL COMPLETE: {ok}/{len(all_results)} succeeded ==='
            ))

            if not single_prop:
                send_summary_email(all_results, period_str)
                clear_state(year, quarter)
                self.stdout.write('State file cleared — job complete.')
            else:
                self.stdout.write('(Skipping email — single property test run)')

        except KeyboardInterrupt:
            self.stdout.write(self.style.ERROR('\n\nScript interrupted!'))
            _send_teams_alert(year, quarter, state, period_str)
        except Exception as e:
            self.stdout.write(self.style.ERROR(f'\n\nScript crashed: {e}'))
            _send_teams_alert(year, quarter, state, period_str)
        finally:
            try:
                shutil.rmtree(download_dir, ignore_errors=True)
            except Exception:
                pass


def _send_teams_alert(year, quarter, state, period_str):
    """Send urgent Teams message to Theresa with status when script stops."""
    if state is None:
        return

    completed = [e for e in state.values() if e['status'] == 'completed']
    pending = [e for e in state.values() if e['status'] in ('pending', 'failed')]

    msg = f"URGENT: Quarterly IS w/ Budget script for {period_str} was stopped!\n\n"
    msg += f"Completed: {len(completed)}/{len(state)} properties\n\n"

    if completed:
        msg += "COMPLETED:\n"
        for p in sorted(completed, key=lambda x: x['prop_code']):
            msg += f"  {p['prop_code']} {p['prop_name']}\n"

    if pending:
        msg += f"\nSTILL REMAINING ({len(pending)}):\n"
        for p in sorted(pending, key=lambda x: x['prop_code']):
            msg += f"  {p['prop_code']} {p['prop_name']}\n"

    msg += "\nRun the command again to resume where it left off."

    try:
        import django
        django.setup()
        from dashboard.teams_bot import send_proactive_message
        send_proactive_message(
            user_email='theresa.morgan@olympusproperty.com',
            message=msg
        )
        logger.info('Teams alert sent to Theresa.')
    except Exception as e:
        logger.error(f'Could not send Teams alert: {e}')
        print(msg)
