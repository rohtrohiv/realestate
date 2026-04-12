"""
Pull Income Statement report from RealPage daily.

Flow (from recorded clicks 04/12/2026):
  Login -> Click Financial Suite tile (opens new tab) ->
  Applications -> Reports -> Financial reports -> filter input -> Enter ->
  Click CSV (opens new tab) -> Click OK in iframe -> Wait for download link ->
  Click "click here for download" -> Wait for file

Retries up to 5 times on Akamai errors.

Usage:
    python Scripts/pull_realpage_income_statement.py --visible    # Watch it run
    python Scripts/pull_realpage_income_statement.py              # Headless (for server)
"""

import os, sys, time, shutil, tempfile
from pathlib import Path
from datetime import datetime

PROJECT_DIR = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(PROJECT_DIR))
os.environ.setdefault('DJANGO_SETTINGS_MODULE', 'olympusproperty.settings')
from dotenv import load_dotenv
load_dotenv(PROJECT_DIR / '.env')

import undetected_chromedriver as uc
from selenium.webdriver.common.by import By
from selenium.webdriver.common.keys import Keys
from selenium.webdriver.support.ui import WebDriverWait
from selenium.webdriver.support import expected_conditions as EC

sys.stdout.reconfigure(line_buffering=True)

RP_USER = os.environ.get('REALPAGE_USER', '')
RP_PASS = os.environ.get('REALPAGE_PASSWORD', '')
REPORT_FILTER = 'NP - Power BI - Income Statement Trend (Oly.ai) - 12 Month Offset'
SAVE_DIR = r'Z:\BI_Reports\Financial Data'
SAVE_FILENAME = REPORT_FILTER + '.csv'
MAX_RETRIES = 5


def _is_error(driver):
    try:
        src = driver.page_source or ''
        return 'An error occurred while processing your request' in src or 'edgesuite.net' in src
    except:
        return False


def _wait_and_switch_new_tab(driver, old_handles, timeout=15):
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


