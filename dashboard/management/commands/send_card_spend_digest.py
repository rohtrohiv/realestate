"""
Weekly Corporate Card Spend digest email.

Summarizes one week of spend from web_ai.card_transactions — headline KPIs (with
a trailing 4-week-average benchmark), spend by merchant / user / category, the
week's largest transactions, and any flagged items — as a brand-styled HTML email
sent via Microsoft Graph (the send_mail helper in dashboard/graph_api.py).

Usage:
    # Iterate on layout — writes HTML to a temp file and opens it in the browser:
    python manage.py send_card_spend_digest --preview

    # Send a test to one or more recipients:
    python manage.py send_card_spend_digest --to nehal.patel@olympusproperty.com

    # Print subject + summary, no send:
    python manage.py send_card_spend_digest --dry-run

    # Report a specific calendar week (Mon-Sun) — pass any date in that week:
    python manage.py send_card_spend_digest --week-of 2026-05-20

The reporting week runs SATURDAY through FRIDAY. With no --week-of, it defaults to
the most recently completed Sat-Fri week relative to today. The job runs Mondays,
so a Monday send reports the Sat-Fri week that ended the previous Friday.

Notes:
  - Mirrors the dashboard flag rules (Disputed, Stalled approval, High Value
    >= $2,500, International) so the flagged callout matches /card-transactions/.
  - MCC category labels are normalized for executives: misleading codes are
    remapped (e.g. "BOOK STORES" -> "Online Retail (Amazon)") and the double
    spaces in raw MCC text are collapsed to " & ".
"""
from __future__ import annotations

import os
import re
import tempfile
import webbrowser
from collections import defaultdict
from datetime import date, datetime, timedelta
from decimal import Decimal

from django.conf import settings
from django.core.management.base import BaseCommand, CommandError
from django.db import connection
from django.template.loader import render_to_string

# Recipients come from the CardSpendDigestSubscriber table (managed at
# /card-spend/subscribers/). FALLBACK_RECIPIENTS is used only if that table is
# empty or unavailable (e.g. before the migration has run), so a send never
# silently goes nowhere.
FALLBACK_RECIPIENTS = (
    'chandler@olympusproperty.com',
    'Wade.Madden@olympusproperty.com',
    'Lisa.Clark@olympusproperty.com',
)

HIGH_VALUE = Decimal('2500')
US_COUNTRIES = {'US', 'USA', 'UNITED STATES', ''}

# MCC labels are raw and sometimes misleading; normalize for an exec-facing label.
MCC_RELABEL = {
    'BOOK STORES': 'Online Retail (Amazon)',
}


def clean_category(mcc: str) -> str:
    """Friendly, exec-facing category label from a raw MCC description."""
    if not mcc:
        return 'Uncategorized'
    key = mcc.strip().upper()
    if key in MCC_RELABEL:
        return MCC_RELABEL[key]
    return re.sub(r'\s{2,}', ' & ', mcc.strip()).title()


def _first_name_from_email(email: str) -> str:
    if not email or '@' not in email:
        return 'there'
    first = email.split('@', 1)[0].split('.', 1)[0].split('+', 1)[0].split('_', 1)[0]
    return first.capitalize() if first else 'there'


