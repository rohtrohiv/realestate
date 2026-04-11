"""
Olly Monitor Jobs — Scheduled checker.

Runs on a schedule (e.g. every 30 minutes via Task Scheduler).
For each active OllyMonitorJob whose interval has elapsed:
  1. Fetches the target URL
  2. Checks whether the user's condition appears on the page
  3. Posts a status update to the Olly-AI Teams chat
  4. If condition met, marks the job and asks user what to do next

Also picks up any pending_url jobs where the user has pasted a URL
into the Teams chat.

Usage:
    python manage.py check_monitor_jobs
    python manage.py check_monitor_jobs --dry-run
"""
import urllib.request
import re
from datetime import timedelta

from django.core.management.base import BaseCommand
from django.utils import timezone


class Command(BaseCommand):
    help = 'Check all active Olly monitor jobs and post updates to Teams.'

    def add_arguments(self, parser):
        parser.add_argument('--dry-run', action='store_true', help='Check but do not update DB or send messages.')

    def handle(self, *args, **options):
        from dashboard.models import OllyMonitorJob
        from dashboard.graph_api import (
            send_chat_message, get_chat_messages, find_or_create_olly_chat,
        )
        dry_run = options['dry_run']
        now = timezone.now()

        # ── Phase 1: Pick up URLs from Teams chat for pending_url jobs ──
        pending_jobs = OllyMonitorJob.objects.filter(status='pending_url')
        for job in pending_jobs:
            if not job.teams_chat_id:
                continue
            try:
                messages = get_chat_messages(job.teams_chat_id, count=20)
                # Look for a URL posted by a user (not the app) after the job was created
                for msg in messages:
                    if msg['from'] in ('Olly - AI', 'Unknown', 'OlympusPropertyDashboard'):
                        continue
                    url_match = re.search(r'(https?://\S+)', msg['body'])
                    if url_match:
                        url = url_match.group(1).rstrip('.,;:)')
                        self.stdout.write(f'  Job #{job.pk}: Found URL: {url}')
                        if not dry_run:
                            job.url = url
                            job.status = 'active'
                            job.save(update_fields=['url', 'status', 'updated_at'])
                            send_chat_message(job.teams_chat_id, (
                                f'✅ <b>Monitor #{job.pk} is now active!</b><br>'
                                f'Watching: <a href="{url}">{url[:80]}</a><br>'
                                f'Looking for: {job.condition}<br>'
                                f'Checking every {job.interval_minutes} minutes.<br>'
                                f'I\'ll post updates here each time I check.'
                            ))
                        break
            except Exception as e:
                self.stderr.write(f'  Job #{job.pk}: Error reading chat: {e}')

        # ── Phase 2: Check active jobs whose interval has elapsed ──
        active_jobs = OllyMonitorJob.objects.filter(status='active')
        for job in active_jobs:
            # Skip if not due yet
            if job.last_checked_at:
                next_check = job.last_checked_at + timedelta(minutes=job.interval_minutes)
                if now < next_check:
                    self.stdout.write(f'  Job #{job.pk}: Not due yet (next check: {next_check})')
                    continue

            if not job.url:
                continue

            self.stdout.write(f'  Job #{job.pk}: Checking {job.url[:80]}...')

            # Fetch the page
            page_text = ''
            try:
                req = urllib.request.Request(job.url, headers={
                    'User-Agent': 'Mozilla/5.0 (Windows NT 10.0; Win64; x64) OllyMonitor/1.0',
                })
                with urllib.request.urlopen(req, timeout=30) as resp:
                    raw = resp.read()
                    # Try UTF-8, fall back to latin-1
                    try:
                        page_text = raw.decode('utf-8')
                    except UnicodeDecodeError:
                        page_text = raw.decode('latin-1')
                # Strip HTML tags for text analysis
                page_text = re.sub(r'<[^>]+>', ' ', page_text)
                page_text = re.sub(r'\s+', ' ', page_text).strip()
            except Exception as fetch_exc:
                self.stderr.write(f'  Job #{job.pk}: Fetch error: {fetch_exc}')
                if not dry_run and job.teams_chat_id:
                    send_chat_message(job.teams_chat_id, (
                        f'⚠️ <b>Monitor #{job.pk}</b> — Could not reach the site.<br>'
                        f'Error: {fetch_exc}<br>'
                        f'Time: {now.strftime("%I:%M %p CT")}<br>'
                        f'I\'ll try again at the next interval.'
                    ))
                    job.last_checked_at = now
                    job.check_count += 1
                    job.last_result = f'Fetch error: {fetch_exc}'
                    job.save(update_fields=['last_checked_at', 'check_count', 'last_result', 'updated_at'])
                continue

            # Check condition — extract keywords from condition and look for them
            condition_lower = job.condition.lower()
            # Extract meaningful phrases to look for
            condition_keywords = re.findall(r'[a-z]{3,}', condition_lower)
            # Remove common filler words
            filler = {'monitor', 'this', 'that', 'site', 'watch', 'look', 'for', 'when',
                      'the', 'and', 'check', 'see', 'let', 'know', 'tell', 'alert',
                      'notify', 'hey', 'olly', 'please', 'can', 'you', 'page', 'website'}
            meaningful = [w for w in condition_keywords if w not in filler]

            page_lower = page_text.lower()[:50000]  # limit search to first 50k chars
            # Condition met if ALL meaningful keywords appear on the page
            found = all(kw in page_lower for kw in meaningful) if meaningful else False

            # Build a snippet around the matched area for context
            snippet = ''
            if found and meaningful:
                idx = page_lower.find(meaningful[0])
                if idx >= 0:
                    start = max(0, idx - 100)
                    end = min(len(page_text), idx + 200)
                    snippet = page_text[start:end].strip()

            time_str = now.strftime('%I:%M %p CT')

            if dry_run:
                self.stdout.write(f'  Job #{job.pk}: {"CONDITION MET" if found else "Not yet"} at {time_str}')
                continue

            job.last_checked_at = now
            job.check_count += 1

            if found:
                job.status = 'condition_met'
                job.last_result = f'Condition met at {time_str}. Snippet: {snippet[:300]}'
                job.save(update_fields=['last_checked_at', 'check_count', 'last_result', 'status', 'updated_at'])
                if job.teams_chat_id:
                    send_chat_message(job.teams_chat_id, (
                        f'🎉 <b>Monitor #{job.pk} — Condition Met!</b><br><br>'
                        f'<b>What I was watching for:</b> {job.condition}<br>'
                        f'<b>Site:</b> <a href="{job.url}">{job.url[:80]}</a><br>'
                        f'<b>Time:</b> {time_str}<br>'
                        f'<b>Checked:</b> {job.check_count} time(s)<br><br>'
                        f'{f"<b>Found:</b> ...{snippet[:200]}...<br><br>" if snippet else ""}'
                        f'Should I <b>keep monitoring</b> for further changes, or <b>stop</b>?'
                    ), importance='high')
                self.stdout.write(self.style.SUCCESS(f'  Job #{job.pk}: CONDITION MET!'))
            else:
                job.last_result = f'Checked at {time_str} — condition not met.'
                job.save(update_fields=['last_checked_at', 'check_count', 'last_result', 'updated_at'])
                if job.teams_chat_id:
                    send_chat_message(job.teams_chat_id, (
                        f'🔍 <b>Monitor #{job.pk}</b> — Checked at {time_str}<br>'
                        f'Condition not met yet. Will check again in {job.interval_minutes} minutes.<br>'
                        f'<i>(Check #{job.check_count})</i>'
                    ))
                self.stdout.write(f'  Job #{job.pk}: Not yet at {time_str}')

        # ── Phase 3: Check for user replies to condition_met jobs ──
        met_jobs = OllyMonitorJob.objects.filter(status='condition_met')
        for job in met_jobs:
            if not job.teams_chat_id:
                continue
            try:
                messages = get_chat_messages(job.teams_chat_id, count=10)
                for msg in reversed(messages):
                    if msg['from'] in ('Olly - AI', 'Unknown', 'OlympusPropertyDashboard'):
                        continue
                    body_lower = msg['body'].lower()
                    if any(w in body_lower for w in ['stop', 'done', 'no more', 'cancel', 'end']):
                        if not dry_run:
                            job.status = 'stopped'
                            job.save(update_fields=['status', 'updated_at'])
                            send_chat_message(job.teams_chat_id, (
                                f'✋ <b>Monitor #{job.pk} stopped.</b> No more checks on this one. '
                                f'Let me know if you need me to watch anything else!'
                            ))
                        self.stdout.write(f'  Job #{job.pk}: User said stop.')
                        break
                    elif any(w in body_lower for w in ['keep', 'continue', 'yes', 'watch', 'monitor']):
                        if not dry_run:
                            job.status = 'active'
                            job.last_result = 'User requested continued monitoring after condition was met.'
                            job.save(update_fields=['status', 'last_result', 'updated_at'])
                            send_chat_message(job.teams_chat_id, (
                                f'👍 <b>Monitor #{job.pk} reactivated!</b> '
                                f'I\'ll keep checking every {job.interval_minutes} minutes '
                                f'and let you know if anything changes.'
                            ))
                        self.stdout.write(f'  Job #{job.pk}: User said keep monitoring.')
                        break
            except Exception as e:
                self.stderr.write(f'  Job #{job.pk}: Error reading replies: {e}')

        self.stdout.write(self.style.SUCCESS('Monitor check complete.'))
