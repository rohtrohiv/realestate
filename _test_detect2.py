"""Detect pricing platform - remaining sites (slower)."""
import time, re, sys, io
sys.stdout = io.TextIOWrapper(sys.stdout.buffer, encoding='utf-8', errors='replace')

from selenium import webdriver
from selenium.webdriver.common.by import By
from selenium.webdriver.chrome.options import Options

opts = Options()
opts.add_argument('--start-maximized')
opts.add_experimental_option('excludeSwitches', ['enable-automation'])
driver = webdriver.Chrome(options=opts)

sites = [
    ('Gates at Meadow Place', 'https://thegatesatmeadowplace.com/'),
    ('Lone Oak Apartments', 'https://www.rentloneoak.com/'),
    ('Preserve at Willow Park', 'https://preservewp.com/'),
    ('Cortland Benbrook', 'https://cortland.com/apartments/cortland-benbrook/'),
    ('Cypress View Villas', 'https://www.cypressviewvillasapartments.com/'),
]

try:
    for name, url in sites:
        print(f'\n{"="*60}')
        print(f'{name}: {url}')
        print(f'{"="*60}')

        try:
            driver.get(url)
            time.sleep(10)

            source = driver.page_source.lower()

            # Detect platforms
            for p in ['sightmap', 'entrata', 'realpage', 'rentcafe', 'yardi', 'engrain', 'appfolio', 'g5']:
                if p in source:
                    print(f'  Platform: {p}')

            # Check iframes
            iframes = driver.find_elements(By.TAG_NAME, 'iframe')
            for f in iframes:
                src = f.get_attribute('src') or ''
                if src and 'google' not in src and 'facebook' not in src and 'youtube' not in src:
                    print(f'  Iframe: {src[:120]}')

            # Sightmap?
            sm = re.findall(r'sightmap\.com/embed/[a-z0-9]+', source)
            if sm:
                print(f'  ** SIGHTMAP: https://{sm[0]}')

            # Try floor plans sub-page
            for path in ['/floor-plans/', '/floorplans/', '/floor-plans']:
                try:
                    fp_url = url.rstrip('/') + path
                    driver.get(fp_url)
                    time.sleep(6)
                    fp_source = driver.page_source.lower()
                    fp_sm = re.findall(r'sightmap\.com/embed/[a-z0-9]+', fp_source)
                    if fp_sm:
                        print(f'  ** SIGHTMAP on {path}: https://{fp_sm[0]}')
                        break
                    fp_iframes = driver.find_elements(By.TAG_NAME, 'iframe')
                    for f in fp_iframes:
                        src = f.get_attribute('src') or ''
                        if src and 'google' not in src:
                            print(f'  Iframe on {path}: {src[:120]}')
                    # Check for prices in text
                    text = driver.find_element(By.TAG_NAME, 'body').text
                    price_lines = [l.strip() for l in text.split('\n') if re.search(r'\$\d{3,4}', l) and len(l.strip()) < 200]
                    if price_lines:
                        print(f'  Prices found on {path}:')
                        for pl in price_lines[:5]:
                            safe = pl.encode('ascii', 'replace').decode('ascii')
                            print(f'    {safe[:150]}')
                        break
                except:
                    pass

        except Exception as e:
            print(f'  ERROR: {str(e)[:80]}')

        time.sleep(8)  # Slow down between sites

finally:
    driver.quit()
    print('\nDone.')
