"""Find and click into Entrata iframe/shadow DOM for floor plans."""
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

    # Check for iframes
    iframes = driver.find_elements(By.TAG_NAME, 'iframe')
    print(f'Found {len(iframes)} iframes')
    for i, f in enumerate(iframes):
        src = f.get_attribute('src') or ''
        name = f.get_attribute('name') or ''
        print(f'  iframe[{i}]: src={src[:100]} name={name}')

    # Try clicking via JavaScript - find ALL clickable elements with floor/pricing text
    results = driver.execute_script("""
        var r = [];
        // Check all elements
        document.querySelectorAll('*').forEach(function(el) {
            var t = el.textContent.trim().substring(0, 50).toUpperCase();
            if (t === 'VIEW FLOOR PLANS' || t === 'PRICING & AVAILABILITY' || t === 'VIEW INTERACTIVE MAP') {
                r.push({tag: el.tagName, text: t, href: el.getAttribute('href') || '',
                         onclick: (el.getAttribute('onclick') || '').substring(0,50),
                         class: el.className.substring(0,50)});
            }
        });
        return r;
    """)
    print(f'\nClickable elements with floor/pricing text: {len(results)}')
    for r in results:
        print(f'  {r}')

    # Try direct URL to floor plans with availability view
    print('\n=== Trying direct floor plans URL ===')
    driver.get('https://www.birchwayhudsonoaks.com/hudson-oaks/birchway-hudson-oaks/conventional/?show=floor-plans')
    time.sleep(8)
    text = driver.find_element(By.TAG_NAME, 'body').text
    lines = text.split('\n')
    print(f'Lines: {len(lines)}')

    # Try the Entrata API endpoint directly
    print('\n=== Trying Entrata availability page ===')
    driver.get('https://www.birchwayhudsonoaks.com/hudson-oaks/birchway-hudson-oaks/conventional/floorplans')
    time.sleep(8)
    text = driver.find_element(By.TAG_NAME, 'body').text
    lines = text.split('\n')
    print(f'Lines: {len(lines)}')
    for i, line in enumerate(lines):
        l = line.strip()
        if l and len(l) < 200 and ('$' in l or 'bed' in l.lower() or 'plan' in l.lower()):
            safe = l.encode('ascii', 'replace').decode('ascii')
            print(f'  [{i}] {safe}')

    # Check page source for Entrata widget config
    print('\n=== Checking page source for pricing data ===')
    source = driver.page_source
    # Look for JSON data in page source
    price_matches = re.findall(r'\$[\d,]+(?:\.\d{2})?', source)
    print(f'Dollar amounts in page source: {len(price_matches)}')
    # Filter to apartment-priced amounts
    for p in sorted(set(price_matches)):
        val = float(p.replace('$', '').replace(',', ''))
        if 800 <= val <= 5000:
            print(f'  {p}')

finally:
    driver.quit()
    print('\nDone.')
