"""
Pipeline deal scanner — reads PDFs from Z:/Acquisitions/Pipeline/
and extracts deal information automatically.

Drop LOI/OM/PSA PDFs into the folder and the Acquisitions page
picks them up on next load. A sidecar JSON cache avoids re-parsing
unchanged files.
"""
import os
import re
import json
import logging

logger = logging.getLogger(__name__)

import sys as _sys
PIPELINE_DIR = r"Z:\Acquisitions\Pipeline" if _sys.platform == 'win32' else "/media/azure-report-storage/Acquisitions/Pipeline"
COMPLETED_DIR = os.path.join(PIPELINE_DIR, "Completed")
CACHE_FILE = os.path.join(PIPELINE_DIR, "pipeline_deals.json")
MANUAL_FILE = os.path.join(PIPELINE_DIR, "pipeline_manual.json")
OVERRIDES_FILE = os.path.join(PIPELINE_DIR, "pipeline_overrides.json")

# Stage priority: higher = further along
STAGE_PRIORITY = {'om': 0, 'loi': 1, 'psa': 2, 'contract': 2}
STAGE_MAP = {'om': 'prospecting', 'loi': 'loi', 'psa': 'contract'}


def scan_pipeline_deals():
    """Main entry point. Returns list of deal dicts ready for JS consumption."""
    try:
        if not os.path.isdir(PIPELINE_DIR):
            logger.warning("Pipeline directory not accessible: %s", PIPELINE_DIR)
            return _load_manual_deals()

        cache = _load_cache()
        all_files = [f for f in os.listdir(PIPELINE_DIR)
                     if os.path.isfile(os.path.join(PIPELINE_DIR, f))
                     and f not in ('pipeline_deals.json', 'pipeline_manual.json', 'pipeline_overrides.json')]
        pdf_files = [f for f in all_files if f.lower().endswith('.pdf')]
        other_files = [f for f in all_files if not f.lower().endswith('.pdf')]

        # Check which files need re-parsing
        cached_files = cache.get('files', {})
        needs_update = False

        # Also scan Completed/ folder for previously processed files
        completed_pdfs = []
        if os.path.isdir(COMPLETED_DIR):
            completed_pdfs = [f for f in os.listdir(COMPLETED_DIR)
                              if f.lower().endswith('.pdf') and os.path.isfile(os.path.join(COMPLETED_DIR, f))]
            for filename in completed_pdfs:
                if filename not in cached_files:
                    filepath = os.path.join(COMPLETED_DIR, filename)
                    mtime = os.path.getmtime(filepath)
                    needs_update = True
                    try:
                        parsed = _parse_pdf(filepath, filename)
                        cached_files[filename] = {'mtime': mtime, **parsed}
                    except Exception as exc:
                        logger.warning("Failed to parse completed file %s: %s", filename, exc)
                        cached_files[filename] = {
                            'mtime': mtime,
                            'deal_name': _extract_deal_name(filename),
                            'doc_type': _classify_doc_type(filename),
                            'is_signed': 'signed' in filename.lower(),
                            'parsed': {},
                        }

        all_known_files = set(pdf_files) | set(completed_pdfs)

        # Remove cached entries only if file is gone from BOTH pipeline AND completed
        for cached_name in list(cached_files.keys()):
            if cached_name not in all_known_files:
                del cached_files[cached_name]
                needs_update = True

        # Parse new or modified files
        for filename in pdf_files:
            filepath = os.path.join(PIPELINE_DIR, filename)
            mtime = os.path.getmtime(filepath)
            cached_entry = cached_files.get(filename)

            if cached_entry and cached_entry.get('mtime') == mtime:
                continue  # Unchanged

            needs_update = True
            try:
                parsed = _parse_pdf(filepath, filename)
                cached_files[filename] = {
                    'mtime': mtime,
                    **parsed,
                }
            except Exception as exc:
                logger.warning("Failed to parse %s: %s", filename, exc)
                cached_files[filename] = {
                    'mtime': mtime,
                    'deal_name': _extract_deal_name(filename),
                    'doc_type': _classify_doc_type(filename),
                    'is_signed': 'signed' in filename.lower(),
                    'parsed': {},
                }

        # Aggregate deals
        deals = _aggregate_deals(cached_files)

        # Apply overrides
        deals = _apply_overrides(deals)

        # Add manual deals (Palmilla, Ascend, etc.)
        manual = _load_manual_deals()
        existing_names = {d['name'].lower() for d in deals}
        for md in manual:
            if md['name'].lower() not in existing_names:
                deals.append(md)

        # Save cache
        if needs_update:
            cache['files'] = cached_files
            cache['deals'] = deals
            cache['version'] = 1
            _save_cache(cache)
            _sync_deals_to_db(deals, cached_files)

        # Auto-move parsed PDFs + related files to Completed/
        _move_parsed_to_completed(pdf_files + other_files, cached_files)

        return deals

    except Exception as exc:
        logger.error("Pipeline scanner failed: %s", exc)
        return _load_manual_deals()


