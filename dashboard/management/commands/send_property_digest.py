"""
Daily Property Digest email.

Each subscriber picks specific communities (via PropertyDigestSubscription) and
receives ONE bundled email with a per-property card for each. Cards show daily
operational metrics with a day-over-day delta arrow.

Data source: web_ai.olympus_lease_trend_analysis — one row per property per
snapshotdate (genuinely daily). We read the latest available snapshotdate and the
prior one, and diff them. (We deliberately do NOT use property_snapshots_api here:
at the property grain it is mostly monthly KPI data, so day-over-day deltas there
are almost always flat.)

Usage:
    # Iterate on the layout — writes HTML to disk, opens in browser:
    python manage.py send_property_digest --preview --to nehal.patel@olympusproperty.com --properties 140 120 143

    # Inspect resolved dates + subscriber property counts:
    python manage.py send_property_digest --dry-run

    # Send to a single recipient (uses their stored subscriptions, or --properties to override):
    python manage.py send_property_digest --to nehal.patel@olympusproperty.com

    # Production (recipients + properties resolved from the DB):
    python manage.py send_property_digest

RLS note: subscriptions are created on the access-gated manage page (only properties
the user can see are offered), so the stored list is already scoped. The send does
not re-resolve RLS offline.
"""
from __future__ import annotations

import os
import tempfile
import webbrowser
from datetime import date, datetime

from django.conf import settings
from django.core.management.base import BaseCommand
from django.template.loader import render_to_string

# Reuse the portfolio digest's name + value helpers so both digests format alike.
from dashboard.management.commands.send_portfolio_digest import (
    _first_name_from_email,
    _format_value,
)


# Per-property card metrics, in display order. Each pulls a column from the
# olympus_lease_trend_analysis row (or computes one).
#   field            — row key to read (None when computed in _metric_value)
#   decimals/unit/prefix — formatting (see _format_value)
#   higher_is_better — controls delta arrow color
# The first entry (occupancy) is rendered as the card's hero; the rest become
# the stat-tile grid. 'short' is the compact tile label.
DAILY_METRICS = [
    {'key': 'occupancy', 'label': 'Occupancy', 'short': 'Occupancy',  'field': None,                          'prefix': '', 'unit': '%', 'decimals': 1, 'higher_is_better': True},
    {'key': 'available', 'label': 'Available Units',  'short': 'Available', 'field': 'vacant_units_without_down_admin', 'prefix': '', 'unit': '', 'decimals': 0, 'higher_is_better': False},
    {'key': 'ntv',       'label': 'Notice to Vacate', 'short': 'NTV',       'field': 'ntv',           'prefix': '', 'unit': '', 'decimals': 0, 'higher_is_better': False},
    {'key': 'applications', 'label': 'Applications',  'short': 'Applications', 'field': 'applications', 'prefix': '', 'unit': '', 'decimals': 0, 'higher_is_better': True},
    {'key': 'move_ins',  'label': 'Move-Ins',  'short': 'Move-Ins',  'field': 'total_move_ins',  'prefix': '', 'unit': '', 'decimals': 0, 'higher_is_better': True},
    {'key': 'move_outs', 'label': 'Move-Outs', 'short': 'Move-Outs', 'field': 'total_move_outs', 'prefix': '', 'unit': '', 'decimals': 0, 'higher_is_better': False},
]

# Columns pulled from the lease-trend table per row.
_ROW_FIELDS = [
    'property_number', 'property_name', 'total_units', 'occupied_units',
    'vacant_units_without_down_admin', 'ntv', 'applications',
    'total_move_ins', 'total_move_outs',
]

DIGEST_FALLBACK_RECIPIENT = 'theresa.morgan@olympusproperty.com'


def _resolve_dates():
    """Return (latest_snapshotdate, prior_snapshotdate) on/before today.

    'Latest available day' basis: most recent snapshotdate present, compared to the
    distinct date immediately before it. prior is None if only one date exists.
    """
    from dashboard.models import OlympusLeaseTrendAnalysis as O
    dates = list(
        O.objects.filter(snapshotdate__lte=date.today())
        .order_by('-snapshotdate')
        .values_list('snapshotdate', flat=True)
        .distinct()[:2]
    )
    latest = dates[0] if dates else None
    prior = dates[1] if len(dates) > 1 else None
    return latest, prior


