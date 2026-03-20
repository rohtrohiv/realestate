import os
import re
import sys
import time
import django
from selenium import webdriver
from selenium.webdriver.common.by import By
from selenium.webdriver.chrome.options import Options
from selenium.webdriver.support.ui import WebDriverWait
from selenium.webdriver.support import expected_conditions as EC

# -- RealPage credentials (set REALPAGE_USER and REALPAGE_PASSWORD in .env) --
RP_USER = os.environ.get('REALPAGE_USER', 'revenuemanagement@olympusproperty.com')
RP_PASS = os.environ.get('REALPAGE_PASSWORD', '')
RP_LOGIN_URL = 'https://www.realpage.com/home/'
RP_AI_RM_REDIRECT = 'https://www.realpage.com/home/product-redirect.html?prod=53&persona=362742'

# -- Combined-property mapping (RealPage name -> list of DB names) --
COMBINED_PROPERTIES = {
    'Cedar Park and Canyon Falls Townhomes': ['Cedar Park'],
    'Olympus Encantada': ['Olympus Encantada - San Pedro', 'Olympus Encantada - Santa Monica'],
    'Olympus Alameda': ['Olympus Alameda - Phase l', 'Olympus Alameda - Phase ll'],
}

# Exposure combined mapping (DB may use different names for KPI table)
COMBINED_EXPOSURE = {
    'Cedar Park and Canyon Falls Townhomes': ['Cedar Park', 'Canyon Falls'],
    'Olympus Encantada': ['Olympus Encantada - San Pedro', 'Olympus Encantada - Santa Monica'],
    'Olympus Alameda': ['Olympus Alameda - Phase l', 'Olympus Alameda - Phase ll'],
}

DATE_PATTERN = re.compile(r'^\d{2}/\d{2}/\d{4}$')


def _login_and_navigate(driver, wait):
    """Login via Unified Platform and navigate to AI RM Property page."""
    driver.get(RP_LOGIN_URL)
    time.sleep(3)
    wait.until(EC.presence_of_element_located((By.ID, 'Username'))).send_keys(RP_USER)
    driver.find_element(By.XPATH, "//*[@id='submit_form']/fieldset/div[5]/button").click()
    time.sleep(3)
    wait.until(EC.presence_of_element_located((By.ID, 'Password'))).send_keys(RP_PASS)
    driver.find_element(By.XPATH, "//*[@id='password-form']/fieldset/section/div[2]/button").click()
    time.sleep(5)
    driver.get(RP_AI_RM_REDIRECT)
    time.sleep(15)


def _create_driver(headless=True):
    """Create a Chrome WebDriver."""
    opts = Options()
    if headless:
        opts.add_argument('--headless=new')
    opts.add_argument('--disable-gpu')
    opts.add_argument('--no-sandbox')
    opts.add_argument('--window-size=1920,1080')
    return webdriver.Chrome(options=opts)


def _parse_property_and_kpis(body_text):
    """Parse property name, occupancy %, leased % from body text."""
    lines = [l.strip() for l in body_text.split('\n')]
    name = None
    occ = None
    leased = None
    for i, line in enumerate(lines):
        if 'Post Date:' in line and i > 0:
            for j in range(max(0, i - 5), i):
                c = lines[j]
                if c and len(c) > 3 and c not in (
                    'Property', 'Asset Optimization', 'Dashboards', 'US',
                    'Asset Optimization / Dashboards / Property'
                ):
                    name = c
        if line == 'Occupancy' and i + 1 < len(lines) and '%' in lines[i + 1]:
            occ = float(lines[i + 1].replace('%', ''))
        if line == 'Leased' and i + 1 < len(lines) and '%' in lines[i + 1]:
            leased = float(lines[i + 1].replace('%', ''))
    return name, occ, leased


