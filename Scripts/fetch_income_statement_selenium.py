"""
RealPage Income Statement fetch (Selenium).

Logs into RealPage (Microsoft 365 SSO), navigates Financial Suite ->
Applications -> Reports -> Financial reports, filters for the
"NP - Power BI - Income Statement Trend (Oly.ai) - 12 Month Offset" report,
runs it as CSV for "All Current Prop" as of today, downloads it via its
generated URL (reusing the browser's session cookies), and saves it as a dated
file in the Income Statement Trend folder where the daily DB import picks it up.

Credentials come from the repo .env (never hard-coded):
    REALPAGE_USER=...
    REALPAGE_PASSWORD=...

Usage:
    python Scripts\\fetch_income_statement_selenium.py            # normal run
    python Scripts\\fetch_income_statement_selenium.py --debug    # also save screenshots/dumps

Output: Z:\\BI_Reports\\Financial Data\\Income Statement Trend\\
        NP - Power BI - Income Statement Trend (Oly.ai) - 12 Month Offset MM.DD.YYYY.csv
"""

import os
import re
import shutil
import sys
import tempfile
import time
from datetime import datetime
from pathlib import Path

from selenium import webdriver
# Use Chrome: its driver is reachable/cached on the server, whereas the Edge
# driver download host (msedgedriver.azureedge.net) is DNS-blocked there.
from selenium.webdriver.chrome.options import Options
# `By` = the different ways to locate an element (id, css, xpath, ...).
from selenium.webdriver.common.by import By
# `Keys` lets us send keyboard keys (like Enter) to an element.
from selenium.webdriver.common.keys import Keys
# ActionChains = simulate mouse moves (needed to HOVER over menus).
from selenium.webdriver.common.action_chains import ActionChains
# WebDriverWait + EC let us WAIT for an element to exist/become clickable,
# instead of guessing with time.sleep(). This is the key to reliable scripts.
from selenium.webdriver.support.ui import WebDriverWait
from selenium.webdriver.support import expected_conditions as EC

from dotenv import load_dotenv

PROJECT_DIR = Path(__file__).resolve().parent.parent
# Load REALPAGE_USER / _PASSWORD from the first .env that has them. Loading both
# (without override) lets this script live in different repos (laptop vs. the
# report server) without edits — whichever .env defines the creds wins.
for _envcand in (PROJECT_DIR / ".env", Path(r"Z:\olympus-django-app\.env")):
    if _envcand.exists():
        load_dotenv(_envcand)

RP_USER = os.environ.get("REALPAGE_USER", "")
RP_PASS = os.environ.get("REALPAGE_PASSWORD", "")

SHOT_DIR = PROJECT_DIR / "Scripts" / "_shots"    # screenshots land here so we can review them

# Screenshots and button-dumps are for debugging only. They are skipped on a
# normal run; pass --debug to save them (e.g. when something breaks).
DEBUG = "--debug" in sys.argv

# Where the final CSV must end up (same place the other dated files live).
SAVE_DIR = Path(r"Z:\BI_Reports\Financial Data\Income Statement Trend")
SAVE_PREFIX = "NP - Power BI - Income Statement Trend (Oly.ai) - 12 Month Offset"


def make_driver(headless=False, download_dir=None):
    opts = Options()
    if headless:
        opts.add_argument("--headless=new")
    opts.add_argument("--window-size=1400,900")
    opts.add_argument("--disable-popup-blocking")
    # 'eager' = don't block commands waiting for full page load. This stops the
    # download-link click from hanging while Chrome streams the file.
    opts.page_load_strategy = "eager"
    if download_dir:
        # Tell Chrome to download to a folder WE control (no save dialog), so we
        # can find the CSV afterward and move it to its final home.
        opts.add_experimental_option("prefs", {
            "download.default_directory": download_dir,
            "download.prompt_for_download": False,
            "download.directory_upgrade": True,
        })
    return webdriver.Chrome(options=opts)


def shot(driver, name):
    """Save a screenshot — only in --debug mode; a no-op otherwise."""
    if not DEBUG:
        return
    SHOT_DIR.mkdir(parents=True, exist_ok=True)
    path = SHOT_DIR / name
    try:
        driver.save_screenshot(str(path))
        print(f"      screenshot -> {path}")
    except Exception:
        pass


