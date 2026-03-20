"""Quick test: scrape our property + competitors from their actual websites."""
import time, re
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


def scrape_page(url, label):
    """Scrape a page and extract per-bedroom pricing."""
    print(f'\n=== {label} ===')
    print(f'URL: {url}')
    driver.get(url)
    time.sleep(5)

    text = driver.find_element(By.TAG_NAME, 'body').text
    lines = text.split('\n')

    # Get name from h1
    name = ''
    try:
        name = driver.find_element(By.CSS_SELECTOR, 'h1').text.strip()
    except:
        pass
    print(f'Name: {name}')

    # Extract pricing by bedroom
    prices = {'studio': [], '1br': [], '2br': [], '3br': []}
    current_bed = None
    in_nearby = False

    for i, line in enumerate(lines):
        l = line.strip()
        ll = l.lower()

        # Stop at nearby/similar sections
        if any(kw in ll for kw in ['nearby', 'similar rental', 'explore similar',
                                    'you may also like', 'pet friendly apartments']):
            in_nearby = True
        if in_nearby:
            continue

        # Detect bed types
        if re.match(r'^studio', ll):
            current_bed = 'studio'
        elif re.match(r'^1\s*(bed|br)', ll):
            current_bed = '1br'
        elif re.match(r'^2\s*(bed|br)', ll):
            current_bed = '2br'
        elif re.match(r'^3\s*(bed|br)', ll):
            current_bed = '3br'

        # Get dollar amounts
        dollar_matches = re.findall(r'\$[\d,]+', l)
        if dollar_matches and current_bed:
            for d in dollar_matches:
                val = float(d.replace('$', '').replace(',', ''))
                if 500 <= val <= 10000:
                    prices[current_bed].append(val)
            current_bed = None  # Reset after finding price

    # Also look for concessions/specials
    concessions = []
    for line in lines:
        if in_nearby:
            break
        ll = line.lower()
        for pat in [r'(\d+\s*weeks?\s*free)', r'(\d+\s*months?\s*free)',
                    r'(\$[\d,]+\s*off)', r'(look\s*(?:and|&)\s*lease[^.]{0,40})']:
            matches = re.findall(pat, line, re.IGNORECASE)
            concessions.extend(matches)

    # Print results
    for bt in ['studio', '1br', '2br', '3br']:
        vals = sorted(set(prices[bt]))
        if vals:
            if len(vals) == 1:
                print(f'  {bt}: ${vals[0]:,.0f}')
            else:
                print(f'  {bt}: ${vals[0]:,.0f} - ${vals[-1]:,.0f}')
        else:
            print(f'  {bt}: N/A')

    if concessions:
        print(f'  Concessions: {"; ".join(set(concessions))}')
    else:
        print(f'  Concessions: None found')

    return prices


try:
    # Our property - olympusproperty.com
    scrape_page(
        'https://www.olympusproperty.com/apartments/tx/hudson-oaks/olympus-hudson-oaks/floor-plans/',
        'OUR PROPERTY: Olympus Hudson Oaks (olympusproperty.com)'
    )

    # Our property - apartments.com (backup)
    scrape_page(
        'https://www.apartments.com/olympus-hudson-oaks-hudson-oaks-tx/z4hrn2z/',
        'OUR PROPERTY: Olympus Hudson Oaks (apartments.com)'
    )

    # Competitors
    scrape_page(
        'https://www.birchwayhudsonoaks.com/',
        'COMPETITOR: Birchway Hudson Oaks (official site)'
    )

    scrape_page(
        'https://www.apartments.com/birchway-hudson-oaks-weatherford-tx/rqcyvt2/',
        'COMPETITOR: Birchway Hudson Oaks (apartments.com)'
    )

    scrape_page(
        'https://www.apartments.com/lone-oak-apartments-weatherford-tx/jn1fzd4/',
        'COMPETITOR: Lone Oak (apartments.com)'
    )

    scrape_page(
        'https://www.apartments.com/mustang-ridge-apartments-weatherford-tx/5jqt6vf/',
        'COMPETITOR: Mustang Ridge (apartments.com)'
    )

finally:
    driver.quit()
    print('\nDone.')
