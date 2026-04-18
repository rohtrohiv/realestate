"""
Pull monthly Finals PDF reports from RealPage for all active properties.

Replaces the VBA/Selenium macros in Final_Reports.xlsm with a Python script
that queries the SOT for the active property list (no Excel dependency),
downloads each property's Finals PDF, moves + copies to the correct folders,
and sends an HTML summary email.

State tracking: A JSON state file is saved after each property so the script
can resume where it left off if interrupted. The state file lives at:
  Z:\\BI_Reports\\Scripts\\finals_state_{YYYY}_{MM}.json
Run the same command again to pick up where it stopped. Use --reset to start fresh.

Usage:
    python manage.py pull_finals_reports                          # Current period, headless
    python manage.py pull_finals_reports --visible                # Watch it run
    python manage.py pull_finals_reports --month 3 --year 2026    # Specific period
    python manage.py pull_finals_reports --property 119           # Single property
    python manage.py pull_finals_reports --dry-run                # List properties only
    python manage.py pull_finals_reports --retries 5              # Custom retry count
    python manage.py pull_finals_reports --reset                  # Clear state, start fresh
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
logger = logging.getLogger('pull_finals')


# ===========================================================================
# 1. Active-property query (SOT + Recap table)
# ===========================================================================

def get_active_properties(reporting_year, reporting_month):
    """Return list of (property_code, property_name) active for the period.

    Rules:
      - From vw_property_source_of_truth
      - Acquired/managed BEFORE the reporting month (not same month)
      - Not disposed as of end of reporting month
      - Not LivCor, not BX
      - Recap table resolves correct property code for the period
    """
    month_start = date(reporting_year, reporting_month, 1)
    _, last_day = monthrange(reporting_year, reporting_month)
    month_end = date(reporting_year, reporting_month, last_day)

    cursor = connection.cursor()

    # Old recap codes (superseded before end of month)
    cursor.execute("""
        SELECT property_id FROM analytics.dim_map_recap_finincials_property
        WHERE sold_date IS NOT NULL AND sold_date <= %s
    """, [month_end])
    recap_old = set(row[0] for row in cursor.fetchall())

    # Current recap codes (active during the month)
    cursor.execute("""
        SELECT property_id FROM analytics.dim_map_recap_finincials_property
        WHERE acquisation_date <= %s AND (sold_date IS NULL OR sold_date > %s)
    """, [month_end, month_end])
    recap_current = set(row[0] for row in cursor.fetchall())

    # Query SOT
    cursor.execute("""
        SELECT property_code, community_name
        FROM web_ai.vw_property_source_of_truth
        WHERE equity_partner NOT IN ('Livcor', 'BX')
          AND (
                (acquisition_date IS NOT NULL AND acquisition_date < %s)
                OR (management_date IS NOT NULL AND management_date < %s)
              )
          AND (original_sold_date IS NULL OR original_sold_date > %s)
        ORDER BY property_code
    """, [month_start, month_start, month_end])

    results = []
    for code, name in cursor.fetchall():
        # Skip old recap codes that are no longer current
        if code in recap_old and code not in recap_current:
            continue
        results.append((code, name))

    return results


# ===========================================================================
# 2. Date helpers
# ===========================================================================

def get_reporting_dates(year, month):
    """Return (as_of_date_str, mm_yy, month_folder_name, year_str)."""
    _, last_day = monthrange(year, month)
    as_of = f"{month:02d}/{last_day:02d}/{year}"
    mm_yy = f"{month:02d}.{year % 100:02d}"
    month_name = date(year, month, 1).strftime('%B')
    month_folder = f"{month:02d} - {month_name}"
    return as_of, mm_yy, month_folder, str(year)


# ===========================================================================
# 2b. State file management (resume after interruption)
# ===========================================================================

def _state_path(year, month):
    return STATE_DIR / f'finals_state_{year}_{month:02d}.json'


def load_state(year, month, properties):
    """Load or create state file. Returns dict keyed by property code."""
    path = _state_path(year, month)
    if path.exists():
        with open(path, 'r') as f:
            state = json.load(f)
        # Merge any new properties that weren't in the saved state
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

    # Create fresh state
    state = {}
    for code, name in properties:
        state[str(code)] = {
            'prop_code': code, 'prop_name': name,
            'status': 'pending',
            'filename': '', 'moved_to': '', 'copied_to': '',
            'moved_ok': False, 'copied_ok': False, 'error': '',
        }
    save_state(year, month, state)
    return state


def save_state(year, month, state):
    """Write state to disk after each property."""
    path = _state_path(year, month)
    with open(path, 'w') as f:
        json.dump(state, f, indent=2)


def clear_state(year, month):
    """Delete state file to start fresh."""
    path = _state_path(year, month)
    if path.exists():
        path.unlink()


def get_pending_properties(state):
    """Return list of (code, name) that still need processing."""
    pending = []
    for key, entry in state.items():
        if entry['status'] == 'pending':
            pending.append((entry['prop_code'], entry['prop_name']))
    return sorted(pending, key=lambda x: x[0])


def get_all_results(state):
    """Return list of result dicts for all properties (for email summary)."""
    return [entry for entry in state.values()]


# ===========================================================================
# 3. Selenium: RealPage login + navigation
# ===========================================================================

def _is_error(driver):
    try:
        src = driver.page_source or ''
        return ('An error occurred while processing your request' in src
                or 'edgesuite.net' in src)
    except Exception:
        return False


def _wait_and_switch_new_tab(driver, old_handles, timeout=20):
    """Wait for a new tab to appear and switch to it."""
    for _ in range(timeout):
        time.sleep(1)
        new_handles = driver.window_handles
        if len(new_handles) > len(old_handles):
            new_tab = [h for h in new_handles if h not in old_handles][0]
            driver.switch_to.window(new_tab)
            time.sleep(3)
            return True
    return False


def create_driver(headless=True, download_dir=None):
    """Create a Chrome WebDriver using the server's existing chromedriver."""
    from selenium import webdriver
    from selenium.webdriver.chrome.service import Service
    from selenium.webdriver.chrome.options import Options

    opts = Options()
    if headless:
        opts.add_argument('--headless=new')
    opts.add_argument('--disable-gpu')
    opts.add_argument('--no-sandbox')
    opts.add_argument('--disable-dev-shm-usage')
    opts.add_argument('--window-size=1400,900')
    opts.add_argument('--disable-popup-blocking')
    prefs = {
        'plugins.always_open_pdf_externally': True,
        'download.prompt_for_download': False,
        'download.directory_upgrade': True,
    }
    if download_dir:
        prefs['download.default_directory'] = download_dir
    opts.add_experimental_option('prefs', prefs)

    webdriver_path = r"C:\Users\revenuemanagement\AppData\Local\SeleniumBasic\chromedriver.exe"
    try:
        service = Service(webdriver_path)
        driver = webdriver.Chrome(service=service, options=opts)
    except Exception:
        # Fallback: let Selenium auto-detect chromedriver
        driver = webdriver.Chrome(options=opts)
    return driver