def robust_click(driver, el):
    """Click an element reliably: scroll it into view, try a normal click, and
    fall back to a JavaScript click if Selenium thinks it isn't 'clickable'
    (common with custom web components like RealPage's tiles)."""
    driver.execute_script("arguments[0].scrollIntoView({block: 'center'});", el)
    time.sleep(0.3)
    try:
        el.click()
    except Exception:
        driver.execute_script("arguments[0].click();", el)


def click_first(driver, xpaths, timeout=6):
    """Try several locators (a button can be a <button>, <a>, or <input value=>),
    searching the current frame then all frames. Click the first match found."""
    for xp in xpaths:
        el = _visible(driver, xp) or find_in_frames(driver, xp, timeout=timeout)
        if el:
            robust_click(driver, el)
            return True
    return False


def find_in_frames(driver, xpath, timeout=25):
    """Find a VISIBLE element matching xpath, searching the main document and up
    to two levels of frames/iframes. RealPage's accounting app is a frameset, so
    elements you can see on screen often live inside a <frame> that a normal
    find_element can't reach until you switch_to.frame() into it.

    Leaves the driver focused in the frame where the element was found (so you
    can interact with it), and returns the element — or None if not found.
    """
    deadline = time.time() + timeout

    def best_visible():
        # Return the DEEPEST visible match (last in document order) — that's the
        # actual label/button rather than a big wrapper container.
        found = None
        for e in driver.find_elements(By.XPATH, xpath):
            try:
                if e.is_displayed():
                    found = e
            except Exception:
                pass
        return found

    while time.time() < deadline:
        driver.switch_to.default_content()
        e = best_visible()
        if e:
            return e
        # one level of frames
        for i in range(len(driver.find_elements(By.CSS_SELECTOR, "frame, iframe"))):
            driver.switch_to.default_content()
            try:
                driver.switch_to.frame(driver.find_elements(By.CSS_SELECTOR, "frame, iframe")[i])
            except Exception:
                continue
            e = best_visible()
            if e:
                return e
            # two levels deep
            for j in range(len(driver.find_elements(By.CSS_SELECTOR, "frame, iframe"))):
                driver.switch_to.default_content()
                try:
                    driver.switch_to.frame(driver.find_elements(By.CSS_SELECTOR, "frame, iframe")[i])
                    driver.switch_to.frame(driver.find_elements(By.CSS_SELECTOR, "frame, iframe")[j])
                except Exception:
                    continue
                e = best_visible()
                if e:
                    return e
        time.sleep(1)
    driver.switch_to.default_content()
    return None


def dump_buttons(driver, label):
    """Print every button / clickable on the page — debugging aid, --debug only."""
    if not DEBUG:
        return
    print(f"      --- buttons on page ({label}) ---")
    els = driver.find_elements(
        By.XPATH, "//button | //input[@type='submit'] | //input[@type='button'] | //a[@role='button']"
    )
    for e in els:
        try:
            txt = (e.text or e.get_attribute("value") or "").strip()
            print(f"        <{e.tag_name}> text={txt!r} id={e.get_attribute('id')!r} "
                  f"type={e.get_attribute('type')!r} shown={e.is_displayed()}")
        except Exception:
            pass
    print("      --------------------------------")