def _move_parsed_to_completed(files, cached_files):
    """Move successfully parsed PDFs and related files to the Completed/ subfolder."""
    try:
        if not files:
            return
        import shutil
        os.makedirs(COMPLETED_DIR, exist_ok=True)
        for filename in files:
            src = os.path.join(PIPELINE_DIR, filename)
            if not os.path.exists(src):
                continue
            dst = os.path.join(COMPLETED_DIR, filename)
            # PDFs: only move if successfully parsed
            if filename.lower().endswith('.pdf'):
                entry = cached_files.get(filename)
                if not entry or not entry.get('parsed'):
                    continue
            shutil.move(src, dst)
            logger.info("Moved to Completed/: %s", filename)
    except Exception as exc:
        logger.warning("Failed to move files to Completed/: %s", exc)


def _load_cache():
    try:
        if os.path.exists(CACHE_FILE):
            with open(CACHE_FILE, 'r') as f:
                return json.load(f)
    except Exception:
        pass
    return {'version': 1, 'files': {}, 'deals': []}


def _save_cache(cache):
    try:
        with open(CACHE_FILE, 'w') as f:
            json.dump(cache, f, indent=2, default=str)
    except Exception as exc:
        logger.warning("Failed to save pipeline cache: %s", exc)


def _load_manual_deals():
    """Load manually-entered deals from pipeline_manual.json."""
    try:
        if os.path.exists(MANUAL_FILE):
            with open(MANUAL_FILE, 'r') as f:
                return json.load(f)
    except Exception:
        pass
    return []


def _apply_overrides(deals):
    """Apply field overrides from pipeline_overrides.json."""
    try:
        if not os.path.exists(OVERRIDES_FILE):
            return deals
        with open(OVERRIDES_FILE, 'r') as f:
            overrides = json.load(f)
        for deal in deals:
            ov = overrides.get(deal['name'])
            if ov:
                deal.update(ov)
    except Exception:
        pass
    return deals


def _classify_doc_type(filename):
    """Determine doc type from filename."""
    stem = filename.rsplit('.', 1)[0].lower()
    if '_om' in stem or ' om ' in stem or stem.endswith(' om'):
        return 'om'
    if 'psa' in stem or 'purchase' in stem:
        return 'psa'
    if 'loi' in stem:
        return 'loi'
    return 'unknown'


def _extract_deal_name(filename):
    """Extract deal name from filename patterns."""
    stem = filename.rsplit('.', 1)[0]
    # Remove "Olympus - " prefix
    name = re.sub(r'^Olympus\s*-\s*', '', stem)
    # Remove doc type suffixes and date patterns
    for pattern in [r'_OM$', r'\s+OM$', r'\s+LOI\s+[\d.]+.*$', r'\s+PSA\s+[\d.]+.*$',
                    r'\s+LOI$', r'\s+PSA$', r'-Signed$']:
        name = re.sub(pattern, '', name, flags=re.IGNORECASE)
    return name.strip()


def _parse_pdf(filepath, filename):
    """Parse a PDF and extract deal information."""
    from pypdf import PdfReader

    doc_type = _classify_doc_type(filename)
    is_signed = 'signed' in filename.lower()
    deal_name = _extract_deal_name(filename)

    reader = PdfReader(filepath)
    text = ''
    for i in range(min(3, len(reader.pages))):
        text += reader.pages[i].extract_text() or ''

    parsed = {}

    if doc_type == 'loi':
        parsed = _parse_loi_text(text)
    elif doc_type == 'om':
        parsed = _parse_om_text(text)

    # Use parsed property name if available, fall back to filename
    if parsed.get('name'):
        deal_name = parsed['name']

    return {
        'deal_name': deal_name,
        'doc_type': doc_type,
        'is_signed': is_signed,
        'parsed': parsed,
    }


