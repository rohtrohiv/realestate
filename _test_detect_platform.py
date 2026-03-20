"""Detect which pricing platform each competitor uses (Sightmap, Entrata, RealPage, Yardi, etc.)."""
import time, re, sys, io
sys.stdout = io.TextIOWrapper(sys.stdout.buffer, encoding='utf-8', errors='replace')

from selenium import webdriver
from selenium.webdriver.common.by import By
from selenium.webdriver.chrome.options import Options

opts = Options()
opts.add_argument('--start-maximized')
opts.add_experimental_option('excludeSwitches', ['enable-automation'])
driver = webdriver.Chrome(options=opts)

PLATFORMS = {
    'sightmap': 'Sightmap/Engrain (iframe embed with unit-level pricing)',
    'entrata': 'Entrata (property management portal)',
    'realpage': 'RealPage (property management portal)',
    'yardi': 'Yardi/RentCafe (property management portal)',
    'rentcafe': 'RentCafe/Yardi',
    'engrain': 'Engrain/Sightmap',
    'appfolio': 'AppFolio',
    'g5': 'G5 platform',
    'liveatlanta': 'Custom site',
}

sites = [
    ('Olympus Hudson Oaks', 'https://www.olympushudsonoaks.com/floor-plans/'),
    ('Birchway Hudson Oaks', 'https://www.birchwayhudsonoaks.com/hudson-oaks/birchway-hudson-oaks/conventional/'),
    ('Gates at Meadow Place', 'https://thegatesatmeadowplace.com/'),
    ('Lone Oak Apartments', 'https://www.rentloneoak.com/'),
    ('Preserve at Willow Park', 'https://preservewp.com/'),
    ('Cortland Benbrook', 'https://cortland.com/apartments/cortland-benbrook/'),
    ('Mustang Ridge', 'https://www.mustangridgeweatherford.com/'),
    ('Cypress View Villas', 'https://www.cypressviewvillasapartments.com/'),
]

try:
    for name, url in sites:
        print(f'\n{"="*60}')
        print(f'{name}')
        print(f'URL: {url}')
        print(f'{"="*60}')

        try:
            driver.get(url)
            time.sleep(8)

            source = driver.page_source.lower()

            # Detect platform from page source
            detected = []
            for platform, desc in PLATFORMS.items():
                if platform in source:
                    detected.append(f'{platform} -> {desc}')

            print(f'  Detected platforms: {len(detected)}')
            for d in detected:
                print(f'    {d}')

            # Check for iframes
            iframes = driver.find_elements(By.TAG_NAME, 'iframe')
            pricing_iframes = []
            for f in iframes:
                src = f.get_attribute('src') or ''
                if src and 'google' not in src and 'facebook' not in src and 'youtube' not in src:
                    pricing_iframes.append(src)
                    print(f'  Iframe: {src[:120]}')

            # Check for sightmap specifically
            sightmap_urls = re.findall(r'sightmap\.com/embed/[a-z0-9]+', source)
            if sightmap_urls:
                print(f'  ** SIGHTMAP FOUND: https://{sightmap_urls[0]}')

            # Check for pricing in main page text
            text = driver.find_element(By.TAG_NAME, 'body').text
            has_dollar = bool(re.search(r'\$\d{3,4}', text))
            has_bedroom = bool(re.search(r'\d\s*bed', text.lower()))
            print(f'  Main page has prices: {has_dollar}')
            print(f'  Main page has bedroom info: {has_bedroom}')

            # Try common floor plan URLs
            base = url.rstrip('/')
            for path in ['/floor-plans/', '/floorplans/', '/floor-plans', '/pricing/']:
                try:
                    fp_url = base + path
                    if fp_url != url:
                        driver.get(fp_url)
                        time.sleep(5)
                        fp_source = driver.page_source.lower()
                        fp_sightmap = re.findall(r'sightmap\.com/embed/[a-z0-9]+', fp_source)
                        if fp_sightmap:
                            print(f'  ** SIGHTMAP on {path}: https://{fp_sightmap[0]}')
                            break
                        fp_iframes = driver.find_elements(By.TAG_NAME, 'iframe')
                        for f in fp_iframes:
                            src = f.get_attribute('src') or ''
                            if src and 'sightmap' in src:
                                print(f'  ** SIGHTMAP iframe on {path}: {src[:120]}')
                                break
                except:
                    pass

            # Summary
            if sightmap_urls or any('sightmap' in s for s in pricing_iframes):
                print(f'  STRATEGY: Switch to sightmap iframe -> read all units')
            elif 'entrata' in source:
                print(f'  STRATEGY: Entrata portal - click VIEW FLOOR PLANS -> read sightmap iframe')
            elif 'realpage' in source or 'rentcafe' in source:
                print(f'  STRATEGY: RentCafe/RealPage - look for pricing section in main page')
            elif 'yardi' in source:
                print(f'  STRATEGY: Yardi - check for pricing API or page text')
            elif has_dollar:
                print(f'  STRATEGY: Direct page scrape - prices visible in main text')
            else:
                print(f'  STRATEGY: No pricing found - may need apartments.com fallback')

        except Exception as e:
            print(f'  ERROR: {str(e)[:100]}')

        time.sleep(2)

finally:
    driver.quit()
    print('\nDone.')