def _fetch_rows_for(snapshotdate) -> dict:
    """Return {int(property_number): row_dict} for a snapshotdate.

    A property can appear under recap-aliased codes; we key by the row's own
    property_number and also index by name for fallback matching.
    """
    from dashboard.models import OlympusLeaseTrendAnalysis as O
    by_number, by_name = {}, {}
    if not snapshotdate:
        return {'by_number': by_number, 'by_name': by_name}
    for r in O.objects.filter(snapshotdate=snapshotdate).values(*_ROW_FIELDS):
        pn = r.get('property_number')
        if pn is not None:
            by_number[int(pn)] = r
        name = (r.get('property_name') or '').strip()
        if name:
            by_name[name] = r
    return {'by_number': by_number, 'by_name': by_name}


def _lookup(index: dict, property_number, property_name) -> dict:
    """Find a property's row by number, then by name."""
    if property_number is not None and int(property_number) in index['by_number']:
        return index['by_number'][int(property_number)]
    name = (property_name or '').strip()
    if name and name in index['by_name']:
        return index['by_name'][name]
    return {}


def _to_num(v):
    try:
        return float(v) if v is not None else None
    except (TypeError, ValueError):
        return None


def _metric_value(spec, row):
    """Resolve a metric's numeric value from a lease-trend row (or None)."""
    if not row:
        return None
    if spec['key'] == 'occupancy':
        total = _to_num(row.get('total_units')) or 0
        occ = _to_num(row.get('occupied_units'))
        if total > 0 and occ is not None:
            return round(occ / total * 100, spec['decimals'])
        return None
    return _to_num(row.get(spec['field']))


def _delta(spec, cur, prev):
    """Build the delta chip dict (arrow/text/tone), or None when flat/no data."""
    if cur is None or prev is None:
        return None
    diff = cur - prev
    if abs(diff) < (10 ** -spec['decimals']) / 2:
        return None
    up = diff > 0
    tone = ('good' if up else 'bad') if spec['higher_is_better'] else ('bad' if up else 'good')
    return {
        'arrow': '▲' if up else '▼',
        'text': _format_value(abs(diff), spec['prefix'], spec['unit'], spec['decimals']),
        'tone': tone,
    }


def _build_card(name, number, today_row, prev_row) -> dict:
    """Assemble one property card: an occupancy hero + a grid of stat tiles."""
    occ_spec = DAILY_METRICS[0]
    occ_cur = _metric_value(occ_spec, today_row)
    occ_prev = _metric_value(occ_spec, prev_row)
    occ_sub = None
    if today_row and (_to_num(today_row.get('total_units')) or 0) > 0:
        occ_sub = (f"{int(_to_num(today_row.get('occupied_units')) or 0):,} of "
                   f"{int(_to_num(today_row.get('total_units')) or 0):,} units occupied")
    occupancy = {
        'display': _format_value(occ_cur, '', '%', occ_spec['decimals']),
        'pct': int(round(occ_cur)) if occ_cur is not None else 0,
        'delta': _delta(occ_spec, occ_cur, occ_prev),
        'sub': occ_sub,
    }

    tiles = []
    for spec in DAILY_METRICS[1:]:
        cur = _metric_value(spec, today_row)
        prev = _metric_value(spec, prev_row)
        tiles.append({
            'label': spec['short'],
            'display': _format_value(cur, spec['prefix'], spec['unit'], spec['decimals']),
            'delta': _delta(spec, cur, prev),
        })

    return {
        'name': name or (today_row.get('property_name') if today_row else None) or f'Property {number}',
        'number': number,
        'occupancy': occupancy,
        'tiles': tiles,
    }


def _resolve_subscribers(to_override, properties_override):
    """Yield (email, [ {property_number, property_name}, ... ]) for each recipient."""
    from dashboard.models import PropertyDigestSubscriber

    if to_override and properties_override:
        props = [{'property_number': int(n), 'property_name': ''} for n in properties_override]
        for email in to_override:
            yield email, props
        return

    if to_override:
        for email in to_override:
            sub = PropertyDigestSubscriber.objects.filter(email=email.lower(), is_active=True).first()
            props = []
            if sub:
                props = [{'property_number': s.property_number, 'property_name': s.property_name}
                         for s in sub.subscriptions.all()]
            yield email, props
        return

    subs = PropertyDigestSubscriber.objects.filter(is_active=True).prefetch_related('subscriptions')
    if not subs:
        yield DIGEST_FALLBACK_RECIPIENT, []
        return
    for sub in subs:
        props = [{'property_number': s.property_number, 'property_name': s.property_name}
                 for s in sub.subscriptions.all()]
        yield sub.email, props