def _parse_loi_text(text):
    """Extract deal details from LOI text."""
    result = {}

    # Property name from "Re: ..."
    m = re.search(r'Re:\s*(.+?)(?:\n|$)', text)
    if m:
        result['name'] = m.group(1).strip()

    # Units
    m = re.search(r'(\d+)-unit', text, re.IGNORECASE)
    if m:
        result['units'] = int(m.group(1))

    # Location — "located at ..., City, ST ZIPCODE" (may span multiple lines)
    flat = re.sub(r'\s+', ' ', text)
    m = re.search(r'located at .+?,\s*(.+?),\s*([A-Z]{2})\s*\d{5}', flat)
    if m:
        result['city'] = m.group(1).strip()
        result['state'] = m.group(2).strip()

    # Price — parenthetical dollar amount after "Purchase Price"
    price_section = text[text.find('Purchase Price'):] if 'Purchase Price' in text else text
    m = re.search(r'\(\$?([\d,]+)\)', price_section)
    if m:
        result['price'] = int(m.group(1).replace(',', ''))

    # Loan balance
    m = re.search(r'approximately.*?\$([\d,]+)', text, re.IGNORECASE)
    if m:
        result['loan_balance'] = int(m.group(1).replace(',', ''))

    # Earnest money
    m = re.search(r'\$([\d,]+).*?(?:refundable )?deposit', text, re.IGNORECASE)
    if m:
        result['earnest_money'] = int(m.group(1).replace(',', ''))

    # Inspection period
    m = re.search(r'(\w+)\s*\((\d+)\)\s*days to inspect', text, re.IGNORECASE)
    if m:
        result['inspection_days'] = int(m.group(2))

    # Signed date — Docusign stamp is often a standalone date line like "3/19/2026"
    m = re.search(r'^(\d{1,2}/\d{1,2}/\d{4})\s*$', text, re.MULTILINE)
    if m:
        result['signed_date'] = m.group(1)

    # Lender name
    m = re.search(r'Lender-?\s*(\w[\w\s]*?)(?:\s+on\b|\s*$)', text)
    if m:
        lender = m.group(1).strip()
        if lender and len(lender) > 2:
            result['lender'] = lender

    return result


def _parse_om_text(text):
    """Extract deal details from OM text (less structured)."""
    result = {}

    # Units
    m = re.search(r'(\d+)\s*(?:units|UNITS)', text, re.IGNORECASE)
    if m:
        result['units'] = int(m.group(1))

    # Location
    m = re.search(r'located (?:at|in) .+?,\s*(.+?),\s*([A-Z]{2})', text)
    if m:
        result['city'] = m.group(1).strip()
        result['state'] = m.group(2).strip()

    return result


def _aggregate_deals(cached_files):
    """Group files by deal name and produce final deal list."""
    deal_map = {}

    for filename, entry in cached_files.items():
        deal_name = entry.get('deal_name', 'Unknown')
        normalized = deal_name.lower().strip()

        if normalized not in deal_map:
            deal_map[normalized] = {
                'name': deal_name,
                'docs': [],
                'best_stage': 'om',
                'best_parsed': {},
                'is_signed': False,
            }

        doc_type = entry.get('doc_type', 'unknown')
        is_signed = entry.get('is_signed', False)
        parsed = entry.get('parsed', {})

        # Track documents
        doc_label = doc_type.upper()
        if is_signed:
            doc_label += ' (Signed)'
        deal_map[normalized]['docs'].append(doc_label)

        # Update signed status
        if is_signed:
            deal_map[normalized]['is_signed'] = True

        # Stage: keep the highest-priority doc type
        current_priority = STAGE_PRIORITY.get(deal_map[normalized]['best_stage'], -1)
        new_priority = STAGE_PRIORITY.get(doc_type, -1)
        if new_priority > current_priority:
            deal_map[normalized]['best_stage'] = doc_type

        # Merge parsed data — LOI data takes precedence over OM
        if doc_type == 'loi':
            deal_map[normalized]['best_parsed'].update(parsed)
        elif doc_type == 'om':
            for k, v in parsed.items():
                if k not in deal_map[normalized]['best_parsed']:
                    deal_map[normalized]['best_parsed'][k] = v
        elif doc_type == 'psa':
            deal_map[normalized]['best_parsed'].update(parsed)

    # Build final deal list
    deals = []
    for key, info in deal_map.items():
        parsed = info['best_parsed']
        stage = STAGE_MAP.get(info['best_stage'], 'prospecting')

        # Build note
        note_parts = []
        if info['is_signed'] and parsed.get('signed_date'):
            note_parts.append(f"LOI signed {parsed['signed_date']}")
        elif info['is_signed']:
            note_parts.append("LOI signed")
        if parsed.get('inspection_days'):
            note_parts.append(f"{parsed['inspection_days']}-day inspection")
        if parsed.get('earnest_money'):
            em = parsed['earnest_money']
            note_parts.append(f"${em/1e6:.0f}M earnest" if em >= 1e6 else f"${em:,.0f} earnest")
        if parsed.get('loan_balance'):
            lb = parsed['loan_balance']
            lender = parsed.get('lender', '')
            lender_str = f" ({lender})" if lender else ''
            note_parts.append(f"Loan assumption ~${lb/1e6:.0f}M{lender_str}")
        note_parts.append(' · '.join(info['docs']))

        deal = {
            'name': parsed.get('name', info['name']),
            'city': parsed.get('city', ''),
            'state': parsed.get('state', ''),
            'units': parsed.get('units', 0),
            'price': parsed.get('price', 0),
            'stage': stage,
            'target': 'Q2 2026',
            'type': 'Class A',
            'note': ' · '.join(note_parts),
        }
        deals.append(deal)

    # Sort by price descending
    deals.sort(key=lambda d: d.get('price', 0), reverse=True)
    return deals


