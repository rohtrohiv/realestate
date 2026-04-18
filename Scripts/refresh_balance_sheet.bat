@echo off
REM Daily Comparative Balance Sheet - download from Outlook and import
REM Schedule: Daily at ~5:00 AM (email arrives ~4:45 AM)

cd /d "C:\Users\Administrator\OneDrive - Olympus Property\Desktop\olympus-django-app"
".venv\Scripts\python.exe" Scripts\import_daily_balance_sheet.py
