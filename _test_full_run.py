"""Full test: Selenium scrapes all Hudson Oaks competitors, Claude formats report."""
import time, re, sys, io, os
sys.stdout = io.TextIOWrapper(sys.stdout.buffer, encoding='utf-8', errors='replace')

from selenium import webdriver
from selenium.webdriver.common.by import By
from selenium.webdriver.chrome.options import Options
from selenium.webdriver.support.ui import WebDriverWait
from selenium.webdriver.support import expected_conditions as EC

# Sites to scrape
SITES = [
    {
        'name': 'Olympus Hudson Oaks',
        'url': 'https://www.olympushudsonoaks.com/floor-plans/',
        'is_ours': True,
        'strategy': 'sightmap',
        'address': '900 Cinema Dr, Hudson Oaks, TX 76087',
    },
    {
        'name': 'Birchway Hudson Oaks',
        'url': 'https://www.birchwayhudsonoaks.com/hudson-oaks/birchway-hudson-oaks/conventional/',
        'strategy': 'sightmap',
        'address': '150 Inspiration Dr, Hudson Oaks, TX 76087',
    },
    {
        'name': 'Gates at Meadow Place',
        'url': 'https://thegatesatmeadowplace.com/floorplans/',
        'strategy': 'realpage',
        'address': '451 Meadow Place Dr, Willow Park, TX 76087',
    },
    {
        'name': 'Lone Oak Apartments',
        'url': 'https://www.rentloneoak.com/weatherford/lone-oak-apartments/conventional/',
        'strategy': 'entrata_wait',
        'address': '1801 Fort Worth Hwy, Weatherford, TX 76086',
    },
    {
        'name': 'Preserve at Willow Park 55+',
        'url': 'https://preservewp.com/floorplans/',
        'strategy': 'realpage',
        'address': '149 Mary Lou Dr, Willow Park, TX 76087',
    },
    {
        'name': 'Cortland Benbrook',
        'url': 'https://cortland.com/apartments/cortland-benbrook/',
        'strategy': 'page_text',
        'address': '9510 Westpark Dr, Benbrook, TX 76126',
    },
    {
        'name': 'Cypress View Villas',
        'url': 'https://www.cypressviewvillasapartments.com/floorplans',
        'strategy': 'yardi',
        'address': '200 Atwood Ct, Weatherford, TX 76086',
    },
]


def scrape_sightmap(driver, url):
    """Scrape a site with a sightmap/Engrain iframe."""
    driver.get(url)
    time.sleep(10)

    def try_sightmap():
        iframes = driver.find_elements(By.TAG_NAME, 'iframe')
        for iframe in iframes:
            src = iframe.get_attribute('src') or ''
            if 'sightmap' in src:
                driver.switch_to.frame(iframe)
                try:
                    WebDriverWait(driver, 15).until(
                        EC.presence_of_element_located((By.XPATH, '//*[contains(text(),"Bed")]'))
                    )
                except:
                    pass
                time.sleep(5)
                text = driver.find_element(By.TAG_NAME, 'body').text
                driver.switch_to.default_content()
                return text
        return None

    # Try 1: check for sightmap iframe directly
    result = try_sightmap()
    if result and '$' in result:
        return result

    # Try 2: click VIEW FLOOR PLANS first
    driver.execute_script("""
        document.querySelectorAll('button').forEach(function(b) {
            if (b.textContent.trim().toUpperCase().includes('FLOOR PLAN')) b.click();
        });
    """)
    time.sleep(8)
    result = try_sightmap()
    if result and '$' in result:
        return result

    return driver.find_element(By.TAG_NAME, 'body').text


def scrape_entrata_wait(driver, url):
    """Scrape Entrata site - wait for JS to render floor plans."""
    driver.get(url)
    try:
        WebDriverWait(driver, 30).until(
            EC.presence_of_element_located((By.XPATH, '//*[contains(text(),"per month")]'))
        )
    except:
        pass
    time.sleep(5)
    text = driver.find_element(By.TAG_NAME, 'body').text
    # Retry if no prices found
    if '$' not in text:
        time.sleep(10)
        text = driver.find_element(By.TAG_NAME, 'body').text
    return text


def scrape_page_text(driver, url):
    """Scrape a site where prices are in plain page text."""
    driver.get(url)
    time.sleep(8)
    return driver.find_element(By.TAG_NAME, 'body').text


def scrape_realpage(driver, url):
    """Scrape RealPage site - navigate to floorplans page."""
    driver.get(url)
    time.sleep(8)
    return driver.find_element(By.TAG_NAME, 'body').text


def scrape_yardi(driver, url):
    """Scrape Yardi/RentCafe site — needs extra time for JS."""
    for attempt in range(3):
        driver.get(url)
        try:
            WebDriverWait(driver, 20).until(
                EC.presence_of_element_located((By.XPATH, '//*[contains(text(),"$")]'))
            )
        except:
            pass
        time.sleep(5)
        text = driver.find_element(By.TAG_NAME, 'body').text
        if '$' in text and 'bed' in text.lower():
            return text
        if attempt < 2:
            print(f'    Retry {attempt + 1} - no prices yet, waiting...')
            time.sleep(8)
    return text