def _sync_deals_to_db(deals, cached_files):
    """Upsert pipeline deals into web_ai.acquisition_pipeline table."""
    import psycopg2
    from django.conf import settings
    db = settings.DATABASES['default']
    conn = None
    try:
        conn = psycopg2.connect(
            host=db['HOST'], database=db['NAME'],
            user=db['USER'], password=db['PASSWORD'],
            port=db.get('PORT', 5432)
        )
        conn.autocommit = True
        cur = conn.cursor()

        # Build per-deal detail from cached files
        deal_details = {}
        for filename, entry in cached_files.items():
            key = entry.get('deal_name', '').lower().strip()
            parsed = entry.get('parsed', {})
            if key not in deal_details:
                deal_details[key] = {'source_files': [], 'is_signed': False}
            deal_details[key]['source_files'].append(filename)
            if entry.get('is_signed'):
                deal_details[key]['is_signed'] = True
            if entry.get('doc_type') == 'loi':
                deal_details[key].update(parsed)

        for deal in deals:
            key = deal['name'].lower().strip()
            detail = deal_details.get(key, {})
            cur.execute('''
                INSERT INTO web_ai.acquisition_pipeline
                    (name, city, state, units, price, stage, target, type, note,
                     is_signed, signed_date, loan_balance, earnest_money,
                     inspection_days, lender, source_files, updated_at)
                VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,NOW())
                ON CONFLICT (name) DO UPDATE SET
                    city=EXCLUDED.city, state=EXCLUDED.state, units=EXCLUDED.units,
                    price=EXCLUDED.price, stage=EXCLUDED.stage, target=EXCLUDED.target,
                    type=EXCLUDED.type, note=EXCLUDED.note, is_signed=EXCLUDED.is_signed,
                    signed_date=EXCLUDED.signed_date, loan_balance=EXCLUDED.loan_balance,
                    earnest_money=EXCLUDED.earnest_money, inspection_days=EXCLUDED.inspection_days,
                    lender=EXCLUDED.lender, source_files=EXCLUDED.source_files,
                    updated_at=NOW()
            ''', (
                deal.get('name'), deal.get('city'), deal.get('state'),
                deal.get('units'), deal.get('price'), deal.get('stage'),
                deal.get('target'), deal.get('type'), deal.get('note'),
                detail.get('is_signed', False), detail.get('signed_date'),
                detail.get('loan_balance'), detail.get('earnest_money'),
                detail.get('inspection_days'), detail.get('lender'),
                ', '.join(detail.get('source_files', [])),
            ))

        logger.info("Synced %d pipeline deals to web_ai.acquisition_pipeline", len(deals))

    except Exception as exc:
        logger.warning("Failed to sync pipeline deals to DB: %s", exc)
    finally:
        if conn is not None:
            try:
                conn.close()
            except Exception:
                pass