def _parse_weekly_table(body_text):
    """Parse the weekly projection table from body text.
    Returns (total_units, rows) where rows is a list of dicts:
    [{week_ending, occupied, pct_occupied, move_ins, move_outs, proj_occupied, proj_pct_occupied}]
    """
    lines = [l.strip() for l in body_text.split('\n')]
    total_units = None
    rows = []

    # Find Total Units
    for i, line in enumerate(lines):
        if 'Total Units:' in line:
            m = re.search(r'Total Units:\s*([\d,]+)', line)
            if m:
                total_units = int(m.group(1).replace(',', ''))
            else:
                # Might be on the next line
                if i + 1 < len(lines):
                    try:
                        total_units = int(lines[i + 1].replace(',', ''))
                    except ValueError:
                        pass

    # Find date rows and extract the 6 following numbers
    for i, line in enumerate(lines):
        if DATE_PATTERN.match(line):
            vals = []
            for j in range(1, 15):  # look ahead for numeric values
                if i + j >= len(lines):
                    break
                v = lines[i + j].replace(',', '').replace('%', '')
                try:
                    vals.append(float(v))
                except ValueError:
                    if DATE_PATTERN.match(lines[i + j]):
                        break
                    continue
                if len(vals) == 6:
                    break
            if len(vals) >= 6:
                rows.append({
                    'week_ending': line,
                    'occupied': int(vals[0]),
                    'pct_occupied': vals[1],
                    'move_ins': int(vals[2]),
                    'move_outs': int(vals[3]),
                    'proj_occupied': int(vals[4]),
                    'proj_pct_occupied': vals[5],
                })

    return total_units, rows


def scrape_occupancy_and_exposure(headless=True):
    """Log into RealPage AI Revenue Management and scrape occupancy + leased %
    for each property. Returns list of dicts:
    [{name, occupancy_pct, leased_pct, exposure_pct}, ...]
    """
    driver = _create_driver(headless)
    wait = WebDriverWait(driver, 30)
    results = []

    try:
        _login_and_navigate(driver, wait)

        # Scrape first property (already loaded)
        body = driver.find_element(By.TAG_NAME, 'body').text
        name, occ, leased = _parse_property_and_kpis(body)
        if name:
            exp = round(100 - leased, 1) if leased is not None else None
            results.append({'name': name, 'occupancy_pct': occ, 'leased_pct': leased, 'exposure_pct': exp})

        # Get property list from dropdown
        dropdown = driver.find_element(By.CSS_SELECTOR, 'span.dropdown-title')
        dropdown.click()
        time.sleep(2)
        items = driver.find_elements(By.CSS_SELECTOR, 'div.dropdown-menu.show div.dropdown-item')
        prop_names = []
        seen = {name}
        for item in items:
            t = item.text.strip()
            if t and t not in seen:
                seen.add(t)
                prop_names.append(t)
        driver.find_element(By.TAG_NAME, 'body').click()
        time.sleep(1)

        # Iterate through each property
        for prop in prop_names:
            try:
                dropdown = driver.find_element(By.CSS_SELECTOR, 'span.dropdown-title')
                dropdown.click()
                time.sleep(1)
                items = driver.find_elements(By.CSS_SELECTOR, 'div.dropdown-menu.show div.dropdown-item')
                clicked = False
                for item in items:
                    if item.text.strip() == prop:
                        item.click()
                        clicked = True
                        break
                if not clicked:
                    driver.find_element(By.TAG_NAME, 'body').click()
                    time.sleep(1)
                    continue
                time.sleep(5)
                body = driver.find_element(By.TAG_NAME, 'body').text
                pname, pocc, pleased = _parse_property_and_kpis(body)
                if pname:
                    pexp = round(100 - pleased, 1) if pleased is not None else None
                    results.append({'name': pname, 'occupancy_pct': pocc, 'leased_pct': pleased, 'exposure_pct': pexp})
            except Exception:
                pass

        return results
    finally:
        driver.quit()


# Alias for backward compatibility
scrape_occupancy = scrape_occupancy_and_exposure


