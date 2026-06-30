"""
Email notifications for the Expense Management system.
All sends are fire-and-forget: failures are logged but never raise.
"""
import logging
import secrets
from datetime import timedelta
from django.core.mail import send_mail
from django.conf import settings
from django.utils import timezone

logger = logging.getLogger(__name__)

# Base URL for links in emails. In dev (DEBUG) point at localhost so the
# clickable links work on the developer's machine; in prod use the configured
# SITE_URL (or the app's canonical host).
SITE_URL = getattr(settings, 'SITE_URL', '') or (
    'http://localhost:8000' if getattr(settings, 'DEBUG', False) else 'https://olympusproperty.ai'
)


def _from_addr():
    """Bare sender address for expense notifications. Configurable via
    EXPENSE_NOTIFY_FROM; otherwise the address out of DEFAULT_FROM_EMAIL.
    Must be a Graph-sendable mailbox."""
    import re
    raw = (getattr(settings, 'EXPENSE_NOTIFY_FROM', None)
           or getattr(settings, 'DEFAULT_FROM_EMAIL', '') or '')
    m = re.search(r'<([^>]+)>', raw)
    return (m.group(1) if m else raw).strip()


def _create_action_token(user, action, entity_type, entity_pk):
    """Create a one-time token for email-based approve/reject (expires in 7 days)."""
    from .models import ExpenseActionToken
    token = secrets.token_urlsafe(32)
    ExpenseActionToken.objects.create(
        token=token,
        user=user,
        action=action,
        entity_type=entity_type,
        entity_pk=entity_pk,
        expires_at=timezone.now() + timedelta(days=7),
    )
    return token


def _send(subject, body, recipients):
    if not recipients:
        return
    # Plain-text bodies get wrapped in the branded card and sent as HTML via Graph
    # (the rest of the app uses Graph; SMTP isn't authenticated in this env).
    html = _branded_email('<p style="margin:0;">' + body.replace('\n', '<br>') + '</p>')
    _send_html(subject, html, recipients, text=body)


def _send_html(subject, html, recipients, text=None, attachments=None):
    """Send a branded HTML email via Microsoft Graph. Fire-and-forget.

    attachments: optional list of {'name','content'(base64 str),'content_type'}.
    """
    if not recipients:
        return
    real_to = list({r for r in recipients if r})
    if not real_to:
        return
    # DEV catch-all: in DEBUG, redirect every expense email to the tester so the
    # whole loop is visible in one inbox and no real employee gets a test mail.
    override = (getattr(settings, 'DEV_EXPENSE_NOTIFY_OVERRIDE', '') or '').strip()
    if getattr(settings, 'DEBUG', False) and override:
        html = (
            '<p style="background:#FDF5E8;border:1px solid #E8C97A;border-radius:6px;'
            'padding:6px 10px;font-size:12px;color:#92600A;margin:0 0 12px;">'
            f'\U0001F527 DEV redirect — in production this goes to: {", ".join(real_to)}</p>'
        ) + html
        subject = '[DEV] ' + subject
        send_to = [override]
    else:
        send_to = real_to
    try:
        from . import graph_api
        graph_api.send_mail(
            from_email=_from_addr(),
            to_emails=send_to,
            subject=subject,
            body_html=html,
            attachments=attachments or None,
        )
    except Exception as exc:
        logger.warning('Expense email failed: %s | to=%s', exc, send_to)


