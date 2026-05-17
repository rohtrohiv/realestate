"""
Loan document scanner — reads PDF/Excel loan files from Z:/Acquisitions/Loans/,
extracts loan details, updates the database AND the Portfolio Excel.

Drop loan statements into the folder and call scan_and_update_loans().
Parsed files auto-move to Completed/.
"""
import os
import re
import json
import logging
from decimal import Decimal

logger = logging.getLogger(__name__)

LOAN_DIR = r"Z:\Acquisitions\Loans"
COMPLETED_DIR = os.path.join(LOAN_DIR, "Completed")
CACHE_FILE = os.path.join(LOAN_DIR, "loan_scan_cache.json")
PENDING_FILE = os.path.join(LOAN_DIR, "_pending_portfolio_updates.json")
PORTFOLIO_EXCEL = r"Z:\Olympus Real Estate Data\Olympus Portfolio of Real Estate Owned and Managed.xlsx"


def scan_and_update_loans():
    """Main entry point. Scan PDFs + Excel files, update DB + Portfolio Excel."""
    if not os.path.isdir(LOAN_DIR):
        logger.warning("Loan directory not accessible: %s", LOAN_DIR)
        return {'processed': 0, 'updated': 0, 'errors': []}

    pdf_files = [f for f in os.listdir(LOAN_DIR)
                 if f.lower().endswith('.pdf') and os.path.isfile(os.path.join(LOAN_DIR, f))]
    excel_files = [f for f in os.listdir(LOAN_DIR)
                   if f.lower().endswith(('.xlsx', '.xls'))
                   and not f.startswith('~$')
                   and os.path.isfile(os.path.join(LOAN_DIR, f))]

    if not pdf_files and not excel_files:
        # Still check for pending updates even with no new files
        pending = _load_pending_updates()
        if pending:
            _update_portfolio_excel(pending)
        return {'processed': 0, 'updated': 0, 'errors': []}

    results = {'processed': 0, 'updated': 0, 'errors': [], 'details': []}
    all_portfolio_updates = []  # Collect for Excel write-back

    # ── Process PDFs ──
    for filename in sorted(pdf_files):
        filepath = os.path.join(LOAN_DIR, filename)
        try:
            parsed = _parse_loan_pdf(filepath, filename)
            if parsed and parsed.get('property_name'):
                updated = _update_db(parsed)
                detail = {
                    'file': filename,
                    'property': parsed['property_name'],
                    'balance': parsed.get('principal_balance'),
                    'rate': parsed.get('interest_rate'),
                    'updated_db': updated,
                }
                results['details'].append(detail)
                if updated:
                    results['updated'] += 1
                    _move_to_completed(filepath, filename)
                    # Track for Portfolio Excel write-back
                    all_portfolio_updates.append({
                        'prop_id': parsed.get('_matched_prop_id'),
                        'prop_name': parsed.get('_matched_prop_name'),
                        'balance': parsed.get('principal_balance'),
                        'rate': parsed.get('interest_rate'),
                        'maturity': parsed.get('maturity_date'),
                        'loan_date': parsed.get('loan_date'),
                        'lender': parsed.get('lender'),
                    })
                results['processed'] += 1
            else:
                results['errors'].append(f"{filename}: could not extract property name")
        except Exception as exc:
            logger.warning("Failed to parse %s: %s", filename, exc)
            results['errors'].append(f"{filename}: {exc}")

    # ── Process Excel loan files ──
    for filename in sorted(excel_files):
        filepath = os.path.join(LOAN_DIR, filename)
        try:
            parsed_rows = _parse_loan_excel(filepath, filename)
            if not parsed_rows:
                results['errors'].append(f"{filename}: no loan data found")
                continue
            file_updated = 0
            cleared_props = set()  # Track which properties had loans cleared this file
            for parsed in parsed_rows:
                if parsed.get('property_name'):
                    updated = _update_db(parsed, cleared_props=cleared_props)
                    if updated:
                        file_updated += 1
                        all_portfolio_updates.append({
                            'prop_id': parsed.get('_matched_prop_id'),
                            'prop_name': parsed.get('_matched_prop_name'),
                            'balance': parsed.get('principal_balance'),
                            'rate': parsed.get('interest_rate'),
                            'maturity': parsed.get('maturity_date'),
                            'loan_date': parsed.get('loan_date'),
                            'lender': parsed.get('lender'),
                            'loan_type': parsed.get('loan_type'),
                        })
            results['details'].append({
                'file': filename,
                'property': f'{len(parsed_rows)} rows',
                'balance': None,
                'rate': None,
                'updated_db': file_updated > 0,
            })
            results['processed'] += 1
            results['updated'] += file_updated
            if file_updated > 0:
                _move_to_completed(filepath, filename)
        except Exception as exc:
            logger.warning("Failed to parse Excel %s: %s", filename, exc)
            results['errors'].append(f"{filename}: {exc}")

    # ── Write-back to Portfolio Excel ──
    pending = _load_pending_updates()
    all_updates = pending + all_portfolio_updates
    if all_updates:
        portfolio_ok = _update_portfolio_excel(all_updates)
        results['portfolio_updated'] = portfolio_ok

    return results


def _move_to_completed(filepath, filename):
    """Move processed file to Completed/ subfolder."""
    try:
        import shutil
        os.makedirs(COMPLETED_DIR, exist_ok=True)
        dst = os.path.join(COMPLETED_DIR, filename)
        if os.path.exists(filepath):
            shutil.move(filepath, dst)
    except Exception as exc:
        logger.warning("Failed to move %s to Completed/: %s", filename, exc)


def _extract_text(filepath, max_pages=3):
    """Extract text from PDF."""
    from pypdf import PdfReader
    reader = PdfReader(filepath)
    text = ''
    for i in range(min(max_pages, len(reader.pages))):
        page_text = reader.pages[i].extract_text()
        if page_text:
            text += page_text + '\n'
    return text