def scrape_expirations(headless=True):
    """Log into RealPage AI RM and scrape the weekly projection table for each property.
    Returns list of dicts:
    [{name, total_units, weeks: [{week_ending, occupied, pct_occupied, move_ins, move_outs, proj_occupied, proj_pct_occupied}]}]
    """
    driver = _create_driver(headless)
    wait = WebDriverWait(driver, 30)
    results = []

    def _select_property(prop_name):
        dropdown = driver.find_element(By.CSS_SELECTOR, 'span.dropdown-title')
        dropdown.click()
        time.sleep(1)
        items = driver.find_elements(By.CSS_SELECTOR, 'div.dropdown-menu.show div.dropdown-item')
        for item in items:
            if item.text.strip() == prop_name:
                item.click()
                return True
        driver.find_element(By.TAG_NAME, 'body').click()
        time.sleep(1)
        return False

    def _scrape_current():
        body = driver.find_element(By.TAG_NAME, 'body').text
        name, _, _ = _parse_property_and_kpis(body)
        total_units, weeks = _parse_weekly_table(body)
        return name, total_units, weeks

    try:
        _login_and_navigate(driver, wait)

        # Scrape first property
        name, total_units, weeks = _scrape_current()
        if name and weeks:
            results.append({'name': name, 'total_units': total_units, 'weeks': weeks})

        # Get property list from dropdown
        dropdown = driver.find_element(By.CSS_SELECTOR, 'span.dropdown-title')
        dropdown.click()
        time.sleep(2)
        items = driver.find_elements(By.CSS_SELECTOR, 'div.dropdown-menu.show div.dropdown-item')
        prop_names = []
        seen = {name}
        for item in items:
            t = item.text.strip()
            if t and t not in seen:
                seen.add(t)
                prop_names.append(t)
        driver.find_element(By.TAG_NAME, 'body').click()
        time.sleep(1)

        # Iterate through each property
        for prop in prop_names:
            try:
                if not _select_property(prop):
                    continue
                time.sleep(5)
                pname, ptotal, pweeks = _scrape_current()
                if pname and pweeks:
                    results.append({'name': pname, 'total_units': ptotal, 'weeks': pweeks})
            except Exception:
                pass

        return results
    finally:
        driver.quit()


def _match_db_name(rp_name, db_map_lower):
    """Case-insensitive fuzzy match of RealPage name to DB name."""
    rp_lower = rp_name.lower()
    if rp_lower in db_map_lower:
        return db_map_lower[rp_lower]
    for db_low, entry in db_map_lower.items():
        if rp_lower in db_low or db_low in rp_lower:
            return entry
    return None


def compare_with_db():
    """Scrape RealPage and compare occupancy with DB. Returns comparison list."""
    if not django.conf.settings.configured:
        os.environ.setdefault('DJANGO_SETTINGS_MODULE', 'olympus_dashboard.settings')
        sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
        django.setup()

    from dashboard.models import OlympusLeaseTrendAnalysis
    from django.db.models import Max

    latest = OlympusLeaseTrendAnalysis.objects.aggregate(mx=Max('snapshotdate'))['mx']
    db_rows = OlympusLeaseTrendAnalysis.objects.filter(snapshotdate=latest).values(
        'property_name', 'total_units', 'occupied_units', 'percentage_occupacy'
    )
    db_map = {}
    for r in db_rows:
        name = (r['property_name'] or '').strip()
        db_map[name] = {
            'total_units': r['total_units'] or 0,
            'occupied': r['occupied_units'] or 0,
            'occupancy_pct': round(float(r['percentage_occupacy'] or 0), 1),
        }

    db_map_lower = {k.lower(): (k, v) for k, v in db_map.items()}
    rp_rows = scrape_occupancy_and_exposure(headless=True)

    comparison = []
    for rp in rp_rows:
        rp_name = rp['name']
        rp_pct = rp['occupancy_pct']
        if rp_pct is None:
            continue

        if rp_name in COMBINED_PROPERTIES:
            db_names = COMBINED_PROPERTIES[rp_name]
            db_total = sum(db_map.get(n, {}).get('total_units', 0) for n in db_names)
            db_occ = sum(db_map.get(n, {}).get('occupied', 0) for n in db_names)
            db_pct = round(db_occ / db_total * 100, 1) if db_total else 0
            label = rp_name + (' (combined)' if len(db_names) > 1 else '')
            comparison.append({
                'property': label, 'rp_pct': rp_pct,
                'db_units': db_total, 'db_occupied': db_occ, 'db_pct': db_pct,
                'units_match': True, 'pct_diff': round(abs(rp_pct - db_pct), 1),
            })
            continue

        match = _match_db_name(rp_name, db_map_lower)
        if match:
            db_name, db_data = match
            comparison.append({
                'property': rp_name, 'rp_pct': rp_pct,
                'db_units': db_data['total_units'], 'db_occupied': db_data['occupied'],
                'db_pct': db_data['occupancy_pct'], 'units_match': True,
                'pct_diff': round(abs(rp_pct - db_data['occupancy_pct']), 1),
            })
        else:
            comparison.append({
                'property': rp_name + ' (no DB match)', 'rp_pct': rp_pct,
                'db_units': 0, 'db_occupied': 0, 'db_pct': 0,
                'units_match': False, 'pct_diff': rp_pct,
            })

    comparison.sort(key=lambda x: x['property'])
    matched = [c for c in comparison if 'no DB match' not in c['property']]
    totals = {
        'property': 'TOTAL',
        'rp_pct': round(sum(c['rp_pct'] for c in matched) / len(matched), 1) if matched else 0,
        'db_units': sum(c['db_units'] for c in matched),
        'db_occupied': sum(c['db_occupied'] for c in matched),
        'db_pct': round(sum(c['db_pct'] for c in matched) / len(matched), 1) if matched else 0,
        'units_match': True,
        'pct_diff': round(abs(
            sum(c['rp_pct'] for c in matched) / len(matched) -
            sum(c['db_pct'] for c in matched) / len(matched)
        ), 1) if matched else 0,
        'rp_occupied': 0,
    }
    return comparison, totals, str(latest)