class Command(BaseCommand):
    help = 'Send the weekly Corporate Card Spend digest email.'

    def add_arguments(self, parser):
        parser.add_argument('--preview', action='store_true',
                            help='Render the email HTML to a temp file and open it in the browser. No send.')
        parser.add_argument('--to', nargs='*', default=None,
                            help='Recipient email(s), space-separated. Defaults to the dashboard owner.')
        parser.add_argument('--cc', nargs='*', default=None,
                            help='CC email(s), space-separated. Optional.')
        parser.add_argument('--bcc', nargs='*', default=None,
                            help='BCC email(s) — silent copy, not visible to other recipients. Optional.')
        parser.add_argument('--from-email', default=None,
                            help='Send-as mailbox. Default: DIGEST_FROM_EMAIL setting, else the dashboard owner.')
        parser.add_argument('--site-url', default=None,
                            help='Override the base URL used for the dashboard button '
                                 '(e.g. a test server). Default: https://olympusproperty.ai.')
        parser.add_argument('--dry-run', action='store_true',
                            help='Print subject + summary to stdout. No send, no preview file.')
        parser.add_argument('--week-of', default=None,
                            help='Report the Sat-Fri week containing this date (YYYY-MM-DD). '
                                 'Default: most recently completed Sat-Fri week relative to today.')
        parser.add_argument('--force', action='store_true',
                            help='Bypass the data-freshness guard and send even if the database '
                                 'is not current through the end of the reporting week.')

    def _active_recipients(self):
        """Active subscriber emails from CardSpendDigestSubscriber.

        Falls back to FALLBACK_RECIPIENTS if the table is empty or unavailable
        (e.g. before its migration has run), so a scheduled send never goes to
        nobody.
        """
        try:
            from dashboard.models import CardSpendDigestSubscriber
            emails = list(
                CardSpendDigestSubscriber.objects.filter(is_active=True)
                .values_list('email', flat=True)
            )
            return emails or list(FALLBACK_RECIPIENTS)
        except Exception as e:
            self.stderr.write(self.style.WARNING(
                f'Subscriber lookup failed ({e}); using fallback recipients.'))
            return list(FALLBACK_RECIPIENTS)

    def handle(self, *args, **opts):
        recipients = opts['to'] or self._active_recipients()
        cc = opts['cc'] or None
        bcc = opts['bcc'] or None
        start, end = self._week_bounds(opts['week_of'])

        self.stdout.write(f'Building card-spend digest for {start} … {end} (Sat–Fri)')
        ctx = self._build_context(start, end, site_url_override=opts.get('site_url'))
        subject = f"Weekly Card Spend — {ctx['week_range_display']}"

        if opts['dry_run']:
            self.stdout.write(self.style.WARNING(f'\n[DRY RUN] Subject: {subject}'))
            self.stdout.write(f'  From: {opts["from_email"] or getattr(settings, "DIGEST_FROM_EMAIL", None) or "theresa.morgan@olympusproperty.com"}')
            self.stdout.write(f'  Recipients: {", ".join(recipients)}')
            if cc:
                self.stdout.write(f'  CC: {", ".join(cc)}')
            if bcc:
                self.stdout.write(f'  BCC (silent): {", ".join(bcc)}')
            self.stdout.write(f'  Spend: ${ctx["_total"]:,.0f} · {ctx["total_transactions"]} txns · '
                              f'{ctx["unique_cardholders"]} cardholders · {ctx["flagged_count"]} flagged')
            self.stdout.write(f'  Summary: {re.sub(r"<[^>]+>", "", ctx["exec_summary"])}')
            return

        if opts['preview']:
            html = render_to_string('email/card_spend_digest.html', ctx)
            path = os.path.join(tempfile.gettempdir(), 'card_spend_digest_preview.html')
            with open(path, 'w', encoding='utf-8') as fh:
                fh.write(html)
            self.stdout.write(self.style.SUCCESS(f'Preview written to: {path}'))
            webbrowser.open(f'file:///{path.replace(os.sep, "/")}')
            return

        from dashboard.graph_api import send_mail as graph_send_mail
        from_email = (opts['from_email']
                      or getattr(settings, 'DIGEST_FROM_EMAIL', None)
                      or 'theresa.morgan@olympusproperty.com')

        # ── Data-freshness guard ──────────────────────────────────────────
        # Never email a stale/incomplete week to executives. If the database
        # isn't current through the end of the reporting week (i.e. the JPM
        # daily pull/import hasn't caught up), SKIP the send and alert the
        # monitor(s) instead. --force bypasses.
        latest = self._latest_data_date()
        if not opts['force'] and (latest is None or latest < end):
            alert_to = bcc or [from_email]
            warn = (f"Weekly Card Spend digest for {start:%b %d}–{end:%b %d, %Y} was "
                    f"NOT sent: card data is only current through "
                    f"{latest.strftime('%b %d, %Y') if latest else 'no data found'}, "
                    f"but the reporting week runs through {end:%b %d, %Y}. The JPM daily "
                    f"pull/import has not refreshed the database. No email went to the "
                    f"recipients. Re-run with --force to send anyway once data is loaded.")
            self.stderr.write(self.style.ERROR(warn))
            alert_html = (
                f'<div style="font-family:DM Sans,Segoe UI,Arial,sans-serif;color:#1C2C4A;'
                f'font-size:14px;line-height:1.5;">'
                f'<p><strong>⚠ Weekly Card Spend digest was skipped — stale data.</strong></p>'
                f'<p>{warn}</p>'
                f'<p style="color:#6b7280;font-size:12px;">Automated guard on '
                f'<code>send_card_spend_digest</code>. Once the JPM pull/import is current, '
                f'the next scheduled run will send normally.</p></div>')
            graph_send_mail(from_email=from_email, to_emails=alert_to,
                            subject=f'[Card Spend] Weekly digest SKIPPED — data stale (through '
                                    f'{latest.strftime("%b %d") if latest else "n/a"})',
                            body_html=alert_html)
            return

        # Real send via Microsoft Graph. One email to all recipients (so they share the
        # thread and can reply-all), with optional CC.
        html = render_to_string('email/card_spend_digest.html', ctx)
        self.stdout.write(f'Sending from: {from_email}')
        self.stdout.write(f'Sending to:   {", ".join(recipients)}')
        if cc:
            self.stdout.write(f'CC:           {", ".join(cc)}')
        if bcc:
            self.stdout.write(f'BCC (silent): {", ".join(bcc)}')
        ok = graph_send_mail(from_email=from_email, to_emails=recipients,
                             subject=subject, body_html=html, cc_emails=cc, bcc_emails=bcc)
        if ok:
            self.stdout.write(self.style.SUCCESS(
                f'Send succeeded — delivered to {len(recipients)} recipient(s).'))
        else:
            self.stderr.write(self.style.ERROR(
                'Send failed — check the [Graph] send_mail error above. Most likely '
                'Mail.Send is not granted on the Azure AD app reg for the sending mailbox.'))

    # ── data ─────────────────────────────────────────────────────────────

    def _week_bounds(self, week_of_opt):
        """Return (start, end) for the reporting week — a SATURDAY→FRIDAY week.

        With --week-of, use the Sat-Fri week containing that date. Otherwise default
        to the most recently completed Sat-Fri week relative to today (the one that
        ended on the most recent Friday). The job runs Mondays, so a Monday send
        reports the Sat-Fri week that ended the previous Friday.
        """
        # weekday(): Mon=0, Tue=1, Wed=2, Thu=3, Fri=4, Sat=5, Sun=6
        if week_of_opt:
            try:
                d = datetime.strptime(week_of_opt, '%Y-%m-%d').date()
            except ValueError:
                raise CommandError(f'--week-of must be YYYY-MM-DD, got: {week_of_opt}')
            saturday = d - timedelta(days=(d.weekday() - 5) % 7)   # Saturday on/before d
            return saturday, saturday + timedelta(days=6)          # Sat … Fri

        today = date.today()
        friday = today - timedelta(days=(today.weekday() - 4) % 7)  # most recent Friday on/before today
        if friday >= today:                     # only happens if run ON a Friday → step back a week
            friday -= timedelta(days=7)
        start = friday - timedelta(days=6)       # the preceding Saturday
        return start, friday                     # Sat … Fri

    def _latest_data_date(self):
        """Most recent transaction_date in the card_transactions view (or None)."""
        with connection.cursor() as c:
            c.execute("SELECT MAX(transaction_date) FROM web_ai.card_transactions "
                      "WHERE transaction_amount IS NOT NULL")
            return c.fetchone()[0]

    def _load(self, start, end):
        # Include ALL posted transactions in the date range — both finalized
        # ('Purchase') and not-yet-finalized ('No') — per the reporting rule
        # "anything with a transaction date in the range". (Previously this
        # excluded transaction_type='No', which understated recent weeks since
        # most recent charges haven't been finalized by JPM yet.)
        sql = """
            SELECT transaction_date, transaction_amount, merchant_name, cardholder,
                   merchant_city, merchant_state_province, merchant_country,
                   mcc_description, dispute_indicator, transaction_approval_status
            FROM web_ai.card_transactions
            WHERE transaction_amount IS NOT NULL
              AND transaction_date BETWEEN %s AND %s
        """
        with connection.cursor() as c:
            c.execute(sql, [start, end])
            cols = [d.name for d in c.description]
            return [dict(zip(cols, r)) for r in c.fetchall()]

    def _build_context(self, start, end, site_url_override=None) -> dict:
        txns = self._load(start, end)

        def total(rows):
            return sum(t['transaction_amount'] for t in rows) or Decimal('0')

        cur_total = total(txns)
        n = len(txns)
        avg = cur_total / n if n else Decimal('0')
        cardholders = {t['cardholder'] for t in txns if t['cardholder']}

        # Benchmark: trailing 4-week average (the 4 full weeks before this one).
        trailing = []
        for w in range(1, 5):
            ws = start - timedelta(days=7 * w)
            trailing.append(total(self._load(ws, ws + timedelta(days=6))))
        trailing_avg = sum(trailing) / len(trailing) if trailing else Decimal('0')

        def vs_avg(cur, base):
            if not base:
                return None
            pct = float((cur - base) / base * 100)
            arrow = '▲' if pct > 0 else ('▼' if pct < 0 else '—')
            tone = 'bad' if pct > 0 else ('good' if pct < 0 else 'neutral')
            return {'arrow': arrow, 'text': f'{abs(pct):.0f}% vs 4-wk avg', 'tone': tone}

        kpis = [
            {'label': 'Total Spend', 'value': f'${cur_total:,.0f}', 'wow': vs_avg(cur_total, trailing_avg)},
            {'label': 'Transactions', 'value': f'{n:,}', 'sub': 'card swipes'},
            {'label': 'Avg Ticket', 'value': f'${avg:,.0f}', 'sub': 'per transaction'},
            {'label': 'Active Cardholders', 'value': str(len(cardholders)), 'sub': 'with spend this week'},
        ]

        top_merchants = self._rank(txns, 'merchant_name', cur_total, with_avg=False)
        top_cardholders = self._rank(txns, 'cardholder', cur_total, with_avg=True)
        top_categories = self._rank(txns, 'mcc_description', cur_total, with_avg=False, label_fn=clean_category)[:8]

        high_value = [
            {'date': t['transaction_date'].strftime('%b %d'),
             'merchant': t['merchant_name'] or 'Unspecified',
             'cardholder': t['cardholder'] or '—',
             'amount': t['transaction_amount']}
            for t in sorted(txns, key=lambda x: x['transaction_amount'], reverse=True)[:8]
        ]

        # Flagged — same rules as the dashboard.
        flagged = [t for t in txns if self._flags(t)]
        flagged_count = len(flagged)
        flagged_total = total(flagged)

        top10_merch_share = sum(m['share'] for m in top_merchants[:10])

        # Executive summary sentence.
        top_cat = top_categories[0]['name'] if top_categories else 'n/a'
        second_cat = top_categories[1]['name'] if len(top_categories) > 1 else None
        if trailing_avg:
            _pct = (cur_total - trailing_avg) / trailing_avg * 100
            trend = (f"{abs(_pct):.0f}% {'above' if _pct > 0 else 'below'} the 4-week average"
                     if abs(_pct) >= 1 else "in line with the 4-week average")
        else:
            trend = "with no prior baseline"
        cat_phrase = f"led by {top_cat}" + (f" and {second_cat}" if second_cat else '')
        review = ("No transactions require review." if not flagged_count
                  else f"{flagged_count} transaction{'s' if flagged_count != 1 else ''} flagged for review.")
        exec_summary = (
            f"Corporate card spend was <strong>${cur_total:,.0f}</strong> across "
            f"<strong>{n:,}</strong> transactions this week ({trend}), {cat_phrase}. "
            f"The top 10 merchants account for {top10_merch_share:.0f}% of spend. {review}")

        site_url = site_url_override or getattr(settings, 'SITE_URL', 'https://olympusproperty.ai')
        now = datetime.now()
        generated = now.strftime('%a %b %d, %Y · %#I:%M %p') if os.name == 'nt' else now.strftime('%a %b %d, %Y · %-I:%M %p')

        return {
            'week_range_display': f"{start.strftime('%b %d')} – {end.strftime('%b %d, %Y')}",
            'exec_summary': exec_summary,
            'kpis': kpis,
            'top_merchants': top_merchants[:10],
            'top_cardholders': top_cardholders[:10],
            'top_categories': top_categories,
            'high_value': high_value,
            'top10_merch_share': round(top10_merch_share),
            'total_transactions': n,
            'unique_cardholders': len(cardholders),
            'flagged_count': flagged_count,
            'flagged_total': flagged_total,
            # Route through the /r/ deep-link trampoline so unauthenticated
            # recipients are returned to the Corporate Card dashboard *after*
            # SSO sign-in, instead of being dropped on the default landing page.
            # (Requires '/card-transactions/' in DEEP_LINK_ALLOWED_PREFIXES.)
            'dashboard_url': f'{site_url}/r/?to=/card-transactions/',
            # "Manage subscribers" button — same /r/ trampoline so recipients
            # land on the subscriber page after SSO sign-in.
            'manage_url': f'{site_url}/r/?to=/card-spend/subscribers/',
            'generated_at': generated,
            '_total': cur_total,  # for dry-run only
        }

    def _rank(self, txns, field, cur_total, with_avg, label_fn=None):
        agg = defaultdict(lambda: {'s': Decimal('0'), 'c': 0})
        for t in txns:
            k = (label_fn(t[field]) if label_fn else (t[field] or 'Unspecified'))
            agg[k]['s'] += t['transaction_amount']
            agg[k]['c'] += 1
        rows = []
        for k, v in agg.items():
            row = {'name': k, 'total_spend': v['s'], 'txn_count': v['c'],
                   'share': float(v['s'] / cur_total * 100) if cur_total else 0}
            if with_avg:
                row['avg_ticket'] = v['s'] / v['c'] if v['c'] else Decimal('0')
            rows.append(row)
        return sorted(rows, key=lambda x: x['total_spend'], reverse=True)

    def _flags(self, t) -> bool:
        if (t['dispute_indicator'] or '').upper() in ('Y', 'YES'):
            return True
        if (t['transaction_approval_status'] or '') == 'Stalled':
            return True
        if t['transaction_amount'] is not None and t['transaction_amount'] >= HIGH_VALUE:
            return True
        if t['merchant_country'] and t['merchant_country'].upper() not in US_COUNTRIES:
            return True
        return False