def _ocr_with_vision(filepath, max_pages=None):
    """OCR a PDF using Google Cloud Vision files:annotate endpoint.

    Vision API limits inline PDFs to 5 pages per request, so we batch
    in 5-page chunks to read the entire document.
    """
    import base64
    import requests as http_requests
    from django.conf import settings as dj_settings
    from pypdf import PdfReader

    api_key = getattr(dj_settings, 'GOOGLE_VISION_API_KEY', '')
    if not api_key:
        logger.warning("Google Vision API key not configured — cannot OCR %s", filepath)
        return ''

    with open(filepath, 'rb') as f:
        b64_pdf = base64.b64encode(f.read()).decode('utf-8')

    # Determine total page count
    try:
        total_pages = len(PdfReader(filepath).pages)
    except Exception:
        total_pages = 5  # fallback
    if max_pages:
        total_pages = min(total_pages, max_pages)

    url = f'https://vision.googleapis.com/v1/files:annotate?key={api_key}'
    text = ''
    CHUNK = 5  # Vision API inline limit

    for start in range(0, total_pages, CHUNK):
        page_list = list(range(start + 1, min(start + CHUNK, total_pages) + 1))
        payload = {
            'requests': [{
                'inputConfig': {
                    'content': b64_pdf,
                    'mimeType': 'application/pdf',
                },
                'features': [{'type': 'DOCUMENT_TEXT_DETECTION'}],
                'pages': page_list,
            }]
        }

        try:
            resp = http_requests.post(url, json=payload, timeout=120)
            resp.raise_for_status()
            result = resp.json()
        except Exception as e:
            logger.warning("Vision API call failed for %s (pages %s): %s",
                           filepath, page_list, e)
            continue

        pages = result.get('responses', [{}])[0].get('responses', [])
        for page in pages:
            page_text = page.get('fullTextAnnotation', {}).get('text', '')
            if page_text:
                text += page_text + '\n'

    if text.strip():
        logger.info("Vision OCR extracted %d chars (%d pages) from %s",
                     len(text), total_pages, os.path.basename(filepath))
    return text


def _parse_property_from_filename(filename):
    """Extract property name from filename pattern like '340_The Point at Town Center_Mortgage Statement.pdf'"""
    stem = filename.rsplit('.', 1)[0]
    # Pattern: NNN_Property Name_Mortgage Statement or NNN_Property Name - Servicer
    m = re.match(r'^\d+[_ ]+(.+?)(?:_Mortgage Statement|_Loan|\s*-\s*(?:CBRE|Trimont|PGIM|Grandbridge))', stem, re.IGNORECASE)
    if m:
        return m.group(1).strip().rstrip('_').strip()
    # Fallback: strip leading number and trailing doc type
    m = re.match(r'^\d+[_ ]+(.+?)$', stem)
    if m:
        name = m.group(1).strip()
        name = re.sub(r'[_ ]*Mortgage Statement$', '', name, flags=re.IGNORECASE)
        return name.strip()
    # "Billing Statement, Property Name, ..." → property name after first comma
    m = re.match(r'Billing\s+Statement\s*,\s*(.+?)(?:,.*)?$', stem, re.IGNORECASE)
    if m:
        return m.group(1).strip()
    # "Servicer Property Name - Note/Loan Agreement" (e.g. "Grandbridge Cadia Crossing - Note")
    m = re.match(r'(?:Grandbridge|Trimont|PGIM|CBRE|Colliers)\s+(.+?)\s*-\s*(?:Note|Loan Agreement)', stem, re.IGNORECASE)
    if m:
        return m.group(1).strip()
    # "Loan Agreement (Property Name)" or "Note (Property Name)" — skip copy-number suffixes like (1)
    m = re.search(r'\(([^)]{3,})\)', stem)
    if m:
        name = m.group(1).strip()
        name = re.sub(r'^Olympus\s+', '', name, flags=re.IGNORECASE)
        return name
    return None


def _clean_dollar(text):
    """Parse dollar amount from text like '$42,168,818.00' or '42168818'."""
    if not text:
        return None
    text = str(text).strip()
    text = text.replace('$', '').replace(',', '').replace(' ', '')
    # Handle parentheses as negative
    if text.startswith('(') and text.endswith(')'):
        text = '-' + text[1:-1]
    try:
        val = float(text)
        return val if val > 0 else None
    except (ValueError, TypeError):
        return None


def _clean_rate(text):
    """Parse interest rate from text like '3.87000 %' or '5.6290000000000%'."""
    if not text:
        return None
    text = str(text).strip()
    m = re.search(r'([\d.]+)\s*%', text)
    if m:
        try:
            rate = float(m.group(1))
            # If rate looks like a decimal (e.g., 0.0387), convert
            if rate < 0.2:
                rate *= 100
            return rate if 0 < rate < 20 else None
        except (ValueError, TypeError):
            return None
    try:
        rate = float(text)
        if rate < 0.2:
            rate *= 100
        return rate if 0 < rate < 20 else None
    except (ValueError, TypeError):
        return None


