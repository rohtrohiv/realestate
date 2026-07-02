"""
Daily Portfolio Overview digest email.

Pulls the same KPI cards + per-property rankings shown on /overview/ and sends
them as a brand-styled HTML email via Microsoft Graph (uses the existing
send_mail helper in dashboard/graph_api.py).

Usage:
    # Iterate on the email layout — writes HTML to disk, opens it in browser:
    python manage.py send_portfolio_digest --preview

    # Send to a single recipient for testing:
    python manage.py send_portfolio_digest --to nehal.patel@olympusproperty.com

    # Production (recipients resolved from PortfolioDigestSubscriber table):
    python manage.py send_portfolio_digest
    #
    # Scheduled via LINUX CRON on the prod app server 10.200.155.11 (user olympus-dev),
    # "30 14 * * *" UTC = 09:30 CT, logging to /home/olympus-dev/logs/portfolio_digest.log.
    # It is a Django command, so it CANNOT run on the Z:/app/scheduler (CCPOLYRM01) box —
    # that scheduler only runs standalone non-Django scripts. Source of truth for prod
    # Django cron: Z:/app/scheduler/PROD_CRON_JOBS.md. Deploy code changes with
    # `python Z:/app/deploy.py` (prod); the cron picks up the pulled code on its next run.
    # (The Scripts/send_portfolio_digest.bat in this repo is a dead legacy artifact.)

Data path:
  - overview_page()           — populates the 10 headline KPIs into a context dict.
                                We patch dashboard.views.render to capture the
                                context without rendering the full page template.
  - property_snapshots_api()  — returns per-property rows for each ranking metric.
                                Called directly as a Python function (not HTTP).

Top/bottom 5 per ranking metric — picked from the snapshot rows. The choice of
"top" vs "bottom" depends on whether the metric is good-when-high (occupancy)
or good-when-low (delinquency, exposure, turn time).
"""
from __future__ import annotations

import os
import tempfile
import webbrowser
from datetime import date, datetime, timedelta

from django.conf import settings
from django.core.management.base import BaseCommand
from django.template.loader import render_to_string
from django.test import RequestFactory
from django.contrib.auth import get_user_model


# Ranking metrics shown in the Rankings section of /overview/.
# For each metric:
#   key            — name returned by property_snapshots_api
#   label          — display label
#   higher_is_better — True if "top 5 = highest values" (occupancy, renewal
#                      conversion, trade out, executed rent YoY, in-place rent);
#                      False if "top 5 = lowest values" (exposure, delinquency,
#                      service requests, avg turn time)
#   unit           — '%', '', etc.
#   prefix         — '$' or ''
#   decimals       — number of decimal places to display
# Mirrors PERF_CFG in templates/dashboard/overview.html so the email ranks
# each metric the same way the page does (same field, same units).
#   higher_is_better: True → "Best 5" = highest values
#   value_field: which row attribute to sort/display by (default 'value';
#                delinquency uses 'delinq_pct' to show % instead of raw $)
#   service_requests is ranked by avg-days-to-close (its 'value' field), to
#   match the page; if we ever want by request count, change to 'opened'.
RANKING_METRICS = [
    {'key': 'occupancy',              'label': 'Occupancy',            'higher_is_better': True,  'unit': '%',     'prefix': '',  'decimals': 1, 'value_field': 'value'},
    {'key': 'exposure',               'label': 'Exposure (8 wks)',     'higher_is_better': False, 'unit': '%',     'prefix': '',  'decimals': 2, 'value_field': 'value'},
    {'key': 'trade_out',              'label': 'Trade Out',            'higher_is_better': True,  'unit': '',      'prefix': '$', 'decimals': 0, 'value_field': 'value'},
    {'key': 'renewal_conversion',     'label': 'Renewal Conversion',   'higher_is_better': True,  'unit': '%',     'prefix': '',  'decimals': 1, 'value_field': 'value'},
    {'key': 'service_requests',       'label': 'Service Requests',     'higher_is_better': False, 'unit': ' days', 'prefix': '',  'decimals': 1, 'value_field': 'value'},
    {'key': 'avg_turn_time',          'label': 'Avg Turn Time',        'higher_is_better': False, 'unit': ' days', 'prefix': '',  'decimals': 1, 'value_field': 'value'},
    {'key': 'delinquency',            'label': 'Delinquency',          'higher_is_better': False, 'unit': '%',     'prefix': '',  'decimals': 2, 'value_field': 'delinq_pct'},
    {'key': 'executed_rent_yoy',      'label': 'Executed Rent YoY',    'higher_is_better': True,  'unit': '%',     'prefix': '',  'decimals': 2, 'value_field': 'value'},
    {'key': 'in_place_rent_per_sqft', 'label': 'In-Place Rent / SqFt', 'higher_is_better': True,  'unit': '',      'prefix': '$', 'decimals': 2, 'value_field': 'value'},
]