class Command(BaseCommand):
    help = 'Send the daily Property Digest email (per-subscriber, per-property).'

    def add_arguments(self, parser):
        parser.add_argument('--preview', action='store_true',
                            help='Render HTML to a temp file and open in the browser. No send.')
        parser.add_argument('--to', nargs='*', default=None,
                            help='Override recipient list (space-separated emails).')
        parser.add_argument('--properties', nargs='*', default=None,
                            help='Ad-hoc property numbers (requires --to). Bypasses stored subscriptions.')
        parser.add_argument('--dry-run', action='store_true',
                            help='Print resolved dates + per-recipient property counts. No send.')

    def handle(self, *args, **options):
        preview = options['preview']
        dry_run = options['dry_run']
        to_override = options['to']
        properties_override = options['properties']

        latest, prior = _resolve_dates()
        if not latest:
            self.stderr.write(self.style.ERROR('No lease-trend snapshot data found — nothing to send.'))
            return

        self.stdout.write(f'Latest snapshot: {latest}   Prior (for deltas): {prior or "—"}')
        today_index = _fetch_rows_for(latest)
        prev_index = _fetch_rows_for(prior)

        if dry_run:
            self.stdout.write(self.style.WARNING('\n[DRY RUN]'))
            self.stdout.write(f'  Properties in latest snapshot: {len(today_index["by_number"])}')
            for email, props in _resolve_subscribers(to_override, properties_override):
                self.stdout.write(f'  {email}: {len(props)} propert{"y" if len(props)==1 else "ies"}')
            return

        site_url = getattr(settings, 'SITE_URL', 'https://olympusproperty.ai')
        as_of_display = latest.strftime('%B %d, %Y')
        generated_at = (datetime.now().strftime('%a %b %d, %Y · %-I:%M %p') if os.name != 'nt'
                        else datetime.now().strftime('%a %b %d, %Y · %#I:%M %p'))

        from dashboard.views import make_property_digest_token

        graph_send_mail = None
        if not preview:
            from dashboard.graph_api import send_mail as graph_send_mail  # noqa: F811
        from_email = getattr(settings, 'DIGEST_FROM_EMAIL', None) or 'theresa.morgan@olympusproperty.com'

        sent, failed, skipped = 0, 0, 0
        for email, props in _resolve_subscribers(to_override, properties_override):
            cards = []
            for prop in props:
                tr = _lookup(today_index, prop['property_number'], prop['property_name'])
                pr = _lookup(prev_index, prop['property_number'], prop['property_name'])
                if not tr:
                    continue  # no snapshot row for this property — skip its card
                cards.append(_build_card(prop['property_name'], prop['property_number'], tr, pr))

            if not cards:
                self.stdout.write(self.style.WARNING(f'Skipping {email} — no subscribed properties with data.'))
                skipped += 1
                continue

            token = make_property_digest_token(email)
            ctx = {
                'recipient_first_name': _first_name_from_email(email),
                'as_of_display': as_of_display,
                'generated_at': generated_at,
                'cards': cards,
                'property_count': len(cards),
                'site_url': site_url,
                'dashboard_url': f'{site_url}/dashboard/',
                'manage_url': f'{site_url}/property-digest/manage/{token}/',
            }
            html = render_to_string('email/property_digest.html', ctx)
            subject = f'Property Digest — {as_of_display}'

            if preview:
                path = os.path.join(tempfile.gettempdir(), 'property_digest_preview.html')
                with open(path, 'w', encoding='utf-8') as fh:
                    fh.write(html)
                self.stdout.write(self.style.SUCCESS(f'\nPreview ({email}, {len(cards)} properties) written to: {path}'))
                webbrowser.open(f'file:///{path.replace(os.sep, "/")}')
                return

            ok = graph_send_mail(from_email=from_email, to_emails=[email], subject=subject, body_html=html)
            if ok:
                sent += 1
                self.stdout.write(self.style.SUCCESS(f'Sent to {email} ({len(cards)} properties).'))
            else:
                failed += 1
                self.stderr.write(self.style.ERROR(f'  Failed: {email}'))

        if not preview:
            self.stdout.write(self.style.SUCCESS(
                f'Done — {sent} sent, {failed} failed, {skipped} skipped (no data).'))
