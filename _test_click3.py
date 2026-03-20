"""Click VIEW FLOOR PLANS, then switch to sightmap iframe and read prices."""
import time, re, sys, io
sys.stdout = io.TextIOWrapper(sys.stdout.buffer, encoding='utf-8', errors='replace')

from selenium import webdriver
from selenium.webdriver.common.by import By
from selenium.webdriver.chrome.options import Options

opts = Options()
opts.add_argument('--start-maximized')
opts.add_experimental_option('excludeSwitches', ['enable-automation'])
driver = webdriver.Chrome(options=opts)

try:
    print('=== Loading Birchway ===')
    driver.get('https://www.birchwayhudsonoaks.com/hudson-oaks/birchway-hudson-oaks/conventional/')
    time.sleep(10)

    # Click VIEW FLOOR PLANS button
    print('Clicking VIEW FLOOR PLANS...')
    driver.execute_script("""
        document.querySelectorAll('button.fp-toggle, button.toggle-btn').forEach(function(b) {
            if (b.textContent.trim().toUpperCase().includes('FLOOR PLAN')) b.click();
        });
    """)
    time.sleep(5)

    # Now check - the floor plans view might load new content
    text = driver.find_element(By.TAG_NAME, 'body').text
    print(f'Main page lines after click: {len(text.split(chr(10)))}')

    # Check the sightmap iframe
    print('\n=== Switching to sightmap iframe ===')
    iframes = driver.find_elements(By.TAG_NAME, 'iframe')
    for iframe in iframes:
        src = iframe.get_attribute('src') or ''
        if 'sightmap' in src:
            print(f'Found sightmap iframe: {src}')
            driver.switch_to.frame(iframe)
            time.sleep(3)
            text = driver.find_element(By.TAG_NAME, 'body').text
            lines = text.split('\n')
            print(f'Sightmap iframe lines: {len(lines)}')
            for i, line in enumerate(lines):
                l = line.strip()
                if l and len(l) < 200:
                    safe = l.encode('ascii', 'replace').decode('ascii')
                    print(f'  [{i:3d}] {safe}')

            # Also check page source for fee-transparency prices
            src_html = driver.page_source
            prices = re.findall(r'\$[\d,]+(?:\.\d{2})?', src_html)
            apartment_prices = set()
            for p in prices:
                val = float(p.replace('$', '').replace(',', ''))
                if 800 <= val <= 5000:
                    apartment_prices.add(p)
            if apartment_prices:
                print(f'\n  Prices found in sightmap source: {sorted(apartment_prices)}')

            driver.switch_to.default_content()
            break

    # Also try direct sightmap URL
    print('\n=== Trying sightmap directly ===')
    driver.get('https://sightmap.com/embed/8ywko9lqvlx')
    time.sleep(8)
    text = driver.find_element(By.TAG_NAME, 'body').text
    lines = text.split('\n')
    print(f'Direct sightmap lines: {len(lines)}')
    for i, line in enumerate(lines):
        l = line.strip()
        if l and ('$' in l or 'bed' in l.lower() or 'sq' in l.lower() or 'avail' in l.lower()):
            safe = l.encode('ascii', 'replace').decode('ascii')
            print(f'  [{i:3d}] {safe[:150]}')

    # Check source for prices
    src_html = driver.page_source
    prices = re.findall(r'\$[\d,]+(?:\.\d{2})?', src_html)
    apartment_prices = sorted(set(p for p in prices if 800 <= float(p.replace('$','').replace(',','')) <= 5000))
    if apartment_prices:
        print(f'\n  ALL prices in sightmap page source: {apartment_prices}')

finally:
    driver.quit()
    print('\nDone.')
