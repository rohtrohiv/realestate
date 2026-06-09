"""
Weekly Critical Incident digest email.

Summarizes the critical-incident backlog from web_ai.critical_incident — headline
KPIs (open backlog + this-week activity), the open critical incidents, the oldest
unresolved items, pending-by-status, and a by-state breakdown — as a brand-styled
HTML email sent via Microsoft Graph (the send_mail helper in dashboard/graph_api.py).

Usage:
    # Iterate on layout — writes HTML to a temp file and opens it in the browser:
    python manage.py send_critical_incident_digest --preview

    # Send a test to one or more recipients:
    python manage.py send_critical_incident_digest --to nehal.patel@olympusproperty.com

    # Print subject + summary, no send:
    python manage.py send_critical_incident_digest --dry-run

    # Report a specific calendar week (Mon-Sun) — pass any date in that week:
    python manage.py send_critical_incident_digest --week-of 2026-06-01

The reporting week is a calendar week, Monday through Sunday, and drives the
"new this week" / "resolved this week" activity counts. The open backlog (open
incidents, open critical, aging, by-status, by-state) is point-in-time — it
reflects everything still unresolved as of the run, not just the reporting week.

Notes:
  - Mirrors the dashboard: test properties are excluded; "critical" uses the
    is_critical_final flag (AI + user + manual override resolved at import).
  - Resolution-time math guards against the known source-data error where
    date_resolved precedes the incident date (negative durations are dropped).
"""
from __future__ import annotations

import os
import re
import tempfile
import webbrowser
from collections import Counter
from datetime import date, datetime, timedelta

from django.conf import settings
from django.core.management.base import BaseCommand, CommandError
from django.db.models import Count, Q
from django.template.loader import render_to_string

# Default recipient when --to is omitted (the dashboard owner).
DEFAULT_RECIPIENT = 'nehal.patel@olympusproperty.com'

# Critical items open longer than this many days get the flagged callout.
AGING_THRESHOLD_DAYS = 30


