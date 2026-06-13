"""
Monthly Financial Reporting digest email (internal Ops).

Summarizes the Financial Reporting page (build_financial_data) — portfolio
headline KPIs (revenue, NOI, NOI margin, OpEx, net income, ANCF) with actual-vs-
budget deltas, an Actual vs Budget table, Top NOI Performers, a Watch List of
communities trailing plan, and a By-Regional-Manager rollup — as a brand-styled
HTML email sent via Microsoft Graph (send_mail in dashboard/graph_api.py).

Usage:
    # Iterate on layout — writes HTML to a temp file and opens it in the browser:
    python manage.py send_financial_digest --preview

    # Send a test to one or more recipients:
    python manage.py send_financial_digest --to nehal.patel@olympusproperty.com

    # Print subject + summary, no send:
    python manage.py send_financial_digest --dry-run

    # Report a specific period (defaults to the latest month in the actuals):
    python manage.py send_financial_digest --month 2026-05

Mirrors the dashboard exactly by reusing build_financial_data() — same investor
exclusions (LivCor/BX), same Development filter, same recap dedup. Variance is
actual NOI vs budget NOI; properties without a budget are excluded from the
variance-ranked tables but still count toward portfolio totals.
"""
from __future__ import annotations

import os
import re
import tempfile
import webbrowser
from collections import defaultdict
from datetime import datetime

from django.conf import settings
from django.core.management.base import BaseCommand, CommandError
from django.template.loader import render_to_string

# Default recipient when --to is omitted (the dashboard owner).
DEFAULT_RECIPIENT = 'nehal.patel@olympusproperty.com'

# How many rows in the Top Performers / Watch List tables.
RANK_LIMIT = 5
# Minimum budgeted NOI (abs) to rank a property — filters noise from near-zero plans.
MIN_BUDGET_NOI = 50_000


def _money(v):
    """Compact dollar formatting: $1.6M, $936K, -$1.5M."""
    try:
        n = float(v or 0)
    except (TypeError, ValueError):
        return '$0'
    sign = '-' if n < 0 else ''
    a = abs(n)
    if a >= 1_000_000:
        return f'{sign}${a / 1_000_000:.1f}M'
    if a >= 1_000:
        return f'{sign}${a / 1_000:.0f}K'
    return f'{sign}${a:.0f}'


def _signed_money(v):
    """Like _money but always shows a leading + for positives."""
    n = float(v or 0)
    return ('+' if n > 0 else ('−' if n < 0 else '')) + _money(abs(n))


def _pct(part, whole):
    """Signed percent of part relative to abs(whole); None if whole is ~0."""
    try:
        w = abs(float(whole or 0))
        if w < 1:
            return None
        return round(float(part or 0) / w * 100, 1)
    except (TypeError, ValueError):
        return None


def _pct_str(p):
    if p is None:
        return '—'
    arrow = '−' if p < 0 else '+'
    return f'{arrow}{abs(p):.1f}%'


