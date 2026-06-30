"""Twilio SMS/MMS webhook for expense receipt uploads.

When an employee texts a photo of a receipt to the Twilio number:
1. Twilio sends the MMS to this webhook
2. We match the sender's phone to an employee via Azure AD
3. Create a draft expense with the receipt attached
4. Reply with confirmation or error

Setup:
    1. Set TWILIO_ACCOUNT_SID, TWILIO_AUTH_TOKEN, TWILIO_PHONE_NUMBER in .env
    2. In Twilio console, set the webhook URL to: https://olympusproperty.ai/api/sms-receipt/
    3. Method: POST
"""
import os
import urllib.request
from datetime import date
from django.http import HttpResponse
from django.views.decorators.csrf import csrf_exempt
from django.views.decorators.http import require_POST
from django.core.files.base import ContentFile
from django.contrib.auth.models import User

# Twilio credentials from environment
TWILIO_AUTH_TOKEN = os.getenv('TWILIO_AUTH_TOKEN', '')
TWILIO_PHONE_NUMBER = os.getenv('TWILIO_PHONE_NUMBER', '')


def _twiml_reply(message: str) -> HttpResponse:
    """Return a TwiML response that sends an SMS reply."""
    import html as _html
    xml = (
        '<?xml version="1.0" encoding="UTF-8"?>'
        f'<Response><Message>{_html.escape(message)}</Message></Response>'
    )
    return HttpResponse(xml, content_type='text/xml')


def _twiml_ack() -> HttpResponse:
    """Empty TwiML — acknowledges Twilio instantly with no auto-reply.

    Used when we'll send the real answer as a follow-up SMS from a background
    thread, so the webhook never risks Twilio's ~15s timeout (which would leave
    the user with no reply at all)."""
    return HttpResponse('<?xml version="1.0" encoding="UTF-8"?><Response></Response>',
                        content_type='text/xml')


def _send_sms(account_sid: str, to: str, body: str) -> None:
    """Send an outbound SMS via the Twilio REST API (used for follow-up replies)."""
    import base64
    import urllib.parse
    if not (account_sid and TWILIO_AUTH_TOKEN and TWILIO_PHONE_NUMBER):
        print('[SMS] cannot send follow-up — missing TWILIO_ACCOUNT_SID/AUTH_TOKEN/PHONE_NUMBER')
        return
    url = f'https://api.twilio.com/2010-04-01/Accounts/{account_sid}/Messages.json'
    payload = urllib.parse.urlencode({'From': TWILIO_PHONE_NUMBER, 'To': to, 'Body': body}).encode()
    creds = base64.b64encode(f'{account_sid}:{TWILIO_AUTH_TOKEN}'.encode()).decode()
    req = urllib.request.Request(url, data=payload, headers={
        'Authorization': f'Basic {creds}',
        'Content-Type': 'application/x-www-form-urlencoded',
        'User-Agent': 'OlympusProperty/1.0',
    })
    try:
        with urllib.request.urlopen(req, timeout=15) as resp:
            resp.read()
    except Exception as e:
        print(f'[SMS] follow-up send failed: {e}')


def _normalize_phone(phone: str) -> str:
    """Strip a phone number to just digits."""
    return ''.join(c for c in phone if c.isdigit())


def _get_registered_user(phone: str):
    """Look up a registered user for this phone number. Returns (User, display_name) or (None, None)."""
    from dashboard.models import SmsPhoneRegistry
    from django.utils import timezone
    digits = _normalize_phone(phone)[-10:]
    try:
        reg = SmsPhoneRegistry.objects.select_related('user').get(phone_digits=digits, verified=True)
        reg.last_used_at = timezone.now()
        reg.save(update_fields=['last_used_at'])
        return reg.user, reg.display_name or reg.user.get_full_name() or reg.user.email
    except SmsPhoneRegistry.DoesNotExist:
        return None, None


def _register_phone_verified(phone: str, user, display_name: str = ''):
    """Register and verify a phone number to a user in the DB."""
    from dashboard.models import SmsPhoneRegistry
    digits = _normalize_phone(phone)[-10:]
    SmsPhoneRegistry.objects.update_or_create(
        phone_digits=digits,
        defaults={
            'user': user,
            'display_name': display_name or user.get_full_name() or user.email,
            'verified': True,
            'verification_code': '',
        }
    )