def _line_items_html(obj):
    """Full line-items table for a report email (so the approver sees everything
    without opening the system). Empty string for a single expense."""
    exps = list(obj.expenses.all()) if hasattr(obj, 'expenses') else []
    if not exps:
        return ''
    rows = ''
    for i, e in enumerate(exps, 1):
        prop = e.property_name or (f'Property {e.property_number}' if e.property_number else '—')
        desc = (e.description or '')[:200]
        dt = e.expense_date.strftime('%b %d, %Y') if e.expense_date else ''
        cat = e.get_category_display() if hasattr(e, 'get_category_display') else (e.category or '')
        gl = f' &middot; GL {e.gl_code}' if getattr(e, 'gl_code', '') else ''
        rows += (
            '<tr>'
            f'<td style="padding:6px 8px;border-bottom:1px solid #F0EFEA;color:#9A9AAE;">{i}</td>'
            f'<td style="padding:6px 8px;border-bottom:1px solid #F0EFEA;white-space:nowrap;">{dt}</td>'
            f'<td style="padding:6px 8px;border-bottom:1px solid #F0EFEA;">{cat}{gl}</td>'
            f'<td style="padding:6px 8px;border-bottom:1px solid #F0EFEA;">{prop}</td>'
            f'<td style="padding:6px 8px;border-bottom:1px solid #F0EFEA;color:#4A4A5E;">{desc}</td>'
            f'<td style="padding:6px 8px;border-bottom:1px solid #F0EFEA;text-align:right;font-weight:600;white-space:nowrap;">${float(e.amount or 0):,.2f}</td>'
            '</tr>'
        )
    total = sum(float(e.amount or 0) for e in exps)
    return (
        f'<div style="font-size:11px;font-weight:700;color:#6D6A63;text-transform:uppercase;letter-spacing:.04em;margin:20px 0 8px;">Line items ({len(exps)})</div>'
        '<table style="width:100%;border-collapse:collapse;font-size:12.5px;">'
        '<thead><tr style="background:#F7F6F2;color:#9A9AAE;font-size:10px;text-transform:uppercase;letter-spacing:.04em;">'
        '<th style="padding:6px 8px;text-align:left;">#</th><th style="padding:6px 8px;text-align:left;">Date</th>'
        '<th style="padding:6px 8px;text-align:left;">Category</th><th style="padding:6px 8px;text-align:left;">Property</th>'
        '<th style="padding:6px 8px;text-align:left;">Description</th><th style="padding:6px 8px;text-align:right;">Amount</th></tr></thead>'
        f'<tbody>{rows}</tbody>'
        '<tfoot><tr style="background:#F7F6F2;"><td colspan="5" style="padding:8px;font-weight:700;border-top:2px solid #ECEAE5;">Report total</td>'
        f'<td style="padding:8px;text-align:right;font-weight:700;border-top:2px solid #ECEAE5;">${total:,.2f}</td></tr></tfoot>'
        '</table>'
    )


def _collect_receipt_attachments(obj, is_report):
    """Gather the receipt file(s) on a report/expense as email attachments,
    de-duped by filename (a split copies one receipt onto N lines)."""
    import base64
    out, seen = [], set()
    exps = list(obj.expenses.all()) if is_report else [obj]
    for e in exps:
        for a in e.attachments.all():
            key = (a.original_filename or str(a.pk)).lower()
            if key in seen:
                continue
            seen.add(key)
            try:
                a.file.open('rb')
                data = a.file.read()
                a.file.close()
                ct = a.content_type or ('application/pdf' if key.endswith('.pdf') else 'application/octet-stream')
                out.append({
                    'name': a.original_filename or 'receipt',
                    'content': base64.b64encode(data).decode('utf-8'),
                    'content_type': ct,
                })
            except Exception as exc:
                logger.warning('attach receipt failed (%s): %s', key, exc)
    return out


def _email_approver_buttons(approve_token, reject_token, info_token, receipt_token):
    """Standard Approve / Reject / Request info / Flag-receipt button block for
    an approver, all token-authed (no login).

    Laid out with spacer table cells (NOT inline-link margins) because Outlook's
    Word rendering engine drops margins on inline <a> elements — which made the
    buttons run together. <td> padding survives every client.
    """
    def _btn(tok, label, bg, fg, border):
        style = (
            'display:inline-block;text-decoration:none;font-weight:600;font-size:14px;'
            f'padding:11px 22px;border-radius:9px;background:{bg};color:{fg};white-space:nowrap;'
            + (f'border:1px solid {border};' if border else 'border:1px solid ' + bg + ';')
        )
        return f'<a href="{SITE_URL}/api/expense-action/{tok}/" style="{style}">{label}</a>'
    return (
        '<p style="font-size:13px;color:#4A4A5E;margin:18px 0 8px;font-weight:600;">Approve or reject right from this email — no login needed:</p>'
        '<table cellpadding="0" cellspacing="0" border="0" role="presentation" style="margin:0 0 8px;"><tr>'
        f'<td style="padding:0 10px 0 0;">{_btn(approve_token, "✓ Approve", "#1E6B3E", "#fff", None)}</td>'
        f'<td>{_btn(reject_token, "✗ Reject", "#A32020", "#fff", None)}</td>'
        '</tr></table>'
        '<table cellpadding="0" cellspacing="0" border="0" role="presentation"><tr>'
        f'<td style="padding:0 10px 0 0;">{_btn(info_token, "Request info", "#fff", "#1C2C4A", "#C2D5EA")}</td>'
        f'<td>{_btn(receipt_token, "Flag missing receipt", "#fff", "#1C2C4A", "#C2D5EA")}</td>'
        '</tr></table>'
    )


