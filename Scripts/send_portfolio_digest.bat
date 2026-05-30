@echo off
REM Daily Portfolio Overview digest email
REM Schedule: Mon-Fri at 8:00 AM CST
REM Recipients: hardcoded in dashboard/management/commands/send_portfolio_digest.py (DEFAULT_RECIPIENTS)
REM
REM Register the scheduled task (run once, as Administrator):
REM   schtasks /Create /TN "OlympusPortfolioDigest" /TR "C:\Users\Administrator\OneDrive - Olympus Property\Desktop\olympus-django-app\Scripts\send_portfolio_digest.bat" /SC WEEKLY /D MON,TUE,WED,THU,FRI /ST 08:00 /RU SYSTEM /RL HIGHEST
REM
REM Inspect / delete:
REM   schtasks /Query /TN "OlympusPortfolioDigest" /V /FO LIST
REM   schtasks /Delete /TN "OlympusPortfolioDigest" /F

cd /d "C:\Users\Administrator\OneDrive - Olympus Property\Desktop\olympus-django-app"
".venv\Scripts\python.exe" manage.py send_portfolio_digest