def _find_user_by_phone(phone: str):
    """Look up a Django User by phone number.

    First checks the local registration cache, then falls back to Azure AD.
    Returns (User, display_name) or (None, None).
    """
    from dashboard.graph_api import _graph
    digits = _normalize_phone(phone)
    if len(digits) == 11 and digits.startswith('1'):
        digits = digits[1:]

    # 1. Check DB phone registry
    reg_user, reg_name = _get_registered_user(phone)
    if reg_user:
        return reg_user, reg_name

    # 2. Fall back to Azure AD phone lookup
    try:
        users = []
        result = _graph('/users', {
            '$select': 'displayName,mail,mobilePhone,businessPhones',
            '$top': 999,
        })
        for u in result.get('value', []):
            mobile = _normalize_phone(u.get('mobilePhone') or '')
            if mobile and (mobile == digits or mobile.endswith(digits[-10:])):
                users = [u]
                break
            for bp in (u.get('businessPhones') or []):
                bp_digits = _normalize_phone(bp)
                if bp_digits and (bp_digits == digits or bp_digits.endswith(digits[-10:])):
                    users = [u]
                    break
            if users:
                break

        if users:
            email = users[0].get('mail', '')
            display = users[0].get('displayName', '')
            if email:
                try:
                    django_user = User.objects.get(email__iexact=email)
                    return django_user, display
                except User.DoesNotExist:
                    try:
                        django_user = User.objects.get(username__iexact=email.split('@')[0])
                        return django_user, display
                    except User.DoesNotExist:
                        pass
    except Exception as e:
        print(f'[SMS] Phone lookup error: {e}')

    return None, None


class _StripAuthOnRedirect(urllib.request.HTTPRedirectHandler):
    """Follow redirects but DROP the Twilio Basic-auth header first.

    Twilio's media REST endpoint (api.twilio.com/.../Media/ME...) responds with
    a 30x redirect to a pre-signed storage host (S3 / GCS). urllib re-sends the
    Authorization header to that host by default, and the storage backend 403s
    on the unexpected header — which surfaced to the user as "trouble saving
    your receipt". Stripping the header on the cross-host hop fixes it.
    """
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        new = super().redirect_request(req, fp, code, msg, headers, newurl)
        if new is not None:
            try:
                new.remove_header('Authorization')
            except Exception:
                pass
            for h in list(getattr(new, 'headers', {})):
                if h.lower() == 'authorization':
                    del new.headers[h]
        return new


def _download_media(media_url: str, account_sid: str, fallback_url: str = '') -> tuple:
    """Download an MMS media file from Twilio. Returns (content_bytes, content_type, filename).

    Tries the canonical REST URL first, then the original CDN URL Twilio sent,
    each with auth-stripping redirect handling.
    """
    import base64
    import time

    auth_token = TWILIO_AUTH_TOKEN
    if not auth_token:
        raise RuntimeError('TWILIO_AUTH_TOKEN is not set on this server — cannot authenticate to Twilio media.')
    credentials = base64.b64encode(f'{account_sid}:{auth_token}'.encode()).decode()
    opener = urllib.request.build_opener(_StripAuthOnRedirect)

    candidates = [u for u in (media_url, fallback_url) if u]
    seen = set()
    candidates = [u for u in candidates if not (u in seen or seen.add(u))]
    last_err = None

    for url in candidates:
        for attempt in range(3):
            try:
                req = urllib.request.Request(url, headers={
                    'Authorization': f'Basic {credentials}',
                    'User-Agent': 'OlympusProperty/1.0',
                })
                with opener.open(req, timeout=30) as resp:
                    content_type = resp.headers.get('Content-Type', 'application/octet-stream')
                    data = resp.read()
                    if not data:
                        raise RuntimeError('empty media body')
                    ext_map = {
                        'image/jpeg': '.jpg', 'image/png': '.png', 'image/gif': '.gif',
                        'image/heic': '.heic', 'application/pdf': '.pdf',
                    }
                    ext = ext_map.get(content_type.split(';')[0].strip(), '.bin')
                    filename = f'receipt_{date.today().strftime("%Y%m%d")}_{os.urandom(4).hex()}{ext}'
                    return data, content_type, filename
            except Exception as e:
                last_err = e
                print(f'[SMS] Download attempt {attempt + 1} for {url[:80]} failed: {e}')
                if attempt < 2:
                    time.sleep(1)
    raise last_err or RuntimeError('media download failed')


