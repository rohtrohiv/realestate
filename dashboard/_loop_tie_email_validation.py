"""Validation + safe-template helpers for the Move-In Gift Fulfillment
Send-to-Vendor compose flow. See Approved/send-to-vendor-compose-email-with-editable-body-sa
README §2 (Security & input handling) for the contract these enforce.
"""
import re
import os
from django.core.exceptions import ValidationError
from django.core.validators import validate_email


_DEFAULT_TO_DOMAIN_ALLOWLIST = ('olympusproperty.com', 'loopandtie.com')


def _to_domain_allowlist():
    raw = os.environ.get('LOOP_TIE_TO_DOMAIN_ALLOWLIST', '').strip()
    if not raw:
        return _DEFAULT_TO_DOMAIN_ALLOWLIST
    return tuple(d.strip().lower() for d in raw.split(',') if d.strip())


class SafeDict(dict):
    """`str.format_map`-friendly dict that returns the literal `{key}` for
    unknown keys instead of raising. Avoids the `.format()` attribute-traversal
    footgun (`{0.__class__...}`) when rendering user-edited templates.
    """
    def __missing__(self, key):
        return '{' + key + '}'


def validate_to_address(email):
    """Validate `email` is a syntactically valid address AND its domain is on
    the allowlist. Raises ValidationError with a user-readable message.
    """
    email = (email or '').strip()
    validate_email(email)
    domain = email.rsplit('@', 1)[-1].lower()
    allow = _to_domain_allowlist()
    if domain not in allow:
        raise ValidationError(
            f"Vendor address domain '{domain}' is not on the allowlist "
            f"({', '.join(allow)}). Add it via the LOOP_TIE_TO_DOMAIN_ALLOWLIST env var."
        )
    return email


def validate_cc_list(raw):
    """Split a CC string on commas/newlines, trim each, validate every entry,
    return a list of clean addresses. Empty input returns []. Raises on any
    invalid address.
    """
    if not raw:
        return []
    parts = [p.strip() for p in re.split(r'[,\n]+', raw) if p.strip()]
    for p in parts:
        validate_email(p)
    return parts


def safe_subject(s):
    """Strip CR/LF (header-injection guard) and cap length at 255 chars."""
    s = (s or '')
    s = s.replace('\r', '').replace('\n', '')
    return s[:255]