# Bootstrap fallback if the PortfolioDigestSubscriber table is empty (or unreachable
# during a Phase-2 rollback). Theresa gets the email so the empty-list signal is loud.
DIGEST_FALLBACK_RECIPIENT = 'theresa.morgan@olympusproperty.com'


# Minimum ownership/management tenure (days) before a property is eligible for the
# per-property Best 5 / Worst 5 rankings. Properties acquired more recently than this
# lack a full cycle of lease, renewal, and ledger history, so their numbers are
# transition-period artifacts rather than real performance: renewal conversion shows
# 0% (Olympus hasn't taken over renewals yet) and delinquency is inflated by
# prior-owner balances carried in during ledger migration. Without this gate those
# properties wrongly land at the top of the "Worst 5" lists (and could just as wrongly
# land in "Best 5" on an empty ledger). 90 days = one full quarter, enough for every
# metric to season. See investigation 2026-06-24: Olympus Creekside Park and Olympus
# at The Woodlands (both acquired 2026-06-05) showed 0.0% renewal conversion.
MIN_TENURE_DAYS = 90


def _recent_acquisition_names(as_of: date, min_days: int = MIN_TENURE_DAYS) -> set:
    """Community names whose ownership/management tenure as of `as_of` is < min_days.

    Tenure start is COALESCE(acquisition_date, management_date) on the current SOT row
    — the same dates get_active_properties_for_period uses to decide "active". Names
    are returned stripped so they match the 'name' field on the snapshot ranking rows.
    Returns an empty set on any DB error so a lookup failure degrades to "exclude
    nobody" (the pre-fix behavior) rather than dropping the whole email.
    """
    from django.db import connection

    cutoff = as_of - timedelta(days=min_days)
    sql = """
        SELECT community_name
        FROM web_ai.vw_property_timeline
        WHERE is_current_flag = 'Y'
          AND COALESCE(acquisition_date, management_date) IS NOT NULL
          AND COALESCE(acquisition_date, management_date) > %s
    """
    names = set()
    try:
        with connection.cursor() as cur:
            cur.execute(sql, [cutoff])
            for (cname,) in cur.fetchall():
                if cname and cname.strip():
                    names.add(cname.strip())
    except Exception as exc:
        print(f'[PORTFOLIO_DIGEST] recent-acquisition tenure lookup failed: {exc}')
    return names


def _first_name_from_email(email: str) -> str:
    """Derive a display first name from an email like 'theresa.morgan@…' -> 'Theresa'.

    Falls back to 'there' for unparseable / empty inputs so the greeting still reads.
    """
    if not email or '@' not in email:
        return 'there'
    local = email.split('@', 1)[0]
    first = local.split('.', 1)[0].split('+', 1)[0].split('_', 1)[0]
    return first.capitalize() if first else 'there'


