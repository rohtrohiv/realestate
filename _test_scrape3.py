"""
Scrape competitor websites fully, then let Claude extract pricing.
Selenium gets ALL text from landing + floor plans pages.
Claude reads through and extracts structured data.
"""
import time, re, sys, io, json, os
sys.stdout = io.TextIOWrapper(sys.stdout.buffer, encoding='utf-8', errors='replace')

from selenium import webdriver
from selenium.webdriver.common.by import By
from selenium.webdriver.chrome.options import Options

# Setup
opts = Options()
opts.add_argument('--start-maximized')
opts.add_experimental_option('excludeSwitches', ['enable-automation'])
opts.add_experimental_option('useAutomationExtension', False)
driver = webdriver.Chrome(options=opts)
driver.execute_cdp_cmd('Page.addScriptToEvaluateOnNewDocument', {
    'source': 'Object.defineProperty(navigator, "webdriver", {get: () => undefined})'
})


def scrape_full_site(url, name):
    """Scrape landing page + find and scrape floor plans page."""
    print(f'\n=== {name} ===')
    all_text = []
    all_urls = []

    # Page 1: Landing page
    print(f'  Scraping: {url}')
    driver.get(url)
    time.sleep(6)
    text = driver.find_element(By.TAG_NAME, 'body').text
    all_text.append(f"--- PAGE: {url} ---\n{text}")
    all_urls.append(url)
    print(f'    Got {len(text)} chars')

    # Find floor plans / pricing links
    links = driver.execute_script("""
        var results = [];
        document.querySelectorAll('a').forEach(function(a) {
            var href = a.getAttribute('href') || '';
            var text = a.textContent.trim().toLowerCase();
            if (text.includes('floor') || text.includes('pricing') || text.includes('availability')
                || text.includes('plan') || text.includes('apartment') || text.includes('unit')
                || href.includes('floor') || href.includes('pricing') || href.includes('availab')) {
                var full = a.href;
                if (full && full.startsWith('http') && !results.includes(full)) {
                    results.push(full);
                }
            }
        });
        return results;
    """)

    # Also try common floor plan URL patterns
    base = url.rstrip('/')
    common_paths = ['/floor-plans/', '/floorplans/', '/floor-plans', '/apartments/',
                    '/availabilities/', '/pricing/', '/availability/']
    for path in common_paths:
        candidate = base + path
        if candidate not in links:
            links.append(candidate)

    print(f'    Found {len(links)} potential floor plan links')

    # Scrape up to 3 sub-pages
    scraped = set()
    for link in links[:5]:
        if link in scraped or link == url:
            continue
        scraped.add(link)
        try:
            print(f'  Scraping: {link}')
            driver.get(link)
            time.sleep(5)
            sub_text = driver.find_element(By.TAG_NAME, 'body').text
            if len(sub_text) > 100:  # Skip empty pages
                all_text.append(f"--- PAGE: {link} ---\n{sub_text}")
                all_urls.append(link)
                print(f'    Got {len(sub_text)} chars')
            else:
                print(f'    Empty/redirect - skipped')
        except Exception as e:
            print(f'    Error: {str(e)[:80]}')

    combined = '\n\n'.join(all_text)
    print(f'  Total scraped: {len(combined)} chars from {len(all_urls)} pages')
    return combined, all_urls


# Scrape competitors
competitors = [
    ('Birchway Hudson Oaks', 'https://www.birchwayhudsonoaks.com/'),
    ('Gates at Meadow Place', 'https://thegatesatmeadowplace.com/'),
    ('Lone Oak Apartments', 'https://www.rentloneoak.com/'),
    ('Preserve at Willow Park', 'https://preservewp.com/'),
]

all_scraped = {}
try:
    for name, url in competitors:
        text, urls = scrape_full_site(url, name)
        all_scraped[name] = {'text': text, 'urls': urls}
        time.sleep(2)
finally:
    driver.quit()

# Now send ALL scraped text to Claude for extraction
print('\n' + '='*60)
print('Sending to Claude for analysis...')
print('='*60)

import anthropic
api_key = os.getenv('ANTHROPIC_API_KEY', '')
if not api_key:
    # Try loading from .env
    env_path = os.path.join(os.path.dirname(__file__), '.env')
    if os.path.exists(env_path):
        for line in open(env_path):
            if line.startswith('ANTHROPIC_API_KEY='):
                api_key = line.split('=', 1)[1].strip()

client = anthropic.Anthropic(api_key=api_key)

# Build prompt with all scraped data
scraped_sections = []
for name, data in all_scraped.items():
    # Truncate to avoid token limits but keep pricing-relevant text
    text = data['text']
    if len(text) > 8000:
        text = text[:8000] + '\n... [truncated]'
    scraped_sections.append(f"### {name}\nURLs: {', '.join(data['urls'])}\n\n{text}")

all_scraped_text = '\n\n'.join(scraped_sections)

response = client.messages.create(
    model='claude-sonnet-4-20250514',
    max_tokens=4000,
    system=(
        "You are a data extraction expert. Extract apartment pricing from scraped website text. "
        "Only report data you can clearly identify in the text. Use N/A if not found."
    ),
    messages=[{
        'role': 'user',
        'content': (
            f"I scraped the following apartment community websites. "
            f"For EACH property, extract:\n"
            f"1. Property name\n"
            f"2. Total unit count\n"
            f"3. Year built\n"
            f"4. 1BR rent (range if multiple floor plans)\n"
            f"5. 2BR rent (range if multiple floor plans)\n"
            f"6. 3BR rent (range if multiple floor plans)\n"
            f"7. Concessions/specials\n"
            f"8. Which URL the pricing came from\n\n"
            f"IMPORTANT: Report 1BR, 2BR, 3BR SEPARATELY. Look for floor plan names "
            f"like A1, A2 (usually 1BR), B1, B2 (usually 2BR), C1 (usually 3BR). "
            f"Look for monthly rent amounts near these floor plan names.\n\n"
            f"SCRAPED DATA:\n\n{all_scraped_text}"
        ),
    }],
)

result = ''
for block in response.content:
    if hasattr(block, 'text'):
        result += block.text

print(result)
