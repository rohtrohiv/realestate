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


# Tags that, when present, signal the body is already HTML and should be
# passed through unmodified. Anything else is treated as plain text typed
# in the textarea and converted to HTML so newlines survive Outlook render.
_HTML_TAG_PATTERN = re.compile(
    r'<\s*(p|br|div|span|table|tr|td|th|ul|ol|li|h[1-6]|b|i|u|strong|em|a|img|hr)\b',
    re.IGNORECASE,
)


def looks_like_html(s):
    """True if `s` contains at least one common block/inline HTML tag.

    Conservative — pure text with stray angle brackets (e.g. "<3") won't
    match because we require a tag *name* after the `<`.
    """
    if not s:
        return False
    return bool(_HTML_TAG_PATTERN.search(s))


def coerce_body_to_html(s):
    """Convert a user-edited body into safe HTML that preserves line breaks.

    Why: the compose modal's body textarea collapses to a single line in the
    sent email because graph_api.send_mail passes body_html straight to
    Outlook, which treats newlines as whitespace. If the user typed plain
    text we need `<br>` / `<p>` tags; if they typed HTML (or kept the
    template default) we leave it alone.

    Rules:
      - If `looks_like_html(s)` returns True -> pass through unchanged.
      - Otherwise: escape any stray `<` `>` `&`, split on blank lines into
        paragraphs, then convert single newlines inside each paragraph to
        `<br>`. Empty input returns empty string.
    """
    if not s:
        return ''
    if looks_like_html(s):
        return s
    # Plain-text path: HTML-escape, then promote blank-line-separated chunks
    # to <p>...</p> blocks with <br> for in-paragraph linebreaks. Preserves
    # what the user sees in the textarea.
    text = (s or '').replace('\r\n', '\n').replace('\r', '\n')
    escaped = (text
        .replace('&', '&amp;')
        .replace('<', '&lt;')
        .replace('>', '&gt;'))
    paragraphs = re.split(r'\n\s*\n', escaped.strip())
    rendered = []
    for para in paragraphs:
        if not para.strip():
            continue
        rendered.append('<p>' + para.replace('\n', '<br>') + '</p>')
    return ''.join(rendered) or '<p></p>'