def login_to_realpage(driver, wait):
    """Login and navigate to the accounting Report Center financial reports list.

    Returns the session token on success, None on failure.
    """
    from selenium.webdriver.common.by import By
    from selenium.webdriver.support import expected_conditions as EC

    rp_user = os.environ.get('REALPAGE_USER', '')
    rp_pass = os.environ.get('REALPAGE_PASSWORD', '')
    if not rp_user or not rp_pass:
        logger.error('REALPAGE_USER / REALPAGE_PASSWORD not set in .env')
        return None

    # Login
    logger.info('Logging in to RealPage...')
    driver.get('https://www.realpage.com/home/')
    time.sleep(3)
    wait.until(EC.presence_of_element_located((By.ID, 'Username'))).send_keys(rp_user)
    driver.find_element(By.XPATH, "//*[@id='submit_form']/fieldset/div[5]/button").click()
    time.sleep(3)
    wait.until(EC.presence_of_element_located((By.ID, 'Password'))).send_keys(rp_pass)
    driver.find_element(By.XPATH, "//*[@id='password-form']/fieldset/section/div[2]/button").click()
    time.sleep(8)
    if _is_error(driver):
        logger.error('Error after login')
        return None
    logger.info('Logged in.')

    # Click Financial Suite tile (opens new tab)
    logger.info('Clicking Financial Suite tile...')
    handles_before = driver.window_handles
    fin = wait.until(EC.element_to_be_clickable(
        (By.XPATH, "//raul-icon[@title='Financial Suite'] | //*[@title='Financial Suite']")
    ))
    fin.click()
    if not _wait_and_switch_new_tab(driver, handles_before):
        logger.error('Financial Suite tab did not open')
        return None
    time.sleep(5)
    if _is_error(driver):
        logger.error('Error on accounting page')
        return None
    logger.info('Switched to accounting tab.')

    # Click Applications menu
    logger.info('Opening Applications menu...')
    driver.switch_to.default_content()
    el = wait.until(EC.element_to_be_clickable((By.ID, 'main-menu')))
    el.click()
    time.sleep(3)

    # Click Report Center — stay on the main Report Center page
    # (NOT the "Financial reports" sub-page — that's a template library)
    logger.info('Opening Report Center...')
    el = wait.until(EC.element_to_be_clickable((By.ID, 'reportcenter')))
    el.click()
    time.sleep(8)

    # Extract session token from URL
    sess_match = re.search(r'\.sess=([^&]+)', driver.current_url)
    if not sess_match:
        logger.warning('Could not extract session token from URL')
        return 'unknown'

    sess = sess_match.group(1)
    logger.info(f'Session token acquired.')

    # Click "Reports Home" in the Report Center menu to get to the report search page
    time.sleep(3)
    logger.info('Clicking Reports Home...')
    try:
        # Try finding "Reports Home" link text
        el = driver.find_element(By.LINK_TEXT, 'Reports Home')
        el.click()
    except Exception:
        try:
            # Fallback: use the overview link class
            el = driver.find_element(By.CSS_SELECTOR, 'a.qx-menu-overview')
            el.click()
        except Exception:
            # Last fallback: load Reports Home directly via session URL
            reports_home_url = (f'https://accounting.onesite.realpage.com/ia/acct/'
                                f'page.phtml?.op=1499&.sess={sess}'
                                f'&.ifmod=reportcenter&.menuItemRefNo=21')
            logger.info('Loading Reports Home via direct URL...')
            try:
                driver.execute_script(
                    f"openInIFrame('iamain', 'page.phtml%3f.op%3d1499%26.sess%3d{sess}"
                    f"%26.ifmod%3dreportcenter&.menuItemRefNo=21')"
                )
            except Exception:
                # Navigate iamain frame directly
                driver.switch_to.default_content()
                frames = driver.find_elements(By.TAG_NAME, 'frame') + driver.find_elements(By.TAG_NAME, 'iframe')
                for frame in frames:
                    fname = frame.get_attribute('id') or frame.get_attribute('name') or ''
                    if 'iamain' in fname.lower():
                        driver.switch_to.frame(frame)
                        driver.get(reports_home_url)
                        driver.switch_to.default_content()
                        break

    time.sleep(8)
    logger.info('Reports Home loaded.')
    return sess


