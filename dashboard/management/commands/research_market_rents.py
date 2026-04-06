"""
Weekly market-rent competitor research via Claude AI + web search.

Usage:
    # Research a single property (for testing)
    python manage.py research_market_rents --property 324

    # Research all non-LivCor properties
    python manage.py research_market_rents --all

    # Dry-run: show what would be researched without calling AI
    python manage.py research_market_rents --all --dry-run

Designed to run weekly: Sunday 2:00 AM Central Time.
"""
import json
import re
from datetime import datetime, timedelta

from django.conf import settings
from django.core.management.base import BaseCommand
from django.db.models import Max
from django.utils import timezone

from dashboard.models import MarketRentResearch, OlympusLeaseTrendAnalysis


def _next_sunday_2am_ct():
    """Return the next Sunday 2:00 AM Central as a timezone-aware datetime."""
    import zoneinfo
    ct = zoneinfo.ZoneInfo('America/Chicago')
    now = datetime.now(ct)
    days_ahead = 6 - now.weekday()  # Sunday = 6
    if days_ahead <= 0:
        days_ahead += 7
    nxt = now.replace(hour=2, minute=0, second=0, microsecond=0) + timedelta(days=days_ahead)
    return nxt


def _fix_markdown_tables(text):
    """Repair markdown tables where lines got split incorrectly."""
    # Claude web search responses often split table rows across many lines
    # with citation markers. Aggressively rejoin: a row starts with '| ' and
    # ends with ' |' — collect everything between into one line.
    lines = text.split('\n')
    fixed = []
    buf = None
    for line in lines:
        s = line.strip()
        if buf is not None:
            # We're accumulating a split table row
            buf += ' ' + s
            # A row is complete when the accumulated buffer has 8+ pipes
            # (header + separator rows have 9 pipes each) AND ends with |
            pipe_count = buf.count('|')
            if pipe_count >= 9 and buf.rstrip().endswith('|'):
                # Row complete — clean up extra whitespace around pipes
                buf = re.sub(r'\s*\|\s*', ' | ', buf).strip()
                if not buf.startswith('|'):
                    buf = '| ' + buf
                fixed.append(buf)
                buf = None
        elif s.startswith('|') and s.endswith('|') and s.count('|') >= 9:
            # Complete single-line table row (header, separator, or properly formatted data)
            fixed.append(line)
        elif s.startswith('|'):
            # Start of a split table row
            buf = s
        else:
            fixed.append(line)
    if buf:
        fixed.append(buf)
    # Also strip the "thinking out loud" lines Claude prepends
    cleaned = []
    skip_preamble = True
    for line in fixed:
        if skip_preamble:
            if line.strip().startswith('#') or line.strip().startswith('|'):
                skip_preamble = False
                cleaned.append(line)
            # skip preamble lines like "I'll research..." / "Let me search..."
        else:
            cleaned.append(line)
    return '\n'.join(cleaned)


def _extract_sources(response_content):
    """
    Extract source URLs from Claude web search tool_result blocks.
    Returns a list of {'url': ..., 'title': ..., 'domain': ...}.
    """
    sources = []
    seen_urls = set()
    for block in response_content:
        # web_search_tool_result blocks contain search results with URLs
        if getattr(block, 'type', '') == 'web_search_tool_result':
            for item in getattr(block, 'content', []):
                if getattr(item, 'type', '') == 'web_search_result':
                    url = getattr(item, 'url', '')
                    title = getattr(item, 'title', '')
                    if url and url not in seen_urls:
                        seen_urls.add(url)
                        domain = re.sub(r'^https?://(www\.)?', '', url).split('/')[0]
                        sources.append({
                            'url': url,
                            'title': title,
                            'domain': domain,
                        })
    return sources


