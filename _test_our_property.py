"""Scrape Olympus Hudson Oaks official website for pricing + specials."""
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
    print('=== Loading Olympus Hudson Oaks ===')
    driver.get('https://www.olympushudsonoaks.com/')
    time.sleep(8)

    # Check what's on the page
    text = driver.find_element(By.TAG_NAME, 'body').text
    lines = text.split('\n')
    print(f'Main page: {len(lines)} lines')

    # Look for floor plans / pricing links
    links = driver.execute_script("""
        var r = [];
        document.querySelectorAll('a, button').forEach(function(el) {
            var t = (el.textContent || '').trim().toLowerCase();
            var h = el.getAttribute('href') || '';
            if (t.includes('floor') || t.includes('pricing') || t.includes('availab')
                || t.includes('plan') || h.includes('floor') || h.includes('pricing')) {
                r.push({tag: el.tagName, text: t.substring(0,60), href: h.substring(0,100)});
            }
        });
        return r;
    """)
    print(f'\nFloor plan links: {len(links)}')
    for l in links:
        print(f'  {l}')

    # Check for iframes (sightmap, entrata, etc)
    iframes = driver.find_elements(By.TAG_NAME, 'iframe')
    print(f'\nIframes: {len(iframes)}')
    for i, f in enumerate(iframes):
        src = f.get_attribute('src') or ''
        print(f'  [{i}] {src[:120]}')

    # Try the floor plans page
    print('\n=== Trying floor plans page ===')
    driver.get('https://www.olympushudsonoaks.com/floor-plans/')
    time.sleep(8)
    text = driver.find_element(By.TAG_NAME, 'body').text
    lines = text.split('\n')
    print(f'Floor plans page: {len(lines)} lines')

    # Show relevant lines
    for i, line in enumerate(lines):
        l = line.strip()
        if not l or len(l) > 250:
            continue
        ll = l.lower()
        if '$' in l or 'bed' in ll or 'sq' in ll or 'plan' in ll or 'special' in ll or 'free' in ll or 'avail' in ll:
            safe = l.encode('ascii', 'replace').decode('ascii')
            print(f'  [{i:3d}] {safe[:180]}')

    # Check for sightmap or entrata iframes on floor plans page
    iframes = driver.find_elements(By.TAG_NAME, 'iframe')
    print(f'\nIframes on floor plans page: {len(iframes)}')
    for i, f in enumerate(iframes):
        src = f.get_attribute('src') or ''
        if src:
            print(f'  [{i}] {src[:150]}')

    # Try switching into any sightmap/entrata iframe
    for iframe in iframes:
        src = iframe.get_attribute('src') or ''
        if 'sightmap' in src or 'entrata' in src or 'realpage' in src or 'engrain' in src:
            print(f'\n=== Switching to iframe: {src[:80]} ===')
            driver.switch_to.frame(iframe)
            time.sleep(5)
            text = driver.find_element(By.TAG_NAME, 'body').text
            lines = text.split('\n')
            print(f'Iframe lines: {len(lines)}')
            for i, line in enumerate(lines):
                l = line.strip()
                if l and len(l) < 200:
                    safe = l.encode('ascii', 'replace').decode('ascii')
                    print(f'  [{i:3d}] {safe}')
            driver.switch_to.default_content()

    # Also try clicking any floor plan / pricing buttons
    print('\n=== Looking for clickable elements ===')
    clickables = driver.execute_script("""
        var r = [];
        document.querySelectorAll('a, button, [onclick], [role=button]').forEach(function(el) {
            var t = (el.textContent || '').trim();
            var h = el.getAttribute('href') || '';
            if (t.length > 2 && t.length < 60) {
                var tl = t.toLowerCase();
                if (tl.includes('view') || tl.includes('floor') || tl.includes('pricing') || tl.includes('plan') || tl.includes('availab')) {
                    r.push({tag: el.tagName, text: t, href: h.substring(0,100), visible: el.offsetParent !== null});
                }
            }
        });
        return r;
    """)
    for c in clickables:
        print(f'  {c}')

    # Try the direct pricing page
    print('\n=== Trying /pricing/ page ===')
    driver.get('https://www.olympushudsonoaks.com/pricing/')
    time.sleep(5)
    text = driver.find_element(By.TAG_NAME, 'body').text
    lines = text.split('\n')
    print(f'Pricing page: {len(lines)} lines')
    for i, line in enumerate(lines):
        l = line.strip()
        if l and '$' in l and len(l) < 200:
            safe = l.encode('ascii', 'replace').decode('ascii')
            print(f'  [{i:3d}] {safe}')

    # Try olympusproperty.com version
    print('\n=== Trying olympusproperty.com ===')
    driver.get('https://www.olympusproperty.com/apartments/tx/hudson-oaks/olympus-hudson-oaks/floor-plans/')
    time.sleep(8)
    text = driver.find_element(By.TAG_NAME, 'body').text
    lines = text.split('\n')
    print(f'olympusproperty.com floor plans: {len(lines)} lines')
    for i, line in enumerate(lines):
        l = line.strip()
        if not l or len(l) > 250:
            continue
        ll = l.lower()
        if '$' in l or 'bed' in ll or 'sq' in ll or 'plan' in ll or re.match(r'^[A-C]\d', l):
            safe = l.encode('ascii', 'replace').decode('ascii')
            print(f'  [{i:3d}] {safe[:180]}')

    # Check for iframes on olympusproperty.com
    iframes = driver.find_elements(By.TAG_NAME, 'iframe')
    print(f'\nIframes: {len(iframes)}')
    for i, f in enumerate(iframes):
        src = f.get_attribute('src') or ''
        if src:
            print(f'  [{i}] {src[:150]}')

    # Try switching into iframes
    for iframe in iframes:
        src = iframe.get_attribute('src') or ''
        if src and 'google' not in src and 'facebook' not in src:
            print(f'\n=== Switching to iframe: {src[:80]} ===')
            try:
                driver.switch_to.frame(iframe)
                time.sleep(3)
                text = driver.find_element(By.TAG_NAME, 'body').text
                lines = text.split('\n')
                print(f'Iframe lines: {len(lines)}')
                for i, line in enumerate(lines[:50]):
                    l = line.strip()
                    if l and len(l) < 200:
                        safe = l.encode('ascii', 'replace').decode('ascii')
                        print(f'  [{i:3d}] {safe}')
                driver.switch_to.default_content()
            except Exception as e:
                print(f'  Error: {str(e)[:80]}')
                driver.switch_to.default_content()

finally:
    driver.quit()
    print('\nDone.')
