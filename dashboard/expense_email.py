"""
Email notifications for the Expense Management system.
All sends are fire-and-forget: failures are logged but never raise.
"""
import logging
from django.core.mail import send_mail
from django.conf import settings

logger = logging.getLogger(__name__)

SITE_URL = getattr(settings, 'SITE_URL', 'https://olympus.olympusproperty.com')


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


def notify_submission(expense_or_report):
    """Notify approvers when an expense or report is submitted."""
    obj = expense_or_report
    is_report = hasattr(obj, 'report_number')
    ref = obj.report_number if is_report else obj.expense_number
    amount = obj.total_amount if is_report else obj.amount
    prop = 'Multiple' if is_report else (obj.property_name or f'Property {obj.property_number}')
    submitter = obj.submitted_by.get_full_name() or obj.submitted_by.email

    if is_report:
        from .models import ExpenseUserRole
        role_qs = ExpenseUserRole.objects.filter(
            role__in=['manager', 'finance_admin']
        ).select_related('user')
        recipients = [r.user.email for r in role_qs]
    else:
        recipients = _approver_emails_for_expense(obj)

    subject = f'[Olympus Expenses] New submission requires approval \u2013 {ref}'
    body = (
        f'A new expense submission requires your review.\n\n'
        f'Reference:    {ref}\n'
        f'Submitted by: {submitter}\n'
        f'Amount:       ${float(amount):,.2f}\n'
        f'Property:     {prop}\n\n'
        f'Review at: {SITE_URL}/expenses/?review={obj.pk}\n'
    )
    _send(subject, body, recipients)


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