def _extract_competitors_structured(markdown_text, sources):
    """
    Parse the AI markdown to extract structured competitor data.
    Matches table rows (with Source column) and "Why These Competitors" rationale.
    Returns a list of dicts per competitor.
    """
    competitors = []
    rationale = {}  # name -> reason text
    addresses = {}  # name -> address string

    # Parse "Why These Competitors" section for rationale
    in_why = False
    in_addr = False
    for line in markdown_text.split('\n'):
        stripped = line.strip()
        if '### Why These Competitor' in stripped:
            in_why = True
            in_addr = False
            continue
        if '### Competitor Address' in stripped:
            in_addr = True
            in_why = False
            continue
        if stripped.startswith('###') or stripped.startswith('## '):
            in_why = False
            in_addr = False
            continue
        if in_why:
            match = re.match(r'^[-*]\s+\*\*(.+?)\*\*:\s*(.+)$', stripped)
            if match:
                rationale[match.group(1).strip()] = match.group(2).strip()
        if in_addr:
            match = re.match(r'^[-*]\s+\*\*(.+?)\*\*:\s*(.+)$', stripped)
            if match:
                addresses[match.group(1).strip()] = match.group(2).strip()

    # Parse table rows
    for line in markdown_text.split('\n'):
        if line.strip().startswith('|') and '---' not in line:
            cells = [c.strip() for c in line.split('|')]
            cells = [c for c in cells if c]
            if len(cells) >= 2 and cells[0].lower() not in ('competitor', 'property', 'name', 'community'):
                comp_name = cells[0]
                source_domain = cells[8].strip() if len(cells) > 8 else ''
                comp = {
                    'name': comp_name,
                    'units': cells[1] if len(cells) > 1 else '',
                    'year_built': cells[2] if len(cells) > 2 else '',
                    'studio': cells[3] if len(cells) > 3 else '',
                    'one_br': cells[4] if len(cells) > 4 else '',
                    'two_br': cells[5] if len(cells) > 5 else '',
                    'three_br': cells[6] if len(cells) > 6 else '',
                    'concessions': cells[7] if len(cells) > 7 else '',
                    'source': source_domain,
                    'rationale': rationale.get(comp_name, ''),
                    'address': addresses.get(comp_name, ''),
                }
                # Find the source URL for this domain
                if source_domain:
                    domain_lower = source_domain.lower().replace(' ', '')
                    for src in sources:
                        if domain_lower in src.get('domain', '').lower():
                            comp['source_url'] = src['url']
                            break
                competitors.append(comp)
    return competitors


