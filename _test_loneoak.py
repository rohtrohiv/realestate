"""Test Lone Oak - try availability page and look for sightmap."""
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
    # Try the conventional/availability page
    url = 'https://www.rentloneoak.com/weatherford/lone-oak-apartments/conventional/'
    print(f'Loading: {url}')
    driver.get(url)
    time.sleep(12)

    source = driver.page_source.lower()
    sm = re.findall(r'sightmap\.com/embed/[a-z0-9]+', source)
    if sm:
        print(f'** SIGHTMAP: https://{sm[0]}')

    # Check all iframes
    iframes = driver.find_elements(By.TAG_NAME, 'iframe')
    print(f'Iframes: {len(iframes)}')
    for i, f in enumerate(iframes):
        src = f.get_attribute('src') or ''
        if src:
            print(f'  [{i}] {src[:150]}')

    # Look for VIEW FLOOR PLANS / VIEW INTERACTIVE MAP buttons
    buttons = driver.execute_script("""
        var r = [];
        document.querySelectorAll('button, a, div').forEach(function(el) {
            var t = (el.textContent || '').trim().toUpperCase();
            if (t.includes('VIEW FLOOR') || t.includes('INTERACTIVE MAP') || t.includes('VIEW ALL')
                || t.includes('FLOOR PLAN') || t === 'VIEW FLOOR PLANS' || t === 'VIEW INTERACTIVE MAP') {
                if (t.length < 50) {
                    r.push({tag: el.tagName, text: t, class: el.className.substring(0,60)});
                }
            }
        });
        return r;
    """)
    print(f'\nButtons: {len(buttons)}')
    for b in buttons:
        print(f'  {b}')

    # Click VIEW FLOOR PLANS if found
    driver.execute_script("""
        document.querySelectorAll('button').forEach(function(b) {
            if (b.textContent.trim().toUpperCase().includes('FLOOR PLAN')) b.click();
        });
    """)
    time.sleep(5)

    # Check again for sightmap after clicking
    source2 = driver.page_source.lower()
    sm2 = re.findall(r'sightmap\.com/embed/[a-z0-9]+', source2)
    if sm2:
        print(f'\n** SIGHTMAP after click: https://{sm2[0]}')

    iframes2 = driver.find_elements(By.TAG_NAME, 'iframe')
    for f in iframes2:
        src = f.get_attribute('src') or ''
        if 'sightmap' in src:
            print(f'\nSwitching to sightmap iframe...')
            driver.switch_to.frame(f)
            time.sleep(5)
            text = driver.find_element(By.TAG_NAME, 'body').text
            lines = text.split('\n')
            print(f'Lines: {len(lines)}')
            for i, line in enumerate(lines):
                l = line.strip()
                if l and len(l) < 200:
                    safe = l.encode('ascii', 'replace').decode('ascii')
                    print(f'  [{i:3d}] {safe}')
            driver.switch_to.default_content()
            break

    # Also check body text after click
    text = driver.find_element(By.TAG_NAME, 'body').text
    lines = text.split('\n')
    print(f'\nBody text lines: {len(lines)}')
    for i, line in enumerate(lines):
        l = line.strip()
        if l and len(l) < 200 and ('$' in l or 'bed' in l.lower() or 'sq' in l.lower()):
            safe = l.encode('ascii', 'replace').decode('ascii')
            print(f'  [{i}] {safe[:180]}')

finally:
    driver.quit()
    print('\nDone.')
