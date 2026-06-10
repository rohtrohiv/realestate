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

SITE_URL = getattr(settings, 'SITE_URL', 'https://olympus.olympusproperty.com')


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
    try:
        send_mail(
            subject=subject,
            message=body,
            from_email=settings.DEFAULT_FROM_EMAIL,
            recipient_list=list({r for r in recipients if r}),
            fail_silently=False,
        )
    except Exception as exc:
        logger.warning('Expense email failed: %s | to=%s', exc, recipients)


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
    from .models import OllyEmployee, ExpenseUserRole
    from django.contrib.auth import get_user_model
    if not submitter or not submitter.email:
        return None
    # 1. Explicit override on the submitter's ExpenseUserRole.
    role = ExpenseUserRole.objects.filter(user=submitter).select_related('approver_override').first()
    if role and role.approver_override:
        return role.approver_override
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


def notify_submission(expense_or_report):
    """Notify approvers when an expense or report is submitted, with one-click approve/reject links."""
    from .models import ExpenseUserRole
    from django.contrib.auth.models import User

    obj = expense_or_report
    is_report = hasattr(obj, 'report_number')
    ref = obj.report_number if is_report else obj.expense_number
    amount = obj.total_amount if is_report else obj.amount
    prop = 'Multiple' if is_report else (obj.property_name or f'Property {obj.property_number}')
    submitter = obj.submitted_by.get_full_name() or obj.submitted_by.email
    entity_type = 'report' if is_report else 'expense'

    if is_report:
        role_qs = ExpenseUserRole.objects.filter(
            role__in=['manager', 'finance_admin']
        ).select_related('user')
        approver_users = [r.user for r in role_qs]
    else:
        role_qs = ExpenseUserRole.objects.filter(
            role__in=['manager', 'finance_admin']
        ).select_related('user')
        approver_users = []
        for r in role_qs:
            if r.all_properties or r.role == 'finance_admin':
                approver_users.append(r.user)
            elif obj.property_number and obj.property_number in (r.scoped_property_numbers or []):
                approver_users.append(r.user)

    # Always include the submitter's direct supervisor (from OllyEmployee
    # lookup) if not already in the property-scoped list. Direct supervisor
    # is the canonical approver per Linh's 2026-06-08 framing.
    supervisor = _supervisor_user_for(obj.submitted_by)
    if supervisor and not any(u.id == supervisor.id for u in approver_users):
        approver_users.append(supervisor)

    # Apply active delegations (swap out-of-office approvers for their delegates)
    approver_users = _apply_delegations(approver_users)

    subject = f'[Olympus Expenses] New submission requires approval \u2013 {ref}'

    # Send individual emails with personalized one-click links
    for approver in approver_users:
        try:
            approve_token = _create_action_token(approver, 'approve', entity_type, obj.pk)
            reject_token = _create_action_token(approver, 'reject', entity_type, obj.pk)

            body = (
                f'A new expense submission requires your review.\n\n'
                f'Reference:    {ref}\n'
                f'Submitted by: {submitter}\n'
                f'Amount:       ${float(amount):,.2f}\n'
                f'Property:     {prop}\n\n'
                f'--- Quick Actions ---\n'
                f'Approve: {SITE_URL}/api/expense-action/{approve_token}/\n'
                f'Reject:  {SITE_URL}/api/expense-action/{reject_token}/\n\n'
                f'Or review in detail: {SITE_URL}/expenses/?review={obj.pk}\n'
            )
            _send(subject, body, [approver.email])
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
        f'Note: {obj.approver_note or "None"}\n'
    )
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
    """Notify all parties on an expense/report when a comment is added."""
    obj = expense_or_report
    ref = getattr(obj, 'report_number', None) or obj.expense_number
    author = comment.author.get_full_name() or comment.author.email

    # Collect: submitter + all previous commenters
    if hasattr(obj, 'report_number'):
        prev_authors = obj.db_comments.exclude(pk=comment.pk).values_list('author__email', flat=True)
    else:
        prev_authors = obj.db_comments.exclude(pk=comment.pk).values_list('author__email', flat=True)

    recipients = {obj.submitted_by.email} | set(prev_authors)
    recipients.discard(comment.author.email)  # don't email the person who just commented

    subject = f'[Olympus Expenses] New comment on {ref}'
    body = (
        f'{author} added a comment on {ref}:\n\n'
        f'"{comment.text}"\n\n'
        f'View at: {SITE_URL}/expenses/?review={obj.pk}\n'
    )
    _send(subject, body, recipients)