def extract_pricing(text, name):
    """Extract per-bedroom pricing from scraped text."""
    prices = {'1br': [], '2br': [], '3br': [], '4br': []}
    concessions = []
    current_bed = None
    is_sightmap = 'FLOOR' in text and 'UNITS' in text and 'APT' in text

    lines = text.split('\n')
    i = 0
    while i < len(lines):
        l = lines[i].strip()
        ll = l.lower()

        # Stop at nearby/similar sections
        if any(kw in ll for kw in ['nearby', 'similar', 'explore similar', 'points of interest']):
            break

        # For sightmap: parse "APT XXXX" blocks
        # Format: APT name, "X Bed / X Bath / XXX sq. ft.", lease term, availability, $price, $base
        if is_sightmap and l.startswith('APT '):
            # Next line has bed/bath info
            if i + 1 < len(lines):
                bed_line = lines[i + 1].strip().lower()
                if '1 bed' in bed_line:
                    current_bed = '1br'
                elif '2 bed' in bed_line:
                    current_bed = '2br'
                elif '3 bed' in bed_line:
                    current_bed = '3br'

            # Find the FIRST dollar amount after APT line (total monthly price)
            # Skip the second one (base rent)
            for j in range(i + 1, min(i + 6, len(lines))):
                price_line = lines[j].strip()
                dollar_match = re.search(r'\$([\d,]+(?:\.\d{2})?)', price_line)
                if dollar_match and current_bed:
                    val = float(dollar_match.group(1).replace(',', ''))
                    if 800 <= val <= 10000:
                        prices[current_bed].append(val)
                    break  # Only take the first price (total monthly), skip base rent
            i += 6  # Skip past this block
            continue

        # For non-sightmap: standard bedroom detection
        if re.search(r'\b1\s*(bed|bd)\b', ll) or 'one bedroom' in ll:
            current_bed = '1br'
        elif re.search(r'\b2\s*(bed|bd)\b', ll) or 'two bedroom' in ll:
            current_bed = '2br'
        elif re.search(r'\b3\s*(bed|bd)\b', ll) or 'three bedroom' in ll:
            current_bed = '3br'
        elif re.search(r'\b4\s*(bed|bd)\b', ll) or 'four bedroom' in ll:
            current_bed = '4br'

        # Extract prices (non-sightmap)
        if not is_sightmap:
            dollar_matches = re.findall(r'\$[\d,]+(?:\.\d{2})?', l)
            for d in dollar_matches:
                val = float(d.replace('$', '').replace(',', ''))
                if 800 <= val <= 10000 and current_bed:
                    prices[current_bed].append(val)

        # Concessions (all formats)
        for pat in [r'(\d+\s*weeks?\s*free[^.]{0,30})', r'(\d+\s*months?\s*free[^.]{0,30})',
                    r'(\$[\d,]+\s*(?:off|look|lease|move)[^.]{0,30})',
                    r'(specials?\s*available)', r'(look\s*(?:and|&)\s*lease[^.]{0,40})',
                    r'(receive\s*up\s*to[^.]{0,50})', r'(get\s*up\s*to[^.]{0,50})']:
            matches = re.findall(pat, l, re.IGNORECASE)
            for m in matches:
                if len(m) < 100 and len(m) > 5:
                    concessions.append(m.strip())

        i += 1

    # Build summary
    result = {'name': name}
    for bt in ['1br', '2br', '3br', '4br']:
        vals = sorted(set(prices[bt]))
        if vals:
            if len(vals) == 1:
                result[bt] = f'${vals[0]:,.0f}'
            else:
                result[bt] = f'${vals[0]:,.0f}-${vals[-1]:,.0f}'
        else:
            result[bt] = 'N/A'
    result['concessions'] = '; '.join(set(concessions))[:200] if concessions else 'None listed'
    return result


# Run scraper
opts = Options()
opts.add_argument('--start-maximized')
opts.add_experimental_option('excludeSwitches', ['enable-automation'])
opts.add_experimental_option('useAutomationExtension', False)
driver = webdriver.Chrome(options=opts)
driver.execute_cdp_cmd('Page.addScriptToEvaluateOnNewDocument', {
    'source': 'Object.defineProperty(navigator, "webdriver", {get: () => undefined})'
})

all_results = []

try:
    for site in SITES:
        name = site['name']
        url = site['url']
        strategy = site['strategy']

        print(f'\n{"="*60}')
        print(f'{name} ({strategy})')
        print(f'URL: {url}')

        try:
            if strategy == 'sightmap':
                text = scrape_sightmap(driver, url)
            elif strategy == 'entrata_wait':
                text = scrape_entrata_wait(driver, url)
            elif strategy == 'realpage':
                text = scrape_realpage(driver, url)
            elif strategy == 'yardi':
                text = scrape_yardi(driver, url)
            else:
                text = scrape_page_text(driver, url)

            result = extract_pricing(text, name)
            result['address'] = site.get('address', '')
            result['source_url'] = url
            result['is_ours'] = site.get('is_ours', False)
            all_results.append(result)

            print(f'  1BR: {result["1br"]}')
            print(f'  2BR: {result["2br"]}')
            print(f'  3BR: {result["3br"]}')
            if result['4br'] != 'N/A':
                print(f'  4BR: {result["4br"]}')
            print(f'  Concessions: {result["concessions"]}')

        except Exception as e:
            print(f'  ERROR: {str(e)[:100]}')

        time.sleep(8)  # Be polite between sites

finally:
    driver.quit()

# Build table
print(f'\n{"="*60}')
print('FINAL TABLE')
print(f'{"="*60}')
print(f'| {"Property":<30} | {"1BR":<20} | {"2BR":<20} | {"3BR":<20} | {"Concessions":<40} | Source |')
print(f'|{"-"*32}|{"-"*22}|{"-"*22}|{"-"*22}|{"-"*42}|--------|')
for r in all_results:
    tag = ' (Our Property)' if r.get('is_ours') else ''
    print(f'| {r["name"]+tag:<30} | {r["1br"]:<20} | {r["2br"]:<20} | {r["3br"]:<20} | {r["concessions"][:40]:<40} | Official |')

print('\nDone.')