def login(driver):
    """Step 2: perform the RealPage Unified Login."""
    wait = WebDriverWait(driver, 30)   # wait up to 30s for things to appear

    print("  [1] Opening login page...")
    driver.get("https://www.realpage.com/home/")   # redirects to the SignIn page

    # --- Username ---
    print("  [2] Entering username...")
    # presence_of_element_located waits until an element matching the locator
    # exists in the page. We try the obvious id first.
    username = wait.until(EC.presence_of_element_located((By.ID, "Username")))
    username.clear()
    username.send_keys(RP_USER)

    # Show us what buttons exist on the username page (diagnostic / learning).
    dump_buttons(driver, "username page")

    # --- Submit username ---
    # The "Next" button click was unreliable, so we PRESS ENTER in the field —
    # login forms almost always submit on Enter. (Button-click kept as fallback.)
    print("  [3] Submitting username (Enter, with Next-button fallback)...")
    try:
        username.send_keys(Keys.RETURN)
        # Wait until the username field goes away / page changes.
        WebDriverWait(driver, 8).until(EC.staleness_of(username))
        print("      page advanced via Enter.")
    except Exception:
        print("      Enter didn't advance; trying to click a Next button...")
        try:
            wait.until(EC.element_to_be_clickable(
                (By.XPATH, "//button[normalize-space()='Next'] | //*[@type='submit']")
            )).click()
        except Exception:
            print("      Could not advance past username — see button dump above.")
            shot(driver, "stuck_username.png")
            return False

    # --- Password (Microsoft 365 SSO page) ---
    # The branded password page can RE-RENDER and clear the field between typing
    # and submit, so the form posts empty ("Please enter your password"). Fix:
    # type -> click Sign in -> if we're STILL on the password page, re-type and
    # try again, looping until the password page actually goes away.
    PWD_SEL = "input[name='passwd'], input#i0118, input#Password, input[type='password']"
    print("  [4] Entering password...")
    WebDriverWait(driver, 30).until(EC.element_to_be_clickable((By.CSS_SELECTOR, PWD_SEL)))
    time.sleep(1.5)   # let the branded form finish loading/wiring up

    print("  [5] Entering + submitting password...")
    submitted = False
    for attempt in range(5):
        # Set the value, fire 'input'/'change' so Microsoft's form registers it,
        # and click Sign in — ALL in one JS call, so the field can't be cleared
        # between typing and submitting (the race that posted an empty password).
        result = driver.execute_script(
            "var p=document.querySelector(arguments[1]);"
            "if(!p){return 'no-field';}"
            "p.focus(); p.value=arguments[0];"
            "p.dispatchEvent(new Event('input',{bubbles:true}));"
            "p.dispatchEvent(new Event('change',{bubbles:true}));"
            "var b=document.getElementById('idSIButton9');"
            "if(b){b.click(); return 'clicked';}"
            "return 'no-button';",
            RP_PASS, PWD_SEL,
        )
        shot(driver, "password_entered.png")
        print(f"      attempt {attempt + 1}: js submit -> {result}")
        time.sleep(3)

        # Real success = no password field is visible anymore (we advanced).
        # (Staleness is unreliable here because the page RE-RENDERS on error.)
        still_on_pwd = False
        try:
            for e in driver.find_elements(By.CSS_SELECTOR, PWD_SEL):
                try:
                    if e.is_displayed():
                        still_on_pwd = True
                        break
                except Exception:
                    pass
        except Exception:
            # Window/handle hiccup on submit — re-focus an available window
            # and treat the password page as passed.
            try:
                driver.switch_to.window(driver.window_handles[-1])
            except Exception:
                pass
        if not still_on_pwd:
            submitted = True
            print(f"      password accepted (attempt {attempt + 1}).")
            break
        print(f"      still on password page (attempt {attempt + 1}); retrying...")
        time.sleep(1)
    if not submitted:
        print("      could not get past the password page — check screenshot.")
        shot(driver, "pwd_stuck.png")

    # --- "Stay signed in?" (Microsoft KMSI prompt) ---
    # Microsoft shows this after a successful login. Its primary button ("Yes")
    # uses the standard id "idSIButton9" on Microsoft sign-in pages.
    # Microsoft's timing varies: the "Stay signed in?" page can take a while to
    # appear. POLL for up to 40s — click 'Yes' as soon as it shows, or stop
    # early if we've already been redirected back to RealPage.
    print("  [6] Handling 'Stay signed in?' (polling)...")
    clicked = False
    deadline = time.time() + 40
    while time.time() < deadline:
        url = driver.current_url.lower()
        if "realpage.com" in url and "login" not in url:
            break                                   # already back on RealPage
        btns = [b for b in driver.find_elements(By.ID, "idSIButton9") if b.is_displayed()]
        if btns:
            try:
                btns[0].click()
                clicked = True
                print("      clicked 'Yes'.")
                break
            except Exception:
                pass
        time.sleep(1)
    if not clicked:
        print("      no 'Stay signed in?' prompt seen (or already past it).")

    # --- Wait until Microsoft redirects back to RealPage ---
    # Success = the URL is back on realpage.com and NOT a login/signin page.
    print("  [7] Waiting to land back on RealPage...")
    try:
        WebDriverWait(driver, 40).until(
            lambda d: "realpage.com" in d.current_url
            and "/login/" not in d.current_url.lower()
            and "signin" not in d.current_url.lower()
        )
        print("      back on RealPage.")
        ok = True
    except Exception:
        print("      did not detect a RealPage landing within 40s.")
        ok = False

    time.sleep(5)
    print("  [8] Final state:")
    print("      title :", driver.title)
    print("      url   :", driver.current_url)
    shot(driver, "after_login.png")
    print("      >> LOGIN SUCCEEDED" if ok else "      >> login uncertain — check screenshot")
    return ok


