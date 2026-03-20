"""Detect pricing platform - ONE site at a time, very slow."""
import time, re, sys, io
sys.stdout = io.TextIOWrapper(sys.stdout.buffer, encoding='utf-8', errors='replace')

from selenium import webdriver
from selenium.webdriver.common.by import By
from selenium.webdriver.chrome.options import Options

# Which site to test - change this index to test different sites
# 0 = Gates, 1 = Lone Oak, 2 = Preserve, 3 = Cortland, 4 = Cypress View
SITE_INDEX = 4

sites = [
    ('Gates at Meadow Place', 'https://thegatesatmeadowplace.com/'),
    ('Lone Oak Apartments', 'https://www.rentloneoak.com/'),
    ('Preserve at Willow Park', 'https://preservewp.com/'),
    ('Cortland Benbrook', 'https://cortland.com/apartments/cortland-benbrook/'),
    ('Cypress View Villas', 'https://www.cypressviewvillasapartments.com/'),
]

name, url = sites[SITE_INDEX]

opts = Options()
opts.add_argument('--start-maximized')
opts.add_experimental_option('excludeSwitches', ['enable-automation'])
driver = webdriver.Chrome(options=opts)

try:
    print(f'=== {name} ===')
    print(f'Loading: {url}')
    driver.get(url)
    time.sleep(12)

    source = driver.page_source.lower()
    text = driver.find_element(By.TAG_NAME, 'body').text

    # Detect platforms
    print('\nPlatforms detected:')
    for p in ['sightmap', 'entrata', 'realpage', 'rentcafe', 'yardi', 'engrain', 'appfolio', 'g5']:
        if p in source:
            print(f'  {p}')

    # Sightmap?
    sm = re.findall(r'sightmap\.com/embed/[a-z0-9]+', source)
    if sm:
        print(f'\n** SIGHTMAP: https://{sm[0]}')

    # All iframes
    print('\nIframes:')
    iframes = driver.find_elements(By.TAG_NAME, 'iframe')
    for i, f in enumerate(iframes):
        src = f.get_attribute('src') or ''
        if src:
            print(f'  [{i}] {src[:150]}')

    # Find ALL links with floor/plan/pricing/availability text
    print('\nLinks with floor/pricing/availability:')
    links = driver.execute_script("""
        var r = [];
        document.querySelectorAll('a, button').forEach(function(el) {
            var t = (el.textContent || '').trim();
            var h = el.getAttribute('href') || '';
            var tl = t.toLowerCase();
            if (tl.includes('floor') || tl.includes('pricing') || tl.includes('availab')
                || tl.includes('plan') || tl.includes('apartment') || tl.includes('unit')
                || h.includes('floor') || h.includes('pricing') || h.includes('availab')) {
                if (t.length > 1 && t.length < 80) {
                    r.push({tag: el.tagName, text: t, href: h.substring(0,120), visible: el.offsetParent !== null});
                }
            }
        });
        return r;
    """)
    for l in links:
        vis = 'VISIBLE' if l['visible'] else 'hidden'
        print(f'  [{vis}] {l["tag"]}: "{l["text"]}" -> {l["href"]}')

    # Show any lines with $ or bedroom
    print('\nLines with prices or bedrooms:')
    for i, line in enumerate(text.split('\n')):
        l = line.strip()
        if l and len(l) < 200 and ('$' in l or re.search(r'\d\s*bed', l.lower())):
            safe = l.encode('ascii', 'replace').decode('ascii')
            print(f'  [{i}] {safe[:180]}')

    # Click the first visible floor plans link
    print('\nTrying to click floor plans link...')
    clicked = False
    for l in links:
        if l['visible'] and l['href'] and l['href'] != '#' and 'javascript' not in l['href']:
            fp_url = l['href']
            if not fp_url.startswith('http'):
                fp_url = url.rstrip('/') + ('/' if not fp_url.startswith('/') else '') + fp_url
            print(f'  Navigating to: {fp_url}')
            driver.get(fp_url)
            time.sleep(10)
            clicked = True
            break

    if clicked:
        fp_source = driver.page_source.lower()
        fp_text = driver.find_element(By.TAG_NAME, 'body').text

        # Check for sightmap on floor plans page
        fp_sm = re.findall(r'sightmap\.com/embed/[a-z0-9]+', fp_source)
        if fp_sm:
            print(f'\n** SIGHTMAP on floor plans page: https://{fp_sm[0]}')

        # Check iframes on floor plans page
        print('\nIframes on floor plans page:')
        fp_iframes = driver.find_elements(By.TAG_NAME, 'iframe')
        for i, f in enumerate(fp_iframes):
            src = f.get_attribute('src') or ''
            if src:
                print(f'  [{i}] {src[:150]}')

        # Check for pricing in text
        print('\nPricing lines on floor plans page:')
        for i, line in enumerate(fp_text.split('\n')):
            l = line.strip()
            if l and len(l) < 200 and ('$' in l or re.search(r'\d\s*bed', l.lower()) or 'sq' in l.lower()):
                safe = l.encode('ascii', 'replace').decode('ascii')
                print(f'  [{i}] {safe[:180]}')

        # Try switching to sightmap iframe if found
        for iframe in fp_iframes:
            src = iframe.get_attribute('src') or ''
            if 'sightmap' in src:
                print(f'\n=== Reading sightmap iframe ===')
                driver.switch_to.frame(iframe)
                time.sleep(5)
                sm_text = driver.find_element(By.TAG_NAME, 'body').text
                for i, line in enumerate(sm_text.split('\n')):
                    l = line.strip()
                    if l and len(l) < 200:
                        safe = l.encode('ascii', 'replace').decode('ascii')
                        print(f'  [{i:3d}] {safe}')
                driver.switch_to.default_content()
                break

finally:
    driver.quit()
    print('\nDone.')