def _read_receipt_with_vision(image_data: bytes, content_type: str) -> dict:
    """Use Claude Vision to extract vendor, amount, date, and description from a receipt image.

    Returns dict with keys: vendor, amount, expense_date, description, category
    All values may be empty strings or 0 if not readable.
    """
    import anthropic
    import json as _json

    try:
        # Map content type to Claude's expected media type
        media_type = content_type if content_type in ('image/jpeg', 'image/png', 'image/gif', 'image/webp') else 'image/jpeg'
        import base64
        b64_image = base64.b64encode(image_data).decode('utf-8')

        client = anthropic.Anthropic()
        message = client.messages.create(
            model='claude-haiku-4-5-20251001',
            max_tokens=500,
            messages=[{
                'role': 'user',
                'content': [
                    {
                        'type': 'image',
                        'source': {
                            'type': 'base64',
                            'media_type': media_type,
                            'data': b64_image,
                        },
                    },
                    {
                        'type': 'text',
                        'text': (
                            'Read this receipt image. Extract the following and return ONLY valid JSON, no other text:\n'
                            '{\n'
                            '  "vendor": "store/restaurant name",\n'
                            '  "amount": 0.00,\n'
                            '  "expense_date": "YYYY-MM-DD",\n'
                            '  "description": "brief description of purchase",\n'
                            '  "category": "one of: meals, travel, office, maintenance, technology, marketing, professional, other"\n'
                            '}\n'
                            'If you cannot read a field, use empty string for text or 0 for amount. '
                            'For the date, use today if not readable.'
                        ),
                    },
                ],
            }],
        )

        text = message.content[0].text.strip()
        # Parse JSON from response (handle markdown code blocks)
        if text.startswith('```'):
            text = text.split('\n', 1)[1].rsplit('```', 1)[0].strip()
        result = _json.loads(text)

        # Validate and clean
        return {
            'vendor': str(result.get('vendor', ''))[:255],
            'amount': float(result.get('amount', 0) or 0),
            'expense_date': str(result.get('expense_date', ''))[:10],
            'description': str(result.get('description', ''))[:500],
            'category': str(result.get('category', 'other'))[:30],
        }
    except Exception as e:
        print(f'[SMS] Vision OCR error: {e}')
        return {'vendor': '', 'amount': 0, 'expense_date': '', 'description': '', 'category': 'other'}


def _all_properties():
    """[(code, name)] of active properties + the two Home Office entities, matching
    the expense portal's picker source (vw_property_source_of_truth)."""
    from django.db import connection
    props = [('001', 'Home Office'), ('100', 'Home Office')]
    try:
        with connection.cursor() as cur:
            cur.execute("""
                SELECT DISTINCT property_code, community_name
                FROM web_ai.vw_property_source_of_truth
                WHERE original_sold_date IS NULL
                ORDER BY community_name
            """)
            for code, name in cur.fetchall():
                if name:
                    props.append((str(code), name))
    except Exception as e:
        print(f'[SMS] property list error: {e}')
    return props


def _match_property(text, props):
    """Best-effort match of free text to a (code, name). Returns the tuple or None."""
    q = (text or '').strip().lower()
    if not q:
        return None
    for code, name in props:
        if name.lower() == q or code.lower() == q:
            return (code, name)
    cands = [(c, n) for c, n in props if n.lower().startswith(q)]
    if not cands:
        cands = [(c, n) for c, n in props if q in n.lower()]
    if not cands:
        # token overlap: any word of the query starts a word in the name
        words = [w for w in re_split_words(q) if len(w) >= 3]
        cands = [(c, n) for c, n in props
                 if any(nw.startswith(w) for w in words for nw in n.lower().split())]
    if not cands:
        return None
    # Prefer the shortest (closest) name when multiple match.
    return sorted(cands, key=lambda x: len(x[1]))[0]


def re_split_words(s):
    import re
    return [w for w in re.split(r'[^a-z0-9]+', s.lower()) if w]


_SKIP_WORDS = {'skip', 'no', 'later', 'none', 'n', 'nope', 'nah'}
_CONVO_TTL = 6 * 3600


