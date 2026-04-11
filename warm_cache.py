"""
Cache warmer — run after starting the dev server to pre-build all heavy pages.
Usage: python warm_cache.py
"""
import os, sys, django, time

os.environ.setdefault('DJANGO_SETTINGS_MODULE', 'olympusproperty.settings')
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
django.setup()

from django.test import Client
from django.test.utils import override_settings
from django.contrib.auth.models import User

u = User.objects.filter(email__icontains='theresa').first() or User.objects.first()
c = Client()
c.force_login(u)

import calendar
from datetime import date
today = date.today()
current_month_end = date(today.year, today.month, calendar.monthrange(today.year, today.month)[1])

pages = [
    ('/', 'Overview (default)'),
    (f'/?as_of={current_month_end.strftime("%Y-%m-%d")}', f'Overview ({current_month_end.strftime("%b %Y")} MTD)'),
    ('/dashboard/', 'Dashboard'),
    ('/financial-reporting/', 'Financial Reporting'),
    ('/acquisitions/', 'Acquisitions'),
]

print('Warming cache...')
with override_settings(ALLOWED_HOSTS=['*']):
    for path, name in pages:
        start = time.time()
        try:
            resp = c.get(path, SERVER_NAME='localhost')
            elapsed = time.time() - start
            print(f'  {name:<25} {resp.status_code}  {len(resp.content):>10,} bytes  {elapsed:.1f}s')
        except Exception as e:
            print(f'  {name:<25} ERROR: {e}')

print('Done! All pages are now cached.')