def _find_frame_with_element(driver, element_id, max_depth=3, _depth=0):
    """Recursively search frames for an element by ID. Returns True if found and switched."""
    from selenium.webdriver.common.by import By

    try:
        driver.find_element(By.ID, element_id)
        return True
    except Exception:
        pass

    if _depth >= max_depth:
        return False

    frames = driver.find_elements(By.TAG_NAME, 'frame') + driver.find_elements(By.TAG_NAME, 'iframe')
    for i, frame in enumerate(frames):
        try:
            fname = frame.get_attribute('id') or frame.get_attribute('name') or f'frame_{i}'
            driver.switch_to.frame(frame)
            if _find_frame_with_element(driver, element_id, max_depth, _depth + 1):
                return True
            driver.switch_to.parent_frame()
        except Exception:
            try:
                driver.switch_to.parent_frame()
            except Exception:
                pass
    return False


def navigate_to_report_list(driver, wait):
    """Find and switch to the frame containing the report list (filter element)."""
    from selenium.webdriver.common.by import By

    driver.switch_to.default_content()
    time.sleep(2)

    # Search all frames recursively for the filter element
    if _find_frame_with_element(driver, 'reportSearch'):
        logger.info('Found filter in frame.')
        return True

    # Fallback: try switching to known frame names
    driver.switch_to.default_content()
    for fname in ['iamain', 'main']:
        try:
            driver.switch_to.frame(fname)
            try:
                driver.find_element(By.ID, 'reportSearch')
                logger.info(f'Found filter in frame: {fname}')
                return True
            except Exception:
                pass
            # Try one level deeper
            try:
                driver.switch_to.frame(0)
                driver.find_element(By.ID, 'reportSearch')
                logger.info(f'Found filter in {fname} > frame(0)')
                return True
            except Exception:
                pass
            driver.switch_to.default_content()
        except Exception:
            driver.switch_to.default_content()

    # Last resort: try frame(0) directly
    try:
        driver.switch_to.frame(0)
        time.sleep(1)
        driver.find_element(By.ID, 'reportSearch')
        logger.info('Found filter in frame(0)')
        return True
    except Exception:
        pass

    logger.error('Could not find reportSearch in any frame')
    driver.switch_to.default_content()
    return False


# ===========================================================================
# 4. Per-property report pull
# ===========================================================================