def _match_gl(text):
    """Map free text to a (code, name) GL tuple. Accepts a code ('5645'), an
    account-name fragment ('travel'), or a 'what it was for' phrase (heuristic)."""
    from dashboard.views import EXPENSE_GL_CODES as CODES
    from dashboard.expense_gl_vendor_map import suggest_gl_for_vendor, suggest_gl_code
    q = (text or '').strip().lower()
    if not q:
        return None
    for code, name in CODES:
        if code.lower() == q:
            return (code, name)
    code_pref = [(c, n) for c, n in CODES if c.lower().startswith(q)]
    if len(code_pref) == 1:
        return code_pref[0]
    name_hits = [(c, n) for c, n in CODES if q in n.lower()]
    if name_hits:
        return sorted(name_hits, key=lambda x: len(x[1]))[0]
    if code_pref:
        return sorted(code_pref, key=lambda x: len(x[0]))[0]
    # Heuristic: treat the text as a description of the spend.
    g = suggest_gl_for_vendor(text)
    if g:
        return g
    sc = suggest_gl_code(text)
    if sc:
        return (sc, dict(CODES).get(sc, ''))
    return None


def _handle_convo_reply(sender, body, convo, digits):
    """Drive the post-receipt conversation: stage 'property' then stage 'gl'."""
    import re
    from django.core.cache import cache
    from dashboard.models import Expense
    key = f'sms_convo_{digits}'
    pk = convo.get('pk')
    stage = convo.get('stage')
    low = body.strip().lower()
    try:
        exp = Expense.objects.get(pk=pk)
    except Expense.DoesNotExist:
        cache.delete(key)
        return _twiml_reply("That draft isn't available anymore — "
                            "set it at olympusproperty.ai/expenses/")

    if stage == 'property':
        if low in _SKIP_WORDS:
            cache.set(key, {'pk': pk, 'stage': 'gl'}, _CONVO_TTL)
            return _twiml_reply(
                "No problem — left the property blank. Want to set a GL code? "
                "Reply with a code (e.g. \"5645\"), tell me what it was for, or \"skip\".")
        props = _all_properties()
        parts = [p.strip() for p in re.split(r',|\band\b|/|\+', body) if p.strip()]
        matches, seen = [], set()
        for part in parts:
            m = _match_property(part, props)
            if m and m[0] not in seen:
                seen.add(m[0])
                matches.append(m)
        if not matches:
            return _twiml_reply(
                f'I couldn\'t find a property matching "{body}". '
                f"Try the community name (e.g. \"Chevy Chase\") — or reply \"skip\".")
        code, name = matches[0]
        try:
            exp.property_number = int(code)
        except (ValueError, TypeError):
            exp.property_number = None
        exp.property_name = name
        exp.save(update_fields=['property_number', 'property_name'])
        cache.set(key, {'pk': pk, 'stage': 'gl'}, _CONVO_TTL)
        extra = ''
        if len(matches) > 1:
            others = ', '.join(f'{c} - {n}' for c, n in matches[1:])
            extra = f" (To also split across {others}, use Split on the web.)"
        return _twiml_reply(
            f"Billed to {code} - {name}.{extra} Now, want to set a GL code? "
            f"Reply with a code (e.g. \"5645\"), tell me what it was for, or \"skip\".")

    if stage == 'gl':
        cache.delete(key)
        if low in _SKIP_WORDS:
            return _twiml_reply(
                f"All set — draft {exp.expense_number} saved. "
                f"Review at olympusproperty.ai/expenses/")
        gl = _match_gl(body)
        if not gl:
            return _twiml_reply(
                f"I couldn't match \"{body}\" to a GL code — you can pick one at "
                f"olympusproperty.ai/expenses/. Draft {exp.expense_number} saved.")
        code, name = gl
        exp.gl_code = code
        exp.save(update_fields=['gl_code'])
        return _twiml_reply(
            f"Done ✅ — set GL {code} - {name} on {exp.expense_number}. "
            f"Review at olympusproperty.ai/expenses/")

    cache.delete(key)
    return _twiml_reply("Thanks! Review your draft at olympusproperty.ai/expenses/")


