"""Test: Selenium clicks through Birchway floor plans and reads actual prices."""
import time, re, sys, io
sys.stdout = io.TextIOWrapper(sys.stdout.buffer, encoding='utf-8', errors='replace')

from selenium import webdriver
from selenium.webdriver.common.by import By
from selenium.webdriver.chrome.options import Options
from selenium.webdriver.support.ui import WebDriverWait
from selenium.webdriver.support import expected_conditions as EC

opts = Options()
opts.add_argument('--start-maximized')
opts.add_experimental_option('excludeSwitches', ['enable-automation'])
opts.add_experimental_option('useAutomationExtension', False)
driver = webdriver.Chrome(options=opts)
driver.execute_cdp_cmd('Page.addScriptToEvaluateOnNewDocument', {
    'source': 'Object.defineProperty(navigator, "webdriver", {get: () => undefined})'
})

try:
    print('=== Loading Birchway Hudson Oaks ===')
    driver.get('https://www.birchwayhudsonoaks.com/hudson-oaks/birchway-hudson-oaks/conventional/')
    time.sleep(8)

    # Click "VIEW FLOOR PLANS" button
    print('Looking for VIEW FLOOR PLANS button...')
    try:
        btn = driver.find_element(By.XPATH, "//*[contains(text(),'VIEW FLOOR PLANS')]")
        print(f'  Found button: {btn.text}')
        btn.click()
        print('  Clicked! Waiting for floor plans to load...')
        time.sleep(6)
    except Exception as e:
        print(f'  Could not find/click button: {e}')
        # Try alternative selectors
        try:
            btn = driver.find_element(By.XPATH, "//a[contains(@href,'floor') or contains(text(),'Floor')]")
            btn.click()
            print('  Clicked alternative link')
            time.sleep(6)
        except:
            print('  No floor plan link found either')

    # Now read the page
    text = driver.find_element(By.TAG_NAME, 'body').text
    lines = text.split('\n')
    print(f'\nTotal lines after click: {len(lines)}')
    print()

    # Show all lines with prices or bedroom info
    for i, line in enumerate(lines):
        l = line.strip()
        if not l or len(l) > 300:
            continue
        ll = l.lower()
        has_price = bool(re.search(r'\$[\d,]+', l))
        has_bed = bool(re.search(r'\b(bed|br|bedroom|studio)\b', ll))
        has_plan = bool(re.search(r'\b[A-C]\d', l))
        has_sqft = 'sq' in ll
        has_avail = 'avail' in ll
        has_month = 'month' in ll
        has_rent = 'rent' in ll

        if has_price or has_bed or has_plan or has_sqft or has_avail or has_rent:
            safe = l.encode('ascii', 'replace').decode('ascii')
            tags = []
            if has_price: tags.append('$')
            if has_bed: tags.append('BED')
            if has_plan: tags.append('PLAN')
            if has_sqft: tags.append('SQFT')
            if has_avail: tags.append('AVAIL')
            print(f'  [{i:3d}] [{",".join(tags)}] {safe[:150]}')

    # Also try clicking bedroom filter buttons (1, 2, 3)
    print('\n=== Trying bedroom filter buttons ===')
    for bed_num in ['1', '2', '3']:
        try:
            # Look for buttons labeled 1, 2, 3 in the bedrooms filter
            btns = driver.find_elements(By.XPATH,
                f"//button[normalize-space(text())='{bed_num}'] | "
                f"//a[normalize-space(text())='{bed_num}'] | "
                f"//div[contains(@class,'bedroom')]//button[contains(text(),'{bed_num}')]"
            )
            for btn in btns:
                if btn.is_displayed() and btn.size['width'] > 10:
                    print(f'\n--- Clicking {bed_num} Bedroom filter ---')
                    btn.click()
                    time.sleep(3)
                    text = driver.find_element(By.TAG_NAME, 'body').text
                    # Show price lines
                    for line in text.split('\n'):
                        l = line.strip()
                        if re.search(r'\$[\d,]+', l) and len(l) < 200:
                            safe = l.encode('ascii', 'replace').decode('ascii')
                            print(f'  {safe[:150]}')
                    break
        except Exception as e:
            print(f'  {bed_num}BR filter error: {e}')

finally:
    driver.quit()
    print('\nDone.')