def pull_single_report(driver, wait, prop_code, prop_name, as_of_date, download_dir):
    """Pull a single property's Finals PDF from RealPage.

    Returns path to downloaded file on success, None on failure.
    """
    from selenium.webdriver.common.by import By
    from selenium.webdriver.common.keys import Keys
    from selenium.webdriver.support import expected_conditions as EC

    logger.info(f'--- Property {prop_code} {prop_name} ---')

    # Make sure we're in the right frame for report search
    if not navigate_to_report_list(driver, wait):
        logger.error(f'  [{prop_code}] Could not find report list frame')
        return None

    # Step 1: Search for the report by property code
    logger.info(f'  [{prop_code}] Searching...')
    try:
        search = driver.find_element(By.ID, 'reportSearch')
        search.click()
        time.sleep(1)
        search.clear()
        search.send_keys(str(prop_code))
        time.sleep(1)
        search.send_keys(Keys.RETURN)
        time.sleep(3)
    except Exception as e:
        logger.error(f'  [{prop_code}] Could not find reportSearch: {e}')
        return None

    # Step 2: Click the matching report link (starts with propCode, NOT containing 'Qtr')
    logger.info(f'  [{prop_code}] Clicking report link...')
    try:
        xpath = f"//a[starts-with(text(), '{prop_code}') and not(contains(text(), 'Qtr'))]"
        link = wait.until(EC.element_to_be_clickable((By.XPATH, xpath)))
        link.click()
        time.sleep(5)
    except Exception:
        try:
            xpath2 = f"//a[contains(text(), '{prop_code}') and not(contains(text(), 'Qtr'))]"
            link = driver.find_element(By.XPATH, xpath2)
            logger.info(f'  [{prop_code}] Found via contains: "{link.text}"')
            link.click()
            time.sleep(5)
        except Exception:
            logger.error(f'  [{prop_code}] Could not find report link')
            return None

    # Step 3: Wait for the report parameter form to load
    logger.info(f'  [{prop_code}] Waiting for report parameters...')
    time.sleep(3)
    if not _find_frame_with_element(driver, '_obj__ASOFDATE'):
        driver.switch_to.default_content()
        time.sleep(3)
        if not _find_frame_with_element(driver, '_obj__ASOFDATE'):
            logger.error(f'  [{prop_code}] Could not find report parameter frame')
            return None

    # Step 4: Set as-of date
    logger.info(f'  [{prop_code}] Setting as-of date: {as_of_date}')
    try:
        date_field = driver.find_element(By.ID, '_obj__ASOFDATE')
        date_field.click()
        time.sleep(1)
        date_field.clear()
        date_field.send_keys(as_of_date)
        time.sleep(1)
    except Exception as e:
        logger.error(f'  [{prop_code}] Could not set as-of date: {e}')
        return None

    # Step 5: Set location
    logger.info(f'  [{prop_code}] Setting location: {prop_code}--')
    try:
        loc_field = driver.find_element(By.ID, '_obj__LOCATION')
        loc_field.click()
        time.sleep(1)
        loc_field.clear()
        loc_field.send_keys(f'{prop_code}--')
        time.sleep(1)
    except Exception as e:
        logger.error(f'  [{prop_code}] Could not set location: {e}')
        return None

    # Step 6: Click location select button
    try:
        driver.find_element(By.ID, '_c_obj__LOCATIONsel').click()
        time.sleep(2)
    except Exception as e:
        logger.warning(f'  [{prop_code}] Location select click failed: {e}')

    # Step 7: Click OK
    logger.info(f'  [{prop_code}] Clicking OK...')
    try:
        driver.find_element(By.ID, 'okbutton').click()
        time.sleep(2)
    except Exception as e:
        logger.error(f'  [{prop_code}] Could not click OK: {e}')
        return None

    # Step 8: Click Done to generate report
    logger.info(f'  [{prop_code}] Clicking Done to generate report...')
    try:
        done = driver.find_element(By.NAME, '.done')
        done.click()
        time.sleep(3)
    except Exception as e:
        logger.error(f'  [{prop_code}] Could not click Done: {e}')
        return None

    logger.info(f'  [{prop_code}] Report submitted, waiting for generation (60s)...')
    time.sleep(60)  # RealPage needs time to generate the report

    # Navigate to group history to find the generated PDF
    driver.switch_to.default_content()
    time.sleep(0.5)

    try:
        el = driver.find_element(By.ID, 'main-menu')
        el.click()
        time.sleep(8)
        el = driver.find_element(By.ID, 'reportcenter')
        el.click()
        time.sleep(8)
        # Click group history / stored reports
        el = driver.find_element(
            By.XPATH, "//*[@id='reportcenter-all-More']/div[7]/div/a[1]"
        )
        el.click()
        time.sleep(2)
    except Exception as e:
        logger.error(f'  [{prop_code}] Could not navigate to report history: {e}')
        return None

    # Remember the main accounting window handle
    main_window = driver.current_window_handle

    # Poll for PDF link in ROW 1 (most recent report = the one we just generated)
    # Up to 5 minutes, refresh every 30 seconds
    start_time = time.time()
    max_wait = 300
    pdf_downloaded = False

    while time.time() - start_time < max_wait:
        # Make sure we're on the main window
        try:
            driver.switch_to.window(main_window)
        except Exception:
            pass

        # Refresh the page
        try:
            driver.switch_to.default_content()
            driver.execute_script('location.reload();')
            time.sleep(3)
        except Exception:
            pass

        # Find the frame with listcontent and check row 1 for PDF
        driver.switch_to.default_content()
        if _find_frame_with_element(driver, 'listcontent'):
            try:
                # Target row 1 specifically (the most recent / just-generated report)
                pdf_link = driver.find_element(
                    By.XPATH, "//table[@id='listcontent']/tbody/tr[1]/td[6]/a"
                )
                link_text = pdf_link.text.strip()
                if link_text == 'PDF':
                    pdf_link.click()
                    pdf_downloaded = True
                    elapsed = int(time.time() - start_time)
                    logger.info(f'  [{prop_code}] PDF link clicked after {elapsed}s')
                    break
            except Exception:
                pass

        elapsed = int(time.time() - start_time)
        logger.info(f'  [{prop_code}] Waiting for PDF... {elapsed}s')
        driver.switch_to.default_content()
        time.sleep(30)

    if not pdf_downloaded:
        logger.error(f'  [{prop_code}] PDF never appeared after {max_wait}s')
        _delete_all_stored_reports(driver, main_window, prop_code)
        _navigate_back_to_reports_home(driver, main_window, prop_code)
        return None

    # Wait for the download to finish (check for .crdownload files)
    logger.info(f'  [{prop_code}] Waiting for download to complete...')
    for tick in range(30):
        time.sleep(1)
        files = os.listdir(download_dir)
        partial = [f for f in files if f.endswith('.crdownload')]
        pdfs = [f for f in files if f.lower().endswith('.pdf')]
        if pdfs and not partial:
            break

    # Close any extra windows/tabs that the PDF download may have opened
    try:
        for handle in driver.window_handles:
            if handle != main_window:
                driver.switch_to.window(handle)
                driver.close()
        driver.switch_to.window(main_window)
    except Exception:
        pass

    # Now delete the stored report — navigate back to group history first
    # (the page may have changed after the PDF click)
    _delete_all_stored_reports(driver, main_window, prop_code)

    # Navigate back to Reports Home for next property
    _navigate_back_to_reports_home(driver, main_window, prop_code)

    # Find the downloaded PDF in temp dir
    time.sleep(2)
    for f in os.listdir(download_dir):
        if f.lower().endswith('.pdf') and not f.endswith('.crdownload'):
            filepath = os.path.join(download_dir, f)
            logger.info(f'  [{prop_code}] Downloaded: {f}')
            return filepath

    logger.error(f'  [{prop_code}] No PDF found in download directory')
    return None