class Command(BaseCommand):
    help = 'Send the monthly Financial Reporting digest email (internal Ops).'

    def add_arguments(self, parser):
        parser.add_argument('--preview', action='store_true',
                            help='Render the email HTML to a temp file and open it in the browser. No send.')
        parser.add_argument('--to', nargs='*', default=None,
                            help='Recipient email(s), space-separated. Defaults to the dashboard owner.')
        parser.add_argument('--dry-run', action='store_true',
                            help='Print subject + summary to stdout. No send, no preview file.')
        parser.add_argument('--month', default=None,
                            help='Report through this month (YYYY-MM). Default: latest month in the actuals.')

    def handle(self, *args, **opts):
        recipients = opts['to'] or [DEFAULT_RECIPIENT]

        as_of_month = None
        if opts['month']:
            try:
                y, m = opts['month'].split('-')
                as_of_month = (int(y), int(m))
            except (ValueError, IndexError):
                raise CommandError(f'--month must be YYYY-MM, got: {opts["month"]}')

        self.stdout.write('Building financial digest from build_financial_data() …')
        ctx = self._build_context(as_of_month)
        subject = f"Financial Reporting — {ctx['as_of_display']} ({_money(ctx['_noi'])} NOI)"

        if opts['dry_run']:
            self.stdout.write(self.style.WARNING(f'\n[DRY RUN] Subject: {subject}'))
            self.stdout.write(f'  Recipients: {", ".join(recipients)}')
            self.stdout.write(f'  Properties: {ctx["property_count"]} · Units: {ctx["total_units"]:,}')
            self.stdout.write(f'  Summary: {re.sub(r"<[^>]+>", "", ctx["exec_summary"])}')
            return

        if opts['preview']:
            html = render_to_string('email/financial_digest.html', ctx)
            path = os.path.join(tempfile.gettempdir(), 'financial_digest_preview.html')
            with open(path, 'w', encoding='utf-8') as fh:
                fh.write(html)
            self.stdout.write(self.style.SUCCESS(f'Preview written to: {path}'))
            webbrowser.open(f'file:///{path.replace(os.sep, "/")}')
            return

        # Real send via Microsoft Graph.
        from dashboard.graph_api import send_mail as graph_send_mail
        from_email = getattr(settings, 'DIGEST_FROM_EMAIL', None) or 'theresa.morgan@olympusproperty.com'
        html = render_to_string('email/financial_digest.html', ctx)
        self.stdout.write(f'Sending from: {from_email}')
        sent, failed = 0, 0
        for recipient in recipients:
            self.stdout.write(f'Sending to:   {recipient}')
            ok = graph_send_mail(from_email=from_email, to_emails=[recipient],
                                 subject=subject, body_html=html)
            if ok:
                sent += 1
            else:
                failed += 1
                self.stderr.write(self.style.ERROR(f'  Failed: {recipient}'))
        if failed == 0 and sent > 0:
            self.stdout.write(self.style.SUCCESS(f'Send succeeded — {sent} email(s) delivered.'))
        else:
            self.stderr.write(self.style.ERROR(
                'Send failed — check the [Graph] send_mail error above. Most likely '
                'Mail.Send is not granted on the Azure AD app reg for the sending mailbox.'))

    # ── data ─────────────────────────────────────────────────────────────

    def _build_context(self, as_of_month) -> dict:
        from dashboard.financial_data_builder import build_financial_data

        data = build_financial_data(investor_exclude='LivCor', as_of_month=as_of_month)
        portfolio = data.get('portfolio', {}) or {}
        props = data.get('props', []) or []
        as_of_display = data.get('as_of') or 'Latest'
        sel_month = data.get('selected_month')

        # The builder sums actuals YTD (month <= selected) but the budget over the
        # full year. Comparing the two makes everything look ~50% "behind", so build
        # a like-for-like YTD budget (months 1..sel_month) for all variance math.
        codes = [p.get('code') for p in props if p.get('code')]
        ytd_b_portfolio, ytd_b_by_code = self._ytd_budget(codes, sel_month)
        ytd_a_portfolio, _ = self._ytd_actuals(codes, sel_month)
        snap_meta = self._snapshot_meta()
        signal = self._rent_occ_signal(codes, sel_month, snap_meta)
        mtd = self._mtd_block(codes, sel_month)
        ss_yoy = self._same_store_yoy(codes, sel_month)

        # ── Headline KPIs (portfolio actual vs budget, both YTD) ──
        rev = portfolio.get('total_rev', 0)
        opex = portfolio.get('total_opex', 0)
        noi = portfolio.get('total_noi', 0)
        ni = portfolio.get('total_ni', 0)
        ancf = portfolio.get('total_ancf', 0)
        units = portfolio.get('total_units', 0)
        noi_margin = portfolio.get('noi_margin', 0)
        b_rev = ytd_b_portfolio.get('rev', 0)
        b_opex = ytd_b_portfolio.get('opex', 0)
        b_noi = ytd_b_portfolio.get('noi', 0)
        b_ni = ytd_b_portfolio.get('ni', 0)
        b_margin = round(b_noi / b_rev * 100, 1) if b_rev else 0

        def _delta(actual, budget, good_when_over=True):
            p = _pct(actual - budget, budget)
            if p is None:
                return None
            over = p >= 0
            tone = 'good' if over == good_when_over else 'bad'
            verb = 'vs budget' if over else 'under budget'
            return {'arrow': '▲' if over else '▼',
                    'text': f'{abs(p):.1f}% {verb}', 'tone': tone}

        margin_bps = round((noi_margin - b_margin) * 100) if b_margin else None
        margin_delta = None
        if margin_bps is not None:
            margin_delta = {'arrow': '▲' if margin_bps >= 0 else '▼',
                            'text': f'{abs(margin_bps)} bps vs budget',
                            'tone': 'good' if margin_bps >= 0 else 'bad'}

        # Portfolio physical occupancy (occupied / total units across displayed props).
        occ_units = sum((snap_meta.get(str(c)) or {}).get('occupied', 0) for c in codes)
        occ_total = sum((snap_meta.get(str(c)) or {}).get('units', 0) for c in codes)
        occ_pct = round(occ_units / occ_total * 100, 1) if occ_total else None

        kpis = [
            {'label': 'Total Revenue', 'value': _money(rev), 'delta': _delta(rev, b_rev)},
            {'label': 'Operating Expense', 'value': _money(opex),
             'delta': _delta(opex, b_opex, good_when_over=False)},
            {'label': 'Net Operating Income', 'value': _money(noi),
             'tone': 'good', 'delta': _delta(noi, b_noi)},
            {'label': 'NOI Margin', 'value': f'{noi_margin:.1f}%', 'delta': margin_delta},
            {'label': 'Net Income', 'value': _money(ni), 'delta': _delta(ni, b_ni)},
            {'label': 'Occupancy', 'value': (f'{occ_pct:.1f}%' if occ_pct is not None else '—'),
             'sub': (f'{occ_units:,} of {occ_total:,} units' if occ_total else None)},
        ]

        # ── Actual vs Budget table ──
        def _avb(metric, a, b, good_when_over=True):
            var = a - b
            over = var >= 0
            tone = 'good' if over == good_when_over else 'bad'
            return {'metric': metric, 'actual': _money(a), 'budget': _money(b),
                    'variance': _signed_money(var), 'tone': tone}

        avb_rows = [
            _avb('Revenue', rev, b_rev),
            _avb('Operating Expense', opex, b_opex, good_when_over=False),
            _avb('Net Operating Income', noi, b_noi),
            _avb('Net Income', ni, b_ni),
        ]

        # ── Revenue drivers (what's moving revenue vs budget, YTD) ──
        # GPR framing: Gross Potential Rent, then Rent Adjustments (vacancy /
        # concessions / loss-to-lease, a negative line), Other Income, and Retail &
        # Commercial — together these reconcile to Total Operating Revenue. Over
        # budget = favorable (green) since more revenue is good; the same holds for
        # adjustments (a smaller loss than planned is favorable).
        REV_CATS = [
            ('gross', 'Gross Potential Rent'), ('adj', 'Rent Adjustments'),
            ('other', 'Other Income'), ('comm', 'Retail & Commercial'),
        ]
        # Kept in income-statement order (GPR → adjustments → other → commercial)
        # rather than swing-sorted: only four components, and the top-line reads
        # most naturally as a waterfall.
        rev_rows = []
        for key, label in REV_CATS:
            a_rev = ytd_a_portfolio.get(key, 0)
            b_rev_c = ytd_b_portfolio.get(key, 0)
            if not a_rev and not b_rev_c:
                continue
            var = a_rev - b_rev_c  # positive = above budget = favorable
            pct = _pct(var, b_rev_c)
            rev_rows.append({
                'cat': label, 'actual': _money(a_rev), 'budget': _money(b_rev_c),
                'var': _signed_money(var) + (f' ({_pct_str(pct)})' if pct is not None else ''),
                'tone': 'good' if var >= 0 else 'bad',
            })

        # ── Expense drivers (what's moving OpEx vs budget, YTD) ──
        # Each operating-expense category, actual vs YTD budget, ranked by the size
        # of the dollar swing. Over budget = unfavorable (red); under = favorable.
        EXP_CATS = [
            ('payroll', 'Payroll & Benefits'), ('instax', 'Insurance & Taxes'),
            ('rm', 'Repair & Maintenance'), ('utilities', 'Utilities'),
            ('contract', 'Contract Services'), ('ga', 'General & Admin'),
            ('marketing', 'Marketing'), ('turnover', 'Turnover'),
            ('mgmt', 'Management Fee'),
        ]
        exp_rows = []
        for key, label in EXP_CATS:
            a_exp = ytd_a_portfolio.get(key, 0)
            b_exp = ytd_b_portfolio.get(key, 0)
            if not a_exp and not b_exp:
                continue
            var = a_exp - b_exp  # positive = over budget = unfavorable
            pct = _pct(var, b_exp)
            exp_rows.append({
                'cat': label, 'actual': _money(a_exp), 'budget': _money(b_exp),
                'var': _signed_money(var) + (f' ({_pct_str(pct)})' if pct is not None else ''),
                'tone': 'bad' if var > 0 else 'good',
                '_abs': abs(var),
            })
        exp_rows.sort(key=lambda r: -r['_abs'])

        # ── Per-property NOI variance (only props with a real budget) ──
        ranked = []
        for p in props:
            pk = p.get('kpis', {}) or {}
            a_noi = pk.get('noi', 0)
            code = str(p.get('code'))
            p_bnoi = ytd_b_by_code.get(code, {}).get('noi', 0)
            if abs(p_bnoi) < MIN_BUDGET_NOI:
                continue
            # Rank by dollar variance, not percent: a property whose NOI has gone
            # negative produces a meaningless % (e.g. -311%) that would dominate the
            # ranking. Dollar variance surfaces the properties actually driving the
            # portfolio miss. Percent is shown alongside only when it's meaningful
            # (positive actual NOI), else suppressed.
            var_dollar = a_noi - p_bnoi
            var_pct = _pct(var_dollar, p_bnoi) if a_noi > 0 else None
            sm = snap_meta.get(code) or {}
            p_occ = round(sm['occupied'] / sm['units'] * 100, 1) if sm.get('units') else None
            ranked.append({
                'property': p.get('short') or p.get('name') or p.get('code'),
                'state': p.get('state') or '—',
                'occ': (f'{p_occ:.0f}%' if p_occ is not None else '—'),
                'noi': _money(a_noi),
                'var': _signed_money(var_dollar) + (f' ({_pct_str(var_pct)})' if var_pct is not None else ''),
                '_var': var_dollar,
            })

        top_rows = [r for r in sorted(ranked, key=lambda r: -r['_var']) if r['_var'] > 0][:RANK_LIMIT]
        watch_rows = [r for r in sorted(ranked, key=lambda r: r['_var']) if r['_var'] < 0][:RANK_LIMIT]

        # ── By Regional Manager rollup ──
        rm_rows = self._rm_rollup(props, ytd_b_by_code, snap_meta)

        # ── Executive summary ──
        rev_p = _pct(rev - b_rev, b_rev)
        noi_p = _pct(noi - b_noi, b_noi)
        opex_p = _pct(opex - b_opex, b_opex)

        def _phrase(p, fav_over):
            if p is None:
                return 'in line with'
            fav = (p >= 0) == fav_over
            mag = f'{abs(p):.1f}%'
            return (f'<strong style="color:#22915A;">{mag} ahead of</strong>' if fav
                    else f'<strong style="color:#D44040;">{mag} behind</strong>')

        # True count of communities trailing plan (not just the capped watch list).
        trailing_n = sum(1 for r in ranked if r['_var'] < 0)
        exec_summary = (
            f'Portfolio NOI of <strong>{_money(noi)}</strong> is '
            f'{_phrase(noi_p, True)} budget, on revenue of <strong>{_money(rev)}</strong> '
            f'({_phrase(rev_p, True)} plan). Operating expense is '
            f'{_phrase(opex_p, False)} budget at <strong>{_money(opex)}</strong>. '
        )
        if trailing_n:
            flagged = min(trailing_n, RANK_LIMIT)
            exec_summary += (f'<strong>{trailing_n}</strong> communit'
                             f'{"y is" if trailing_n == 1 else "ies are"} trailing the NOI plan'
                             + (f'; the {flagged} largest shortfalls are flagged below.'
                                if trailing_n > flagged else ' and are flagged below.'))
        else:
            exec_summary += 'No communities are trailing their NOI plan.'

        site_url = getattr(settings, 'SITE_URL', 'https://olympusproperty.ai')
        now = datetime.now()
        generated = now.strftime('%a %b %d, %Y · %#I:%M %p') if os.name == 'nt' else now.strftime('%a %b %d, %Y · %-I:%M %p')

        return {
            'as_of_display': as_of_display,
            'property_count': portfolio.get('properties', len(props)),
            'total_units': units,
            'exec_summary': exec_summary,
            'signal': signal,
            'mtd': mtd,
            'ss_yoy': ss_yoy,
            'kpis': kpis,
            'avb_rows': avb_rows,
            'rev_rows': rev_rows,
            'exp_rows': exp_rows,
            'top_rows': top_rows,
            'watch_rows': watch_rows,
            'rm_rows': rm_rows,
            'dashboard_url': f'{site_url}/financial/',
            'generated_at': generated,
            '_noi': noi,
        }

    def _ytd_budget(self, codes, sel_month):
        """YTD 2026 budget summary totals (months 1..sel_month)."""
        from dashboard.models import BudgetLineItem
        return self._ytd_summary(BudgetLineItem, codes, sel_month)

    def _ytd_actuals(self, codes, sel_month):
        """YTD 2026 actual summary totals (months 1..sel_month), restricted to the
        same property set the builder displays so totals reconcile with the cards."""
        from dashboard.models import IncomeStatementActual
        return self._ytd_summary(IncomeStatementActual, codes, sel_month, is_mtd=False)

    def _ytd_summary(self, model, codes, sel_month, **extra):
        """Sum a model's summary lines for 2026 months 1..sel_month (YTD).

        Returns (portfolio_totals, by_code) where each value is a {kpi_key: amount}
        dict using the same account-code→KPI mapping the builder applies. Works for
        both BudgetLineItem and IncomeStatementActual (pass is_mtd=False for actuals).
        """
        upto = sel_month or 12
        return self._period_summary(model, codes, 2026, range(1, upto + 1), **extra)

    def _period_summary(self, model, codes, year, months, **extra):
        """Sum a model's summary lines for `year` over `months` (an iterable of month
        numbers). Returns (portfolio_totals, by_code), each a {kpi_key: amount} dict
        using the builder's account-code→KPI mapping. is_mtd=False rows are monthly
        (the builder sums them across months for YTD), so a single-month range gives
        that month's MTD figure."""
        from dashboard.financial_data_builder import _SUMMARY_KPI_MAP

        portfolio = defaultdict(float)
        by_code = defaultdict(lambda: defaultdict(float))
        if not codes:
            return portfolio, by_code
        rows = (model.objects
                .filter(property_code__in=codes, year=year, month__in=list(months),
                        is_summary_line=True, **extra)
                .values_list('property_code', 'account_code', 'amount'))
        for pcode, acode, amount in rows:
            key = _SUMMARY_KPI_MAP.get(acode)
            if not key:
                continue
            try:
                val = float(amount or 0)
            except (TypeError, ValueError):
                continue
            by_code[str(pcode)][key] += val
            portfolio[key] += val
        return portfolio, by_code

    def _mtd_block(self, codes, sel_month):
        """Current-month (MTD) revenue & NOI, actual vs budget. YTD totals can bury a
        weak month; this surfaces the latest month on its own. Returns None when no
        month is selected (full-year run) or the month has no actuals yet."""
        from dashboard.models import IncomeStatementActual, BudgetLineItem

        if not codes or not sel_month:
            return None
        a, _ = self._period_summary(IncomeStatementActual, codes, 2026, [sel_month], is_mtd=False)
        rev, noi = a.get('rev', 0), a.get('noi', 0)
        if not rev and not noi:
            return None
        b, _ = self._period_summary(BudgetLineItem, codes, 2026, [sel_month])
        b_rev, b_noi = b.get('rev', 0), b.get('noi', 0)

        def _row(label, act, bud, fav_over=True):
            var = act - bud
            pct = _pct(var, bud)
            tone = 'good' if (var >= 0) == fav_over else 'bad'
            return {'metric': label, 'actual': _money(act), 'budget': _money(bud),
                    'variance': _signed_money(var)
                                + (f' ({_pct_str(pct)})' if pct is not None else ''),
                    'tone': tone}

        return {
            'month': datetime(2026, sel_month, 1).strftime('%B'),
            'rows': [_row('Revenue', rev, b_rev),
                     _row('Net Operating Income', noi, b_noi)],
        }

    def _same_store_yoy(self, codes, sel_month):
        """Same-store revenue & NOI growth, YTD 2026 vs 2025 (months 1..sel_month).

        Same-store = properties carrying prior-year NOI, so acquisitions and
        dispositions don't distort the rate. vs-budget can be flattered by a soft
        plan; year-over-year is the real growth number. Returns None if no property
        has a comparable prior year."""
        from dashboard.models import IncomeStatementActual

        if not codes:
            return None
        upto = sel_month or 12
        months = range(1, upto + 1)
        _, cur = self._period_summary(IncomeStatementActual, codes, 2026, months, is_mtd=False)
        _, pri = self._period_summary(IncomeStatementActual, codes, 2025, months, is_mtd=False)
        ss = [c for c in cur if c in pri and pri[c].get('noi')]
        if not ss:
            return None

        def _sum(bc, key):
            return sum(bc[c].get(key, 0) for c in ss)

        def _row(label, c, p):
            pct = _pct(c - p, p)
            return {'metric': label, 'cur': _money(c), 'prior': _money(p),
                    'growth': _pct_str(pct),
                    'tone': ('good' if pct >= 0 else 'bad') if pct is not None else 'neutral'}

        return {
            'count': len(ss),
            'rows': [_row('Revenue', _sum(cur, 'rev'), _sum(pri, 'rev')),
                     _row('Net Operating Income', _sum(cur, 'noi'), _sum(pri, 'noi'))],
        }

    def _snapshot_meta(self):
        """code → {ram, occupied, units} from the latest OlympusLeaseTrendAnalysis
        snapshot — the same source the builder uses for property metadata. Feeds the
        By-RM rollup and the occupancy figures."""
        from django.db.models import Max
        from dashboard.models import OlympusLeaseTrendAnalysis

        meta = {}
        try:
            snap = OlympusLeaseTrendAnalysis.objects.aggregate(d=Max('snapshotdate'))['d']
            if snap:
                for row in (OlympusLeaseTrendAnalysis.objects.filter(snapshotdate=snap)
                            .values('property_number', 'regional_area_manager',
                                    'total_units', 'occupied_units')):
                    meta[str(row['property_number'])] = {
                        'ram': (row['regional_area_manager'] or '').strip(),
                        'units': row['total_units'] or 0,
                        'occupied': row['occupied_units'] or 0,
                    }
        except Exception:
            pass
        return meta

    def _rent_occ_signal(self, codes, sel_month, snap_meta):
        """Classify the portfolio into the rent-vs-occupancy quadrant, year-over-year.

        Same-store (only properties present in both periods) so acquisitions and
        dispositions don't masquerade as a trend:
          - Occupancy: latest snapshot vs the snapshot ~1 year earlier (pts change).
          - Rental income: YTD 2026 vs YTD 2025, same months (% change).

        Returns a dict for the callout, or None if prior-year data is unavailable.
        """
        from datetime import timedelta
        from django.db.models import Max
        from dashboard.models import IncomeStatementActual, OlympusLeaseTrendAnalysis

        if not codes:
            return None
        upto = sel_month or 12
        codeset = {str(c) for c in codes}

        # ── Same-store rental income YoY (YTD, months 1..sel_month) ──
        def _rental(year):
            agg = defaultdict(float)
            for pc, amt in (IncomeStatementActual.objects
                            .filter(property_code__in=codes, year=year, month__lte=upto,
                                    is_mtd=False, account_code='TOTAL_RENTAL_INCOME')
                            .values_list('property_code', 'amount')):
                agg[str(pc)] += float(amt or 0)
            return agg
        cur_r, prior_r = _rental(2026), _rental(2025)
        ss_rent = [c for c in cur_r if c in prior_r and prior_r[c]]
        cur_rent = sum(cur_r[c] for c in ss_rent)
        prior_rent = sum(prior_r[c] for c in ss_rent)
        if not prior_rent:
            return None
        rent_pct = (cur_rent - prior_rent) / prior_rent * 100

        # ── Same-store occupancy YoY (latest snapshot vs ~1 year prior) ──
        latest = OlympusLeaseTrendAnalysis.objects.aggregate(d=Max('snapshotdate'))['d']
        if not latest:
            return None
        target = latest - timedelta(days=365)
        # Nearest snapshot to one year before the latest.
        prior_dates = sorted(set(OlympusLeaseTrendAnalysis.objects
                                 .filter(snapshotdate__lte=target + timedelta(days=31),
                                         snapshotdate__gte=target - timedelta(days=31))
                                 .values_list('snapshotdate', flat=True)),
                             key=lambda d: abs((d - target).days))
        if not prior_dates:
            return None
        prior_snap_date = prior_dates[0]
        prior_occ = {}
        for pn, occ, un in (OlympusLeaseTrendAnalysis.objects
                            .filter(snapshotdate=prior_snap_date)
                            .values_list('property_number', 'occupied_units', 'total_units')):
            prior_occ[str(pn)] = (occ or 0, un or 0)

        ss_occ = [c for c in codeset
                  if c in snap_meta and snap_meta[c].get('units')
                  and c in prior_occ and prior_occ[c][1]]
        cur_un = sum(snap_meta[c]['units'] for c in ss_occ)
        cur_oc = sum(snap_meta[c]['occupied'] for c in ss_occ)
        pr_un = sum(prior_occ[c][1] for c in ss_occ)
        pr_oc = sum(prior_occ[c][0] for c in ss_occ)
        if not cur_un or not pr_un:
            return None
        occ_now = cur_oc / cur_un * 100
        occ_prior = pr_oc / pr_un * 100
        occ_delta = occ_now - occ_prior  # percentage points

        # ── Classify (small deadbands so noise doesn't flip the label) ──
        OCC_DB, RENT_DB = 0.2, 0.5  # pts / percent
        occ_up = occ_delta >= 0
        rent_up = rent_pct >= 0
        if abs(occ_delta) < OCC_DB and abs(rent_pct) < RENT_DB:
            label, text, tone = ('Holding steady',
                                 'Occupancy and rents are both roughly flat year-over-year.',
                                 'neutral')
        elif occ_up and rent_up:
            label, text, tone = ('Healthy growth',
                                 'Occupancy and rents are both up year-over-year — demand is supporting the portfolio.',
                                 'good')
        elif occ_up and not rent_up:
            label, text, tone = ('Buying occupancy',
                                 'Occupancy is up but rents are down — gains are coming from lowering rents.',
                                 'warn')
        elif not occ_up and rent_up:
            label, text, tone = ('Pushing rents',
                                 'Rents are up but occupancy is down — pushing rate at the expense of occupancy.',
                                 'warn')
        else:
            label, text, tone = ('Market softening',
                                 'Both occupancy and rents are down year-over-year — a sign of softening demand.',
                                 'bad')

        def _pts(v):
            return ('+' if v >= 0 else '−') + f'{abs(v):.1f} pts'

        # ── Per-community quadrant counts (strict sign, same-store both metrics) ──
        # Quadrant keys: (occ_up, rent_up).
        quad_def = [
            ((True, True),   'Healthy growth',   'occ ↑ · rent ↑', 'good'),
            ((False, True),  'Pushing rents',    'occ ↓ · rent ↑', 'warn'),
            ((True, False),  'Buying occupancy', 'occ ↑ · rent ↓', 'warn'),
            ((False, False), 'Market softening', 'occ ↓ · rent ↓', 'bad'),
        ]
        quad_counts = {k: 0 for k, _, _, _ in quad_def}
        analyzed = 0
        for c in codeset:
            sm = snap_meta.get(c)
            if not sm or not sm.get('units'):
                continue
            if c not in prior_occ or not prior_occ[c][1]:
                continue
            if c not in cur_r or c not in prior_r or not prior_r[c]:
                continue
            p_occ_delta = sm['occupied'] / sm['units'] * 100 - prior_occ[c][0] / prior_occ[c][1] * 100
            p_rent_pct = (cur_r[c] - prior_r[c]) / prior_r[c] * 100
            quad_counts[(p_occ_delta >= 0, p_rent_pct >= 0)] += 1
            analyzed += 1
        quadrants = [{'label': lbl, 'cond': cond, 'count': quad_counts[k], 'tone': tn}
                     for k, lbl, cond, tn in quad_def]

        return {
            'label': label, 'text': text, 'tone': tone,
            'occ': f'Occupancy {_pts(occ_delta)} YoY',
            'rent': f'Rental income {_pct_str(round(rent_pct, 1))} YoY',
            'basis': f'Same-store, vs. {prior_snap_date.strftime("%b %Y")} occupancy '
                     f'and YTD-{upto}mo 2025 rental income',
            'quadrants': quadrants,
            'analyzed': analyzed,
            'excluded': len(codeset) - analyzed,
        }

    def _rm_rollup(self, props, ytd_b_by_code, snap_meta):
        """Group properties by regional manager and roll up NOI vs YTD budget."""
        agg = defaultdict(lambda: {'props': 0, 'noi': 0.0, 'b_noi': 0.0})
        for p in props:
            ram = (snap_meta.get(str(p.get('code'))) or {}).get('ram') or 'Unassigned'
            pk = p.get('kpis', {}) or {}
            a = agg[ram]
            a['props'] += 1
            a['noi'] += pk.get('noi', 0) or 0
            a['b_noi'] += ytd_b_by_code.get(str(p.get('code')), {}).get('noi', 0) or 0

        rows = []
        for ram, a in agg.items():
            var_pct = _pct(a['noi'] - a['b_noi'], a['b_noi'])
            rows.append({
                'rm': re.sub(r'\s*[-–]\s*OP\s*$', '', ram) or 'Unassigned',
                'props': a['props'],
                'noi': _money(a['noi']),
                'var': _pct_str(var_pct),
                'tone': ('good' if (var_pct or 0) >= 0 else 'bad') if var_pct is not None else 'neutral',
                '_noi': a['noi'],
            })
        rows.sort(key=lambda r: -r['_noi'])
        return rows