def _extract_loan_terms_from_schedule(filepath):
    """Scan full PDF for Summary of Loan Terms schedule (Loan Agreements / Notes).

    Returns dict with rate, maturity, loan_amount, term_months, io_months,
    prepayment_calc if found.
    """
    from pypdf import PdfReader
    from datetime import datetime as _dt
    terms = {}
    try:
        reader = PdfReader(filepath)
    except Exception:
        return terms

    all_text = ''
    for i in range(len(reader.pages)):
        t = reader.pages[i].extract_text() or ''
        if not t.strip():
            continue
        all_text += t + '\n'

        # Rate: "Initial Adjustable Rate 5.517% per annum" or "Fixed Interest Rate 5.11%"
        m = re.search(r'(?:Initial Adjustable Rate|Fixed Interest Rate)\s*([\d.]+)\s*%', t, re.IGNORECASE)
        if m and not terms.get('rate'):
            rate = _clean_rate(m.group(1) + '%')
            if rate:
                terms['rate'] = rate

        # Maturity: "Maturity Date\nApril 1, 2031, or any later..."
        m = re.search(r'(?:Scheduled\s+)?Maturity\s+Date[\s\n]*([A-Z][a-z]+ \d{1,2},?\s*\d{4})', t, re.IGNORECASE)
        if m and not terms.get('maturity'):
            raw = m.group(1).strip()
            for fmt in ('%B %d, %Y', '%B %d %Y'):
                try:
                    dt = _dt.strptime(raw, fmt)
                    terms['maturity'] = dt.strftime('%m/%d/%Y')
                    break
                except ValueError:
                    continue

        # Loan Amount: "Loan Amount $24,559,000.00"
        m = re.search(r'Loan\s+Amount\s*\$?\s*([\d,]+(?:\.\d+)?)', t, re.IGNORECASE)
        if m and not terms.get('loan_amount'):
            val = _clean_dollar(m.group(1))
            if val and val > 100000:
                terms['loan_amount'] = val

        # Amortization Period: "0 months" → full-term I/O
        m = re.search(r'Amortization\s+Period.*?(\d+)\s*months', t, re.IGNORECASE)
        if m and 'amort_months' not in terms:
            terms['amort_months'] = int(m.group(1))

        # Prepayment: yield maintenance, defeasance
        if not terms.get('prepayment_calc'):
            for pp in [
                r'(Yield\s+Maintenance)',
                r'(Defeasance)',
            ]:
                pm = re.search(pp, t, re.IGNORECASE)
                if pm:
                    terms['prepayment_calc'] = pm.group(1).strip().title()
                    break

    # Calculate term from Effective Date → Scheduled Maturity Date across all text
    eff_m = re.search(r'Effective\s+Date.*?(?:As\s+of\s+)?(\w+ \d{1,2},?\s*\d{4})', all_text, re.IGNORECASE)
    mat_m = re.search(r'Scheduled\s+Maturity\s+Date[\s\n]*([A-Z][a-z]+ \d{1,2},?\s*\d{4})', all_text, re.IGNORECASE)
    if eff_m and mat_m:
        eff_dt = mat_dt = None
        for fmt in ('%B %d, %Y', '%B %d %Y'):
            try:
                eff_dt = _dt.strptime(eff_m.group(1).strip(), fmt)
                break
            except ValueError:
                continue
        for fmt in ('%B %d, %Y', '%B %d %Y'):
            try:
                mat_dt = _dt.strptime(mat_m.group(1).strip(), fmt)
                break
            except ValueError:
                continue
        if eff_dt and mat_dt:
            terms['loan_date'] = eff_dt.strftime('%m/%d/%Y')
            term = (mat_dt.year - eff_dt.year) * 12 + (mat_dt.month - eff_dt.month)
            if mat_dt.day < eff_dt.day:
                term -= 1
            if term > 0:
                terms['term_months'] = term
                amort = terms.get('amort_months', -1)
                if amort == 0:
                    terms['io_months'] = term  # Full-term I/O
                elif amort > 0 and amort < term:
                    terms['io_months'] = term - amort

    terms.pop('amort_months', None)
    if terms:
        logger.info("Extracted loan terms from schedule: %s", terms)
    return terms