def _email_submitter_reply_button(reply_token):
    """Primary 'Update & resubmit' button for the submitter, token-authed (no
    login). Opens the full expense editor, then sends the report back to the
    approver."""
    return (
        f'<a href="{SITE_URL}/api/expense-action/{reply_token}/" style="display:inline-block;background:#1C2C4A;'
        'color:#fff;text-decoration:none;font-weight:600;font-size:14px;padding:12px 24px;border-radius:9px;">'
        'Update &amp; resubmit</a>'
    )


def _branded_email(inner_html):
    """Wrap message HTML in the Olympus / Spend Smart card (DM Sans, brand colors).
    No personal signature — these are system notifications."""
    return (
        '<div style="margin:0;background:#F0EFEA;padding:24px 12px;'
        'font-family:\'DM Sans\',Segoe UI,Arial,sans-serif;color:#1A1A2E;">'
        '<div style="max-width:520px;margin:0 auto;background:#fff;border-radius:14px;'
        'overflow:hidden;border:1px solid #E5E3DA;">'
        '<div style="background:#1C2C4A;padding:18px 24px;">'
        '<span style="color:#fff;font-size:18px;font-weight:700;letter-spacing:-0.01em;">Olympus Property</span>'
        '<span style="color:#59E6F6;font-size:11px;font-weight:600;letter-spacing:0.14em;'
        'text-transform:uppercase;display:block;margin-top:2px;">Spend Smart &middot; Expense Portal</span>'
        '</div>'
        '<div style="padding:24px;line-height:1.5;font-size:14px;">' + inner_html + '</div>'
        '</div>'
        '<div style="max-width:520px;margin:10px auto 0;text-align:center;color:#9A9AAE;'
        'font-size:11px;">Olympus Property &middot; Spend Smart Expense Portal</div>'
        '</div>'
    )


def _first_name_for(user):
    """Friendly first name for greetings (preferred name when set, e.g. Peggie)."""
    from .models import OllyEmployee
    emp = OllyEmployee.objects.filter(email__iexact=(user.email or '')).first()
    if emp and (emp.preferred_name or emp.first_name):
        return emp.preferred_name or emp.first_name
    return user.first_name or ((user.email or 'there').split('@')[0])


def _approver_emails_for_expense(expense):
    """Return email addresses of managers/admins scoped to this expense's property."""
    from .models import ExpenseUserRole
    role_qs = ExpenseUserRole.objects.filter(
        role__in=['manager', 'finance_admin']
    ).select_related('user')
    emails = []
    for r in role_qs:
        if r.all_properties or r.role == 'finance_admin':
            emails.append(r.user.email)
        elif expense.property_number and expense.property_number in (r.scoped_property_numbers or []):
            emails.append(r.user.email)
    return emails


def _supervisor_user_for(submitter):
    """Resolve the submitter's approver as a Django User.

    Priority (highest first):
      1. ExpenseUserRole.approver_override (explicit per-user override —
         set on the Profile page for out-of-office or project handoffs)
      2. OllyEmployee.supervisor_name → OllyEmployee (by name) → email → User

    Returns None if neither path resolves. Used by notify_submission to
    include the approver on every approval email regardless of property
    scoping.
    """
    from .models import OllyEmployee, ExpenseUserRole, ExpenseApproverAssignment
    from django.contrib.auth import get_user_model
    if not submitter or not submitter.email:
        return None
    U = get_user_model()
    # 1. Explicit override on the submitter's ExpenseUserRole (Profile page / OOO).
    role = ExpenseUserRole.objects.filter(user=submitter).select_related('approver_override').first()
    if role and role.approver_override:
        return role.approver_override
    # 1b. Manual approver assigned from the Approval Tree (email-keyed). Resolve
    #     the assigned approver_email to a User; if they have no login yet, fall
    #     through (the assignment still applies once they're provisioned).
    asn = ExpenseApproverAssignment.objects.filter(
        submitter_email__iexact=submitter.email).first()
    if asn and asn.approver_email:
        u = U.objects.filter(email__iexact=asn.approver_email).first()
        if u:
            return u
    # 2. Derived supervisor from OllyEmployee.
    emp = OllyEmployee.objects.filter(email__iexact=submitter.email).first()
    if not emp or not (emp.supervisor_name or '').strip():
        return None
    name = emp.supervisor_name.strip()
    parts = name.split()
    if not parts:
        return None
    sup = OllyEmployee.objects.filter(
        first_name__iexact=parts[0],
        last_name__iexact=parts[-1],
    ).first()
    if not sup or not sup.email:
        return None
    U = get_user_model()
    return U.objects.filter(email__iexact=sup.email).first()


