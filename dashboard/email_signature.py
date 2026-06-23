"""Signed-email helpers — the single path for sending mail on Theresa's behalf.

Guarantees every outbound email (a) uses real HTML structure and (b) carries
Theresa's Outlook signature with the Olympus logo + NAA badge embedded inline.

Background: a reply sent as plain text with bare ``\\n`` newlines collapsed into
one run-on paragraph in the recipient's client (rpssit ticket #1149432,
2026-06-23). HTML email ignores bare newlines — structure must be real markup.
See memory ``feedback_email_formatting_and_signature``.

Usage:
    from dashboard.email_signature import send_signed_mail, send_signed_reply

    # New mail
    send_signed_mail(
        'theresa.morgan@olympusproperty.com',
        ['someone@example.com'],
        'Subject line',
        '<p>Hi,</p><p>Body text.</p><ul><li>point one</li></ul>',
        cc_emails=['cc@example.com'],
    )

    # Reply threaded onto an existing message (preserves the conversation +
    # quoted original); override recipients for ticket-queue replies.
    send_signed_reply(
        'theresa.morgan@olympusproperty.com', message_id,
        '<p>Following up...</p>',
        to_emails=['internal@rpssit.com'],
        cc_emails=['quinton.hollis@olympusproperty.com'],
    )

``body_html`` MUST be real HTML (``<p>``, ``<br>``, ``<ul>``...). Never pass
plain text with bare newlines.
"""
import base64
import os
import urllib.parse

from . import graph_api

_ASSETS = os.path.join(os.path.dirname(__file__), 'email_assets')
# (contentId referenced in signature.html, bundled PNG filename)
_IMAGES = (('sigimg001', 'image001.png'), ('sigimg002', 'image002.png'))


def _read_signature_html() -> str:
    with open(os.path.join(_ASSETS, 'signature.html'), encoding='utf-8') as f:
        return f.read()


def _signature_attachments() -> list:
    """Inline fileAttachments for the signature images (CID-referenced)."""
    atts = []
    for cid, fn in _IMAGES:
        with open(os.path.join(_ASSETS, fn), 'rb') as f:
            b64 = base64.b64encode(f.read()).decode()
        atts.append({
            '@odata.type': '#microsoft.graph.fileAttachment',
            'name': fn,
            'contentType': 'image/png',
            'contentBytes': b64,
            'isInline': True,
            'contentId': cid,
        })
    return atts


def _body_fragment(body_html: str) -> str:
    """Body wrapped in the base font frame, with the signature appended.

    Returns an HTML *fragment* (no <html>/<body> wrapper) so it can be embedded
    inside an existing reply document as well as a fresh message.
    """
    return (
        '<div style="font-family:Aptos,Calibri,Helvetica,sans-serif;'
        'font-size:11pt;color:#000;">'
        + body_html +
        '</div>'
        # blank line between the message body and the signature
        '<div style="height:14px;line-height:14px;">&nbsp;</div>'
        + _read_signature_html()
    )


def build_signed_html(body_html: str) -> str:
    """Full HTML document for a new message: body fragment + signature."""
    frag = graph_api._normalize_outbound_html(_body_fragment(body_html))
    return '<html><head><meta charset="utf-8"></head><body>' + frag + '</body></html>'


def send_signed_mail(from_email: str, to_emails: list, subject: str,
                     body_html: str, cc_emails: list = None,
                     bcc_emails: list = None, save_to_sent: bool = True) -> bool:
    """Send a new email with proper HTML + signature (inline images)."""
    try:
        message = {
            'subject': subject,
            'body': {'contentType': 'HTML', 'content': build_signed_html(body_html)},
            'toRecipients': [{'emailAddress': {'address': e}} for e in to_emails],
            'ccRecipients': [{'emailAddress': {'address': e}} for e in (cc_emails or [])],
            'bccRecipients': [{'emailAddress': {'address': e}} for e in (bcc_emails or [])],
            'attachments': _signature_attachments(),
        }
        graph_api._graph_post(
            f'/users/{urllib.parse.quote(from_email)}/sendMail',
            {'message': message, 'saveToSentItems': str(save_to_sent).lower()},
        )
        return True
    except Exception as e:
        print(f'[email_signature] send_signed_mail error: {e}')
        return False


def send_signed_reply(from_email: str, message_id: str, body_html: str,
                      to_emails: list = None, cc_emails: list = None) -> bool:
    """Reply on an existing thread with proper HTML + signature.

    Uses Graph createReply so the conversation, threading headers, and quoted
    original are preserved (important for ticketing systems). Pass to_emails /
    cc_emails to override the default reply recipients (e.g. send to a ticket
    queue address instead of the original message sender).
    """
    try:
        base = f'/users/{urllib.parse.quote(from_email)}'
        draft = graph_api._graph_post(f'{base}/messages/{message_id}/createReply', {})
        did = draft['id']
        existing = (draft.get('body') or {}).get('content', '') or ''
        frag = graph_api._normalize_outbound_html(_body_fragment(body_html))
        # insert our content just inside the reply's <body>, above the quoted original
        low = existing.lower()
        if '<body' in low:
            close = existing.find('>', low.find('<body'))
            content = existing[:close + 1] + frag + existing[close + 1:]
        else:
            content = frag + existing
        patch = {'body': {'contentType': 'HTML', 'content': content}}
        if to_emails is not None:
            patch['toRecipients'] = [{'emailAddress': {'address': e}} for e in to_emails]
        if cc_emails is not None:
            patch['ccRecipients'] = [{'emailAddress': {'address': e}} for e in cc_emails]
        graph_api._graph_patch(f'{base}/messages/{did}', patch)
        for att in _signature_attachments():
            graph_api._graph_post(f'{base}/messages/{did}/attachments', att)
        graph_api._graph_post(f'{base}/messages/{did}/send', {})
        return True
    except Exception as e:
        print(f'[email_signature] send_signed_reply error: {e}')
        return False