def _parse_loan_pdf(filepath, filename):
    """Parse a loan PDF and return extracted info."""
    try:
        text = _extract_text(filepath)
    except Exception as exc:
        # Try with error handling for encoding issues
        try:
            from pypdf import PdfReader
            reader = PdfReader(filepath)
            text = ''
            for i in range(min(3, len(reader.pages))):
                try:
                    t = reader.pages[i].extract_text()
                    if t:
                        # Replace problematic unicode chars
                        t = t.encode('ascii', 'ignore').decode('ascii')
                        text += t + '\n'
                except Exception:
                    pass
        except Exception:
            raise exc

    if not text or len(text.strip()) < 20:
        # Fallback: OCR via Google Vision for image-based/scanned PDFs
        try:
            text = _ocr_with_vision(filepath)
        except Exception as exc:
            logger.warning("Vision OCR failed for %s: %s", filename, exc)
        if not text or len(text.strip()) < 20:
            return None

    property_name = _parse_property_from_filename(filename)
    # Extract leading property code (e.g. "342" from "342_Eterno_Mortgage Statement.pdf")
    code_match = re.match(r'^(\d{3})[_ ]', filename)
    property_code = int(code_match.group(1)) if code_match else None
    result = {
        'property_name': property_name,
        'property_code': property_code,
        'filename': filename,
        'principal_balance': None,
        'interest_rate': None,
        'maturity_date': None,
        'loan_date': None,
        'lender': None,
        'loan_number': None,
        'monthly_payment': None,
        'escrow_balance': None,
        'term_months': None,
        'io_months': None,
        'prepayment_calc': None,
    }

    # Flatten for multi-line matching
    flat = re.sub(r'\s+', ' ', text)

    # ── Principal Balance ──
    for pattern in [
        r'(?:Current\s+)?Principal\s+Balance\s*\$?\s*([\d,]+(?:\.\d+)?)',
        r'Loan\s+Balance[:\s]*\$?\s*([\d,]+(?:\.\d+)?)',
        r'CURRENT\s+PRINCIPAL\s+BALANCE\s*\$?\s*([\d,]+(?:\.\d+)?)',
        r'ENDING\s+BALANCE[:\s]*\$?\s*([\d,]+(?:\.\d+)?)',
        r'Beginning Balance[:\s]*\$?\s*([\d,]+(?:\.\d+)?)',
        r'principal\s+amount\s+of.*?US\s*\$\s*([\d,]+(?:\.\d+)?)',
        r'US\s*\$\s*([\d,]+(?:\.\d+)?)',
    ]:
        m = re.search(pattern, text, re.IGNORECASE)
        if m:
            val = _clean_dollar(m.group(1))
            if val and val > 100000:  # Loan balances should be > $100K
                result['principal_balance'] = val
                break

    # ── Interest Rate ──
    for pattern in [
        r'(?:Current\s+)?Interest\s+Rate\s*([\d.]+\s*%)',
        r'Current\s+(?:Pay|Contract)\s+Rate\s*([\d.]+\s*%)',
        r'Interest\s+Rate[:\s]*([\d.]+)',
        r'([\d.]+\s*%)',  # Bare percentage (last resort — picks first % in doc)
    ]:
        m = re.search(pattern, text, re.IGNORECASE)
        if m:
            rate = _clean_rate(m.group(1))
            if rate:
                result['interest_rate'] = rate
                break

    # ── Maturity Date ──
    for pattern in [
        r'Maturity\s+Date\s*[:\s]*([\d/]+/\d{4})',
        r'Maturity\s+Date\s*[:\s]*(\d{1,2}/\d{1,2}/\d{2,4})',
        r'Maturity\s+Date["\s]*[:\s]*([A-Z][a-z]+ \d{1,2},?\s*\d{4})',
    ]:
        m = re.search(pattern, text, re.IGNORECASE)
        if m:
            raw = m.group(1).strip()
            # Normalize "April 1, 2031" → "04/01/2031"
            if re.match(r'[A-Z]', raw, re.IGNORECASE):
                try:
                    from datetime import datetime
                    for fmt in ('%B %d, %Y', '%B %d %Y', '%b %d, %Y', '%b %d %Y'):
                        try:
                            dt = datetime.strptime(raw.replace(',', ',').strip(), fmt)
                            raw = dt.strftime('%m/%d/%Y')
                            break
                        except ValueError:
                            continue
                except Exception:
                    pass
            result['maturity_date'] = raw
            break

    # ── Loan Number ──
    for pattern in [
        r'Loan\s+(?:Number|#|No\.?)\s*[:\s]*(\w+)',
        r'Loan\s+#\s*(\d+)',
        r'LOAN\s+NUMBER\s*(\d+)',
    ]:
        m = re.search(pattern, text, re.IGNORECASE)
        if m:
            result['loan_number'] = m.group(1).strip()
            break

    # ── Lender ──
    # Try to identify lender from text
    lender_patterns = {
        'Colliers Mortgage': r'Colliers\s+Mortgage',
        'Trimont': r'Trimont',
        'PGIM': r'PGIM\s+Real\s+Estate',
        'CBRE': r'CBRE',
        'Grandbridge': r'Grandbridge',
        'Wells Fargo': r'Wells\s+Fargo',
        'KeyBank': r'KeyBank',
        'Berkadia': r'Berkadia',
        'Newmark': r'Newmark',
        'JLL': r'JLL\s+Real\s+Estate',
        'Fannie Mae': r'Fannie\s+Mae',
        'Freddie Mac': r'Freddie\s+Mac',
    }
    for lender_name, pattern in lender_patterns.items():
        if re.search(pattern, text, re.IGNORECASE):
            result['lender'] = lender_name
            break

    # If no lender found, check the invoice payee
    if not result['lender']:
        m = re.search(r'Name:\s*(.+?)(?:\n|$)', text)
        if m:
            payee = m.group(1).strip()
            if 'BREIT' in payee or 'Revantage' in payee.lower() or 'BRE ' in payee or 'BPP ' in payee:
                result['lender'] = 'Blackstone/BREIT'
            elif payee:
                result['lender'] = payee[:50]

    # ── Monthly Payment (from invoice total) ──
    for pattern in [
        r'TOTAL\s+(?:PAYMENT\s+)?DUE\s*\$?\s*([\d,]+(?:\.\d+)?)',
        r'Total\s+Due\s*\$?\s*([\d,]+(?:\.\d+)?)',
        r'(?:Current\s+)?Amount\s+Due\s*\$?\s*([\d,]+(?:\.\d+)?)',
    ]:
        m = re.search(pattern, text, re.IGNORECASE)
        if m:
            val = _clean_dollar(m.group(1))
            if val and val > 1000:
                result['monthly_payment'] = val
                break

    # ── Term & I/O (from Note / Loan Agreement key terms) ──
    # Amortization Period: 0 months → full-term I/O
    amort_m = re.search(r'Amortization\s+Period.*?(\d+)\s*months', text, re.IGNORECASE)
    # Calculate term from Effective Date → Scheduled Maturity Date
    # Fannie Mae: "Effective Date: As of <date>"; Freddie Mac: "Effective Date" and
    # "As of <date>" on separate lines. Anchor on "Effective Date" so we don't grab
    # an earlier unrelated "as of <date>" reference (e.g. a recital from a prior note).
    eff_m = re.search(
        r'Effective\s+Date["\s:]{0,20}(?:As\s+of\s+)?([A-Z][a-z]+ \d{1,2},?\s*\d{4})',
        text, re.IGNORECASE,
    )
    if not eff_m:
        eff_m = re.search(r'As\s+of\s+([A-Z][a-z]+ \d{1,2},?\s*\d{4})', text, re.IGNORECASE)
    mat_m = re.search(r'Scheduled\s+Maturity\s+Date["\s]*([A-Z][a-z]+ \d{1,2},?\s*\d{4})', text, re.IGNORECASE)
    if eff_m and mat_m:
        try:
            from datetime import datetime as _dt
            for fmt in ('%B %d, %Y', '%B %d %Y'):
                try:
                    eff_dt = _dt.strptime(eff_m.group(1).strip(), fmt)
                    break
                except ValueError:
                    eff_dt = None
            for fmt in ('%B %d, %Y', '%B %d %Y'):
                try:
                    mat_dt = _dt.strptime(mat_m.group(1).strip(), fmt)
                    break
                except ValueError:
                    mat_dt = None
            if eff_dt and mat_dt:
                if not result['loan_date']:
                    result['loan_date'] = eff_dt.strftime('%m/%d/%Y')
                term = (mat_dt.year - eff_dt.year) * 12 + (mat_dt.month - eff_dt.month)
                # Don't count partial month (e.g. Mar 31 → Apr 1 = 0, not 1)
                if mat_dt.day < eff_dt.day:
                    term -= 1
                if term > 0:
                    result['term_months'] = term
                    # If Amortization Period = 0, I/O for the full term
                    if amort_m and int(amort_m.group(1)) == 0:
                        result['io_months'] = term
        except Exception:
            pass
    # Partial I/O: look for explicit I/O month count
    if not result['io_months'] and amort_m and result['term_months']:
        amort = int(amort_m.group(1))
        if amort > 0 and amort < result['term_months']:
            result['io_months'] = result['term_months'] - amort

    # ── Prepayment (yield maintenance, defeasance, lockout) ──
    # Freddie Mac/Fannie Mae docs use ☑ before the selected option
    pm = re.search(r'☑\s*(Defeasance|Yield\s+Maintenance)', flat, re.IGNORECASE)
    if pm:
        result['prepayment_calc'] = pm.group(1).strip().title()
    if not result['prepayment_calc']:
        for pattern in [
            r'(?:Prepayment|Lockout).*?(Yield\s+Maintenance)',
            r'(?:Prepayment|Lockout).*?(Defeasance)',
        ]:
            pm = re.search(pattern, flat, re.IGNORECASE)
            if pm:
                result['prepayment_calc'] = pm.group(1).strip().title()
                break

    # ── Property name from PDF text (if not from filename) ──
    if not result['property_name']:
        m = re.search(r'Property\s+Name[:\s]*(.+?)(?:\n|$)', text, re.IGNORECASE)
        if m:
            result['property_name'] = m.group(1).strip()
    if not result['property_name']:
        # Try first line of text — loan docs often start with the property name
        first_line = (text.strip().split('\n') or [''])[0].strip()
        if first_line and len(first_line) < 60 and not re.match(r'^[\d$]', first_line):
            name = re.sub(r'^Olympus\s+', '', first_line, flags=re.IGNORECASE)
            result['property_name'] = name

    # ── Deep scan: search full PDF for Summary of Loan Terms schedule ──
    needs_deep = (not result['interest_rate'] or not result['maturity_date']
                  or not result['term_months'] or not result['prepayment_calc'])
    if needs_deep:
        terms = _extract_loan_terms_from_schedule(filepath)
        if terms.get('rate') and not result['interest_rate']:
            result['interest_rate'] = terms['rate']
        if terms.get('maturity') and not result['maturity_date']:
            result['maturity_date'] = terms['maturity']
        if terms.get('loan_date') and not result['loan_date']:
            result['loan_date'] = terms['loan_date']
        if terms.get('loan_amount') and not result['principal_balance']:
            result['principal_balance'] = terms['loan_amount']
        if terms.get('term_months') and not result['term_months']:
            result['term_months'] = terms['term_months']
        if terms.get('io_months') and not result['io_months']:
            result['io_months'] = terms['io_months']
        if terms.get('prepayment_calc') and not result['prepayment_calc']:
            result['prepayment_calc'] = terms['prepayment_calc']

    return result