def _active_recipients():
    """Resolve current active subscribers from the DB.

    Falls back to DIGEST_FALLBACK_RECIPIENT if the table is empty so the send never
    silently no-ops — Theresa sees the email and knows to investigate.
    """
    from dashboard.models import PortfolioDigestSubscriber
    emails = list(
        PortfolioDigestSubscriber.objects.filter(is_active=True)
        .values_list('email', flat=True)
    )
    return emails or [DIGEST_FALLBACK_RECIPIENT]


def _build_admin_request(path: str, params: dict | None = None):
    """Build a RequestFactory request with full-access (spdeveloper) context.

    Mirrors warm_overview_cache._build_request — overview_page and
    property_snapshots_api both check group membership and per-user property
    access, so this gives the digest the same view a developer sees on the page.
    """
    factory = RequestFactory()
    User = get_user_model()
    admin_user = User.objects.filter(is_superuser=True).first() or User.objects.filter(is_staff=True).first()
    if not admin_user:
        raise RuntimeError('No superuser/staff user found to use for digest data access.')

    qs = '&'.join(f'{k}={v}' for k, v in (params or {}).items())
    full_path = f'{path}?{qs}' if qs else path
    request = factory.get(full_path)
    request.user = admin_user
    request.session = {}
    request.user_group_slugs = {'spdeveloper'}
    request.sso_claims = {}
    request.sso_groups = ['spdeveloper']
    request.sso_profile = {
        'email': admin_user.email,
        'name': admin_user.get_full_name(),
        'groups': ['spdeveloper'],
    }
    request.sso_group_names = {'spdeveloper': 'spdeveloper'}
    request._sso_context_resolved = True
    return request


def _capture_overview_context() -> dict:
    """Call overview_page() and capture the template context dict.

    overview_page builds an enormous context dict then calls render(). We
    monkey-patch render in the dashboard.views module for the duration of
    the call so we get the dict back instead of an HttpResponse. The page
    is unaffected — patch is reverted in a finally block.
    """
    from dashboard import views as _views
    from django.http import HttpResponse

    captured = {}
    original_render = _views.render

    def _capture_render(request, template_name, context=None, *a, **kw):
        if context:
            captured.update(context)
        return HttpResponse(b'')

    # _real=1 bypasses overview_page's loading-shell short-circuit; without it the
    # view returns an empty skeleton response and the captured ctx stays empty.
    request = _build_admin_request('/overview/', {'_real': '1'})
    try:
        _views.render = _capture_render
        _views.overview_page(request)
    finally:
        _views.render = original_render

    return captured


def _fetch_ranking_rows() -> dict:
    """Call property_snapshots_api() directly and parse its JSON response.

    Returns a dict shaped like:
      {
        'occupancy': {'label': 'Occupancy', 'unit': '%', 'rows': [{'name': '...', 'value': 95.3, ...}, ...]},
        'exposure':  {...},
        ...
      }
    """
    import json
    from dashboard.views import property_snapshots_api

    request = _build_admin_request('/api/property-snapshots/')
    response = property_snapshots_api(request)
    payload = response.content.decode('utf-8') if response.content else '{}'
    return json.loads(payload)


def _format_value(value, prefix: str, unit: str, decimals: int) -> str:
    """Render a numeric value with prefix/unit/decimals (e.g. '$4', '95.3%')."""
    if value is None:
        return '—'
    try:
        v = float(value)
    except (TypeError, ValueError):
        return str(value)
    if decimals == 0:
        body = f'{v:,.0f}'
    else:
        body = f'{v:,.{decimals}f}'
    return f'{prefix}{body}{unit}'


def _pick_top_bottom(rows: list, higher_is_better: bool, value_field: str = 'value', n: int = 5):
    """Return (top_5, bottom_5) sorted lists.

    - Filters out rows where the chosen value_field is None (no data)
    - For higher_is_better metrics: top = highest values, bottom = lowest
    - For lower_is_better metrics: we flip the labels so "Best 5" still means
      the desirable end (lowest delinquency, lowest exposure, etc.)
    """
    valid = [r for r in (rows or []) if r.get(value_field) is not None]
    if not valid:
        return [], []
    valid.sort(key=lambda r: float(r[value_field]), reverse=higher_is_better)
    top = valid[:n]            # best (desirable end)
    bottom = list(reversed(valid[-n:]))  # worst (undesirable end, displayed worst-first)
    return top, bottom