def research_single_property(property_number, snap_date, dry_run=False, stdout=None):
    """
    Run AI market research for a single property.
    Returns the MarketRentResearch instance or None on error.
    """
    import anthropic as _anthropic

    api_key = getattr(settings, 'ANTHROPIC_API_KEY', '')
    if not api_key:
        if stdout:
            stdout.write(f"  ERROR: ANTHROPIC_API_KEY not configured.\n")
        return None

    # Get snapshot data
    snap = (
        OlympusLeaseTrendAnalysis.objects
        .filter(snapshotdate=snap_date, property_number=property_number)
        .values('property_name', 'total_units', 'occupied_units',
                'percentage_occupacy', 'effective_rent', 'market_rent')
    )
    if not snap.exists():
        if stdout:
            stdout.write(f"  SKIP: Property #{property_number} not in snapshot {snap_date}\n")
        return None
    snap = snap[0]

    prop_name = snap['property_name']
    units = snap.get('total_units') or 0
    occ = round(float(snap.get('percentage_occupacy') or 0), 1)
    eff_rent = round(float(snap.get('effective_rent') or 0), 0)
    mkt_rent = round(float(snap.get('market_rent') or 0), 0)

    # Get city/state/address from web_ai.vw_property_source_of_truth
    from django.db import connection
    city, state, address = '', '', ''
    with connection.cursor() as cur:
        cur.execute(
            "SELECT city, state, street_address FROM web_ai.vw_property_source_of_truth "
            "WHERE property_code = %s AND is_current_flag = 'Y' LIMIT 1",
            [property_number],
        )
        row = cur.fetchone()
        if row:
            city = (row[0] or '').strip()
            state = (row[1] or '').strip()
            address = (row[2] or '').strip()

    if stdout:
        stdout.write(f"  Property: {prop_name} (#{property_number})\n")
        stdout.write(f"  Location: {city}, {state} | {units} units | {occ}% occ | Eff ${eff_rent:,.0f}\n")

    if dry_run:
        if stdout:
            stdout.write(f"  DRY-RUN: would research competitors for {city}, {state}\n")
        return None

    # Build prompt
    # Build list of our property names to exclude from competitor results
    from dashboard.models import OlympusLeaseTrendAnalysis as _OLTA
    our_names = list(
        _OLTA.objects
        .values_list('property_name', flat=True).distinct()
    )
    our_names_str = ', '.join(sorted(set(n for n in our_names if n)))

    system_prompt = (
        "You are a market research analyst for Olympus Property. "
        "Research competing apartments near the given property using web search. "
        "Find 3-6 competing apartment communities within a 5-mile radius.\n\n"
        "IMPORTANT EXCLUSIONS: Do NOT include any of OUR properties as competitors. "
        "We own all of the following — they are NOT competitors:\n"
        f"{our_names_str}\n"
        "Also skip any property with 'Olympus' or 'LivCor' in the name. "
        "Only include communities owned by OTHER companies.\n\n"
        "RESEARCH METHOD:\n"
        "1. FIRST search for the competitor's own official website and check it for complete "
        "unit mix, pricing, and floor plans. The property's own site has the most accurate data.\n"
        "2. THEN supplement with listing sites (apartments.com, apartmentlist.com, etc.) for "
        "anything the official site doesn't show (concessions, unit count, year built).\n"
        "3. For each bedroom type, report the rent ONLY if the property actually offers that type. "
        "If a property has 2BR and 3BR units, those columns must have data, not N/A.\n\n"
        "For each competitor find: name, total unit count (just a number, NOT square footage), year built, "
        "rent by bedroom (Studio, 1BR, 2BR, 3BR), and any current concessions or specials.\n\n"
        "DATA RULES:\n"
        "- Units column: ONLY a whole number (e.g. 250). Use N/A if unknown. NEVER include square footage.\n"
        "- Year column: ONLY a 4-digit year (e.g. 2022). Use N/A if unknown.\n"
        "- Rent columns: Dollar amounts only (e.g. $1,200 or $1,200-$1,400). Use N/A ONLY if the property "
        "does not offer that bedroom type. If they DO offer it but you can't find the price, search harder.\n"
        "- ACCURACY: Only report a rent price if you SAW it on an actual webpage during your search. "
        "NEVER fabricate, estimate, or infer rent prices. If you search a competitor's official website "
        "AND at least 2 listing sites (apartments.com, rent.com, zillow.com, apartmentlist.com, "
        "trulia.com, rentcafe.com, apartmentfinder.com, apartmentguide.com, har.com, homes.com) "
        "and STILL cannot find a specific rent price, mark it as N/A.\n"
        "- WARNING: Listing sites like rentcafe.com and apartments.com show 'Similar Apartments' or "
        "'Nearby Apartments' sections at the bottom of the page. DO NOT use prices from those sections — "
        "they are for DIFFERENT properties. Only use prices from the MAIN listing at the top of the page. "
        "If the main listing says 'Call for Pricing' or 'Contact for Rent', that means N/A.\n"
        "- PRIORITY: Always get pricing from the competitor's OFFICIAL WEBSITE first. "
        "Then cross-check with apartments.com. If the official site and apartments.com show different prices, "
        "use the official site price and note the discrepancy.\n"
        "- The Source column should show the official website domain first. If you had to fall back to "
        "a listing site, show that domain instead. Format: 'officialsite.com' or 'apartments.com' if "
        "official site had no pricing.\n"
        "- CONFIDENCE: If a data point came from only one source and you're not 100% confident, "
        "add a ~ before the value (e.g. ~$1,200). This tells our team to verify it.\n\n"
        "IMPORTANT: After the table, include a section:\n"
        "### Competitor Addresses\n"
        "- **Competitor Name**: full street address, city, state ZIP\n"
        "Include the actual street address for each competitor so we can map them.\n\n"
        "FORMATTING RULES:\n"
        "1. Start with: ### {property_name} — {city}, {state}\n"
        "2. Then a markdown table of competitors with a Source column:\n"
        "| Competitor | Units | Year | Studio | 1BR | 2BR | 3BR | Concessions | Source |\n"
        "|---|---|---|---|---|---|---|---|---|\n"
        "| Example Place | 250 | 2021 | N/A | $1,100 | $1,400 | $1,700 | 1 month free | apartments.com |\n"
        "3. After the table, add 2-3 lines of factual market commentary. "
        "Do NOT use subjective phrases like 'brand new', 'luxury', 'premium'. "
        "State facts only: year built, distance, rent ranges, concession trends. "
        "Remember the current year is 2026 — a property built in 2022 is 4 years old, not new.\n"
        "4. Then add: ### Why These Competitors\n"
        "   For each competitor, one bullet explaining why it's a good comparison:\n"
        "   - **Example Place**: Similar vintage (2021), comparable unit count, within 2 miles\n"
        "5. Then add: ### Source Links\n"
        "   For EACH competitor, list ALL the actual page URLs you used to get data:\n"
        "   - **Example Place**:\n"
        "     - https://www.exampleplace.com/floorplans (official site)\n"
        "     - https://www.apartments.com/example-place/12345 (listing)\n"
        "   Include the full URL, not just the domain. Include the competitor's official website if found.\n"
        "6. End with: ### Market Takeaways\n"
        "   - 2-3 bullet points summarizing competitive position.\n\n"
        "CRITICAL TABLE FORMAT: Each row MUST be ONE line with pipes. "
        "NEVER split a table row across multiple lines. Use N/A if data unavailable.\n"
        "The Source column in the table should contain the primary domain name (e.g. apartments.com). "
        "The full URLs go in the Source Links section."
    )

    user_prompt = (
        f"Research competing apartment rents near our property:\n\n"
        f"**{prop_name}** ({city}, {state})\n"
        f"- Address: {address}\n"
        f"- {units} units, {occ}% occupied\n"
        f"- Effective Rent: ${eff_rent:,.0f}/mo, Market Rent: ${mkt_rent:,.0f}/mo\n\n"
        f"STEP 1: Search our property's official website (olympusproperty.com) to find:\n"
        f"- Year built\n"
        f"- Our current rent prices by bedroom type (Studio, 1BR, 2BR, 3BR)\n"
        f"- Any concessions or specials we are currently offering\n"
        f"Include this info in a row at the TOP of the table labeled '**{prop_name} (Our Property)**' "
        f"with Source = olympusproperty.com.\n\n"
        f"STEP 2: For each competitor:\n"
        f"  a) FIRST go to the competitor's official website and get their pricing from their floor plans page\n"
        f"  b) THEN check apartments.com for the same competitor and compare prices\n"
        f"  c) Use the official website price as the primary source. Only use apartments.com if the "
        f"official site doesn't list pricing.\n"
        f"Search for 3-6 competing apartment communities near {address}, {city}, {state}. "
        f"Include the URL source for each competitor's data."
    )

    # ── Choose research engine: Perplexity (preferred) or Claude (fallback) ──
    perplexity_key = getattr(settings, 'PERPLEXITY_API_KEY', '')
    if perplexity_key:
        return _research_with_perplexity(
            perplexity_key, api_key, property_number, prop_name, city, state, address,
            units, occ, eff_rent, mkt_rent, our_names_str, stdout,
        )
    else:
        if stdout:
            stdout.write(f"  No PERPLEXITY_API_KEY — using Claude web search (less accurate)\n")
        return _research_with_claude(
            api_key, property_number, prop_name, city, state, address,
            units, occ, eff_rent, mkt_rent, system_prompt, user_prompt, stdout,
        )