def compare_exposure_with_db():
    """Scrape RealPage exposure (100 - Leased%) and compare with DB exposure."""
    if not django.conf.settings.configured:
        os.environ.setdefault('DJANGO_SETTINGS_MODULE', 'olympus_dashboard.settings')
        sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
        django.setup()

    from dashboard.models import OlympusLeaseKpisTrendMonthly
    from django.db.models import Max

    latest_exp = OlympusLeaseKpisTrendMonthly.objects.filter(
        exposure__isnull=False, exposure__gt=0
    ).aggregate(mx=Max('enddateofmonth'))['mx']

    db_rows = OlympusLeaseKpisTrendMonthly.objects.filter(
        enddateofmonth=latest_exp, exposure__isnull=False
    ).values('property_name', 'exposure')

    db_map = {}
    for r in db_rows:
        name = r['property_name'].strip()
        db_map[name] = round(float(r['exposure']) * 100, 1)

    db_map_lower = {k.lower(): (k, v) for k, v in db_map.items()}
    rp_rows = scrape_occupancy_and_exposure(headless=True)

    comparison = []
    for rp in rp_rows:
        rp_name = rp['name']
        rp_exp = rp.get('exposure_pct')
        if rp_exp is None:
            continue

        if rp_name in COMBINED_EXPOSURE:
            db_names = COMBINED_EXPOSURE[rp_name]
            vals = [db_map.get(n) for n in db_names if db_map.get(n) is not None]
            db_exp = round(sum(vals) / len(vals), 1) if vals else 0
            label = rp_name + (' (combined)' if len(db_names) > 1 else '')
            comparison.append({
                'property': label, 'rp_exp': rp_exp, 'db_exp': db_exp,
                'pct_diff': round(abs(rp_exp - db_exp), 1),
            })
            continue

        match = _match_db_name(rp_name, db_map_lower)
        if match:
            _, db_exp = match
            comparison.append({
                'property': rp_name, 'rp_exp': rp_exp, 'db_exp': db_exp,
                'pct_diff': round(abs(rp_exp - db_exp), 1),
            })
        else:
            comparison.append({
                'property': rp_name + ' (no DB match)', 'rp_exp': rp_exp, 'db_exp': 0,
                'pct_diff': rp_exp,
            })

    comparison.sort(key=lambda x: x['property'])
    matched = [c for c in comparison if 'no DB match' not in c['property']]
    totals = {
        'property': 'TOTAL',
        'rp_exp': round(sum(c['rp_exp'] for c in matched) / len(matched), 1) if matched else 0,
        'db_exp': round(sum(c['db_exp'] for c in matched) / len(matched), 1) if matched else 0,
        'pct_diff': round(abs(
            sum(c['rp_exp'] for c in matched) / len(matched) -
            sum(c['db_exp'] for c in matched) / len(matched)
        ), 1) if matched else 0,
    }
    return comparison, totals, str(latest_exp)