def open_financial_suite(driver):
    """Step 3a: from the RealPage dashboard, click the 'Financial Suite' tile.
    It opens in a NEW TAB, so we must switch the driver's focus to that tab."""
    wait = WebDriverWait(driver, 30)
    print("  [9] Looking for the 'Financial Suite' tile...")
    before = driver.window_handles           # remember tabs open BEFORE the click

    # element_to_be_clickable was too strict (the tile is a custom component),
    # so we just FIND it by title and JS-click it.
    tiles = driver.find_elements(By.XPATH, "//*[@title='Financial Suite']")
    tiles = [t for t in tiles if t.is_displayed()] or tiles
    if not tiles:
        print("      Could not find the Financial Suite tile at all.")
        shot(driver, "no_financial_suite.png")
        return False

    print("      found tile; clicking...")
    robust_click(driver, tiles[0])
    print("      clicked tile; waiting for the new tab...")
    try:
        # Wait until a new tab appears, then switch to it.
        WebDriverWait(driver, 20).until(lambda d: len(d.window_handles) > len(before))
        new_tab = [h for h in driver.window_handles if h not in before][-1]
        driver.switch_to.window(new_tab)
        time.sleep(5)
        print("      switched to new tab:", driver.current_url[:90])
    except Exception:
        print("      no new tab opened; staying on:", driver.current_url[:90])

    shot(driver, "financial_suite.png")
    return True


def open_applications(driver):
    """Step 3b: click the 'Applications' menu in the accounting nav bar."""
    print("  [10] Looking for the 'Applications' menu (across frames)...")
    el = find_in_frames(driver, "//*[normalize-space(text())='Applications']", timeout=25)
    if not el:
        print("       Could not find 'Applications' in any frame.")
        shot(driver, "no_applications.png")
        return False
    print("       found it; clicking...")
    robust_click(driver, el)
    time.sleep(3)                      # let the menu expand
    shot(driver, "applications_open.png")
    print("       clicked — screenshot saved (let's see the menu).")
    return True


def _ci_exact(text):
    """Build an XPath that matches an element whose text equals `text`,
    case-INSENSITIVELY (RealPage labels vary in capitalization, e.g. the link is
    'Financial reports', not 'Financial Reports')."""
    lower = text.lower()
    return ("//*[translate(normalize-space(text()),"
            "'ABCDEFGHIJKLMNOPQRSTUVWXYZ','abcdefghijklmnopqrstuvwxyz')="
            f"{lower!r}]")


def _visible(driver, xpath):
    """Deepest visible element matching xpath in the CURRENT frame, or None."""
    got = None
    for e in driver.find_elements(By.XPATH, xpath):
        try:
            if e.is_displayed():
                got = e
        except Exception:
            pass
    return got