def _research_with_perplexity(pplx_key, anthropic_key, property_number, prop_name,
                               city, state, address, units, occ, eff_rent, mkt_rent,
                               our_names_str, stdout=None):
    """
    Hybrid research:
    1. Perplexity finds competitor names + apartments.com URLs
    2. Claude Opus visits each URL individually for per-bedroom pricing
    3. Claude Sonnet formats the final report
    """
    import time as _time
    import requests
    import anthropic as _anthropic

    if stdout:
        stdout.write(f"  Step 1: Perplexity finds competitors...\n")

    # ── Step 1: Perplexity finds competitor names + URLs ──
    try:
        resp = requests.post(
            'https://api.perplexity.ai/chat/completions',
            headers={'Authorization': f'Bearer {pplx_key}', 'Content-Type': 'application/json'},
            json={
                'model': 'sonar-pro',
                'messages': [
                    {'role': 'system', 'content': 'You are a real estate research assistant. Return factual data only.'},
                    {'role': 'user', 'content': (
                        f"List 4-6 apartment communities near {address}, {city}, {state} "
                        f"that compete with {prop_name}. For each, provide:\n"
                        f"- Property name\n"
                        f"- apartments.com listing URL\n"
                        f"- Street address\n\n"
                        f"Exclude any property with 'Olympus' or 'LivCor' in the name."
                    )},
                ],
                'temperature': 0.1,
            },
            timeout=120,
        )
        resp.raise_for_status()
        pplx_data = resp.json()
        pplx_text = pplx_data['choices'][0]['message']['content']
        pplx_citations = pplx_data.get('citations', [])

        if stdout:
            stdout.write(f"    Perplexity: {len(pplx_text)} chars, {len(pplx_citations)} citations\n")

    except Exception as e:
        if stdout:
            stdout.write(f"    Perplexity error: {e}\n")
        return None

    # Extract competitor names from Perplexity response
    comp_names = []
    comp_names.extend(re.findall(r'\*\*([A-Z][A-Za-z\s\'\-&\.]+?)\*\*', pplx_text))
    comp_names.extend(re.findall(r'(?:^|\n)\s*(?:\d+[.)]\s*|[-•]\s*)([A-Z][A-Za-z\s\'\-&\.]{4,40}?)(?:\s*[-–:,]|\s*\()', pplx_text))
    comp_names = [n.strip().rstrip(':- .') for n in comp_names if len(n.strip()) > 4]
    comp_names = [n for n in comp_names if 'olympus' not in n.lower() and 'livcor' not in n.lower()]
    seen = set()
    unique_names = []
    for n in comp_names:
        nl = n.lower()
        if nl not in seen:
            seen.add(nl)
            unique_names.append(n)
    comp_names = unique_names[:6]

    # Extract apartments.com URLs from Perplexity text
    apt_urls = re.findall(r'https?://www\.apartments\.com/[a-z0-9\-]+/[a-z0-9]+/?', pplx_text)
    # Also check citations
    for cite in pplx_citations:
        if 'apartments.com/' in cite and cite not in apt_urls:
            apt_urls.append(cite)

    if stdout:
        stdout.write(f"    Found {len(comp_names)} competitors: {', '.join(comp_names)}\n")
        stdout.write(f"    Found {len(apt_urls)} apartments.com URLs\n")

    # ── Step 2: Claude Opus visits each competitor's page for per-bedroom pricing ──
    if stdout:
        stdout.write(f"  Step 2: Claude Opus reads each competitor page...\n")

    client = _anthropic.Anthropic(api_key=anthropic_key)
    comp_data = []

    # First: our property
    if stdout:
        stdout.write(f"    Researching: {prop_name} (our property)...\n")
    try:
        our_resp = client.messages.create(
            model='claude-opus-4-20250514',
            max_tokens=3000,
            system='Extract apartment pricing from websites. Report ONLY data you find. Never fabricate.',
            tools=[{'type': 'web_search_20250305', 'name': 'web_search', 'max_uses': 5}],
            messages=[{'role': 'user', 'content': (
                f"Go to the official website for {prop_name} in {city}, {state}. "
                f"The website is olympusproperty.com.\n\n"
                f"Find the floor plans or pricing page for this property.\n"
                f"1. List each 1 BEDROOM floor plan with name, sq ft, and monthly price\n"
                f"2. List each 2 BEDROOM floor plan with name, sq ft, and monthly price\n"
                f"3. List each 3 BEDROOM floor plan with name, sq ft, and monthly price\n"
                f"4. Note any specials or concessions\n"
                f"5. Report year built if shown\n"
                f"6. Report the exact URL of the floor plans page"
            )}],
        )
        our_text = '\n'.join(b.text for b in our_resp.content if hasattr(b, 'text'))
        comp_data.append(f"=== OUR PROPERTY: {prop_name} ===\n{our_text}")
        if stdout:
            stdout.write(f"      Done ({len(our_text)} chars)\n")
    except Exception as e:
        if stdout:
            stdout.write(f"      Error: {e}\n")
    _time.sleep(2)

    # Then: each competitor
    for comp_name in comp_names:
        if stdout:
            stdout.write(f"    Researching: {comp_name}...\n")
        try:
            # Find apartments.com URL for this competitor
            comp_slug = comp_name.lower().replace(' ', '-').replace("'", '')
            matching_url = None
            for u in apt_urls:
                if comp_slug[:10] in u.lower():
                    matching_url = u
                    break

            prompt = (
                f"Find the official website for {comp_name} apartments in {city}, {state}. "
                f"NOT apartments.com — their OWN website.\n\n"
                f"Once you find it:\n"
                f"1. Go to their Pricing, Availability, or Floor Plans page\n"
                f"2. Look at the 1 BEDROOM floor plans — list each plan name, sq ft, and monthly price\n"
                f"3. Look at the 2 BEDROOM floor plans — list each plan name, sq ft, and monthly price\n"
                f"4. Look at the 3 BEDROOM floor plans — list each plan name, sq ft, and monthly price\n"
                f"5. Note any specials, concessions, or move-in deals shown on the page\n\n"
                f"IMPORTANT PRICING RULE: Always report the 'Total Monthly Leasing Price' or "
                f"'Total Monthly Price' — NOT the base rent. The total price includes base rent plus "
                f"all mandatory monthly fees. If the page shows both, use the TOTAL price.\n\n"
                f"Also report:\n"
                f"- Street address\n"
                f"- Total units (if shown)\n"
                f"- Year built (if shown)\n"
                f"- The exact URL of the floor plans/pricing page you found\n\n"
                f"Report prices from their official website first. If their site says "
                f"'Call for Pricing' or doesn't show prices, then search apartments.com "
                f"for '{comp_name} {city} {state}' and get the per-bedroom pricing from there instead. "
                f"Note which source the price came from (official site vs apartments.com)."
            )

            comp_resp = client.messages.create(
                model='claude-opus-4-20250514',
                max_tokens=3000,
                system='You are researching apartment pricing. Go to the property official website, find the floor plans page, and report every floor plan with bedroom count, sq ft, and monthly price. Only report data from the official website. Never use listing sites.',
                tools=[{'type': 'web_search_20250305', 'name': 'web_search', 'max_uses': 5}],
                messages=[{'role': 'user', 'content': prompt}],
            )
            comp_text = '\n'.join(b.text for b in comp_resp.content if hasattr(b, 'text'))
            comp_data.append(f"=== COMPETITOR: {comp_name} ===\n{comp_text}")
            if stdout:
                stdout.write(f"      Done ({len(comp_text)} chars)\n")
        except _anthropic.RateLimitError:
            if stdout:
                stdout.write(f"      Rate limited, waiting 65s...\n")
            _time.sleep(65)
            # Retry once
            try:
                comp_resp = client.messages.create(
                    model='claude-opus-4-20250514',
                    max_tokens=3000,
                    system='You are researching apartment pricing. Go to the property official website, find the floor plans page, and report every floor plan with bedroom count, sq ft, and monthly price. Only report data from the official website.',
                    tools=[{'type': 'web_search_20250305', 'name': 'web_search', 'max_uses': 5}],
                    messages=[{'role': 'user', 'content': prompt}],
                )
                comp_text = '\n'.join(b.text for b in comp_resp.content if hasattr(b, 'text'))
                comp_data.append(f"=== COMPETITOR: {comp_name} ===\n{comp_text}")
                if stdout:
                    stdout.write(f"      Done on retry ({len(comp_text)} chars)\n")
            except Exception as e2:
                if stdout:
                    stdout.write(f"      Retry failed: {e2}\n")
        except Exception as e:
            if stdout:
                stdout.write(f"      Error: {e}\n")
        _time.sleep(3)  # Be polite between calls

    pplx_text = "\n\n".join(comp_data)
    pplx_citations = list(dict.fromkeys(pplx_citations))

    # ── Step 2: Claude formats the verified data ──
    if stdout:
        stdout.write(f"  Step 2: Claude formats the report...\n")

    import anthropic as _anthropic
    client = _anthropic.Anthropic(api_key=anthropic_key)

    citations_text = ""
    if pplx_citations:
        citations_text = "\n\nSOURCE CITATIONS (from Perplexity search):\n"
        for i, url in enumerate(pplx_citations):
            citations_text += f"[{i+1}] {url}\n"

    format_prompt = (
        f"I have verified market research data for {prop_name} in {city}, {state}. "
        f"Format this into our standard report.\n\n"
        f"VERIFIED DATA FROM PERPLEXITY (with citations):\n"
        f"{pplx_text}\n"
        f"{citations_text}\n\n"
        f"Our property stats: {units} units, {occ}% occupied, "
        f"Effective Rent ${eff_rent:,.0f}/mo\n\n"
        f"FORMAT AS:\n"
        f"1. ### {prop_name} — {city}, {state}\n"
        f"2. Markdown table:\n"
        f"| Competitor | Units | Year | Studio | 1BR | 2BR | 3BR | Concessions | Source |\n"
        f"|---|---|---|---|---|---|---|---|---|\n"
        f"Put our property as the FIRST row labeled '**{prop_name} (Our Property)**'\n"
        f"3. 2-3 lines of factual market commentary (no subjective language)\n"
        f"4. ### Why These Competitors — one bullet each\n"
        f"5. ### Source Links — actual URLs per competitor from the citations above\n"
        f"6. ### Competitor Addresses — full street address per competitor\n"
        f"7. ### Market Takeaways — 2-3 bullet points\n\n"
        f"CRITICAL: Use ONLY the data and prices from the Perplexity results above. "
        f"Do NOT add, change, or estimate any prices. If Perplexity reported N/A, keep it as N/A. "
        f"Each row must be one line. Use the citation URLs as source links."
    )

    try:
        fmt_response = client.messages.create(
            model='claude-sonnet-4-20250514',
            max_tokens=6000,
            system="You are a report formatter. Format verified data into markdown. NEVER change any numbers.",
            messages=[{'role': 'user', 'content': format_prompt}],
        )
        result_parts = []
        for block in fmt_response.content:
            if hasattr(block, 'text'):
                result_parts.append(block.text)
        result_text = _fix_markdown_tables("\n".join(result_parts))
    except Exception as e:
        if stdout:
            stdout.write(f"    Claude formatting error: {e}\n")
        # Use raw Perplexity text as fallback
        result_text = f"### {prop_name} — {city}, {state}\n\n{pplx_text}"

    # Build sources list from Perplexity citations
    sources = [{'url': url, 'domain': url.split('/')[2] if '/' in url else url}
               for url in pplx_citations]

    # Parse structured competitors
    competitors = _extract_competitors_structured(result_text, sources)

    if stdout:
        stdout.write(f"  Found {len(competitors)} competitors, {len(sources)} citations\n")

    # Save to DB
    valid_until = _next_sunday_2am_ct()
    record = MarketRentResearch.objects.create(
        property_number=property_number,
        property_name=prop_name,
        city=city,
        state=state,
        research_markdown=result_text,
        competitors={'competitors': competitors, 'sources': sources},
        our_units=units,
        our_occupancy=occ,
        our_eff_rent=eff_rent,
        our_mkt_rent=mkt_rent,
        valid_until=valid_until,
    )

    if stdout:
        stdout.write(f"  Saved (ID {record.pk}), valid until {valid_until}\n")
    return record


