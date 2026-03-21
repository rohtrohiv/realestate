"""
Loan document scanner — reads PDF loan statements from Z:/Acquisitions/Loans/
and extracts loan details to update the database.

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


def scan_and_update_loans():
    """Main entry point. Scan PDFs, parse loan info, update DB, move to Completed/."""
    if not os.path.isdir(LOAN_DIR):
        logger.warning("Loan directory not accessible: %s", LOAN_DIR)
        return {'processed': 0, 'updated': 0, 'errors': []}

    pdf_files = [f for f in os.listdir(LOAN_DIR)
                 if f.lower().endswith('.pdf') and os.path.isfile(os.path.join(LOAN_DIR, f))]

    if not pdf_files:
        return {'processed': 0, 'updated': 0, 'errors': []}

    results = {'processed': 0, 'updated': 0, 'errors': [], 'details': []}

    for filename in sorted(pdf_files):
        filepath = os.path.join(LOAN_DIR, filename)
        try:
            parsed = _parse_loan_pdf(filepath, filename)
            if parsed and parsed.get('property_name'):
                updated = _update_db(parsed)
                results['details'].append({
                    'file': filename,
                    'property': parsed['property_name'],
                    'balance': parsed.get('principal_balance'),
                    'rate': parsed.get('interest_rate'),
                    'updated_db': updated,
                })
                if updated:
                    results['updated'] += 1
                results['processed'] += 1
                # Move to completed
                _move_to_completed(filepath, filename)
            else:
                results['errors'].append(f"{filename}: could not extract property name")
                # Still move it so it doesn't block future scans
                _move_to_completed(filepath, filename)
        except Exception as exc:
            logger.warning("Failed to parse %s: %s", filename, exc)
            results['errors'].append(f"{filename}: {exc}")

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
        return None

    property_name = _parse_property_from_filename(filename)
    result = {
        'property_name': property_name,
        'filename': filename,
        'principal_balance': None,
        'interest_rate': None,
        'maturity_date': None,
        'lender': None,
        'loan_number': None,
        'monthly_payment': None,
        'escrow_balance': None,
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
    ]:
        m = re.search(pattern, text, re.IGNORECASE)
        if m:
            result['maturity_date'] = m.group(1).strip()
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

    # ── Property name from PDF text (if not from filename) ──
    if not result['property_name']:
        m = re.search(r'Property\s+Name[:\s]*(.+?)(?:\n|$)', text, re.IGNORECASE)
        if m:
            result['property_name'] = m.group(1).strip()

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


def _update_db(parsed):
    """Update the database with parsed loan information."""
    from django.db import connection

    property_name = parsed.get('property_name')
    if not property_name:
        return False

    try:
        with connection.cursor() as cursor:
            # Get all 3rd party properties for matching
            cursor.execute("""
                SELECT property_id, property_name, lender, current_total_loan_balance
                FROM web_ai.real_estate_owned_managed_property_stage
                WHERE disposition_date IS NULL
                ORDER BY property_name
            """)
            cols = [desc[0] for desc in cursor.description]
            all_props = [dict(zip(cols, row)) for row in cursor.fetchall()]

            matched = _fuzzy_match_property(property_name, all_props)
            if not matched:
                logger.warning("No DB match for property: %s", property_name)
                return False

            prop_id = matched['property_id']
            prop_name = matched['property_name']

            # Update property_stage with loan info
            updates = []
            params = []
            if parsed.get('principal_balance'):
                updates.append("current_total_loan_balance = %s")
                params.append(Decimal(str(parsed['principal_balance'])))
            if parsed.get('lender') and not matched.get('lender'):
                updates.append("lender = %s")
                params.append(parsed['lender'])
            if parsed.get('interest_rate'):
                # Store LTV isn't rate, but we can update lender
                pass

            if updates:
                params.append(prop_id)
                cursor.execute(f"""
                    UPDATE web_ai.real_estate_owned_managed_property_stage
                    SET {', '.join(updates)}
                    WHERE property_id = %s
                """, params)

            # Upsert into loan_details
            balance = parsed.get('principal_balance')
            rate = parsed.get('interest_rate')
            lender = parsed.get('lender')
            maturity = parsed.get('maturity_date')

            if balance:
                # Check if loan record exists
                cursor.execute("""
                    SELECT property_id FROM web_ai.real_estate_owned_managed_properties_loan_details
                    WHERE property_id = %s
                """, [prop_id])
                existing = cursor.fetchone()

                if existing:
                    # Update existing
                    loan_updates = ["current_loan_balance = %s"]
                    loan_params = [Decimal(str(balance))]
                    if rate:
                        loan_updates.append("rate = %s")
                        loan_params.append(str(rate))
                    if lender:
                        loan_updates.append("agency = %s")
                        loan_params.append(lender)
                    if maturity:
                        try:
                            from datetime import datetime
                            mat_date = datetime.strptime(maturity, '%m/%d/%Y').date()
                            loan_updates.append("maturity_date = %s")
                            loan_params.append(mat_date)
                        except Exception:
                            pass
                    loan_params.append(prop_id)
                    cursor.execute(f"""
                        UPDATE web_ai.real_estate_owned_managed_properties_loan_details
                        SET {', '.join(loan_updates)}
                        WHERE property_id = %s
                    """, loan_params)
                else:
                    # Insert new
                    mat_date = None
                    if maturity:
                        try:
                            from datetime import datetime
                            mat_date = datetime.strptime(maturity, '%m/%d/%Y').date()
                        except Exception:
                            pass
                    cursor.execute("""
                        INSERT INTO web_ai.real_estate_owned_managed_properties_loan_details
                        (property_id, property_name, agency, loan_amount, rate, maturity_date,
                         current_loan_balance, is_sold, insert_at)
                        VALUES (%s, %s, %s, %s, %s, %s, %s, false, NOW())
                    """, [
                        prop_id, prop_name, lender or '',
                        Decimal(str(balance)), str(rate) if rate else '',
                        mat_date, Decimal(str(balance)),
                    ])

            logger.info("Updated loan for %s (matched: %s): balance=%s, rate=%s",
                        property_name, prop_name, balance, rate)
            return True

    except Exception as exc:
        logger.error("DB update failed for %s: %s", property_name, exc)
        import traceback
        traceback.print_exc()
        return False
