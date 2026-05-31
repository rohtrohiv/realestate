@echo off
REM Daily Portfolio Excel import into analytics.dim_real_estate_owned_managed_property_stage
REM Source: Z:\Olympus Real Estate Data\Olympus Portfolio of Real Estate Owned and Managed.xlsx
REM         (falls back to UNC \\10.200.155.8\azure-report-storage if Z: is unmapped)
REM Schedule: Daily at 6:00 AM. The import no-ops when the Excel is unchanged, so a daily run is cheap.
REM Output is appended to Scripts\import_portfolio_excel.log so you can confirm each run.
REM
REM Register the scheduled task (run once, as Administrator):
REM   schtasks /Create /TN "OlympusPortfolioImport" /TR "C:\Users\Administrator\OneDrive - Olympus Property\Desktop\olympus-django-app\Scripts\import_portfolio_excel.bat" /SC DAILY /ST 06:00 /RU SYSTEM /RL HIGHEST
REM
REM   NOTE: if SYSTEM cannot reach the network share, register it to run as Administrator
REM   "whether logged on or not" (stores the password) so the task has network credentials:
REM     schtasks /Create /TN "OlympusPortfolioImport" /TR "...\Scripts\import_portfolio_excel.bat" /SC DAILY /ST 06:00 /RU Administrator /RP * /RL HIGHEST
REM
REM Inspect / delete:
REM   schtasks /Query /TN "OlympusPortfolioImport" /V /FO LIST
REM   schtasks /Delete /TN "OlympusPortfolioImport" /F

cd /d "C:\Users\Administrator\OneDrive - Olympus Property\Desktop\olympus-django-app"
".venv\Scripts\python.exe" Scripts\import_portfolio_excel.py --apply >> "Scripts\import_portfolio_excel.log" 2>&1