def get_expirations_data():
    """Scrape weekly expiration/projection data from RealPage.
    Returns (properties_data, portfolio_totals).
    """
    rp_data = scrape_expirations(headless=True)

    if not rp_data:
        return [], {}

    # Build portfolio-level aggregation
    all_weeks = {}
    total_portfolio_units = 0
    for prop in rp_data:
        total_portfolio_units += (prop['total_units'] or 0)
        for w in prop['weeks']:
            dt = w['week_ending']
            if dt not in all_weeks:
                all_weeks[dt] = {
                    'week_ending': dt,
                    'occupied': 0, 'move_ins': 0, 'move_outs': 0,
                    'proj_occupied': 0,
                }
            all_weeks[dt]['occupied'] += w['occupied']
            all_weeks[dt]['move_ins'] += w['move_ins']
            all_weeks[dt]['move_outs'] += w['move_outs']
            all_weeks[dt]['proj_occupied'] += w['proj_occupied']

    portfolio_weeks = []
    for dt in sorted(all_weeks.keys()):
        w = all_weeks[dt]
        w['pct_occupied'] = round(w['occupied'] / total_portfolio_units * 100, 2) if total_portfolio_units else 0
        w['proj_pct_occupied'] = round(w['proj_occupied'] / total_portfolio_units * 100, 2) if total_portfolio_units else 0
        portfolio_weeks.append(w)

    portfolio_totals = {
        'total_units': total_portfolio_units,
        'total_properties': len(rp_data),
        'weeks': portfolio_weeks,
    }

    return rp_data, portfolio_totals


if __name__ == '__main__':
    import argparse
    parser = argparse.ArgumentParser(description='RealPage Occupancy/Exposure Scraper')
    parser.add_argument('--compare', action='store_true', help='Compare occupancy with DB')
    parser.add_argument('--exposure', action='store_true', help='Compare exposure with DB')
    parser.add_argument('--expirations', action='store_true', help='Scrape weekly expirations')
    parser.add_argument('--visible', action='store_true', help='Show browser window')
    args = parser.parse_args()

    if args.compare:
        rows, totals, snap_date = compare_with_db()
        print(f"\nDB Snapshot: {snap_date}")
        print(f"{'Property':<48} {'RP Occ%':>8} {'DB Occ%':>8} {'DB Units':>8} {'Diff':>6}")
        print('-' * 85)
        for r in rows:
            print(f"{r['property']:<48} {r['rp_pct']:>7.1f}% {r['db_pct']:>7.1f}% {r['db_units']:>8} {r['pct_diff']:>5.1f}%")
        print('-' * 85)
        t = totals
        print(f"{'AVG':<48} {t['rp_pct']:>7.1f}% {t['db_pct']:>7.1f}% {t['db_units']:>8} {t['pct_diff']:>5.1f}%")
    elif args.exposure:
        rows, totals, exp_date = compare_exposure_with_db()
        print(f"\nDB Exposure Month: {exp_date}")
        print(f"{'Property':<48} {'RP Exp%':>8} {'DB Exp%':>8} {'Diff':>6}")
        print('-' * 75)
        for r in rows:
            print(f"{r['property']:<48} {r['rp_exp']:>7.1f}% {r['db_exp']:>7.1f}% {r['pct_diff']:>5.1f}%")
        print('-' * 75)
        t = totals
        print(f"{'AVG':<48} {t['rp_exp']:>7.1f}% {t['db_exp']:>7.1f}% {t['pct_diff']:>5.1f}%")
    elif args.expirations:
        props, portfolio = get_expirations_data()
        print(f"\nPortfolio: {portfolio['total_properties']} properties, {portfolio['total_units']:,} total units")
        print(f"\n{'Week Ending':<14} {'# Occupied':>12} {'% Occupied':>12} {'Move-Ins':>10} {'Move-Outs':>11} {'Proj #Occ':>11} {'Proj %Occ':>11}")
        print('-' * 85)
        for w in portfolio['weeks']:
            print(f"{w['week_ending']:<14} {w['occupied']:>12,} {w['pct_occupied']:>11.2f}% {w['move_ins']:>10,} {w['move_outs']:>11,} {w['proj_occupied']:>11,} {w['proj_pct_occupied']:>10.2f}%")
    else:
        results = scrape_occupancy_and_exposure(headless=not args.visible)
        print(f"{'Property':<48} {'Occ%':>8} {'Leased%':>8} {'Exp%':>8}")
        print('-' * 76)
        for r in results:
            o = f"{r['occupancy_pct']:.1f}%" if r['occupancy_pct'] else '-'
            l = f"{r['leased_pct']:.1f}%" if r['leased_pct'] else '-'
            e = f"{r['exposure_pct']:.1f}%" if r['exposure_pct'] else '-'
            print(f"{r['name']:<48} {o:>8} {l:>8} {e:>8}")