def _research_with_claude(api_key, property_number, prop_name, city, state, address,
                          units, occ, eff_rent, mkt_rent, system_prompt, user_prompt, stdout=None):
    """Original Claude web search approach (fallback when no Perplexity key)."""
    import anthropic as _anthropic
    import time as _time

    if stdout:
        stdout.write(f"  Calling Claude AI with web search...\n")

    try:
        client = _anthropic.Anthropic(api_key=api_key)
        response = None
        for _attempt in range(4):
            try:
                response = client.messages.create(
                    model='claude-opus-4-20250514',
                    max_tokens=8000,
                    system=system_prompt,
                    tools=[{'type': 'web_search_20250305', 'name': 'web_search', 'max_uses': 15}],
                    messages=[{'role': 'user', 'content': user_prompt}],
                )
                break
            except _anthropic.RateLimitError:
                wait = 65 * (2 ** _attempt)
                if stdout:
                    stdout.write(f"  Rate limited, waiting {wait}s (attempt {_attempt + 1}/4)...\n")
                _time.sleep(wait)
        if response is None:
            if stdout:
                stdout.write(f"  ERROR: Rate limit persisted after 4 retries.\n")
            return None

        result_parts = []
        for block in response.content:
            if hasattr(block, 'text'):
                result_parts.append(block.text)
        result_text = _fix_markdown_tables("\n".join(result_parts))

        sources = _extract_sources(response.content)
        competitors = _extract_competitors_structured(result_text, sources)

        if stdout:
            stdout.write(f"  Found {len(competitors)} competitors, {len(sources)} source URLs\n")

        valid_until = _next_sunday_2am_ct()
        record = MarketRentResearch.objects.create(
            property_number=property_number,
            property_name=prop_name,
            city=city,
            state=state,
            research_markdown=result_text,
            competitors={'competitors': competitors, 'sources': sources},
            our_units=units,
            our_occupancy=occ,
            our_eff_rent=eff_rent,
            our_mkt_rent=mkt_rent,
            valid_until=valid_until,
        )

        if stdout:
            stdout.write(f"  Saved research (ID {record.pk}), valid until {valid_until}\n")
        return record

    except Exception as e:
        if stdout:
            stdout.write(f"  ERROR: {e}\n")
        return None


