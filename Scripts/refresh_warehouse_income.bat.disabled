@echo off
REM ============================================================
REM Warehouse-fed Income Statement loader.
REM
REM Pulls 5 summary lines (Total Rental Income, Total Other
REM Income, Total Operating Revenue, Total Operating Expense,
REM Net Operating Income) from analytics.fact_income_statement
REM and writes them to web_ai.income_statement_actual via
REM gap-fill upsert (existing CSV-derived rows are NOT touched).
REM
REM Net Income is excluded — still CSV-fed until finance
REM validates a warehouse mapping.
REM
REM Recommended schedule: monthly on the 5th at 6:00 AM CT.
REM   (Yardi -> warehouse refresh typically completes by the 3rd
REM    of the following month; running on the 5th leaves slack.)
REM
REM Schedule via Windows Task Scheduler.
REM ============================================================

set PROJECT_DIR=C:\Users\Administrator\OneDrive - Olympus Property\Desktop\olympus-django-app
set PYTHON=%PROJECT_DIR%\.venv\Scripts\python.exe
set LOG_DIR=%PROJECT_DIR%\logs
set LOG_FILE=%LOG_DIR%\warehouse_income_%date:~-4,4%%date:~-10,2%%date:~-7,2%.log

if not exist "%LOG_DIR%" mkdir "%LOG_DIR%"

echo [%date% %time%] Starting warehouse income refresh... >> "%LOG_FILE%"

cd /d "%PROJECT_DIR%"
"%PYTHON%" manage.py warehouse_income_statement >> "%LOG_FILE%" 2>&1

echo [%date% %time%] Completed. >> "%LOG_FILE%"