def _attempt(headless=True, download_dir=None):
    opts = uc.ChromeOptions()
    if headless:
        opts.add_argument('--headless=new')
    opts.add_argument('--disable-gpu')
    opts.add_argument('--no-sandbox')
    opts.add_argument('--disable-dev-shm-usage')
    opts.add_argument('--window-size=1400,900')
    opts.add_argument('--disable-popup-blocking')
    if download_dir:
        opts.add_experimental_option('prefs', {
            'download.default_directory': download_dir,
            'download.prompt_for_download': False,
            'download.directory_upgrade': True,
        })

    driver = uc.Chrome(options=opts)
    wait = WebDriverWait(driver, 30)

    try:
        # ── LOGIN ──
        print('  [1] Logging in...')
        driver.get('https://www.realpage.com/home/')
        time.sleep(3)
        wait.until(EC.presence_of_element_located((By.ID, 'Username'))).send_keys(RP_USER)
        driver.find_element(By.XPATH, "//*[@id='submit_form']/fieldset/div[5]/button").click()
        time.sleep(3)
        wait.until(EC.presence_of_element_located((By.ID, 'Password'))).send_keys(RP_PASS)
        driver.find_element(By.XPATH, "//*[@id='password-form']/fieldset/section/div[2]/button").click()
        time.sleep(8)
        print(f'      Logged in.')
        if _is_error(driver): print('      ERROR on login'); return None

        # ── CLICK FINANCIAL SUITE TILE (opens new tab) ──
        print('  [2] Clicking Financial Suite tile...')
        handles_before = driver.window_handles
        fin = wait.until(EC.element_to_be_clickable(
            (By.XPATH, "//raul-icon[@title='Financial Suite'] | //*[@title='Financial Suite']")
        ))
        fin.click()
        if not _wait_and_switch_new_tab(driver, handles_before):
            print('      No new tab opened'); return None
        print(f'      Switched to accounting tab: {driver.current_url[:80]}')
        time.sleep(5)
        if _is_error(driver): print('      ERROR'); return None

        # ── CLICK APPLICATIONS MENU ──
        print('  [3] Clicking Applications...')
        # The accounting page uses frames — find main-menu in any frame
        found = False
        driver.switch_to.default_content()
        try:
            el = WebDriverWait(driver, 10).until(EC.element_to_be_clickable((By.ID, 'main-menu')))
            el.click()
            found = True
        except:
            pass
        if not found:
            for frame in driver.find_elements(By.TAG_NAME, 'frame') + driver.find_elements(By.TAG_NAME, 'iframe'):
                try:
                    driver.switch_to.frame(frame)
                    el = driver.find_element(By.ID, 'main-menu')
                    el.click()
                    found = True
                    driver.switch_to.default_content()
                    break
                except:
                    driver.switch_to.default_content()
        if not found: print('      Could not find Applications'); return None
        time.sleep(3)
        print('      Clicked.')

        # ── CLICK REPORTS ──
        print('  [4] Clicking Reports...')
        found = False
        driver.switch_to.default_content()
        try:
            el = WebDriverWait(driver, 10).until(EC.element_to_be_clickable((By.ID, 'reportcenter')))
            el.click()
            found = True
        except:
            pass
        if not found:
            for frame in driver.find_elements(By.TAG_NAME, 'frame') + driver.find_elements(By.TAG_NAME, 'iframe'):
                try:
                    driver.switch_to.frame(frame)
                    el = driver.find_element(By.ID, 'reportcenter')
                    el.click()
                    found = True
                    driver.switch_to.default_content()
                    break
                except:
                    driver.switch_to.default_content()
        if not found: print('      Could not find Reports'); return None
        time.sleep(3)
        print('      Clicked.')

        # ── OPEN FINANCIAL REPORTS DIRECTLY ──
        # The "Financial reports" link calls javascript:openInIFrame('iamain', url).
        # It's buried in a frame we can't reliably reach. Instead, extract the
        # session from the current URL and load the report list directly into iamain.
        print('  [5] Loading Financial reports...')
        # Get session token from the frameset URL
        import re
        current = driver.current_url
        sess_match = re.search(r'\.sess=([^&]+)', current)
        if not sess_match:
            print('      Could not extract session token')
            return None
        sess = sess_match.group(1)
        # Build the lister URL and load it in the iamain frame
        lister_url = f'lister.phtml?.op=29&.sess={sess}&.ifmod=reportcenter&.done=x&.menuItemRefNo=0'
        driver.switch_to.default_content()
        loaded = False
        for frame in driver.find_elements(By.TAG_NAME, 'frame') + driver.find_elements(By.TAG_NAME, 'iframe'):
            fname = frame.get_attribute('id') or frame.get_attribute('name') or ''
            if 'iamain' in fname.lower():
                try:
                    driver.switch_to.frame(frame)
                    driver.get(f'https://accounting.onesite.realpage.com/ia/acct/{lister_url}')
                    loaded = True
                    print(f'      Loaded report list in {fname}')
                    break
                except:
                    driver.switch_to.default_content()
        if not loaded:
            # Try executing JS in the parent to load it
            driver.switch_to.default_content()
            try:
                driver.execute_script(f"openInIFrame('iamain', '{lister_url}')")
                loaded = True
                print('      Loaded via JS openInIFrame')
            except:
                pass
        if not loaded:
            # Last resort: navigate directly
            driver.get(f'https://accounting.onesite.realpage.com/ia/acct/{lister_url}')
            loaded = True
            print('      Loaded via direct navigation')
        time.sleep(5)
        driver.switch_to.default_content()
        if _is_error(driver): print('      ERROR'); return None

        # ── TYPE IN FILTER AND PRESS ENTER ──
        print('  [6] Filtering for report...')
        found = False
        # The filter is in the iamain frame
        driver.switch_to.default_content()
        for frame in driver.find_elements(By.TAG_NAME, 'frame') + driver.find_elements(By.TAG_NAME, 'iframe'):
            try:
                fname = frame.get_attribute('id') or frame.get_attribute('name') or ''
                driver.switch_to.frame(frame)
                try:
                    filt = driver.find_element(By.ID, 'filter')
                    filt.clear()
                    filt.send_keys(REPORT_FILTER)
                    time.sleep(1)
                    filt.send_keys(Keys.RETURN)
                    found = True
                    print(f'      Typed in frame: {fname}')
                    break
                except:
                    pass
                driver.switch_to.default_content()
            except:
                driver.switch_to.default_content()
        if not found:
            # Try main page
            driver.switch_to.default_content()
            try:
                filt = driver.find_element(By.ID, 'filter')
                filt.clear()
                filt.send_keys(REPORT_FILTER)
                time.sleep(1)
                filt.send_keys(Keys.RETURN)
                found = True
            except:
                pass
        if not found: print('      Could not find filter input'); return None
        time.sleep(5)
        if _is_error(driver): print('      ERROR'); return None

        # ── CLICK CSV LINK (opens new tab) ──
        print('  [7] Clicking CSV...')
        handles_before = driver.window_handles
        csv_found = False
        # Stay in current frame context from step 6 (iamain)
        try:
            csv_link = driver.find_element(
                By.XPATH, "//a[contains(@href,'csvdownload') and contains(@href,'.r=593')]"
            )
            csv_link.click()
            csv_found = True
        except:
            pass
        if not csv_found:
            # Search all frames
            driver.switch_to.default_content()
            for frame in driver.find_elements(By.TAG_NAME, 'frame') + driver.find_elements(By.TAG_NAME, 'iframe'):
                try:
                    driver.switch_to.frame(frame)
                    csv_link = driver.find_element(
                        By.XPATH, "//a[contains(@href,'csvdownload') and contains(@href,'.r=593')]"
                    )
                    csv_link.click()
                    csv_found = True
                    driver.switch_to.default_content()
                    break
                except:
                    driver.switch_to.default_content()
        if not csv_found: print('      Could not find CSV link'); return None
        print('      Clicked CSV.')
        time.sleep(3)

        # Check if new tab opened or if iframe appeared
        new_handles = driver.window_handles
        if len(new_handles) > len(handles_before):
            # CSV opened in new tab — but we need to handle the OK dialog first
            # The OK dialog might be in the current tab's iframe
            pass

        if _is_error(driver): print('      ERROR'); return None

        # ── CLICK OK IN IFRAME ──
        print('  [8] Clicking OK...')
        ok_found = False
        # Check current tab for picker iframe
        driver.switch_to.default_content()
        for handle in driver.window_handles:
            driver.switch_to.window(handle)
            driver.switch_to.default_content()
            # Check for OK button directly
            try:
                ok = WebDriverWait(driver, 5).until(EC.element_to_be_clickable(
                    (By.XPATH, "//input[@value='OK'] | //button[text()='OK']")
                ))
                ok.click()
                ok_found = True
                print('      Clicked OK (main page).')
                break
            except:
                pass
            # Check iframes
            for frame in driver.find_elements(By.TAG_NAME, 'frame') + driver.find_elements(By.TAG_NAME, 'iframe'):
                try:
                    driver.switch_to.frame(frame)
                    ok = WebDriverWait(driver, 3).until(EC.element_to_be_clickable(
                        (By.XPATH, "//input[@value='OK'] | //button[text()='OK']")
                    ))
                    ok.click()
                    ok_found = True
                    print(f'      Clicked OK in iframe.')
                    driver.switch_to.default_content()
                    break
                except:
                    driver.switch_to.default_content()
            if ok_found:
                break
        if not ok_found: print('      Could not find OK button'); return None
        time.sleep(5)

        # After OK, a new tab may open for the download
        handles_after_ok = driver.window_handles
        if len(handles_after_ok) > len(new_handles):
            latest = [h for h in handles_after_ok if h not in new_handles][0]
            driver.switch_to.window(latest)
            time.sleep(3)
            print(f'      Switched to download tab.')

        if _is_error(driver): print('      ERROR on download page'); return None

        # ── WAIT FOR "CLICK HERE FOR DOWNLOAD" ──
        print('  [9] Waiting for download link (up to 20 min)...')
        dl_found = False
        for tick in range(1200):  # 20 minutes
            time.sleep(1)
            if _is_error(driver):
                print('      ERROR during report generation')
                return None
            # Search all tabs and frames for download link
            for handle in driver.window_handles:
                try:
                    driver.switch_to.window(handle)
                    driver.switch_to.default_content()
                    try:
                        dl = driver.find_element(By.XPATH, "//*[contains(text(),'click here')]")
                        dl.click()
                        dl_found = True
                        print(f'      Clicked download link at {tick}s.')
                        break
                    except:
                        pass
                    for frame in driver.find_elements(By.TAG_NAME, 'frame') + driver.find_elements(By.TAG_NAME, 'iframe'):
                        try:
                            driver.switch_to.frame(frame)
                            dl = driver.find_element(By.XPATH, "//*[contains(text(),'click here')]")
                            dl.click()
                            dl_found = True
                            print(f'      Clicked download link in frame at {tick}s.')
                            driver.switch_to.default_content()
                            break
                        except:
                            driver.switch_to.default_content()
                    if dl_found:
                        break
                except:
                    pass
            if dl_found:
                break
            if tick % 60 == 0 and tick > 0:
                print(f'      Still waiting... {tick}s')

        if not dl_found:
            print('      Download link never appeared after 20 minutes.')
            return None

        # ── WAIT FOR FILE TO DOWNLOAD ──
        print('  [10] Waiting for file download...')
        downloaded_file = None
        for _ in range(120):
            time.sleep(1)
            files = os.listdir(download_dir)
            csv_files = [f for f in files if f.endswith('.csv')]
            partial = [f for f in files if f.endswith('.crdownload')]
            if csv_files and not partial:
                downloaded_file = os.path.join(download_dir, csv_files[0])
                break

        if not downloaded_file:
            print('      File download did not complete.')
            return None

        size = os.path.getsize(downloaded_file)
        print(f'      Downloaded: {os.path.basename(downloaded_file)} ({size:,} bytes)')
        return downloaded_file

    except Exception as e:
        print(f'  EXCEPTION: {e}')
        import traceback; traceback.print_exc()
        return None
    finally:
        try: driver.quit()
        except: pass