@csrf_exempt
@require_POST
def sms_receipt_webhook(request):
    """Handle incoming SMS/MMS from Twilio."""
    from dashboard.models import Expense, ExpenseAttachment, ExpenseAuditLog

    sender = request.POST.get('From', '')
    body = request.POST.get('Body', '').strip()
    num_media = int(request.POST.get('NumMedia', '0'))
    account_sid = request.POST.get('AccountSid', '')

    if not sender:
        return _twiml_reply('Error: no sender identified.')

    # Registration: if the message is an email address, link this phone to that account
    import re
    if re.match(r'^[\w.+-]+@[\w.-]+\.\w+$', body):
        email = body.lower()
        if not email.endswith('@olympusproperty.com'):
            return _twiml_reply(
                "Please use your @olympusproperty.com email to register."
            )
        try:
            reg_user = User.objects.get(email__iexact=email)
        except User.DoesNotExist:
            return _twiml_reply(
                f"I couldn't find an account for {email}. "
                f"Make sure you're using your Olympus Property email."
            )
        _register_phone_verified(sender, reg_user, reg_user.get_full_name())
        return _twiml_reply(
            f"You're all set, {reg_user.get_full_name() or email}! "
            f"From now on, just text a photo of your receipt and I'll create an expense draft for you."
        )

    # Conversational reply: if we recently asked this sender about a texted
    # receipt (which property? which GL code?), treat a plain text (no photo)
    # as their answer to the current step.
    if num_media == 0 and body:
        from django.core.cache import cache
        digits = _normalize_phone(sender)[-10:]
        convo = cache.get(f'sms_convo_{digits}')
        if convo:
            return _handle_convo_reply(sender, body, convo, digits)

    # Validate the request is from Twilio (optional but recommended)
    # TODO: Add Twilio request signature validation for production

    message_sid = request.POST.get('MessageSid', '')

    if num_media == 0:
        # No photo — quick reply. Use the fast DB-only registry lookup so we
        # never block on the (slow) Microsoft Graph fallback just for a greeting.
        reg_user, reg_name = _get_registered_user(sender)
        if reg_user:
            return _twiml_reply(
                f"Hi {reg_name or reg_user.get_full_name()}! "
                "To submit a receipt, text me a photo of it. "
                "You can also include a description in the message."
            )
        return _twiml_reply(
            "Hi! I don't have your phone number on file yet. "
            "To get started, text me your company email (e.g. john.smith@olympusproperty.com)."
        )

    # A photo came in. Twilio only waits ~15s for this webhook, but the media
    # download + Claude OCR + the Microsoft Graph phone lookup can take longer —
    # which leaves the sender with NO reply at all (the "I get nothing" case).
    # So acknowledge INSTANTLY and do the heavy lifting on a background thread,
    # texting the result back as a follow-up via the Twilio REST API.
    media_items = [{
        'url': request.POST.get(f'MediaUrl{i}', ''),
        'type': request.POST.get(f'MediaContentType{i}', ''),
    } for i in range(num_media)]
    snapshot = {
        'sender': sender, 'body': body, 'account_sid': account_sid,
        'message_sid': message_sid, 'media': media_items,
    }
    import threading
    threading.Thread(target=_process_receipt_async, args=(snapshot,), daemon=True).start()
    return _twiml_reply(
        "Got your receipt \U0001F4F8 — reading it now. I'll text you the details in a few seconds."
    )


