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

    # Get city/state/address from analytics.dim_info_property (authoritative source)
    from django.db import connection
    city, state, address = '', '', ''
    with connection.cursor() as cur:
        cur.execute(
            "SELECT city, state, street_address FROM analytics.dim_info_property "
            "WHERE property_number = %s LIMIT 1",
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
    system_prompt = (
        "You are a market research analyst for Olympus Property. "
        "Research competing apartments near the given property using web search. "
        "Find 3-6 competing apartment communities within a 5-mile radius.\n\n"
        "IMPORTANT EXCLUSIONS: Do NOT include any Olympus Property communities or "
        "LivCor communities as competitors. We own those — they are NOT competitors. "
        "Skip any property with 'Olympus' or 'LivCor' in the name. "
        "Only include communities owned by OTHER companies.\n\n"
        "For each competitor find: name, total unit count (just a number, NOT square footage), year built, "
        "rent by bedroom (Studio, 1BR, 2BR, 3BR), and any current concessions or specials.\n\n"
        "DATA RULES:\n"
        "- Units column: ONLY a whole number (e.g. 250). Use N/A if unknown. NEVER include square footage.\n"
        "- Year column: ONLY a 4-digit year (e.g. 2022). Use N/A if unknown.\n"
        "- Rent columns: Dollar amounts only (e.g. $1,200 or $1,200-$1,400). Use N/A if unavailable.\n\n"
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
        "3. After the table, add 2-3 lines of market commentary.\n"
        "4. Then add: ### Why These Competitors\n"
        "   For each competitor, one bullet explaining why it's a good comparison:\n"
        "   - **Example Place**: Similar vintage (2021), comparable unit count, within 2 miles\n"
        "5. End with: ### Market Takeaways\n"
        "   - 2-3 bullet points summarizing competitive position.\n\n"
        "CRITICAL TABLE FORMAT: Each row MUST be ONE line with pipes. "
        "NEVER split a table row across multiple lines. Use N/A if data unavailable.\n"
        "The Source column should contain the domain name (e.g. apartments.com) where you found the data."
    )

    user_prompt = (
        f"Research competing apartment rents near our property:\n\n"
        f"**{prop_name}** ({city}, {state})\n"
        f"- Address: {address}\n"
        f"- {units} units, {occ}% occupied\n"
        f"- Effective Rent: ${eff_rent:,.0f}/mo, Market Rent: ${mkt_rent:,.0f}/mo\n\n"
        f"Search for 3-6 competing apartment communities near {address}, {city}, {state} "
        f"and compile their current rents by bedroom type, concessions, and unit counts. "
        f"Include the URL source for each competitor's data."
    )

    if stdout:
        stdout.write(f"  Calling Claude AI with web search...\n")

    try:
        import time as _time
        client = _anthropic.Anthropic(api_key=api_key)
        response = None
        for _attempt in range(4):
            try:
                response = client.messages.create(
                    model='claude-sonnet-4-20250514',
                    max_tokens=8000,
                    system=system_prompt,
                    tools=[{'type': 'web_search_20250305', 'name': 'web_search', 'max_uses': 15}],
                    messages=[{'role': 'user', 'content': user_prompt}],
                )
                break
            except _anthropic.RateLimitError:
                wait = 65 * (2 ** _attempt)  # 65s, 130s, 260s, 520s
                if stdout:
                    stdout.write(f"  Rate limited, waiting {wait}s (attempt {_attempt + 1}/4)...\n")
                _time.sleep(wait)
        if response is None:
            if stdout:
                stdout.write(f"  ERROR: Rate limit persisted after 4 retries.\n")
            return None

        # Extract text
        result_parts = []
        for block in response.content:
            if hasattr(block, 'text'):
                result_parts.append(block.text)
        result_text = _fix_markdown_tables("\n".join(result_parts))

        # Extract source URLs from web search results
        sources = _extract_sources(response.content)

        # Parse structured competitors
        competitors = _extract_competitors_structured(result_text, sources)

        if stdout:
            stdout.write(f"  Found {len(competitors)} competitors, {len(sources)} source URLs\n")

        # Save to DB
        valid_until = _next_sunday_2am_ct()
        record = MarketRentResearch.objects.create(
            property_number=property_number,
            property_name=prop_name,
            city=city,
            state=state,
            research_markdown=result_text,
            competitors=competitors,
            our_units=units,
            our_occupancy=occ,
            our_eff_rent=eff_rent,
            our_mkt_rent=mkt_rent,
            valid_until=valid_until,
        )

        # Also store sources in the competitors JSON
        record.competitors = {
            'competitors': competitors,
            'sources': sources,
        }
        record.save(update_fields=['competitors'])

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