class Command(BaseCommand):
    help = 'Run weekly market rent competitor research via Claude AI + web search'

    def add_arguments(self, parser):
        parser.add_argument('--property', type=int, help='Research a single property by number')
        parser.add_argument('--all', action='store_true', help='Research all non-LivCor properties')
        parser.add_argument('--dry-run', action='store_true', help='Show what would be researched')
        parser.add_argument('--resume', action='store_true', help='Skip properties already researched this week')

    def handle(self, *args, **options):
        prop_num = options.get('property')
        do_all = options.get('all')
        dry_run = options.get('dry_run')
        resume = options.get('resume')

        # Get latest snapshot
        latest_snap = OlympusLeaseTrendAnalysis.objects.exclude(
            investor__iexact='Livcor'
        ).aggregate(latest=Max('snapshotdate'))['latest']

        if not latest_snap:
            self.stderr.write("No snapshot data found.")
            return

        self.stdout.write(f"Latest snapshot: {latest_snap}\n")

        if prop_num:
            self.stdout.write(f"\nResearching property #{prop_num}...\n")
            research_single_property(prop_num, latest_snap, dry_run=dry_run, stdout=self.stdout)
        elif do_all:
            props = (
                OlympusLeaseTrendAnalysis.objects
                .filter(snapshotdate=latest_snap)
                .exclude(investor__iexact='Livcor')
                .values_list('property_number', flat=True)
                .distinct()
                .order_by('property_number')
            )
            # Skip already-researched properties if resuming
            already_done = set()
            if resume:
                from django.utils import timezone as _tz
                already_done = set(
                    MarketRentResearch.objects
                    .filter(valid_until__gt=_tz.now())
                    .values_list('property_number', flat=True)
                )
                self.stdout.write(f"Resume mode: {len(already_done)} properties already done, skipping.\n")

            total = len(props)
            self.stdout.write(f"\nResearching {total} properties...\n")
            success = 0
            for i, pn in enumerate(props, 1):
                if pn in already_done:
                    self.stdout.write(f"\n[{i}/{total}] Property #{pn} — already done, skipping.\n")
                    success += 1
                    continue
                self.stdout.write(f"\n[{i}/{total}] Property #{pn}\n")
                result = research_single_property(pn, latest_snap, dry_run=dry_run, stdout=self.stdout)
                if result:
                    success += 1
                    # Cooldown between properties to avoid rate limits (30K tokens/min)
                    if not dry_run and i < total:
                        import time as _time
                        self.stdout.write(f"  Cooling down 75s before next property...\n")
                        _time.sleep(75)
            self.stdout.write(f"\nDone: {success}/{total} properties researched.\n")
        else:
            self.stderr.write("Please specify --property <num> or --all\n")
