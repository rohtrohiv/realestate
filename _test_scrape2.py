"""Test scraping competitor official websites with Selenium."""
import time, re, sys, io
sys.stdout = io.TextIOWrapper(sys.stdout.buffer, encoding='utf-8', errors='replace')

from selenium import webdriver
from selenium.webdriver.common.by import By
from selenium.webdriver.chrome.options import Options

opts = Options()
opts.add_argument('--start-maximized')
opts.add_experimental_option('excludeSwitches', ['enable-automation'])
opts.add_experimental_option('useAutomationExtension', False)
driver = webdriver.Chrome(options=opts)
driver.execute_cdp_cmd('Page.addScriptToEvaluateOnNewDocument', {
    'source': 'Object.defineProperty(navigator, "webdriver", {get: () => undefined})'
})


def scrape_property(url, name):
    print(f'\n{"="*60}')
    print(f'{name}')
    print(f'URL: {url}')
    print(f'{"="*60}')
    driver.get(url)
    time.sleep(8)  # Wait for JS to render

    text = driver.find_element(By.TAG_NAME, 'body').text
    lines = text.split('\n')
    print(f'Total lines: {len(lines)}')

    # Collect all pricing data
    prices = {'studio': [], '1br': [], '2br': [], '3br': []}
    current_bed = None

    for i, line in enumerate(lines):
        l = line.strip()
        if not l:
            continue

        ll = l.lower()

        # Detect bedroom sections
        if re.search(r'\bstudio\b', ll) and len(l) < 100:
            current_bed = 'studio'
        elif re.search(r'\b1\s*(?:bed|br|bedroom)\b', ll) and len(l) < 100:
            current_bed = '1br'
        elif re.search(r'\b2\s*(?:bed|br|bedroom)\b', ll) and len(l) < 100:
            current_bed = '2br'
        elif re.search(r'\b3\s*(?:bed|br|bedroom)\b', ll) and len(l) < 100:
            current_bed = '3br'

        # Extract dollar amounts
        dollar_matches = re.findall(r'\$[\d,]+(?:\.\d{2})?', l)
        if dollar_matches:
            for d in dollar_matches:
                val = float(d.replace('$', '').replace(',', ''))
                if 500 <= val <= 10000 and current_bed:
                    prices[current_bed].append(val)

        # Print relevant lines
        has_price = bool(re.search(r'\$[\d,]+', l))
        is_bed = bool(re.search(r'\b(?:studio|1\s*bed|2\s*bed|3\s*bed|1br|2br|3br|bedroom)\b', ll))
        is_special = any(kw in ll for kw in ['free', 'special', 'concession', 'off first', 'move-in', 'weeks'])

        if (has_price or is_bed or is_special) and len(l) < 200:
            tag = ''
            if is_special:
                tag = ' [SPECIAL]'
            if is_bed:
                tag += ' [BED]'
            if has_price:
                tag += ' [PRICE]'
            # Safely encode for console
            safe_line = l.encode('ascii', 'replace').decode('ascii')
            print(f'  [{i:3d}]{tag} {safe_line[:150]}')

    # Summary
    print(f'\n  --- EXTRACTED PRICES ---')
    for bt in ['studio', '1br', '2br', '3br']:
        vals = sorted(set(prices[bt]))
        if vals:
            if len(vals) == 1:
                print(f'  {bt}: ${vals[0]:,.0f}')
            else:
                print(f'  {bt}: ${vals[0]:,.0f} - ${vals[-1]:,.0f}')
        else:
            print(f'  {bt}: N/A')


try:
    # Birchway Hudson Oaks
    scrape_property(
        'https://www.birchwayhudsonoaks.com/hudson-oaks/birchway-hudson-oaks/conventional/',
        'Birchway Hudson Oaks'
    )

    # Gates at Meadow Place
    scrape_property(
        'https://thegatesatmeadowplace.com/',
        'Gates at Meadow Place'
    )

    # Lone Oak Apartments
    scrape_property(
        'https://www.rentloneoak.com/',
        'Lone Oak Apartments'
    )

    # Preserve at Willow Park
    scrape_property(
        'https://preservewp.com/',
        'Preserve at Willow Park'
    )

    # Mustang Ridge
    scrape_property(
        'https://www.mustangridgeapts.com/',
        'Mustang Ridge Apartments'
    )

finally:
    driver.quit()
    print('\nDone.')