def _fuzzy_match_property(name, db_properties):
    """Find the best matching property name in the DB."""
    if not name:
        return None

    name_lower = name.lower().strip()

    # Exact match first
    for prop in db_properties:
        if prop['property_name'].lower().strip() == name_lower:
            return prop

    # Contains match
    for prop in db_properties:
        db_name = prop['property_name'].lower().strip()
        if name_lower in db_name or db_name in name_lower:
            return prop

    # Partial word match — check if key words overlap
    name_words = set(re.findall(r'\w+', name_lower)) - {'the', 'at', 'on', 'of', 'apartments', 'apartment'}
    best_match = None
    best_score = 0
    for prop in db_properties:
        db_words = set(re.findall(r'\w+', prop['property_name'].lower())) - {'the', 'at', 'on', 'of', 'apartments', 'apartment'}
        overlap = len(name_words & db_words)
        if overlap > best_score and overlap >= max(1, len(name_words) // 2):
            best_score = overlap
            best_match = prop
    return best_match


def _update_db(parsed, cleared_props=None):
    """Update the database with parsed loan information.

    Args:
        parsed: dict with loan fields (property_name, principal_balance, etc.)
        cleared_props: optional set of property_ids already cleared in this batch.
            When provided (Excel imports), existing loans are deleted on first
            encounter so all rows get inserted fresh — supports multiple loans
            per property.
    """
    from django.db import connection

    property_name = parsed.get('property_name')
    if not property_name:
        return False

    try:
        with connection.cursor() as cursor:
            # Get all 3rd party properties for matching
            cursor.execute("""
                SELECT property_id, property_name, lender, current_total_loan_balance
                FROM analytics.dim_real_estate_owned_managed_property_stage
                WHERE disposition_date IS NULL
                ORDER BY property_name
            """)
            cols = [desc[0] for desc in cursor.description]
            all_props = [dict(zip(cols, row)) for row in cursor.fetchall()]

            # Try matching by property code first (most reliable)
            matched = None
            property_code = parsed.get('property_code')
            if property_code:
                for prop in all_props:
                    if prop['property_id'] == property_code:
                        matched = prop
                        break

            # Check name overrides (e.g. "Gilbert Heritage" → Cadia Crossing #350)
            if not matched:
                for override_name, override_id in _NAME_OVERRIDES.items():
                    if property_name and override_name.lower() in property_name.lower():
                        for prop in all_props:
                            if prop['property_id'] == override_id:
                                matched = prop
                                break
                        break

            # Fall back to fuzzy name matching
            if not matched:
                matched = _fuzzy_match_property(property_name, all_props)
            if not matched:
                logger.warning("No DB match for property: %s (code=%s)", property_name, property_code)
                return False

            prop_id = matched['property_id']
            prop_name = matched['property_name']

            # Update property_stage lender if not already set
            if parsed.get('lender') and not matched.get('lender'):
                cursor.execute("""
                    UPDATE analytics.dim_real_estate_owned_managed_property_stage
                    SET lender = %s WHERE property_id = %s
                """, [parsed['lender'], prop_id])

            # Upsert into loan_details
            balance = parsed.get('principal_balance')
            rate = parsed.get('interest_rate')
            lender = parsed.get('lender')
            maturity = parsed.get('maturity_date')
            term_months = parsed.get('term_months')
            io_months = parsed.get('io_months')
            prepayment_calc = parsed.get('prepayment_calc')

            if balance:
                from datetime import datetime as _dt
                mat_date = None
                if maturity:
                    try:
                        mat_date = _dt.strptime(maturity, '%m/%d/%Y').date()
                    except Exception:
                        pass

                # Excel imports: clear all existing loans for this property on first
                # encounter, then always insert — supports multiple loans per property
                if cleared_props is not None and prop_id not in cleared_props:
                    cursor.execute("""
                        DELETE FROM web_ai.real_estate_owned_managed_properties_loan_details
                        WHERE property_id = %s
                    """, [prop_id])
                    cleared_props.add(prop_id)

                if cleared_props is not None:
                    # Excel import: always insert (we cleared old rows above)
                    cursor.execute("""
                        INSERT INTO web_ai.real_estate_owned_managed_properties_loan_details
                        (property_id, property_name, agency, loan_amount, rate, maturity_date,
                         term_months, io_months, prepayment_calc,
                         current_loan_balance, is_sold, insert_at)
                        VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, false, NOW())
                    """, [
                        prop_id, prop_name, lender or '',
                        Decimal(str(balance)), str(rate) if rate else '',
                        mat_date, term_months, io_months, prepayment_calc or '',
                        Decimal(str(balance)),
                    ])
                else:
                    # PDF import: upsert by (property_id, agency)
                    lender_key = (lender or '').strip()
                    cursor.execute("""
                        SELECT property_id FROM web_ai.real_estate_owned_managed_properties_loan_details
                        WHERE property_id = %s AND COALESCE(LTRIM(RTRIM(agency)), '') = %s
                    """, [prop_id, lender_key])
                    existing = cursor.fetchone()

                    if existing:
                        loan_updates = ["current_loan_balance = %s"]
                        loan_params = [Decimal(str(balance))]
                        if rate:
                            loan_updates.append("rate = %s")
                            loan_params.append(str(rate))
                        if mat_date:
                            loan_updates.append("maturity_date = %s")
                            loan_params.append(mat_date)
                        if term_months:
                            loan_updates.append("term_months = %s")
                            loan_params.append(term_months)
                        if io_months:
                            loan_updates.append("io_months = %s")
                            loan_params.append(io_months)
                        if prepayment_calc:
                            loan_updates.append("prepayment_calc = %s")
                            loan_params.append(prepayment_calc)
                        loan_params.extend([prop_id, lender_key])
                        cursor.execute(f"""
                            UPDATE web_ai.real_estate_owned_managed_properties_loan_details
                            SET {', '.join(loan_updates)}
                            WHERE property_id = %s AND COALESCE(LTRIM(RTRIM(agency)), '') = %s
                        """, loan_params)
                    else:
                        cursor.execute("""
                            INSERT INTO web_ai.real_estate_owned_managed_properties_loan_details
                            (property_id, property_name, agency, loan_amount, rate, maturity_date,
                             term_months, io_months, prepayment_calc,
                             current_loan_balance, is_sold, insert_at)
                            VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, false, NOW())
                        """, [
                            prop_id, prop_name, lender or '',
                            Decimal(str(balance)), str(rate) if rate else '',
                            mat_date, term_months, io_months, prepayment_calc or '',
                            Decimal(str(balance)),
                        ])

            # No balance but has supplementary fields — update existing record if one exists
            if not balance and (term_months or io_months or prepayment_calc):
                supp_updates = []
                supp_params = []
                if term_months:
                    supp_updates.append("term_months = %s")
                    supp_params.append(term_months)
                if io_months:
                    supp_updates.append("io_months = %s")
                    supp_params.append(io_months)
                if prepayment_calc:
                    supp_updates.append("prepayment_calc = %s")
                    supp_params.append(prepayment_calc)
                if supp_updates:
                    supp_params.append(prop_id)
                    cursor.execute(f"""
                        UPDATE web_ai.real_estate_owned_managed_properties_loan_details
                        SET {', '.join(supp_updates)}
                        WHERE property_id = %s
                    """, supp_params)

            # Recalculate total loan balance from all loan_details rows for this property
            cursor.execute("""
                SELECT COALESCE(SUM(current_loan_balance), 0)
                FROM web_ai.real_estate_owned_managed_properties_loan_details
                WHERE property_id = %s
            """, [prop_id])
            total_balance = cursor.fetchone()[0]
            if total_balance:
                cursor.execute("""
                    UPDATE analytics.dim_real_estate_owned_managed_property_stage
                    SET current_total_loan_balance = %s
                    WHERE property_id = %s
                """, [total_balance, prop_id])

            # Store matched IDs back into parsed dict for Portfolio write-back
            parsed['_matched_prop_id'] = prop_id
            parsed['_matched_prop_name'] = prop_name

            logger.info("Updated loan for %s (matched: %s): balance=%s, rate=%s, lender=%s",
                        property_name, prop_name, balance, rate, lender)
            return True

    except Exception as exc:
        logger.error("DB update failed for %s: %s", property_name, exc)
        import traceback
        traceback.print_exc()
        return False


# ── Excel loan file parsing ────────────────────────────────────────────

# Keyword maps for flexible column header sniffing
_COL_KEYWORDS = {
    'property_name': ['asset name', 'property name', 'debt description'],
    'property_id':   ['property id', 'property #', 'prop id'],
    'balance':       ['ending principal balance', 'current loan balance',
                      'current balance', 'loan balance', 'balance'],
    'rate':          ['fixed coupon', 'coupon', 'interest rate', 'rate'],
    'maturity':      ['contractual maturity date', 'maturity date', 'maturity'],
    'loan_date':     ['loan date', 'origination date', 'closing date',
                      'effective date', 'note date', 'funding date'],
    'lender':        ['agency', 'lender', 'servicer'],
    'loan_amount':   ['loan amount', 'original balance', 'orig loan'],
    'fixed_float':   ['fixed / floating', 'fixed/floating', 'type'],
    'floating_index': ['floating index', 'floating rate index', 'index'],
}

# Names that indicate portfolio-level rows, not individual properties
_SKIP_KEYWORDS = [
    'BREIT', 'Credit Facility', 'Revolver', 'Term Loan', 'MCFA',
    'Praedium', 'Project ', 'Olympus 2-Pack', 'Rapids Multifamily',
    'Badger Multifamily Portfolio', 'Badger Multifamily - Term',
]

# Manual name → property_id overrides for names that don't fuzzy-match
_NAME_OVERRIDES = {
    'Badger Multifamily - Avenue 25': 362,
    'Badger Multifamily - Cielo': 318,
    'Gilbert Heritage': 350,  # Cadia Crossing
}


def _sniff_excel_columns(header_row):
    """Map column indices to semantic fields by matching header keywords."""
    col_map = {}
    for idx, cell in enumerate(header_row):
        if not cell:
            continue
        cell_lower = str(cell).lower().strip()
        for field, keywords in _COL_KEYWORDS.items():
            if field in col_map:
                continue
            for kw in keywords:
                if kw in cell_lower:
                    # "Contractual Maturity Year" shouldn't match maturity — need the date column
                    if field == 'maturity' and 'year' in cell_lower:
                        continue
                    col_map[field] = idx
                    break
    return col_map


def _parse_loan_excel(filepath, filename):
    """Parse an Excel loan data file. Returns list of parsed loan dicts."""
    import openpyxl

    try:
        wb = openpyxl.load_workbook(filepath, read_only=True)
    except Exception as exc:
        logger.warning("Could not open Excel %s: %s", filename, exc)
        return []

    results = []
    for sheet_name in wb.sheetnames:
        ws = wb[sheet_name]
        rows = list(ws.iter_rows(values_only=True))
        if len(rows) < 2:
            continue

        # Find the header row (first row with at least 3 non-empty cells)
        header_idx = None
        for i, row in enumerate(rows[:5]):
            non_empty = sum(1 for c in row if c)
            if non_empty >= 3:
                header_idx = i
                break
        if header_idx is None:
            continue

        col_map = _sniff_excel_columns(rows[header_idx])
        if 'balance' not in col_map and 'loan_amount' not in col_map:
            continue  # Not a loan data sheet

        name_idx = col_map.get('property_name')
        id_idx = col_map.get('property_id')
        bal_idx = col_map.get('balance', col_map.get('loan_amount'))
        rate_idx = col_map.get('rate')
        mat_idx = col_map.get('maturity')
        ld_idx = col_map.get('loan_date')
        lender_idx = col_map.get('lender')
        ff_idx = col_map.get('fixed_float')
        fi_idx = col_map.get('floating_index')

        for row in rows[header_idx + 1:]:
            name_val = row[name_idx] if name_idx is not None and name_idx < len(row) else None
            if not name_val:
                continue

            name_str = str(name_val)
            # Skip portfolio-level rows
            if any(kw in name_str for kw in _SKIP_KEYWORDS):
                continue

            # Get balance
            raw_bal = row[bal_idx] if bal_idx is not None and bal_idx < len(row) else None
            balance = None
            if raw_bal is not None:
                try:
                    balance = abs(float(raw_bal))
                    if balance < 100000:
                        balance = None
                except (ValueError, TypeError):
                    pass

            # Get rate — try fixed coupon first, fall back to floating index description
            rate = None
            if rate_idx is not None and rate_idx < len(row):
                raw_rate = row[rate_idx]
                if raw_rate is not None:
                    try:
                        r = float(raw_rate)
                        rate = r * 100 if r < 1 else r
                        if rate <= 0 or rate > 20:
                            rate = None
                    except (ValueError, TypeError):
                        pass
            if rate is None and fi_idx is not None and fi_idx < len(row):
                raw_fi = row[fi_idx]
                if raw_fi:
                    rate = str(raw_fi).strip()  # e.g. "1 mo. USD-SOFR CME Term"

            # Get maturity
            maturity = None
            if mat_idx is not None and mat_idx < len(row):
                raw_mat = row[mat_idx]
                if raw_mat is not None:
                    if hasattr(raw_mat, 'strftime'):
                        maturity = raw_mat.strftime('%m/%d/%Y')
                    else:
                        maturity = str(raw_mat)

            # Get loan date (origination/closing/effective)
            loan_date = None
            if ld_idx is not None and ld_idx < len(row):
                raw_ld = row[ld_idx]
                if raw_ld is not None:
                    if hasattr(raw_ld, 'strftime'):
                        loan_date = raw_ld.strftime('%m/%d/%Y')
                    else:
                        loan_date = str(raw_ld).strip() or None

            # Get lender
            lender = None
            if lender_idx is not None and lender_idx < len(row):
                raw_lender = row[lender_idx]
                if raw_lender:
                    lender = str(raw_lender).strip()

            # Property code from ID column or name prefix
            property_code = None
            if id_idx is not None and id_idx < len(row) and row[id_idx]:
                try:
                    property_code = int(row[id_idx])
                except (ValueError, TypeError):
                    pass

            # Capture loan type suffix before stripping (e.g. Senior, Supplemental, Mezzanine)
            loan_type_match = re.search(r'-\s*(Fixed|Floating|Senior|Supplemental|Mezzanine)',
                                        name_str, flags=re.IGNORECASE)
            loan_type = loan_type_match.group(1).strip().title() if loan_type_match else None

            # Clean up property name: strip suffixes like " - Fixed", " (assumed)"
            clean_name = re.split(r'\s*-\s*(?:Fixed|Floating|Senior|Supplemental|Mezzanine)',
                                  name_str, flags=re.IGNORECASE)[0]
            clean_name = re.sub(r'\s*\(.*?\)\s*$', '', clean_name).strip()

            results.append({
                'property_name': clean_name,
                'property_code': property_code,
                'filename': filename,
                'principal_balance': balance,
                'interest_rate': rate,
                'maturity_date': maturity,
                'loan_date': loan_date,
                'lender': lender,
                'loan_type': loan_type,
                'loan_number': None,
                'monthly_payment': None,
                'escrow_balance': None,
                '_from_excel': True,
            })

    wb.close()
    logger.info("Parsed %d loan rows from Excel %s", len(results), filename)
    return results


# ── Portfolio Excel write-back ─────────────────────────────────────────

def _load_pending_updates():
    """Load any pending portfolio updates from a previous locked run."""
    if not os.path.exists(PENDING_FILE):
        return []
    try:
        with open(PENDING_FILE, 'r') as f:
            return json.load(f)
    except Exception:
        return []


def _save_pending_updates(updates):
    """Save updates to JSON for retry on next run."""
    try:
        with open(PENDING_FILE, 'w') as f:
            json.dump(updates, f, default=str)
        logger.info("Saved %d pending portfolio updates to %s", len(updates), PENDING_FILE)
    except Exception as exc:
        logger.error("Failed to save pending updates: %s", exc)


def _update_portfolio_excel(all_updates):
    """Write loan data back to the Portfolio Excel (both sheets)."""
    if not all_updates:
        return False

    import openpyxl

    # Check for lock file
    excel_dir = os.path.dirname(PORTFOLIO_EXCEL)
    excel_name = os.path.basename(PORTFOLIO_EXCEL)
    lock_file = os.path.join(excel_dir, '~$' + excel_name)

    if os.path.exists(lock_file):
        logger.warning("Portfolio Excel is open (lock file detected). Saving pending updates.")
        _save_pending_updates(all_updates)
        return False

    try:
        wb = openpyxl.load_workbook(PORTFOLIO_EXCEL)
    except PermissionError:
        logger.warning("Portfolio Excel locked (PermissionError). Saving pending updates.")
        _save_pending_updates(all_updates)
        return False
    except Exception as exc:
        logger.error("Could not open Portfolio Excel: %s", exc)
        return False

    # Build lookup: prop_id -> best update (prefer the one with balance)
    update_map = {}
    for u in all_updates:
        pid = u.get('prop_id')
        if not pid:
            continue
        existing = update_map.get(pid)
        if not existing or (u.get('balance') and not existing.get('balance')):
            # Carry forward any fields the new payload is missing
            if existing:
                for k, v in existing.items():
                    if v and not u.get(k):
                        u[k] = v
            update_map[pid] = u
        else:
            # Fill in missing fields on the kept entry
            for k, v in u.items():
                if v and not existing.get(k):
                    existing[k] = v

    try:
        _write_portfolio_sheet(wb, update_map)
        _write_loan_list_sheet(wb, update_map)
        wb.save(PORTFOLIO_EXCEL)
        logger.info("Portfolio Excel updated with %d properties", len(update_map))
        # Clear pending file on success
        if os.path.exists(PENDING_FILE):
            os.remove(PENDING_FILE)
        return True
    except PermissionError:
        logger.warning("Portfolio Excel save failed (PermissionError). Saving pending updates.")
        _save_pending_updates(all_updates)
        return False
    except Exception as exc:
        logger.error("Portfolio Excel write failed: %s", exc)
        return False
    finally:
        wb.close()


def _write_portfolio_sheet(wb, update_map):
    """Update the Portfolio sheet: Current Total Loan Balance (col S) and Lender (col P)."""
    if 'Portfolio' not in wb.sheetnames:
        return

    ws = wb['Portfolio']
    # Build prop_id -> row number lookup (col A = property_id)
    id_to_row = {}
    for row_num in range(2, ws.max_row + 1):
        cell_val = ws.cell(row=row_num, column=1).value
        if cell_val is not None:
            try:
                id_to_row[int(cell_val)] = row_num
            except (ValueError, TypeError):
                pass

    updated = 0
    for pid, data in update_map.items():
        row = id_to_row.get(pid)
        if not row:
            continue
        if data.get('balance'):
            ws.cell(row=row, column=19, value=data['balance'])  # Col S = Current Total Loan Balance
        if data.get('lender'):
            current_lender = ws.cell(row=row, column=16).value  # Col P = Lender
            if not current_lender:
                ws.cell(row=row, column=16, value=data['lender'])
        updated += 1

    logger.info("Portfolio sheet: %d rows updated", updated)


def _coerce_date(val):
    """Convert string or datetime-like value to a datetime suitable for Excel."""
    if val is None:
        return None
    if hasattr(val, 'strftime'):
        return val
    s = str(val).strip()
    if not s:
        return None
    from datetime import datetime
    for fmt in ('%m/%d/%Y', '%Y-%m-%d', '%m/%d/%y',
                '%B %d, %Y', '%b %d, %Y', '%B %d %Y', '%b %d %Y'):
        try:
            return datetime.strptime(s, fmt)
        except ValueError:
            continue
    return None


def _write_loan_list_sheet(wb, update_map):
    """Update the Loan List sheet: balance, rate, maturity, agency."""
    if 'Loan List' not in wb.sheetnames:
        return

    ws = wb['Loan List']
    # Build prop_id -> row number lookup (col A = property_id)
    id_to_row = {}
    for row_num in range(2, ws.max_row + 1):
        cell_val = ws.cell(row=row_num, column=1).value
        if cell_val is not None:
            try:
                id_to_row[int(cell_val)] = row_num
            except (ValueError, TypeError):
                pass

    updated = 0
    appended = 0
    for pid, data in update_map.items():
        row = id_to_row.get(pid)
        if row:
            # Update existing row
            if data.get('balance'):
                ws.cell(row=row, column=11, value=data['balance'])  # Col K = Current Loan Balance
            if data.get('rate'):
                rate_val = data['rate']
                # Store as decimal fraction (0.0387) to match existing format
                if rate_val > 1:
                    rate_val = rate_val / 100
                ws.cell(row=row, column=6, value=rate_val)  # Col F = Rate
            if data.get('maturity'):
                mat = data['maturity']
                if isinstance(mat, str):
                    try:
                        from datetime import datetime
                        mat = datetime.strptime(mat, '%m/%d/%Y')
                    except Exception:
                        pass
                if hasattr(mat, 'strftime'):
                    ws.cell(row=row, column=7, value=mat)  # Col G = Maturity Date
            if data.get('loan_date') and not ws.cell(row=row, column=3).value:
                ld = _coerce_date(data['loan_date'])
                if ld is not None:
                    ws.cell(row=row, column=3, value=ld)  # Col C = Loan Date
            if data.get('lender'):
                ws.cell(row=row, column=4, value=data['lender'])  # Col D = Agency
            updated += 1
        else:
            # Append new row
            new_row = ws.max_row + 1
            ws.cell(row=new_row, column=1, value=pid)
            ws.cell(row=new_row, column=2, value=data.get('prop_name', ''))
            if data.get('loan_date'):
                ld = _coerce_date(data['loan_date'])
                if ld is not None:
                    ws.cell(row=new_row, column=3, value=ld)  # Col C = Loan Date
            if data.get('lender'):
                ws.cell(row=new_row, column=4, value=data['lender'])
            if data.get('balance'):
                ws.cell(row=new_row, column=5, value=data['balance'])  # Loan Amount
                ws.cell(row=new_row, column=11, value=data['balance'])  # Current Balance
            if data.get('rate'):
                rate_val = data['rate'] / 100 if data['rate'] > 1 else data['rate']
                ws.cell(row=new_row, column=6, value=rate_val)
            if data.get('maturity'):
                mat = data['maturity']
                if isinstance(mat, str):
                    try:
                        from datetime import datetime
                        mat = datetime.strptime(mat, '%m/%d/%Y')
                    except Exception:
                        pass
                if hasattr(mat, 'strftime'):
                    ws.cell(row=new_row, column=7, value=mat)
            appended += 1

    logger.info("Loan List sheet: %d updated, %d appended", updated, appended)