def open_financial_reports(driver):
    """Step 3c: hover the 'Reports' category, then click 'Financial Reports'."""
    print("  [11] Opening Reports -> Financial Reports...")

    # We should still be in the nav frame from the Applications click.
    reports = _visible(driver, "//*[normalize-space(text())='Reports']") \
        or find_in_frames(driver, "//*[normalize-space(text())='Reports']")
    if not reports:
        print("       couldn't find 'Reports'.")
        shot(driver, "no_reports.png")
        return False

    # Hover to reveal the submenu (mega-menus expand on mouse-over).
    ActionChains(driver).move_to_element(reports).perform()
    time.sleep(2)
    shot(driver, "reports_hover.png")

    # NOTE: the link is "Financial reports" (lowercase r); avoid matching the
    # nearby section header "Financial reporting".
    fin = _visible(driver, _ci_exact("Financial reports"))
    if not fin:
        # Hover didn't reveal it — try clicking the Reports category instead.
        print("       hover didn't reveal it; clicking 'Reports'...")
        robust_click(driver, reports)
        time.sleep(2)
        fin = _visible(driver, _ci_exact("Financial reports"))

    if not fin:
        print("       'Financial reports' not found — check reports_hover.png.")
        shot(driver, "no_financial_reports.png")
        return False

    robust_click(driver, fin)
    time.sleep(6)                      # the report list page loads into a frame
    shot(driver, "financial_reports.png")
    print("       clicked 'Financial Reports' — screenshot saved.")
    return True


def filter_reports(driver):
    """Step 4: type '%oly.ai' into the Name filter to narrow 222 reports down."""
    print("  [12] Filtering the report list by name '%oly.ai'...")
    # The table lives in the content frame. Land in it by finding a unique
    # header ('Report audience'), which leaves us focused in that frame.
    anchor = find_in_frames(driver, _ci_exact("Report audience"))
    if not anchor:
        print("       couldn't locate the report-table frame.")
        shot(driver, "no_report_table.png")
        return False

    # The 4 column filters are text inputs; the leftmost is Name.
    inputs = [i for i in driver.find_elements(
        By.CSS_SELECTOR, "input[type='text'], input:not([type])") if i.is_displayed()]
    print(f"       found {len(inputs)} visible text input(s) in the table frame")
    if not inputs:
        shot(driver, "no_name_input.png")
        return False

    name_input = inputs[0]
    name_input.clear()
    name_input.send_keys("%oly.ai")
    name_input.send_keys(Keys.RETURN)        # submit the filter
    time.sleep(5)
    shot(driver, "filtered.png")
    print("       typed filter and pressed Enter — screenshot saved.")
    return True


def click_csv(driver):
    """Step 5: click the 'CSV' link on the Income Statement Trend row.
    There are many 'CSV' links (one per row), so we pick the one whose row
    contains the unique phrase 'Income Statement Trend'."""
    print("  [13] Clicking 'CSV' on the Income Statement Trend row...")
    xpath = ("//a[normalize-space()='CSV']"
             "[ancestor::tr[contains(., 'Income Statement Trend')]]")
    el = _visible(driver, xpath) or find_in_frames(driver, xpath)
    if not el:
        print("       couldn't find the CSV link for that row.")
        shot(driver, "no_csv.png")
        return False

    before = driver.window_handles
    robust_click(driver, el)
    time.sleep(5)
    # Clicking CSV may open a "Report Prompt" in a new tab — switch if so.
    if len(driver.window_handles) > len(before):
        driver.switch_to.window([h for h in driver.window_handles if h not in before][-1])
        time.sleep(3)
        print("       a new tab opened; switched to it.")
    shot(driver, "after_csv.png")
    print("       clicked CSV — screenshot saved (let's see the Report Prompt).")
    return True


def open_location_picker(driver):
    """Step 6a: in the Report Prompt, click 'Select' under Location."""
    print("  [14] Opening the Location picker ('Select')...")
    el = _visible(driver, _ci_exact("Select")) or find_in_frames(driver, _ci_exact("Select"))
    if not el:
        print("       couldn't find the 'Select' button.")
        shot(driver, "no_select.png")
        return False
    robust_click(driver, el)
    time.sleep(3)
    shot(driver, "location_picker.png")
    print("       clicked 'Select' — screenshot saved (let's see the picker).")
    return True


def search_location(driver):
    """Step 6b: type 'All Current Prop' into the Location picker's search box."""
    print("  [15] Searching Location for 'All Current Prop'...")
    box = find_in_frames(driver, "//input[contains(@placeholder,'Search items')]") \
        or find_in_frames(driver, "//input[contains(@placeholder,'Search')]")
    if not box:
        print("       couldn't find the 'Search items' box.")
        shot(driver, "no_search_items.png")
        return False
    box.clear()
    box.send_keys("All Current Prop")
    time.sleep(3)
    shot(driver, "loc_search.png")
    print("       typed search — screenshot saved (let's see the match + its arrow).")
    return True