def _delete_all_stored_reports(driver, main_window, prop_code):
    """Navigate to group history and delete ALL stored reports (clean slate)."""
    from selenium.webdriver.common.by import By

    try:
        # Make sure we're on the main window
        driver.switch_to.window(main_window)
        driver.switch_to.default_content()
        time.sleep(1)

        # Navigate to report history
        driver.find_element(By.ID, 'main-menu').click()
        time.sleep(5)
        driver.find_element(By.ID, 'reportcenter').click()
        time.sleep(5)
        driver.find_element(
            By.XPATH, "//*[@id='reportcenter-all-More']/div[7]/div/a[1]"
        ).click()
        time.sleep(3)

        # Switch to the frame with listcontent
        driver.switch_to.default_content()
        if not _find_frame_with_element(driver, 'listcontent'):
            logger.warning(f'  [{prop_code}] Could not find listcontent for delete')
            return

        # Check the checkbox on row 1
        driver.find_element(
            By.XPATH, "//*[@id='listcontent']/tbody/tr[1]/td[15]/font/div/input"
        ).click()
        time.sleep(0.5)

        # Click multi-delete
        driver.find_element(By.ID, 'top_multidelete').click()
        time.sleep(1)

        # Accept the confirmation alert
        driver.switch_to.alert.accept()
        time.sleep(2)
        logger.info(f'  [{prop_code}] Stored report deleted.')

    except Exception as e:
        logger.warning(f'  [{prop_code}] Could not delete stored report: {e}')
        # Try to dismiss any lingering alert
        try:
            driver.switch_to.alert.accept()
        except Exception:
            pass


def _navigate_back_to_reports_home(driver, main_window, prop_code):
    """Navigate back to Reports Home for the next property."""
    from selenium.webdriver.common.by import By

    try:
        driver.switch_to.window(main_window)
    except Exception:
        pass

    driver.switch_to.default_content()
    time.sleep(1)
    try:
        driver.find_element(By.ID, 'main-menu').click()
        time.sleep(8)
        driver.find_element(By.ID, 'reportcenter').click()
        time.sleep(5)
        # Click Reports Home
        try:
            driver.find_element(By.LINK_TEXT, 'Reports Home').click()
        except Exception:
            driver.find_element(By.CSS_SELECTOR, 'a.qx-menu-overview').click()
        time.sleep(8)
    except Exception as e:
        logger.warning(f'  [{prop_code}] Could not navigate back to Reports Home: {e}')


# ===========================================================================
# 5. File move + copy with result tracking
# ===========================================================================

ONEDRIVE_ROOT = r'C:\Users\revenuemanagement\OneDrive - Olympus Property'