def _apply_delegations(approver_users):
    """Swap out any approver who has an active delegation for their delegate."""
    from .models import ExpenseDelegation
    today = timezone.now().date()
    active_delegations = ExpenseDelegation.objects.filter(
        is_active=True, start_date__lte=today, end_date__gte=today
    ).select_related('delegator', 'delegate')

    delegator_map = {}
    for d in active_delegations:
        delegator_map[d.delegator_id] = d.delegate

    final = []
    seen = set()
    for user in approver_users:
        target = delegator_map.get(user.id, user)
        if target.id not in seen:
            final.append(target)
            seen.add(target.id)
    return final


def notify_submission(expense_or_report, test_recipient_email=None):
    """Notify approvers when an expense or report is submitted, with one-click approve/reject links.

    test_recipient_email (DEV "file as" testing): when set, the approval email is
    delivered to that address instead of the real approver(s), but the body still
    names the real approver of record and the action tokens are minted for the
    tester — so a developer can run the full submit→approve flow without emailing
    a real approver.
    """
    from .models import ExpenseUserRole
    from django.contrib.auth.models import User

    obj = expense_or_report
    is_report = hasattr(obj, 'report_number')
    ref = obj.report_number if is_report else obj.expense_number
    amount = obj.total_amount if is_report else obj.amount
    prop = 'Multiple' if is_report else (obj.property_name or f'Property {obj.property_number}')
    submitter = obj.submitted_by.get_full_name() or obj.submitted_by.email
    entity_type = 'report' if is_report else 'expense'

    # Recipients = the submitter's resolved approver (assignment override, else
    # supervisor) + all finance admins (who see/approve everything). This matches
    # the approver-based scoping of the Approvals page.
    approver_users = []
    approver = _supervisor_user_for(obj.submitted_by)
    if approver:
        approver_users.append(approver)
    for r in ExpenseUserRole.objects.filter(role='finance_admin').select_related('user'):
        if r.user:
            approver_users.append(r.user)

    # Apply active delegations (swap out-of-office approvers for their delegates)
    approver_users = _apply_delegations(approver_users)

    # De-dupe by id; require an email.
    seen, recipients = set(), []
    for u in approver_users:
        if u and u.email and u.id not in seen:
            seen.add(u.id)
            recipients.append(u)

    label = 'expense report' if is_report else 'expense'
    subject = f'[Olympus Expenses] {label.capitalize()} from {submitter} needs your approval \u2013 {ref}'
    approvals_link = f'{SITE_URL}/expenses/?view=approvals'

    # Full detail so the approver can decide straight from the email: the line
    # items table + the receipt(s) attached to the message.
    items_html = _line_items_html(obj) if is_report else ''
    receipts = _collect_receipt_attachments(obj, is_report)
    receipt_note = (
        f'<p style="font-size:12px;color:#3A4A66;background:#F2FBFD;border:1px solid #BFECF4;'
        f'border-radius:8px;padding:8px 11px;margin:16px 0 0;">\U0001F4CE '
        f'{len(receipts)} receipt{"s" if len(receipts) != 1 else ""} attached to this email — '
        f'open the attachment to review.</p>'
    ) if receipts else ''

    # DEV "file as" test redirect: deliver to the tester, name the real approver.
    if test_recipient_email:
        # Resolve the approver-of-record NAME from the roster (works even when
        # they have no Django login yet): explicit assignment, else supervisor.
        from .models import ExpenseApproverAssignment, OllyEmployee
        real_name, real_email = None, ''
        sub_email = (getattr(obj.submitted_by, 'email', '') or '')
        asn = ExpenseApproverAssignment.objects.filter(submitter_email__iexact=sub_email).first()
        if asn and (asn.approver_name or '').strip():
            real_name = asn.approver_name.strip()
            real_email = (asn.approver_email or '').strip()
        if not real_name:
            emp = OllyEmployee.objects.filter(email__iexact=sub_email).first()
            if emp and (emp.supervisor_name or '').strip():
                real_name = emp.supervisor_name.strip()
                parts = real_name.split()
                if parts:
                    sup = OllyEmployee.objects.filter(
                        first_name__iexact=parts[0], last_name__iexact=parts[-1]).first()
                    if sup:
                        real_email = (sup.email or '').strip()
        if not real_name:
            real = recipients[0] if recipients else None
            if real:
                real_name = real.get_full_name() or real.email
                real_email = real.email or ''
            else:
                real_name = 'the assigned approver'
        approver_label = real_name + (f' &lt;{real_email}&gt;' if real_email else '')
        tester = User.objects.filter(email__iexact=test_recipient_email).first()
        if not tester:
            return
        try:
            approve_token = _create_action_token(tester, 'approve', entity_type, obj.pk)
            reject_token = _create_action_token(tester, 'reject', entity_type, obj.pk)
            info_token = _create_action_token(tester, 'info', entity_type, obj.pk)
            receipt_token = _create_action_token(tester, 'receipt', entity_type, obj.pk)
            banner = (
                '<p style="background:#FDF5E8;border:1px solid #E8C97A;border-radius:8px;'
                'padding:8px 12px;font-size:12.5px;color:#92600A;margin:0 0 14px;">'
                f'\U0001F527 <strong>Test routing:</strong> in production this goes to '
                f'<strong>{approver_label}</strong> &mdash; the approver of record for {submitter}. '
                'Sent to you so you can run the full flow.</p>'
            )
            inner = banner + (
                f'<p style="font-size:16px;font-weight:700;margin:0 0 14px;">1 {label} requires approval</p>'
                f'<p style="margin:0 0 6px;">Hi {_first_name_for(tester)},</p>'
                f'<p style="margin:0 0 16px;color:#4A4A5E;"><strong>{submitter}</strong> submitted an {label} '
                f'that\u2019s ready for review.</p>'
                '<table style="font-size:13.5px;border-collapse:collapse;margin:0 0 18px;">'
                f'<tr><td style="color:#9A9AAE;padding:3px 16px 3px 0;">Approver of record</td><td><strong>{real_name}</strong>{f" &lt;{real_email}&gt;" if real_email else ""}</td></tr>'
                f'<tr><td style="color:#9A9AAE;padding:3px 16px 3px 0;">Reference</td><td>{ref}</td></tr>'
                f'<tr><td style="color:#9A9AAE;padding:3px 16px 3px 0;">Amount</td><td><strong>${float(amount or 0):,.2f}</strong></td></tr>'
                f'<tr><td style="color:#9A9AAE;padding:3px 16px 3px 0;">Property</td><td>{prop}</td></tr>'
                '</table>'
                f'{items_html}{receipt_note}'
                f'<p style="margin:18px 0 0;"><a href="{approvals_link}" style="display:inline-block;background:#1C2C4A;'
                'color:#fff;text-decoration:none;font-weight:600;font-size:14px;'
                'padding:12px 24px;border-radius:9px;">Review approvals</a></p>'
                + _email_approver_buttons(approve_token, reject_token, info_token, receipt_token)
            )
            text = (f'(TEST) {submitter} submitted an {label} ({ref}, ${float(amount or 0):,.2f}). '
                    f'Routes to {real_name} in production. Review at {approvals_link}')
            _send_html(f'[Olympus Expenses] (TEST) {label.capitalize()} from {submitter} \u2013 routes to {real_name} \u2013 {ref}',
                       _branded_email(inner), [test_recipient_email], text=text, attachments=receipts)
        except Exception as exc:
            logger.warning('Failed to send TEST approval email to %s: %s', test_recipient_email, exc)
        return

    for approver in recipients:
        try:
            approve_token = _create_action_token(approver, 'approve', entity_type, obj.pk)
            reject_token = _create_action_token(approver, 'reject', entity_type, obj.pk)
            info_token = _create_action_token(approver, 'info', entity_type, obj.pk)
            receipt_token = _create_action_token(approver, 'receipt', entity_type, obj.pk)
            inner = (
                f'<p style="font-size:16px;font-weight:700;margin:0 0 14px;">'
                f'1 {label} requires your approval</p>'
                f'<p style="margin:0 0 6px;">Hi {_first_name_for(approver)},</p>'
                f'<p style="margin:0 0 16px;color:#4A4A5E;">'
                f'<strong>{submitter}</strong> submitted an {label} that\u2019s ready for your review.</p>'
                '<table style="font-size:13.5px;border-collapse:collapse;margin:0 0 18px;">'
                f'<tr><td style="color:#9A9AAE;padding:3px 16px 3px 0;">Reference</td><td>{ref}</td></tr>'
                f'<tr><td style="color:#9A9AAE;padding:3px 16px 3px 0;">Amount</td><td><strong>${float(amount or 0):,.2f}</strong></td></tr>'
                f'<tr><td style="color:#9A9AAE;padding:3px 16px 3px 0;">Property</td><td>{prop}</td></tr>'
                '</table>'
                f'{items_html}{receipt_note}'
                + _email_approver_buttons(approve_token, reject_token, info_token, receipt_token)
                + f'<p style="font-size:12px;color:#9A9AAE;margin:16px 0 0;">Prefer the portal? <a href="{approvals_link}" style="color:#2D5A9E;">Open your Approvals page</a>.</p>'
            )
            text = (f'{submitter} submitted an {label} ({ref}, ${float(amount or 0):,.2f}, {prop}) '
                    f'that needs your approval. Approve/reject from the email or review at {approvals_link}')
            _send_html(subject, _branded_email(inner), [approver.email], text=text, attachments=receipts)
        except Exception as exc:
            logger.warning('Failed to send approval email to %s: %s', approver.email, exc)