class Command(BaseCommand):
    help = 'Send the weekly Critical Incident digest email.'

    def add_arguments(self, parser):
        parser.add_argument('--preview', action='store_true',
                            help='Render the email HTML to a temp file and open it in the browser. No send.')
        parser.add_argument('--to', nargs='*', default=None,
                            help='Recipient email(s), space-separated. Defaults to the dashboard owner.')
        parser.add_argument('--dry-run', action='store_true',
                            help='Print subject + summary to stdout. No send, no preview file.')
        parser.add_argument('--week-of', default=None,
                            help='Report the calendar week (Mon-Sun) containing this date (YYYY-MM-DD). '
                                 'Default: most recent complete Mon-Sun week in the data.')

    def handle(self, *args, **opts):
        recipients = opts['to'] or [DEFAULT_RECIPIENT]
        start, end = self._week_bounds(opts['week_of'])

        self.stdout.write(f'Building critical-incident digest for {start} … {end} (Mon–Sun)')
        ctx = self._build_context(start, end)
        subject = f"Critical Incidents — {ctx['open_count']} open ({ctx['week_range_display']})"

        if opts['dry_run']:
            self.stdout.write(self.style.WARNING(f'\n[DRY RUN] Subject: {subject}'))
            self.stdout.write(f'  Recipients: {", ".join(recipients)}')
            self.stdout.write(f'  Open: {ctx["open_count"]} · Critical: {ctx["open_critical_count"]} · '
                              f'Properties: {ctx["properties_affected"]} · New: {ctx["new_count"]} · '
                              f'Resolved: {ctx["resolved_count"]} · Aging>{AGING_THRESHOLD_DAYS}d: {ctx["flagged_count"]}')
            self.stdout.write(f'  Summary: {re.sub(r"<[^>]+>", "", ctx["exec_summary"])}')
            return

        if opts['preview']:
            html = render_to_string('email/critical_incident_digest.html', ctx)
            path = os.path.join(tempfile.gettempdir(), 'critical_incident_digest_preview.html')
            with open(path, 'w', encoding='utf-8') as fh:
                fh.write(html)
            self.stdout.write(self.style.SUCCESS(f'Preview written to: {path}'))
            webbrowser.open(f'file:///{path.replace(os.sep, "/")}')
            return

        # Real send via Microsoft Graph.
        from dashboard.graph_api import send_mail as graph_send_mail
        from_email = getattr(settings, 'DIGEST_FROM_EMAIL', None) or 'theresa.morgan@olympusproperty.com'
        html = render_to_string('email/critical_incident_digest.html', ctx)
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

    def _week_bounds(self, week_of_opt):
        """Return (monday, sunday) for the reporting calendar week.

        With --week-of, use the Mon-Sun week containing that date. Otherwise use
        the most recent COMPLETE week in the data: the week containing the latest
        incident date if that week's Sunday has been reached, else the week before.
        """
        from dashboard.models import CriticalIncident as CI
        if week_of_opt:
            try:
                d = datetime.strptime(week_of_opt, '%Y-%m-%d').date()
            except ValueError:
                raise CommandError(f'--week-of must be YYYY-MM-DD, got: {week_of_opt}')
            monday = d - timedelta(days=d.weekday())   # weekday(): Mon=0 … Sun=6
            return monday, monday + timedelta(days=6)

        latest = (CI.objects.filter(incident_datetime__isnull=False)
                  .order_by('-incident_datetime')
                  .values_list('incident_datetime', flat=True).first())
        if not latest:
            raise CommandError('No incidents found in web_ai.critical_incident.')
        latest = latest.date()
        monday = latest - timedelta(days=latest.weekday())
        sunday = monday + timedelta(days=6)
        if sunday > latest:                            # current week not finished -> step back
            monday -= timedelta(days=7)
            sunday -= timedelta(days=7)
        return monday, sunday

    def _build_context(self, start, end) -> dict:
        from dashboard.models import CriticalIncident as CI

        today = date.today()
        base = CI.objects.exclude(property_name__icontains='test')

        # ── Open backlog (point-in-time) ──
        open_qs = base.filter(is_resolved=False)
        open_count = open_qs.count()
        open_critical = open_qs.filter(is_critical_final=True)
        open_critical_count = open_critical.count()
        properties_affected = open_qs.values('property_name').distinct().count()

        def days_open(inc_dt):
            return (today - inc_dt.date()).days if inc_dt else None

        open_dates = list(open_qs.filter(incident_datetime__isnull=False)
                          .values_list('incident_datetime', flat=True))
        open_days = [days_open(d) for d in open_dates]
        avg_days_open = round(sum(open_days) / len(open_days), 1) if open_days else 0

        # ── This-week activity ──
        new_qs = base.filter(incident_datetime__date__range=(start, end))
        new_count = new_qs.count()
        resolved_qs = base.filter(date_resolved__range=(start, end))
        resolved_count = resolved_qs.count()

        # Net change to the open backlog this week (added minus closed).
        net_change = new_count - resolved_count
        if net_change > 0:
            backlog_delta = {'arrow': '▲', 'text': f'up {net_change} this week', 'tone': 'bad'}
        elif net_change < 0:
            backlog_delta = {'arrow': '▼', 'text': f'down {abs(net_change)} this week', 'tone': 'good'}
        else:
            backlog_delta = {'arrow': '—', 'text': 'flat this week', 'tone': 'neutral'}

        # Avg resolution time this week — guard the known negative-duration rows.
        res_days = []
        for inc_dt, res in resolved_qs.filter(incident_datetime__isnull=False).values_list(
                'incident_datetime', 'date_resolved'):
            delta = (res - inc_dt.date()).days
            if 0 <= delta <= 3650:
                res_days.append(delta)
        avg_resolution = round(sum(res_days) / len(res_days), 1) if res_days else None

        # ── KPI cards ──
        kpis = [
            {'label': 'Open Incidents', 'value': f'{open_count:,}', 'delta': backlog_delta},
            {'label': 'Open Critical', 'value': f'{open_critical_count:,}', 'sub': 'flagged critical',
             'tone': 'bad' if open_critical_count else 'neutral'},
            {'label': 'Properties Affected', 'value': f'{properties_affected:,}', 'sub': 'with open items'},
            {'label': 'Avg Days Open', 'value': f'{avg_days_open:g}', 'sub': 'across open backlog'},
            {'label': 'New This Week', 'value': f'{new_count:,}', 'sub': 'reported this week'},
            {'label': 'Resolved This Week', 'value': f'{resolved_count:,}',
             'sub': (f'avg {avg_resolution:g}d to close' if avg_resolution is not None else 'closed this week'),
             'tone': 'good' if resolved_count else 'neutral'},
        ]

        def _clean_rm(p):
            """Display-friendly RM name: drop the ' - OP' / ' – OP' suffix."""
            return re.sub(r'\s*[-–]\s*OP\s*$', '', (p or '').strip())

        # ── Open critical incidents (most overdue first) ──
        critical_rows = []
        for inc in open_critical.order_by('incident_datetime'):
            critical_rows.append({
                'property': inc.property_name, 'state': inc.state,
                'date': inc.incident_datetime.strftime('%b %d') if inc.incident_datetime else '—',
                'days': days_open(inc.incident_datetime),
                'issue': inc.critical_issue_type or '—',
                'status': (inc.incident_status or '—')[:32],
                'owner': (inc.point_of_contact or inc.person_completing or _clean_rm(inc.portfolio) or '—')[:24],
            })
        critical_rows.sort(key=lambda r: (r['days'] is None, -(r['days'] or 0)))
        critical_rows = critical_rows[:12]

        # ── New this week ──
        def _brief(text, limit=120):
            t = ' '.join((text or '').split())
            return (t[:limit].rstrip() + '…') if len(t) > limit else (t or '—')

        new_rows = []
        for inc in new_qs.order_by('-incident_datetime')[:15]:
            new_rows.append({
                'property': inc.property_name, 'state': inc.state,
                'issue': inc.critical_issue_type or '—',
                'desc': _brief(inc.description),
                'is_critical': inc.is_critical_final,
            })

        # ── Oldest open (aging, any criticality) ──
        aging_rows = []
        for inc in open_qs.filter(incident_datetime__isnull=False):
            aging_rows.append({
                'property': inc.property_name, 'state': inc.state,
                'date': inc.incident_datetime.strftime('%b %d, %Y'),
                'days': days_open(inc.incident_datetime),
                'status': (inc.incident_status or '—')[:38],
                'is_critical': inc.is_critical_final,
            })
        aging_rows.sort(key=lambda r: -r['days'])
        aging_rows = aging_rows[:10]

        # ── Pending by status ──
        status_rows = [
            {'name': r['incident_status'] or 'Unspecified', 'count': r['n']}
            for r in (open_qs.values('incident_status').annotate(n=Count('id')).order_by('-n'))
        ][:8]

        # ── By state ──
        state_agg = (open_qs.values('state')
                     .annotate(total=Count('id'),
                               crit=Count('id', filter=Q(is_critical_final=True)))
                     .order_by('-total'))
        state_rows = [{'state': (r['state'] or '—'), 'total': r['total'], 'crit': r['crit']}
                      for r in state_agg][:10]

        # ── By regional manager (owner accountability) ──
        rm_agg = (open_qs.exclude(portfolio='').values('portfolio')
                  .annotate(total=Count('id'),
                            crit=Count('id', filter=Q(is_critical_final=True)))
                  .order_by('-total'))
        rm_rows = [{'rm': _clean_rm(r['portfolio']) or '—', 'total': r['total'], 'crit': r['crit']}
                   for r in rm_agg][:10]

        # ── Flagged callout: critical items aging past threshold ──
        flagged = [r for r in critical_rows if r['days'] is not None and r['days'] > AGING_THRESHOLD_DAYS]
        # critical_rows is capped at 12; recompute count against the full open-critical set
        flagged_count = sum(1 for d in open_critical.filter(incident_datetime__isnull=False)
                            .values_list('incident_datetime', flat=True)
                            if days_open(d) and days_open(d) > AGING_THRESHOLD_DAYS)

        # ── Executive summary ──
        oldest = aging_rows[0]['days'] if aging_rows else 0
        crit_phrase = (f"<strong>{open_critical_count}</strong> flagged critical"
                       if open_critical_count else "none flagged critical")
        if new_count or resolved_count:
            if net_change < 0:
                direction = f" — a net <strong>decrease of {abs(net_change)}</strong> to the open backlog"
            elif net_change > 0:
                direction = f" — a net <strong>increase of {net_change}</strong> to the open backlog"
            else:
                direction = " — leaving the open backlog flat"
            activity = (f"This week brought <strong>{new_count}</strong> new "
                        f"incident{'s' if new_count != 1 else ''} and "
                        f"<strong>{resolved_count}</strong> resolution{'s' if resolved_count != 1 else ''}"
                        f"{direction}.")
        else:
            activity = "No new incidents were reported and none were resolved this week."
        review = ("All critical items are within the aging threshold."
                  if not flagged_count else
                  f"<strong>{flagged_count}</strong> critical "
                  f"incident{'s' if flagged_count != 1 else ''} "
                  f"{'have' if flagged_count != 1 else 'has'} been open over "
                  f"{AGING_THRESHOLD_DAYS} days.")
        exec_summary = (
            f"There are <strong>{open_count}</strong> open incidents across "
            f"<strong>{properties_affected}</strong> properties, {crit_phrase}. "
            f"{activity} The oldest open item has been pending "
            f"<strong>{oldest}</strong> days. {review}")

        site_url = getattr(settings, 'SITE_URL', 'https://olympusproperty.ai')
        now = datetime.now()
        generated = now.strftime('%a %b %d, %Y · %#I:%M %p') if os.name == 'nt' else now.strftime('%a %b %d, %Y · %-I:%M %p')

        return {
            'week_range_display': f"{start.strftime('%b %d')} – {end.strftime('%b %d, %Y')}",
            'exec_summary': exec_summary,
            'kpis': kpis,
            'critical_rows': critical_rows,
            'new_rows': new_rows,
            'aging_rows': aging_rows,
            'status_rows': status_rows,
            'state_rows': state_rows,
            'rm_rows': rm_rows,
            'open_count': open_count,
            'open_critical_count': open_critical_count,
            'properties_affected': properties_affected,
            'new_count': new_count,
            'resolved_count': resolved_count,
            'flagged_count': flagged_count,
            'aging_threshold': AGING_THRESHOLD_DAYS,
            'dashboard_url': f'{site_url}/critical-incidents/',
            'generated_at': generated,
        }
