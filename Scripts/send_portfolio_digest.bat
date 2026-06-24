@echo off
REM ============================================================================
REM  DEPRECATED - DO NOT USE. This .bat does NOT run the production digest.
REM ============================================================================
REM
REM  The daily "Portfolio Overview" digest email is scheduled via LINUX CRON on
REM  the prod app server 10.200.155.11 (user olympus-dev), NOT by this script and
REM  NOT by the Z:\app\scheduler (CCPOLYRM01) box.
REM
REM    Cron:    30 14 * * *  (UTC)  = 09:30 CT
REM    Dir:     /home/olympus-dev/Test_env/olympus-django-app
REM    Command: venv/bin/python manage.py send_portfolio_digest
REM    Log:     /home/olympus-dev/logs/portfolio_digest.log
REM    SoT:     Z:\app\scheduler\PROD_CRON_JOBS.md
REM
REM  To deploy a code change to the digest, run a prod deploy from a workstation:
REM    python Z:\app\deploy.py
REM  (pulls feature/ui-improvements on 10.200.155.11; the cron uses the new code
REM   on its next run). A TEST deploy (--test, 10.200.155.15) does NOT affect it.
REM
REM  This file is kept only as a signpost. It intentionally does nothing.
REM ============================================================================

echo This script is deprecated and does not send the digest.
echo The digest runs via Linux cron on 10.200.155.11 - see PROD_CRON_JOBS.md on the Z: share.
exit /b 1