def _find_property_accounting_folder(prop_code, prop_name):
    """Find the property's accounting folder in OneDrive.

    Handles combined properties like Olympus Alameda (Phase l / Phase ll)
    where both share one folder with property code subfolders.

    Search order:
      1. Exact: "{PropertyName} - Accounting"
      2. Partial: strip suffixes like "- Phase l", "- Phase ll",
         "- Santa Monica", "- San Pedro" and search for parent folder
      3. Scan OneDrive root for any folder containing the property code

    Returns (folder_path, use_code_subfolder) or (None, False).
    """
    # 1. Exact match
    exact = os.path.join(ONEDRIVE_ROOT, f'{prop_name} - Accounting')
    if os.path.isdir(exact):
        return exact, False

    # 2. Strip common suffixes to find shared parent folder
    suffixes_to_strip = [
        ' - Phase l', ' - Phase ll', ' - Phase I', ' - Phase II',
        ' - Santa Monica', ' - San Pedro',
    ]
    base_name = prop_name
    for suffix in suffixes_to_strip:
        if base_name.endswith(suffix):
            base_name = base_name[:-len(suffix)]
            break

    if base_name != prop_name:
        parent = os.path.join(ONEDRIVE_ROOT, f'{base_name} - Accounting')
        if os.path.isdir(parent):
            return parent, True  # Use property code as subfolder

    # 3. Scan OneDrive root for a folder containing the property code at the start
    try:
        for folder in os.listdir(ONEDRIVE_ROOT):
            if folder.endswith(' - Accounting'):
                folder_path = os.path.join(ONEDRIVE_ROOT, folder)
                if os.path.isdir(folder_path):
                    # Check if this folder has a subfolder matching our property code
                    code_sub = os.path.join(folder_path, str(prop_code))
                    if os.path.isdir(code_sub):
                        return folder_path, True
    except Exception:
        pass

    # 4. Nothing found — create exact match folder
    return exact, False


def move_and_copy_file(source_path, prop_code, prop_name, mm_yy, month_folder, year_str):
    """Move file to Financial Reports folder and copy to property accounting folder.

    Returns dict with keys: filename, moved_to, copied_to, moved_ok, copied_ok, error
    """
    filename = f"{mm_yy} - {prop_code} {prop_name} Finals.pdf"
    result = {
        'filename': filename,
        'moved_to': '',
        'copied_to': '',
        'moved_ok': False,
        'copied_ok': False,
        'error': '',
    }

    # Move destination
    finals_dir = os.path.join(
        ONEDRIVE_ROOT, 'Accounting', 'Financial Reports',
        f'{year_str} Financials', 'Finals', month_folder
    )
    os.makedirs(finals_dir, exist_ok=True)
    move_dest = os.path.join(finals_dir, filename)
    result['moved_to'] = move_dest

    try:
        if os.path.exists(move_dest):
            logger.warning(f'  [{prop_code}] File already exists at destination, overwriting')
        shutil.move(source_path, move_dest)
        result['moved_ok'] = os.path.exists(move_dest)
    except Exception as e:
        result['error'] = f'Move failed: {e}'
        logger.error(f'  [{prop_code}] Move failed: {e}')

    # Copy destination — find the right accounting folder
    acct_folder, use_code_sub = _find_property_accounting_folder(prop_code, prop_name)

    if use_code_sub:
        # Combined property: {SharedFolder}\{Year}\{PropCode}\
        prop_acct_dir = os.path.join(acct_folder, year_str, str(prop_code))
        logger.info(f'  [{prop_code}] Using shared folder with code subfolder: {acct_folder}')
    else:
        # Standard: {PropertyName} - Accounting\{Year}\Finals\
        prop_acct_dir = os.path.join(acct_folder, year_str, 'Finals')

    result['copied_to'] = os.path.join(prop_acct_dir, filename)

    try:
        os.makedirs(prop_acct_dir, exist_ok=True)
        copy_dest = os.path.join(prop_acct_dir, filename)
        if os.path.exists(move_dest):
            shutil.copy2(move_dest, copy_dest)
            result['copied_ok'] = os.path.exists(copy_dest)
        else:
            result['error'] += ' Copy skipped (moved file missing).'
    except Exception as e:
        result['error'] += f' Copy failed: {e}'
        logger.error(f'  [{prop_code}] Copy failed: {e}')

    return result


# ===========================================================================
# 6. HTML summary email
# ===========================================================================