def select_prop_and_done(driver):
    """Step 6c: move the (filtered) 'All Current Prop' item to Selected, click Done."""
    print("  [16] Moving 'All Current Prop' to Selected, then Done...")
    # The list is filtered to a single item, so 'Add all' adds just that one.
    addall = _visible(driver, _ci_exact("Add all")) or find_in_frames(driver, _ci_exact("Add all"))
    if not addall:
        print("       couldn't find 'Add all'.")
        shot(driver, "no_addall.png")
        return False
    robust_click(driver, addall)
    time.sleep(2)
    shot(driver, "loc_selected.png")            # verify only the one item moved

    done = _visible(driver, _ci_exact("Done")) or find_in_frames(driver, _ci_exact("Done"))
    if not done:
        print("       couldn't find 'Done'.")
        shot(driver, "no_done.png")
        return False
    robust_click(driver, done)
    time.sleep(3)
    shot(driver, "after_done.png")
    print("       moved item and clicked Done — screenshot saved.")
    return True


def _download_via_http(driver, url, download_dir):
    """Download the report directly over HTTP, reusing the browser's session
    cookies. Avoids the click→navigate→hang problem entirely. Returns the saved
    path, or None if the response doesn't look like the report (e.g. we got
    bounced to a login page)."""
    import urllib.request
    try:
        cookies = driver.get_cookies()
        referer = driver.current_url
    except Exception:
        cookies = []
        referer = url
    cookie_header = "; ".join(f"{c['name']}={c['value']}" for c in cookies)
    req = urllib.request.Request(url, headers={
        "Cookie": cookie_header,
        "User-Agent": "Mozilla/5.0",
        "Referer": referer,
    })
    # This URL GENERATES the report on demand (can take several minutes), so we
    # allow a long read timeout.
    print("       fetching (the report generates server-side; up to ~10 min)...")
    try:
        with urllib.request.urlopen(req, timeout=600) as resp:
            data = resp.read()
    except Exception as e:
        print(f"       HTTP download failed: {type(e).__name__}: {e}")
        return None
    head = data[:5000].decode("utf-8", "ignore")
    if "As Of" not in head and "Income Statement" not in head:
        print(f"       HTTP response didn't look like the report ({len(data):,} bytes).")
        return None
    dest = os.path.join(download_dir, "report.csv")
    with open(dest, "wb") as f:
        f.write(data)
    print(f"       downloaded via HTTP: {len(data):,} bytes")
    return dest


def _wait_for_csv(download_dir, timeout):
    """Poll the download folder until a finished .csv appears (no .crdownload).
    Pure filesystem — works even if the browser connection hiccuped."""
    deadline = time.time() + timeout
    while time.time() < deadline:
        try:
            files = os.listdir(download_dir)
        except Exception:
            files = []
        csvs = [f for f in files if f.lower().endswith(".csv")]
        partial = [f for f in files if f.endswith(".crdownload")]
        if csvs and not partial:
            return os.path.join(download_dir, csvs[0])
        time.sleep(2)
    return None


