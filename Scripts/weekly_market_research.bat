@echo off
REM ============================================================
REM Weekly Market Rent Research — runs every Sunday 2:00 AM CT
REM Schedule via Windows Task Scheduler
REM ============================================================

set PROJECT_DIR=C:\Users\Administrator\OneDrive - Olympus Property\Desktop\olympus-django-app
set PYTHON=%PROJECT_DIR%\.venv\Scripts\python.exe
set LOG_DIR=%PROJECT_DIR%\logs
set LOG_FILE=%LOG_DIR%\market_research_%date:~-4,4%%date:~-10,2%%date:~-7,2%.log

if not exist "%LOG_DIR%" mkdir "%LOG_DIR%"

echo [%date% %time%] Starting weekly market rent research... >> "%LOG_FILE%"

cd /d "%PROJECT_DIR%"
"%PYTHON%" manage.py research_market_rents --all >> "%LOG_FILE%" 2>&1

echo [%date% %time%] Completed. >> "%LOG_FILE%"