def send_summary_email(results, reporting_period_str):
    """Send HTML summary email via Outlook on the server."""
    import win32com.client as win32

    success = [r for r in results if r['moved_ok'] and r['copied_ok']]
    partial = [r for r in results if r['moved_ok'] != r['copied_ok']]
    failed = [r for r in results if not r['moved_ok'] and not r['copied_ok']]

    html = f"""<html><body style="font-family:Calibri;font-size:11pt;">
<p>Hi Team,</p>
<p>Below is confirmation of {reporting_period_str} Finals PDFs moved to Financial Reports
and copied to each property Accounting folder.</p>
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
            status = 'Moved & Copied'
            color = '#E2EFDA'
        elif r['moved_ok']:
            status = 'Moved Only'
            color = '#FFF2CC'
        elif r['copied_ok']:
            status = 'Copied Only'
            color = '#FFF2CC'
        else:
            status = 'Failed'
            color = '#FCE4EC'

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
            html += f"<li>{r['prop_code']} {r['prop_name']}: {r.get('error', 'Unknown error')}</li>"
        html += "</ul>"

    html += """<p>Best,<br>Theresa</p></body></html>"""

    try:
        outlook = win32.Dispatch("Outlook.Application")
        mail = outlook.CreateItem(0)
        mail.To = "revenuemanagement@olympusproperty.com;gillian.armour@olympusproperty.com;valerie.lopez@olympusproperty.com;rebecca.muir@olympusproperty.com;nana.kaur@olympusproperty.com;linh.luu@olympusproperty.com"
        mail.Subject = f"{reporting_period_str} Finals PDFs - Move/Copy Confirmation"
        mail.HTMLBody = html
        mail.Send()
        logger.info('Summary email sent via Outlook.')
    except Exception as e:
        logger.error(f'Failed to send email: {e}')
        logger.info('Email body printed to console instead:')
        print(html)


# ===========================================================================
# 7. Management command
# ===========================================================================

class Command(BaseCommand):
    help = 'Pull monthly Finals PDF reports from RealPage for all active properties'

    def add_arguments(self, parser):
        # Default to prior month
        today = date.today()
        if today.month == 1:
            def_month, def_year = 12, today.year - 1
        else:
            def_month, def_year = today.month - 1, today.year

        parser.add_argument('--month', type=int, default=def_month,
                            help=f'Reporting month (default: {def_month})')
        parser.add_argument('--year', type=int, default=def_year,
                            help=f'Reporting year (default: {def_year})')
        parser.add_argument('--property', type=int, default=None,
                            help='Run for a single property code (for testing)')
        parser.add_argument('--dry-run', action='store_true',
                            help='List properties and exit without pulling reports')
        parser.add_argument('--visible', action='store_true',
                            help='Run Chrome in visible mode (for debugging)')
        parser.add_argument('--retries', type=int, default=3,
                            help='Max retries per property on failure (default: 3)')
        parser.add_argument('--reset', action='store_true',
                            help='Clear saved state and start fresh')

    def handle(self, *args, **options):
        from dotenv import load_dotenv
        load_dotenv(Path(__file__).resolve().parent.parent.parent.parent / '.env')

        # Configure logging
        handler = logging.StreamHandler(sys.stdout)
        handler.setFormatter(logging.Formatter('%(asctime)s %(message)s', '%H:%M:%S'))
        logger.addHandler(handler)
        logger.setLevel(logging.INFO)
        sys.stdout.reconfigure(line_buffering=True)

        month = options['month']
        year = options['year']
        single_prop = options['property']
        dry_run = options['dry_run']
        visible = options['visible']
        max_retries = options['retries']
        reset = options['reset']

        as_of_date, mm_yy, month_folder, year_str = get_reporting_dates(year, month)
        period_str = f"{date(year, month, 1).strftime('%B')} {year}"

        self.stdout.write(self.style.SUCCESS(
            f'\n=== Finals Report Pull: {period_str} ===\n'
            f'As-of date: {as_of_date}\n'
            f'File prefix: {mm_yy}\n'
            f'Destination: ...\\{year_str} Financials\\Finals\\{month_folder}\\\n'
        ))

        # Get active properties
        properties = get_active_properties(year, month)
        if single_prop:
            properties = [(c, n) for c, n in properties if c == single_prop]
            if not properties:
                self.stdout.write(self.style.ERROR(
                    f'Property {single_prop} not found in active list for {period_str}'
                ))
                return

        self.stdout.write(f'Active properties: {len(properties)}\n')

        if dry_run:
            for i, (code, name) in enumerate(properties, 1):
                self.stdout.write(f'  {i:>3}. {code:>5}  {name}')
            self.stdout.write(self.style.WARNING('\n[DRY RUN] Exiting without pulling reports.'))
            return

        # --- State tracking ---
        if single_prop:
            # Single property test — no state file
            state = None
            to_process = properties
        else:
            # Full run — use state file for resume
            if reset:
                clear_state(year, month)
                self.stdout.write(self.style.WARNING('State cleared — starting fresh.\n'))

            state = load_state(year, month, properties)
            to_process = get_pending_properties(state)

            done = len(properties) - len(to_process)
            if done > 0:
                self.stdout.write(self.style.SUCCESS(
                    f'Resuming: {done} already completed, {len(to_process)} remaining.\n'
                ))
            state_path = _state_path(year, month)
            self.stdout.write(f'State file: {state_path}\n')

        if not to_process:
            self.stdout.write(self.style.SUCCESS('All properties already completed!'))
            # Send email if not already sent
            if state:
                all_results = get_all_results(state)
                send_summary_email(all_results, period_str)
            return

        for i, (code, name) in enumerate(to_process, 1):
            self.stdout.write(f'  {i:>3}. {code:>5}  {name}')

        # Create temp download directory
        download_dir = tempfile.mkdtemp(prefix='finals_download_')
        self.stdout.write(f'\nDownload temp dir: {download_dir}\n')

        from selenium.webdriver.support.ui import WebDriverWait

        # ── Outer loop: keep retrying until ALL properties are completed ──
        # If the browser crashes, relaunch and continue from where we left off.
        # If the script is interrupted (Ctrl+C, crash), send Teams alert.
        pass_number = 0
        try:
            while True:
                pass_number += 1

                # Refresh pending list from state
                if state is not None:
                    to_process = get_pending_properties(state)
                    # Also retry any that failed in a previous pass
                    failed_props = [(e['prop_code'], e['prop_name'])
                                    for e in state.values() if e['status'] == 'failed']
                    for fp in failed_props:
                        if fp not in to_process:
                            to_process.append(fp)
                            state[str(fp[0])]['status'] = 'pending'
                    to_process = sorted(to_process, key=lambda x: x[0])
                    save_state(year, month, state)

                if not to_process:
                    break  # All done!

                self.stdout.write(self.style.SUCCESS(
                    f'\n=== Pass {pass_number}: {len(to_process)} properties remaining ==='
                ))

                # Launch browser
                driver = create_driver(headless=not visible, download_dir=download_dir)
                wait = WebDriverWait(driver, 30)

                try:
                    sess = login_to_realpage(driver, wait)
                    if not sess:
                        self.stdout.write(self.style.ERROR('Login failed. Retrying in 30s...'))
                        time.sleep(30)
                        continue

                    navigate_to_report_list(driver, wait)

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
                            'prop_code': prop_code,
                            'prop_name': prop_name,
                            'status': 'pending',
                            'filename': '', 'moved_to': '', 'copied_to': '',
                            'moved_ok': False, 'copied_ok': False, 'error': '',
                        }

                        # Retry loop (per property)
                        downloaded = None
                        for attempt in range(1, max_retries + 1):
                            try:
                                downloaded = pull_single_report(
                                    driver, wait, prop_code, prop_name,
                                    as_of_date, download_dir
                                )
                                if downloaded:
                                    break
                            except Exception as e:
                                err_msg = str(e)
                                logger.error(f'  [{prop_code}] Attempt {attempt}: {err_msg[:100]}')
                                # If browser died, break out to relaunch
                                if 'window' in err_msg.lower() or 'session' in err_msg.lower():
                                    logger.error(f'  [{prop_code}] Browser crashed — will relaunch')
                                    result['status'] = 'pending'
                                    result['error'] = 'Browser crashed'
                                    if state is not None:
                                        state[str(prop_code)] = result
                                        save_state(year, month, state)
                                    raise  # Break to outer loop to relaunch browser
                            if attempt < max_retries:
                                wait_s = 15 * attempt
                                logger.info(f'  [{prop_code}] Retrying in {wait_s}s...')
                                time.sleep(wait_s)

                        if downloaded:
                            file_result = move_and_copy_file(
                                downloaded, prop_code, prop_name,
                                mm_yy, month_folder, year_str
                            )
                            result.update(file_result)
                            result['status'] = 'completed'
                            status_txt = 'OK' if result['moved_ok'] and result['copied_ok'] else 'PARTIAL'
                            self.stdout.write(self.style.SUCCESS(f'  [{prop_code}] {status_txt}'))
                        else:
                            result['error'] = f'Failed after {max_retries} attempts'
                            result['status'] = 'failed'
                            self.stdout.write(self.style.ERROR(
                                f'  [{prop_code}] FAILED — will retry next pass'
                            ))

                        if state is not None:
                            state[str(prop_code)] = result
                            save_state(year, month, state)

                except Exception as e:
                    # Browser crashed mid-property — close and relaunch on next pass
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

            ok = sum(1 for r in all_results if r.get('moved_ok') and r.get('copied_ok'))
            self.stdout.write(self.style.SUCCESS(
                f'\n=== ALL COMPLETE: {ok}/{len(all_results)} succeeded ==='
            ))

            if not single_prop:
                send_summary_email(all_results, period_str)
                clear_state(year, month)
                self.stdout.write('State file cleared — job complete.')
            else:
                self.stdout.write('(Skipping email — single property test run)')

        except KeyboardInterrupt:
            self.stdout.write(self.style.ERROR('\n\nScript interrupted by user!'))
            _send_teams_status_alert(year, month, state, period_str)
        except Exception as e:
            self.stdout.write(self.style.ERROR(f'\n\nScript crashed: {e}'))
            _send_teams_status_alert(year, month, state, period_str)
        finally:
            # Clean up temp dir
            try:
                shutil.rmtree(download_dir, ignore_errors=True)
            except Exception:
                pass


def _send_teams_status_alert(year, month, state, period_str):
    """Send urgent Teams message to Theresa with current status when script stops."""
    if state is None:
        return

    completed = [e for e in state.values() if e['status'] == 'completed']
    pending = [e for e in state.values() if e['status'] in ('pending', 'failed')]

    msg = f"URGENT: Finals report script for {period_str} was stopped!\n\n"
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
        # Bootstrap Django if needed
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
        # Print to console as fallback
        print(msg)