def finish_and_download(driver, download_dir):
    """Steps 7-9: click OK, wait for the report to generate, click the download
    link, then save the CSV (dated) into the Income Statement Trend folder."""
    # --- Click OK (top-right of the Report Prompt) ---
    # OK isn't plain text — it may be a <button>, <a>, or <input value="OK">.
    print("  [17] Clicking 'OK' to run the report...")
    ok_locators = [
        "//button[normalize-space()='OK']",
        "//a[normalize-space()='OK']",
        "//input[@value='OK']",
        "//*[@aria-label='OK']",
        "//*[normalize-space()='OK' and (self::button or self::a or self::span or self::div)]",
    ]
    if not click_first(driver, ok_locators):
        print("       couldn't find 'OK'.")
        shot(driver, "no_ok.png")
        return False

    # --- Wait for the "Please click here for download" link (report can take
    #     several minutes to generate). It may appear in a new tab. ---
    print("  [18] Waiting for the download link (up to 15 min)...")
    link = None
    dl_xpath = ("//*[contains(translate(normalize-space(.),"
                "'ABCDEFGHIJKLMNOPQRSTUVWXYZ','abcdefghijklmnopqrstuvwxyz'),"
                "'click here')]")
    deadline = time.time() + 900
    while time.time() < deadline and not link:
        for h in driver.window_handles:
            driver.switch_to.window(h)
            link = find_in_frames(driver, dl_xpath, timeout=2)
            if link:
                break
        if not link:
            time.sleep(5)
    if not link:
        print("       download link never appeared.")
        shot(driver, "no_dl_link.png")
        return False
    shot(driver, "download_ready.png")

    # Prefer fetching the file directly via its URL + session cookies (clicking a
    # download link tends to hang the WebDriver command). Clicking is fallback.
    href = None
    try:
        href = link.get_attribute("href")
    except Exception:
        pass
    print(f"  [19] Download link href: {href}")

    csv_path = None
    if href and href.lower().startswith("http"):
        csv_path = _download_via_http(driver, href, download_dir)

    if not csv_path:
        print("       HTTP fetch didn't work; clicking the link instead...")
        try:
            robust_click(driver, link)
        except Exception as e:
            print(f"       (click raised {type(e).__name__}; download may still proceed)")
        csv_path = _wait_for_csv(download_dir, 180)

    if not csv_path:
        print("       download did not complete.")
        return False
    print(f"       downloaded {os.path.basename(csv_path)} ({os.path.getsize(csv_path):,} bytes)")

    # --- Save it dated, where the other files live (read 'As Of' from the CSV) ---
    as_of = None
    with open(csv_path, "r", encoding="utf-8-sig", errors="ignore") as f:
        for line in f:
            m = re.search(r"As Of:\s*(\d{2})/(\d{2})/(\d{4})", line)
            if m:
                as_of = f"{m.group(1)}.{m.group(2)}.{m.group(3)}"
                break
    if not as_of:
        as_of = datetime.now().strftime("%m.%d.%Y")   # fallback to today
    SAVE_DIR.mkdir(parents=True, exist_ok=True)
    dest = SAVE_DIR / f"{SAVE_PREFIX} {as_of}.csv"
    shutil.copyfile(csv_path, dest)
    print(f"  [20] SAVED -> {dest}")
    return True


def dismiss_notices(driver):
    """Dismiss occasional RealPage post-login interstitials (e.g. an 'Important
    Message' / maintenance notice) by clicking 'Continue'. No-op if none appear."""
    print("  [8b] Checking for post-login notice pages...")
    locators = [
        "//button[contains(normalize-space(),'Continue')]",
        "//a[contains(normalize-space(),'Continue')]",
        "//input[(@type='submit' or @type='button') and contains(@value,'Continue')]",
        "//*[(self::span or self::div) and contains(normalize-space(text()),'Continue')]",
    ]
    for _ in range(3):              # handle up to a few stacked notices
        time.sleep(2)
        if click_first(driver, locators, timeout=3):
            print("      dismissed a notice ('Continue').")
        else:
            break
    shot(driver, "after_notices.png")


def main():
    if not RP_USER or not RP_PASS:
        print("ERROR: REALPAGE_USER / REALPAGE_PASSWORD not set in .env")
        print("       Add them to:", PROJECT_DIR / ".env")
        return

    download_dir = tempfile.mkdtemp(prefix="rp_is_dl_")   # Chrome downloads here

    print("Launching Chrome...")
    driver = make_driver(headless=False, download_dir=download_dir)  # visible so you can watch
    try:
        if login(driver):
            dismiss_notices(driver)                 # clear any post-login notice
            if open_financial_suite(driver):       # Step 3a
                dismiss_notices(driver)             # notice appears in the accounting tab
                if open_applications(driver):       # Step 3b
                    if open_financial_reports(driver):  # Step 3c
                        if filter_reports(driver):      # Step 4
                            if click_csv(driver):       # Step 5
                                if open_location_picker(driver):  # Step 6a
                                    if search_location(driver):   # Step 6b
                                        if select_prop_and_done(driver):  # Step 6c
                                            finish_and_download(driver, download_dir)  # Steps 7-9
        print("\nDone. Leaving the window open 10s...")
        time.sleep(10)
    finally:
        driver.quit()
        print("Closed.")


if __name__ == "__main__":
    main()
