"""
Auto-import EliseAI metrics, shifting current week to prior and loading new file as current.
Run every Monday after EliseAI file is dropped at Z:\Monday Reports\Knock Reports\

Usage:
    python Scripts/refresh_elise_ai.py
"""
import os, sys, subprocess
from datetime import date, timedelta

# Find this Monday's week dates (Mon-Sun)
today = date.today()
monday = today - timedelta(days=today.weekday())  # This Monday
sunday = monday + timedelta(days=6)
prior_monday = monday - timedelta(days=7)
prior_sunday = sunday - timedelta(days=7)

start = prior_monday.strftime('%Y-%m-%d')
end = prior_sunday.strftime('%Y-%m-%d')

elise_file = r'Z:\Monday Reports\Knock Reports\1. Metrics by Building All Metrics.csv'

if not os.path.exists(elise_file):
    print(f'File not found: {elise_file}')
    sys.exit(1)

print(f'Importing EliseAI for week {start} to {end}')

os.chdir(r'C:\Users\Administrator\OneDrive - Olympus Property\Desktop\olympus-django-app')
subprocess.run([
    r'.venv\Scripts\python.exe', 'manage.py', 'import_elise_ai',
    elise_file, '--start', start, '--end', end, '--replace'
])
