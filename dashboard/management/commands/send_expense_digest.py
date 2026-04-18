"""
Send approval digest emails to managers/finance admins with pending items.

Usage:
    python manage.py send_expense_digest              # all pending
    python manage.py send_expense_digest --min-age 3  # only items pending > 3 days
    python manage.py send_expense_digest --dry-run     # preview without sending

Can be scheduled via cron (e.g., daily at 8 AM):
    0 8 * * 1-5 cd /path/to/app && python manage.py send_expense_digest
"""
from datetime import timedelta
from collections import defaultdict

from django.core.management.base import BaseCommand
from django.utils import timezone
from django.core.mail import send_mail
from django.conf import settings


class Command(BaseCommand):
    help = 'Send expense approval digest emails to managers and finance admins'

    def add_arguments(self, parser):
        parser.add_argument(
            '--min-age', type=int, default=0,
            help='Only include items pending longer than N days (default: 0 = all pending)',
        )
        parser.add_argument(
            '--dry-run', action='store_true',
            help='Print digest to console without sending emails',
        )

    def handle(self, *args, **options):
        from dashboard.models import Expense, ExpenseReport, ExpenseUserRole

        min_age = options['min_age']
        dry_run = options['dry_run']
        cutoff = timezone.now() - timedelta(days=min_age) if min_age else None

        # Gather pending expenses
        exp_qs = Expense.objects.filter(status='pending').select_related('submitted_by')
        if cutoff:
            exp_qs = exp_qs.filter(submitted_at__lte=cutoff)

        # Gather pending reports
        rpt_qs = ExpenseReport.objects.filter(status='pending').select_related('submitted_by')
        if cutoff:
            rpt_qs = rpt_qs.filter(submitted_at__lte=cutoff)

        pending_exps = list(exp_qs)
        pending_rpts = list(rpt_qs)
        total_pending = len(pending_exps) + len(pending_rpts)

        if total_pending == 0:
            self.stdout.write(self.style.SUCCESS('No pending items — no digest to send.'))
            return

        # Get all approvers
        approvers = ExpenseUserRole.objects.filter(
            role__in=['manager', 'finance_admin']
        ).select_related('user')

        # Map items to approvers based on property scoping
        digest_map = defaultdict(lambda: {'expenses': [], 'reports': []})

        for approver in approvers:
            email = approver.user.email
            name = approver.user.get_full_name() or email
            is_global = approver.role == 'finance_admin' or not approver.scoped_property_numbers

            for exp in pending_exps:
                if is_global or (exp.property_number in (approver.scoped_property_numbers or [])):
                    digest_map[(email, name)]['expenses'].append(exp)

            for rpt in pending_rpts:
                if is_global:
                    digest_map[(email, name)]['reports'].append(rpt)
                else:
                    # Check if any expense in report matches scoped properties
                    rpt_props = set(rpt.expenses.values_list('property_number', flat=True))
                    if rpt_props & set(approver.scoped_property_numbers or []):
                        digest_map[(email, name)]['reports'].append(rpt)

        site_url = getattr(settings, 'SITE_URL', 'https://olympus.olympusproperty.com')
        emails_sent = 0

        for (email, name), items in digest_map.items():
            exp_list = items['expenses']
            rpt_list = items['reports']
            item_count = len(exp_list) + len(rpt_list)

            if item_count == 0:
                continue

            total_amount = (
                sum(float(e.amount or 0) for e in exp_list) +
                sum(float(r.total_amount or 0) for r in rpt_list)
            )

            # Build email body
            lines = [
                f'Hi {name.split()[0] if name else "there"},',
                '',
                f'You have {item_count} expense item{"s" if item_count != 1 else ""} '
                f'totaling ${total_amount:,.2f} awaiting your approval.',
                '',
            ]

            if rpt_list:
                lines.append(f'--- Reports ({len(rpt_list)}) ---')
                for r in rpt_list:
                    submitter = r.submitted_by.get_full_name() or r.submitted_by.email
                    days = (timezone.now() - r.submitted_at).days if r.submitted_at else 0
                    age = f'{days}d ago' if days > 0 else 'today'
                    lines.append(
                        f'  {r.report_number}  |  {submitter}  |  '
                        f'${float(r.total_amount or 0):,.2f}  |  {age}'
                    )
                lines.append('')

            if exp_list:
                lines.append(f'--- Expenses ({len(exp_list)}) ---')
                for e in exp_list:
                    submitter = e.submitted_by.get_full_name() or e.submitted_by.email
                    prop = e.property_name or f'Prop {e.property_number}'
                    days = (timezone.now() - e.submitted_at).days if e.submitted_at else 0
                    age = f'{days}d ago' if days > 0 else 'today'
                    lines.append(
                        f'  {e.expense_number}  |  {submitter}  |  '
                        f'${float(e.amount or 0):,.2f}  |  {prop}  |  {age}'
                    )
                lines.append('')

            lines += [
                f'Review and approve at: {site_url}/expenses/',
                '',
                '— Olympus Expense System',
            ]

            body = '\n'.join(lines)
            subject = (
                f'[Olympus Expenses] {item_count} item{"s" if item_count != 1 else ""} '
                f'awaiting your approval (${total_amount:,.2f})'
            )

            if dry_run:
                self.stdout.write(self.style.WARNING(f'\n--- TO: {email} ---'))
                self.stdout.write(f'Subject: {subject}')
                self.stdout.write(body)
            else:
                try:
                    send_mail(
                        subject=subject,
                        message=body,
                        from_email=settings.DEFAULT_FROM_EMAIL,
                        recipient_list=[email],
                        fail_silently=False,
                    )
                    emails_sent += 1
                except Exception as exc:
                    self.stderr.write(self.style.ERROR(f'Failed to send to {email}: {exc}'))

        if dry_run:
            self.stdout.write(self.style.WARNING(
                f'\n[DRY RUN] Would have sent {len(digest_map)} digest emails '
                f'covering {total_pending} pending items.'
            ))
        else:
            self.stdout.write(self.style.SUCCESS(
                f'Sent {emails_sent} digest email{"s" if emails_sent != 1 else ""} '
                f'covering {total_pending} pending items.'
            ))