class Command(BaseCommand):
    help = 'Send the daily Portfolio Overview digest email.'

    def add_arguments(self, parser):
        parser.add_argument(
            '--preview', action='store_true',
            help='Render the email HTML to a temp file and open it in the browser. No send.',
        )
        parser.add_argument(
            '--to', nargs='*', default=None,
            help='Override the recipient list (space-separated emails). Sends instead of resolving from the PortfolioDigestSubscriber table.',
        )
        parser.add_argument(
            '--dry-run', action='store_true',
            help='Print the subject + a summary to stdout. No send, no preview file.',
        )

    def handle(self, *args, **options):
        preview = options['preview']
        dry_run = options['dry_run']
        recipients = options['to'] or _active_recipients()

        self.stdout.write('Fetching portfolio overview context …')
        overview_ctx = _capture_overview_context()

        self.stdout.write('Fetching property-level rankings …')
        snapshot = _fetch_ranking_rows()

        # Exclude brand-new acquisitions (< MIN_TENURE_DAYS tenure) from the rankings
        # so their transition-period artifacts (0% renewal conversion, inflated
        # delinquency) don't skew the Best 5 / Worst 5 lists. See MIN_TENURE_DAYS.
        excluded_recent = _recent_acquisition_names(date.today())
        if excluded_recent:
            self.stdout.write(
                f'Excluding {len(excluded_recent)} property(ies) with < {MIN_TENURE_DAYS}d tenure '
                f'from rankings: {", ".join(sorted(excluded_recent))}'
            )

        # Build top/bottom 5 per ranking metric
        rankings = []
        for spec in RANKING_METRICS:
            section = snapshot.get(spec['key']) or {}
            vf = spec.get('value_field', 'value')
            _rows = [
                r for r in (section.get('rows') or [])
                if (r.get('name') or '').strip() not in excluded_recent
            ]
            top, bottom = _pick_top_bottom(_rows, spec['higher_is_better'], value_field=vf)
            if not top and not bottom:
                continue
            rankings.append({
                'label': spec['label'],
                'higher_is_better': spec['higher_is_better'],
                'top': [
                    {'name': r.get('name', '—'), 'display': _format_value(r.get(vf), spec['prefix'], spec['unit'], spec['decimals'])}
                    for r in top
                ],
                'bottom': [
                    {'name': r.get('name', '—'), 'display': _format_value(r.get(vf), spec['prefix'], spec['unit'], spec['decimals'])}
                    for r in bottom
                ],
            })

        # Reconcile service_requests count with what /overview/ displays. The bulk
        # health_kpi aggregate (overview_ctx['total_service']) sums across the
        # KPI table without the active-universe filter, while the page shows
        # sum(row.opened) from property_snapshots_api (which IS filtered). Use
        # the snapshot sum so the email matches the page exactly.
        _sr_rows = (snapshot.get('service_requests') or {}).get('rows') or []
        if _sr_rows:
            overview_ctx['total_service'] = sum(int(r.get('opened') or 0) for r in _sr_rows)

        # Headline KPI cards — same context variables the overview page template uses
        kpis = self._build_kpi_cards(overview_ctx)

        # As-of date for the subject + header
        as_of_display = overview_ctx.get('snapshot_date_display') or overview_ctx.get('latest_kpi_date_display') or date.today().strftime('%B %Y')

        site_url = getattr(settings, 'SITE_URL', 'https://olympusproperty.ai')

        base_ctx = {
            'as_of_display': as_of_display,
            'generated_at': datetime.now().strftime('%a %b %d, %Y · %-I:%M %p') if os.name != 'nt' else datetime.now().strftime('%a %b %d, %Y · %#I:%M %p'),
            'kpis': kpis,
            'rankings': rankings,
            'total_units': overview_ctx.get('total_units'),
            'total_properties': overview_ctx.get('total_properties'),
            'site_url': site_url,
            'overview_url': f'{site_url}/overview/',
            # Ranking eligibility note — driven from MIN_TENURE_DAYS so the
            # email text can never drift from the actual exclusion threshold.
            'min_tenure_days': MIN_TENURE_DAYS,
            'excluded_count': len(excluded_recent),
            # manage_url is generated per-recipient in the send loop below so
            # the token is bound to that recipient's email.
        }
        subject = f'Portfolio Overview — {as_of_display}'

        # Local import keeps the command importable even if views.py changes signatures.
        from dashboard.views import make_portfolio_digest_token

        if preview:
            preview_recipient = recipients[0] if recipients else 'preview@olympusproperty.com'
            preview_token = make_portfolio_digest_token(preview_recipient)
            ctx = dict(
                base_ctx,
                recipient_first_name=_first_name_from_email(preview_recipient),
                manage_url=f'{site_url}/portfolio-digest/manage/{preview_token}/',
            )
            html = render_to_string('email/portfolio_digest.html', ctx)
            path = os.path.join(tempfile.gettempdir(), 'portfolio_digest_preview.html')
            with open(path, 'w', encoding='utf-8') as fh:
                fh.write(html)
            self.stdout.write(self.style.SUCCESS(f'\nPreview written to: {path}'))
            webbrowser.open(f'file:///{path.replace(os.sep, "/")}')
            return

        if dry_run:
            self.stdout.write(self.style.WARNING(f'\n[DRY RUN] Subject: {subject}'))
            self.stdout.write(f'  Recipients: {", ".join(recipients)}')
            self.stdout.write(f'  KPI cards:  {len(kpis)}')
            self.stdout.write(f'  Rankings:   {len(rankings)} metrics × (5 best + 5 worst)')
            self.stdout.write(f'  Excluded:   {len(excluded_recent)} new acquisition(s) (< {MIN_TENURE_DAYS}d tenure)')
            return

        # Real send via Microsoft Graph — one email per recipient so the greeting
        # can address each person by their first name.
        from dashboard.graph_api import send_mail as graph_send_mail
        # The mailbox the message is sent FROM. Needs Mail.Send permission on
        # the Azure AD app reg for this user (or Mail.Send + admin-consent for
        # any mailbox in the tenant if granted as application permission).
        from_email = getattr(settings, 'DIGEST_FROM_EMAIL', None) or 'theresa.morgan@olympusproperty.com'
        self.stdout.write(f'Sending from: {from_email}')
        sent, failed = 0, 0
        for recipient in recipients:
            first_name = _first_name_from_email(recipient)
            # Sign a per-recipient manage token so forwarding the email
            # doesn't grant access to whoever received the forward.
            manage_token = make_portfolio_digest_token(recipient)
            ctx = dict(
                base_ctx,
                recipient_first_name=first_name,
                manage_url=f'{site_url}/portfolio-digest/manage/{manage_token}/',
            )
            html = render_to_string('email/portfolio_digest.html', ctx)
            self.stdout.write(f'Sending to:   {recipient}  (greeting: "Good morning, {first_name}.")')
            ok = graph_send_mail(
                from_email=from_email,
                to_emails=[recipient],
                subject=subject,
                body_html=html,
            )
            if ok:
                sent += 1
            else:
                failed += 1
                self.stderr.write(self.style.ERROR(f'  Failed: {recipient}'))
        ok = (failed == 0) and (sent > 0)
        if ok:
            self.stdout.write(self.style.SUCCESS(f'Send succeeded — {sent} email(s) delivered.'))
        else:
            self.stderr.write(self.style.ERROR(
                'Send failed. Check stdout above for [Graph] send_mail error — '
                'most likely Mail.Send permission is not granted on the Azure AD app reg.'
            ))

    def _build_kpi_cards(self, ctx: dict) -> list:
        """Pull the 10 headline KPI cards out of the overview_page context.

        Matches the cards shown on /overview/. Each card is a dict with:
          label, value, sub (optional subline), yoy (optional YoY dict), tone
        """
        def fmt(v, prefix='', suffix='', decimals=2):
            if v is None:
                return '—'
            try:
                return f'{prefix}{float(v):,.{decimals}f}{suffix}'
            except (TypeError, ValueError):
                return str(v)

        def fmt_int(v):
            if v is None:
                return '—'
            try:
                return f'{int(v):,}'
            except (TypeError, ValueError):
                return str(v)

        def fmt_money_int(v):
            """Numeric coercion + int dollar formatting. Returns '' if not numeric."""
            if v is None:
                return ''
            try:
                return f'${float(v):,.0f}'
            except (TypeError, ValueError):
                return ''

        def to_float(v, default=0.0):
            try:
                return float(v) if v is not None else default
            except (TypeError, ValueError):
                return default

        health_yoy = ctx.get('health_yoy') or {}

        def yoy_pill(key: str, lower_is_better: bool, unit: str = '%'):
            """Pre-render the YoY pill so the template stays dumb.

            Returns dict with: arrow ('▲'/'▼'), text ('1.99 pp YoY'), tone
            ('good'/'bad'/'flat'). Or None if no data.

            lower_is_better=True flips the color logic (an increase in
            delinquency/exposure/turn-time is bad, not good).
            """
            data = health_yoy.get(key)
            if not data:
                return None
            pct = data.get('pct')
            if pct is None:
                return None
            up = bool(data.get('up'))
            if pct == 0:
                tone = 'flat'
                arrow = '■'
            else:
                arrow = '▲' if up else '▼'
                if up:
                    tone = 'bad' if lower_is_better else 'good'
                else:
                    tone = 'good' if lower_is_better else 'bad'
            try:
                pct_str = f'{float(pct):.2f}'.rstrip('0').rstrip('.')
            except (TypeError, ValueError):
                pct_str = str(pct)
            return {'arrow': arrow, 'text': f'{pct_str}{unit} YoY', 'tone': tone}

        # Row 1: Occupancy, Exposure
        # Row 2: Trade Out, Renewal Conversion
        # Row 3: Avg Turn Time, Delinquency
        cards = [
            {'label': 'Avg Occupancy',      'value': fmt(ctx.get('avg_occupancy'), suffix='%', decimals=1), 'sub': 'Portfolio average', 'yoy': None},
            {'label': 'Exposure (8 wks)',   'value': fmt(ctx.get('avg_exposure'), suffix='%', decimals=2), 'sub': None,
             'yoy': yoy_pill('exposure', lower_is_better=True, unit='%')},
            {'label': 'Trade Out',          'value': ('+' if to_float(ctx.get('avg_trade_out')) >= 0 else '') + fmt(ctx.get('avg_trade_out'), prefix='$', decimals=0),
             'sub': f"{int(to_float(ctx.get('trade_out_positive'))):,} of {int(to_float(ctx.get('trade_out_count'))):,} leases positive" if ctx.get('trade_out_count') else None,
             'yoy': None},
            {'label': 'Renewal Conversion', 'value': fmt(ctx.get('avg_renewal_conversion'), suffix='%', decimals=1),
             'sub': f"{ctx.get('rc_renewed', 0):,} of {ctx.get('rc_expirations', 0):,} leases renewed" if ctx.get('rc_expirations') else None,
             'yoy': yoy_pill('renewal_conversion', lower_is_better=False, unit='%')},
            {'label': 'Avg Turn Time',      'value': fmt(ctx.get('avg_turn'), suffix=' days', decimals=1), 'sub': None, 'yoy': None},
            {'label': 'Delinquency',        'value': fmt(ctx.get('avg_delinquency'), suffix='%', decimals=2), 'sub': None,
             'yoy': yoy_pill('delinquency', lower_is_better=True, unit='%')},
        ]
        return cards
