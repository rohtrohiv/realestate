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


def _twiml_reply(message: str) -> HttpResponse:
    """Return a TwiML response that sends an SMS reply."""
    xml = (
        '<?xml version="1.0" encoding="UTF-8"?>'
        f'<Response><Message>{message}</Message></Response>'
    )
    return HttpResponse(xml, content_type='text/xml')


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


def _download_media(media_url: str, account_sid: str) -> tuple:
    """Download an MMS media file from Twilio. Returns (content_bytes, content_type, filename)."""
    auth_token = TWILIO_AUTH_TOKEN
    # Twilio media URLs require basic auth
    import base64
    credentials = base64.b64encode(f'{account_sid}:{auth_token}'.encode()).decode()
    req = urllib.request.Request(media_url, headers={
        'Authorization': f'Basic {credentials}',
    })
    with urllib.request.urlopen(req, timeout=30) as resp:
        content_type = resp.headers.get('Content-Type', 'application/octet-stream')
        data = resp.read()
        # Determine extension from content type
        ext_map = {
            'image/jpeg': '.jpg', 'image/png': '.png', 'image/gif': '.gif',
            'image/heic': '.heic', 'application/pdf': '.pdf',
        }
        ext = ext_map.get(content_type, '.bin')
        filename = f'receipt_{date.today().strftime("%Y%m%d")}_{os.urandom(4).hex()}{ext}'
        return data, content_type, filename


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

    # Validate the request is from Twilio (optional but recommended)
    # TODO: Add Twilio request signature validation for production

    # Find the employee
    user, display_name = _find_user_by_phone(sender)
    if not user:
        return _twiml_reply(
            "Hi! I don't have your phone number on file yet. "
            "To get started, text me your company email (e.g. john.smith@olympusproperty.com)."
        )

    if num_media == 0:
        return _twiml_reply(
            f"Hi {display_name or user.get_full_name()}! "
            "To submit a receipt, text me a photo of it. "
            "You can also include a description in the message."
        )

    # Create a draft expense for each media attachment
    created = []
    for i in range(num_media):
        media_url = request.POST.get(f'MediaUrl{i}', '')
        media_type = request.POST.get(f'MediaContentType{i}', '')

        if not media_url:
            continue

        try:
            # Download the media
            data, content_type, filename = _download_media(media_url, account_sid)

            # Create draft expense
            from dashboard.views import _next_expense_number
            exp = Expense.objects.create(
                expense_number=_next_expense_number(),
                submitted_by=user,
                category='other',
                expense_type='standard',
                description=body or f'Receipt submitted via text ({date.today().strftime("%m/%d/%Y")})',
                amount=0,  # User will fill in on the web
                expense_date=date.today(),
                status='draft',
            )

            # Attach the receipt
            att = ExpenseAttachment.objects.create(
                expense=exp,
                file=ContentFile(data, name=filename),
                original_filename=filename,
                file_size=len(data),
                content_type=content_type,
                uploaded_by=user,
            )

            # Audit log
            ExpenseAuditLog.objects.create(
                expense=exp,
                action='created_via_sms',
                actor=user,
                note=f'Receipt texted from {sender}',
            )

            created.append(exp.expense_number)

        except Exception as e:
            print(f'[SMS] Error processing media {i}: {e}')
            continue

    if created:
        nums = ', '.join(created)
        return _twiml_reply(
            f"Got it, {display_name or user.get_full_name()}! "
            f"Created draft expense{'s' if len(created) > 1 else ''} {nums}. "
            f"Go to olympusproperty.ai/expenses/ to add the amount and details."
        )
    else:
        return _twiml_reply(
            "Sorry, I had trouble saving your receipt. "
            "Please try again or upload directly at olympusproperty.ai/expenses/"
        )
