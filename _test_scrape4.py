"""
Scrape apartments.com INDIVIDUAL listing pages (not search results).
These have per-bedroom pricing. Then Claude extracts structured data.
"""
import time, re, sys, io, os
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

# Known apartments.com listing URLs for Hudson Oaks competitors
# (we got these from our earlier Perplexity research)
listings = [
    ('Olympus Hudson Oaks (Our Property)', 'https://www.apartments.com/olympus-hudson-oaks-hudson-oaks-tx/z4hrn2z/'),
    ('Birchway Hudson Oaks', 'https://www.apartments.com/birchway-hudson-oaks-weatherford-tx/rqcyvt2/'),
    ('Lone Oak Apartments', 'https://www.apartments.com/lone-oak-apartments-weatherford-tx/jn1fzd4/'),
    ('Gates at Meadow Place', 'https://www.apartments.com/gates-at-meadow-place-willow-park-tx/4yqd90r/'),
    ('Preserve at Willow Park 55+', 'https://www.apartments.com/preserve-at-willow-park-55-willow-park-tx/jpeyh25/'),
    ('Mustang Ridge Apartments', 'https://www.apartments.com/mustang-ridge-apartments-weatherford-tx/5jqt6vf/'),
]

all_scraped = {}

try:
    for name, url in listings:
        print(f'\n=== {name} ===')
        print(f'URL: {url}')
        try:
            driver.get(url)
            time.sleep(5)

            text = driver.find_element(By.TAG_NAME, 'body').text
            lines = text.split('\n')
            print(f'  Got {len(lines)} lines, {len(text)} chars')

            # Check if we got blocked
            if 'Access Denied' in text or len(lines) < 10:
                print(f'  BLOCKED or empty page')
                all_scraped[name] = {'text': 'BLOCKED', 'url': url}
                continue

            # Find the pricing section (before "Nearby" or "Similar" sections)
            pricing_text = []
            in_nearby = False
            for line in lines:
                ll = line.lower().strip()
                if any(kw in ll for kw in ['nearby pet', 'nearby apartment', 'similar rental',
                                            'explore similar', 'points of interest', 'location',
                                            'education', 'transportation']):
                    in_nearby = True
                if not in_nearby:
                    pricing_text.append(line)

            clean_text = '\n'.join(pricing_text)
            all_scraped[name] = {'text': clean_text, 'url': url, 'full_text_lines': len(lines)}
            print(f'  Pricing section: {len(clean_text)} chars (cut at nearby section)')

            # Quick preview of pricing lines
            for i, line in enumerate(pricing_text):
                l = line.strip()
                if re.search(r'\$[\d,]+', l) and len(l) < 200:
                    safe = l.encode('ascii', 'replace').decode('ascii')
                    print(f'    [{i}] {safe[:120]}')

        except Exception as e:
            print(f'  Error: {str(e)[:100]}')
            all_scraped[name] = {'text': f'ERROR: {e}', 'url': url}

        time.sleep(3)  # Be polite between requests

finally:
    driver.quit()

# Send to Claude for structured extraction
print('\n' + '='*60)
print('Sending to Claude for per-bedroom extraction...')
print('='*60)

import anthropic
api_key = ''
env_path = os.path.join(os.path.dirname(os.path.abspath(__file__)), '.env')
if os.path.exists(env_path):
    for line in open(env_path):
        if line.startswith('ANTHROPIC_API_KEY='):
            api_key = line.split('=', 1)[1].strip()

if not api_key:
    print('ERROR: No ANTHROPIC_API_KEY found')
    sys.exit(1)

client = anthropic.Anthropic(api_key=api_key)

# Build scraped data for Claude
sections = []
for name, data in all_scraped.items():
    text = data['text']
    if len(text) > 6000:
        text = text[:6000]
    sections.append(f"### {name}\nSource: {data['url']}\n\n{text}")

scraped_for_claude = '\n\n---\n\n'.join(sections)

response = client.messages.create(
    model='claude-sonnet-4-20250514',
    max_tokens=4000,
    system=(
        "You extract apartment pricing from scraped apartments.com pages. "
        "Each property has floor plan sections with bedroom counts and prices. "
        "Report ONLY data you find in the text. Never fabricate."
    ),
    messages=[{
        'role': 'user',
        'content': (
            f"Extract per-bedroom pricing from these scraped apartments.com listings.\n\n"
            f"For each property, give me a markdown table row:\n"
            f"| Property | Units | Year | Studio | 1BR | 2BR | 3BR | Concessions | Source |\n\n"
            f"RULES:\n"
            f"- 1BR, 2BR, 3BR must be SEPARATE columns with their own price ranges\n"
            f"- Floor plans A1/A2 are usually 1BR, B1/B2 are 2BR, C1 is 3BR\n"
            f"- Look for 'X Bed' or 'X Bedroom' headers followed by prices\n"
            f"- Concessions: look for 'weeks free', 'months free', 'special', 'move-in'\n"
            f"- Source = apartments.com for all\n"
            f"- Use N/A if data is not in the text\n\n"
            f"SCRAPED DATA:\n\n{scraped_for_claude}"
        ),
    }],
)

result = ''
for block in response.content:
    if hasattr(block, 'text'):
        result += block.text

print(result)
