"""
EliseAI Explorer — opens browser, waits for you to log in,
then crawls the navigation to find reporting/analytics pages.
"""
import time
import json
from selenium import webdriver
from selenium.webdriver.common.by import By
from selenium.webdriver.chrome.options import Options

opts = Options()
opts.add_argument('--window-size=1920,1080')
driver = webdriver.Chrome(options=opts)

print('Opening EliseAI...')
driver.get('https://app.meetelise.com/home')
time.sleep(5)

# Wait for login — poll until URL changes from login page
print('Waiting for you to log in (watching for URL change)...')
for i in range(120):  # wait up to 2 minutes
    url = driver.current_url
    if 'login.meetelise.com' not in url and 'meetelise.com' in url:
        print(f'Logged in! URL: {url}')
        break
    time.sleep(2)
else:
    print('Timed out waiting for login')
    driver.quit()
    exit()

time.sleep(5)
print(f'Home page title: {driver.title}')
print(f'Home page URL: {driver.current_url}')

# Find all navigation links and clickable elements in sidebar
print('\n=== Exploring Navigation ===')
try:
    # Get all anchor tags
    links = driver.find_elements(By.TAG_NAME, 'a')
    print(f'Found {len(links)} links on page')
    seen_hrefs = set()
    for link in links:
        href = link.get_attribute('href') or ''
        text = link.text.strip()
        if href and 'meetelise.com' in href and href not in seen_hrefs:
            seen_hrefs.add(href)
            print(f'  Link: {text[:50]:50s} -> {href}')
except Exception as e:
    print(f'Error getting links: {e}')

# Get all sidebar/nav items
print('\n=== Sidebar Items ===')
try:
    # Look for nav, sidebar, menu elements
    for selector in ['nav a', '[role="navigation"] a', 'aside a', '.sidebar a',
                     '[class*="sidebar"] a', '[class*="nav"] a', '[class*="menu"] a',
                     'svg', '[data-testid]', 'button']:
        elements = driver.find_elements(By.CSS_SELECTOR, selector)
        if elements:
            print(f'\nSelector: {selector} ({len(elements)} elements)')
            for el in elements[:20]:
                text = el.text.strip() or el.get_attribute('aria-label') or el.get_attribute('title') or ''
                href = el.get_attribute('href') or ''
                tag = el.tag_name
                cls = (el.get_attribute('class') or '')[:60]
                if text or href:
                    print(f'  [{tag}] {text[:40]:40s} href={href[:60]}  class={cls}')
except Exception as e:
    print(f'Error: {e}')

# Try clicking each sidebar icon to discover pages
print('\n=== Exploring Sidebar Icons ===')
try:
    # The sidebar appears to have icon-only navigation
    sidebar_links = driver.find_elements(By.CSS_SELECTOR, 'a[href*="/"]')
    nav_urls = set()
    for link in sidebar_links:
        href = link.get_attribute('href') or ''
        if 'meetelise.com' in href and '/home' not in href:
            nav_urls.add(href)

    print(f'Found {len(nav_urls)} navigation URLs to explore')
    for url in sorted(nav_urls):
        print(f'\n--- Navigating to: {url} ---')
        try:
            driver.get(url)
            time.sleep(3)
            title = driver.title
            # Look for table data, metrics, numbers
            page_text = driver.find_element(By.TAG_NAME, 'body').text[:500]
            print(f'  Title: {title}')
            print(f'  Preview: {page_text[:200]}')

            # Check for export buttons
            exports = driver.find_elements(By.XPATH, "//*[contains(text(), 'Export') or contains(text(), 'Download') or contains(text(), 'CSV') or contains(text(), 'Report')]")
            if exports:
                print(f'  EXPORT OPTIONS FOUND:')
                for ex in exports:
                    print(f'    {ex.tag_name}: {ex.text[:60]}')
        except Exception as e:
            print(f'  Error: {e}')
except Exception as e:
    print(f'Error exploring: {e}')

# Also check for any analytics/reports specific URLs
print('\n=== Trying Common Report URLs ===')
for path in ['/analytics', '/reports', '/dashboard', '/insights', '/performance',
             '/activity', '/leasing', '/metrics', '/stats']:
    url = f'https://app.meetelise.com{path}'
    try:
        driver.get(url)
        time.sleep(2)
        if '404' not in driver.title.lower() and 'not found' not in driver.page_source.lower()[:500]:
            print(f'  FOUND: {url} -> {driver.title}')
            body = driver.find_element(By.TAG_NAME, 'body').text[:300]
            print(f'    Content: {body[:200]}')
    except:
        pass

print('\n=== Done exploring. Browser left open for you. ===')
print('Close it manually when done.')

# Keep browser open
while True:
    time.sleep(60)