def pull_report(headless=True):
    ts = datetime.now().strftime('%Y-%m-%d %H:%M:%S')
    print(f'[{ts}] RealPage Income Statement Pull')
    if not RP_USER or not RP_PASS:
        print('ERROR: Set REALPAGE_USER / REALPAGE_PASSWORD in .env')
        return False

    download_dir = tempfile.mkdtemp(prefix='rp_download_')

    for attempt in range(1, MAX_RETRIES + 1):
        print(f'\n=== Attempt {attempt}/{MAX_RETRIES} ===')
        result = _attempt(headless=headless, download_dir=download_dir)
        if result:
            dest = os.path.join(SAVE_DIR, SAVE_FILENAME)
            os.makedirs(SAVE_DIR, exist_ok=True)
            shutil.move(result, dest)
            print(f'\n  SAVED: {dest}')
            print(f'[{datetime.now().strftime("%Y-%m-%d %H:%M:%S")}] Success on attempt {attempt}.')
            return True
        if attempt < MAX_RETRIES:
            wait_s = 30 * attempt
            print(f'  Retrying in {wait_s}s...')
            time.sleep(wait_s)

    print(f'\nFailed after {MAX_RETRIES} attempts.')
    return False


if __name__ == '__main__':
    visible = '--visible' in sys.argv
    success = pull_report(headless=not visible)
    sys.exit(0 if success else 1)