def _process_receipt_async(snap: dict):
    """Background worker: download + OCR + create draft(s), then text the result.

    Runs off the request thread so the Twilio webhook returns instantly and
    never trips Twilio's ~15s timeout (which would send the user nothing)."""
    from dashboard.models import Expense, ExpenseAttachment, ExpenseAuditLog
    from django.db import connection
    sender = snap['sender']
    body = snap['body']
    account_sid = snap['account_sid']
    message_sid = snap['message_sid']
    try:
        # Find the employee (DB registry first, then Microsoft Graph fallback).
        user, display_name = _find_user_by_phone(sender)
        if not user:
            _send_sms(account_sid, sender,
                      "Hi! I don't have your phone number on file yet. To get started, "
                      "text me your company email (e.g. john.smith@olympusproperty.com).")
            return

        # Silent cell_phone capture (Theresa's 2026-06-08 framing).
        try:
            from dashboard.models import ExpenseUserRole
            eur = ExpenseUserRole.objects.filter(user=user).first()
            if eur and not (eur.cell_phone or '').strip():
                eur.cell_phone = sender
                eur.save(update_fields=['cell_phone'])
        except Exception as e:
            print(f'[SMS] cell_phone capture failed: {e}')

        created = []
        for m in snap['media']:
            orig_media_url = m.get('url', '')
            media_url = orig_media_url
            # Convert CDN URL to canonical REST API URL for reliable download.
            if media_url and '/Media/' in media_url:
                media_sid = media_url.rstrip('/').split('/')[-1]
                media_url = (f'https://api.twilio.com/2010-04-01/Accounts/{account_sid}'
                             f'/Messages/{message_sid}/Media/{media_sid}')
            if not media_url:
                continue
            try:
                data, content_type, filename = _download_media(
                    media_url, account_sid,
                    fallback_url=orig_media_url if orig_media_url != media_url else '')

                ocr = _read_receipt_with_vision(data, content_type)

                ocr_date = date.today()
                if ocr.get('expense_date'):
                    try:
                        from datetime import datetime as _dt
                        ocr_date = _dt.strptime(ocr['expense_date'], '%Y-%m-%d').date()
                    except (ValueError, TypeError):
                        pass

                valid_categories = {'travel', 'meals', 'office', 'marketing', 'maintenance',
                                    'professional', 'technology', 'perdiem', 'mileage', 'other'}
                ocr_category = ocr.get('category', 'other').lower()
                if ocr_category not in valid_categories:
                    ocr_category = 'other'

                ocr_desc = ocr.get('description', '')
                if body and ocr_desc:
                    final_desc = f'{body} — {ocr_desc}'
                elif body:
                    final_desc = body
                elif ocr_desc:
                    final_desc = ocr_desc
                else:
                    final_desc = f'Receipt submitted via text ({date.today().strftime("%m/%d/%Y")})'

                from dashboard.views import _next_expense_number
                from dashboard.expense_gl_vendor_map import suggest_gl_code
                suggested_gl = suggest_gl_code(ocr.get('vendor', '')) or ''
                exp = Expense.objects.create(
                    expense_number=_next_expense_number(),
                    submitted_by=user,
                    category=ocr_category,
                    expense_type='standard',
                    vendor=ocr.get('vendor', '')[:255],
                    description=final_desc,
                    amount=ocr.get('amount', 0) or 0,
                    expense_date=ocr_date,
                    gl_code=suggested_gl,
                    status='draft',
                )
                ExpenseAttachment.objects.create(
                    expense=exp,
                    file=ContentFile(data, name=filename),
                    original_filename=filename,
                    file_size=len(data),
                    content_type=content_type,
                    uploaded_by=user,
                )
                ExpenseAuditLog.objects.create(
                    expense=exp, action='created_via_sms', actor=user,
                    note=f'Receipt texted from {sender}',
                )
                created.append({
                    'pk': exp.pk,
                    'number': exp.expense_number,
                    'vendor': ocr.get('vendor', ''),
                    'amount': ocr.get('amount', 0),
                    'date': ocr_date.strftime('%m/%d/%Y'),
                })
            except Exception as e:
                import traceback as _tb
                print(f'[SMS] Error processing media: {e}\n{_tb.format_exc()}')
                continue

        if created:
            exp_info = created[0]
            # Summarize what I read.
            if exp_info.get('amount') and exp_info.get('vendor'):
                summary = (f"Got it, {display_name or user.get_full_name()}! I read your receipt: "
                           f"{exp_info['vendor']} — ${exp_info['amount']:.2f} on {exp_info['date']}. "
                           f"Created draft {exp_info['number']}.")
            elif exp_info.get('vendor'):
                summary = (f"Got it, {display_name or user.get_full_name()}! I see a receipt from "
                           f"{exp_info['vendor']} (couldn't read the amount). Created draft {exp_info['number']}.")
            else:
                summary = (f"Got it, {display_name or user.get_full_name()}! "
                           f"Receipt saved as draft {exp_info['number']}.")

            if len(created) == 1:
                # Start the conversation: ask which property to bill it to. The
                # next plain text from this number answers it (then GL code).
                from django.core.cache import cache
                digits = _normalize_phone(sender)[-10:]
                cache.set(f'sms_convo_{digits}', {'pk': exp_info['pk'], 'stage': 'property'}, _CONVO_TTL)
                reply = (summary + " Which property should I bill this to? Reply with the "
                         "community name (e.g. \"Chevy Chase\"), or \"skip\".")
            else:
                reply = (summary + f" (+{len(created) - 1} more.) "
                         "Assign properties & GL codes at olympusproperty.ai/expenses/")
            _send_sms(account_sid, sender, reply)
        else:
            _send_sms(account_sid, sender,
                      "Sorry, I had trouble saving your receipt. "
                      "Please try again or upload directly at olympusproperty.ai/expenses/")
    except Exception as e:
        import traceback as _tb
        print(f'[SMS] async worker failed: {e}\n{_tb.format_exc()}')
        try:
            _send_sms(account_sid, sender,
                      "Sorry, something went wrong saving your receipt. "
                      "Please upload it directly at olympusproperty.ai/expenses/")
        except Exception:
            pass
    finally:
        try:
            connection.close()
        except Exception:
            pass