def notify_approved(expense_or_report):
    """Notify submitter when their expense/report is approved."""
    obj = expense_or_report
    ref = getattr(obj, 'report_number', None) or obj.expense_number
    approver = (obj.reviewed_by.get_full_name() or obj.reviewed_by.email) if obj.reviewed_by else 'Approver'
    amount = obj.total_amount if hasattr(obj, 'report_number') else obj.amount

    subject = f'[Olympus Expenses] Approved \u2013 {ref}'
    body = (
        f'Your expense submission has been approved.\n\n'
        f'Reference: {ref}\n'
        f'Amount:    ${float(amount):,.2f}\n'
        f'Approved by: {approver}\n'
    )
    # Only include a note line if the approver left one ON the approval \u2014 not a
    # leftover info-request question (that's cleared on resubmit).
    if (obj.approver_note or '').strip():
        body += f'Note: {obj.approver_note.strip()}\n'
    _send(subject, body, [obj.submitted_by.email])


def notify_rejected(expense_or_report):
    """Notify submitter when their expense/report is rejected."""
    obj = expense_or_report
    ref = getattr(obj, 'report_number', None) or obj.expense_number
    approver = (obj.reviewed_by.get_full_name() or obj.reviewed_by.email) if obj.reviewed_by else 'Approver'

    subject = f'[Olympus Expenses] Action required \u2013 {ref} rejected'
    body = (
        f'Your expense submission was rejected and requires your attention.\n\n'
        f'Reference: {ref}\n'
        f'Rejected by: {approver}\n'
        f'Reason: {obj.approver_note or "No reason provided"}\n\n'
        f'Resubmit at: {SITE_URL}/expenses/\n'
    )
    _send(subject, body, [obj.submitted_by.email])


def notify_comment(expense_or_report, comment):
    """Notify all parties on an expense/report when a comment is added (incl.
    info-requested / awaiting-receipt bounce-backs).

    The email carries the FULL context so it can be handled without opening the
    portal: the line-items table + the receipt(s) attached, plus the right
    action buttons for each recipient —
      • the submitter gets a token-authed **Reply & resubmit** form, and
      • an approver (e.g. when the submitter replies) gets Approve / Reject /
        Request info buttons.
    Sent per-recipient so each person gets buttons minted for them."""
    from django.contrib.auth import get_user_model
    U = get_user_model()

    obj = expense_or_report
    is_report = hasattr(obj, 'report_number')
    ref = obj.report_number if is_report else obj.expense_number
    desc = (obj.title if is_report else obj.description) or '(no description)'
    author = comment.author.get_full_name() or comment.author.email
    entity_type = 'report' if is_report else 'expense'
    amount = obj.total_amount if is_report else obj.amount
    prop = 'Multiple' if is_report else (obj.property_name or f'Property {obj.property_number}')
    submitter_email = (obj.submitted_by.email or '').lower()

    prev_authors = obj.db_comments.exclude(pk=comment.pk).values_list('author__email', flat=True)
    recipients = {obj.submitted_by.email} | set(prev_authors)
    recipients.discard(comment.author.email)  # don't email the person who just commented
    recipients = {r for r in recipients if r}
    if not recipients:
        return

    # Full detail so the item can be handled from the email alone.
    items_html = _line_items_html(obj) if is_report else ''
    receipts = _collect_receipt_attachments(obj, is_report)
    receipt_note = (
        f'<p style="font-size:12px;color:#3A4A66;background:#F2FBFD;border:1px solid #BFECF4;'
        f'border-radius:8px;padding:8px 11px;margin:16px 0 0;">\U0001F4CE '
        f'{len(receipts)} receipt{"s" if len(receipts) != 1 else ""} attached to this email.</p>'
    ) if receipts else ''

    portal_link = (
        f'{SITE_URL}/expenses/?view=my-expenses&role=employee&'
        f'{"openrpt" if is_report else "open"}={obj.pk}'
    )
    subject = f'[Olympus Expenses] {ref} — {desc[:70]}'

    detail_block = (
        f'<p style="font-size:15px;margin:0 0 6px;"><strong>{author}</strong> commented on this {("report" if is_report else "expense")}:</p>'
        f'<p style="font-size:13px;color:#6D6A63;margin:0 0 14px;"><strong>{ref}</strong> — {desc}</p>'
        '<table style="font-size:13.5px;border-collapse:collapse;margin:0 0 6px;">'
        f'<tr><td style="color:#9A9AAE;padding:3px 16px 3px 0;">Amount</td><td><strong>${float(amount or 0):,.2f}</strong></td></tr>'
        f'<tr><td style="color:#9A9AAE;padding:3px 16px 3px 0;">Property</td><td>{prop}</td></tr>'
        '</table>'
        f'<div style="background:#F9F8F5;border:1px solid #ECEAE5;border-radius:8px;padding:12px 14px;'
        f'font-size:13.5px;color:#1A1A2E;margin:14px 0 4px;">{comment.text}</div>'
        f'{items_html}{receipt_note}'
    )

    for email in recipients:
        try:
            is_submitter = (email or '').lower() == submitter_email
            if is_submitter:
                # Submitter side: reply + resubmit straight from the email.
                reply_token = _create_action_token(obj.submitted_by, 'reply', entity_type, obj.pk)
                actions = (
                    '<p style="font-size:13px;color:#4A4A5E;margin:20px 0 8px;font-weight:600;">'
                    'Update the expense with what was asked and send it back — no login needed:</p>'
                    + _email_submitter_reply_button(reply_token)
                    + f'<p style="font-size:12px;color:#9A9AAE;margin:14px 0 0;">Prefer the portal? '
                      f'<a href="{portal_link}" style="color:#2D5A9E;">Open it in My Expenses</a>.</p>'
                )
            else:
                # Approver side (e.g. the submitter just replied): let them close
                # the loop from the email if the item is still pending.
                ruser = U.objects.filter(email__iexact=email).first()
                if ruser and obj.status == 'pending':
                    approve_token = _create_action_token(ruser, 'approve', entity_type, obj.pk)
                    reject_token = _create_action_token(ruser, 'reject', entity_type, obj.pk)
                    info_token = _create_action_token(ruser, 'info', entity_type, obj.pk)
                    receipt_token = _create_action_token(ruser, 'receipt', entity_type, obj.pk)
                    actions = _email_approver_buttons(approve_token, reject_token, info_token, receipt_token)
                else:
                    actions = (
                        f'<a href="{portal_link}" style="display:inline-block;background:#1C2C4A;color:#fff;'
                        'text-decoration:none;font-weight:600;font-size:14px;padding:12px 24px;border-radius:9px;'
                        'margin-top:18px;">Open in the Expense Portal</a>'
                    )
            inner = detail_block + actions
            text = f'{author} commented on {ref} ({desc}): "{comment.text}". Open at {portal_link}'
            _send_html(subject, _branded_email(inner), [email], text=text, attachments=receipts)
        except Exception as exc:
            logger.warning('notify_comment failed for %s: %s', email, exc)
