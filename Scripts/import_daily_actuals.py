"""
Daily Import: Income Statement Actuals (Trailing 12-Month)
Runs: Daily (after RealPage updates the file)
Source: Z:\BI_Reports\Financial Data\NP - Power BI - Income Statement Trend (Oly.ai) - 12 Month Offset.csv

This script imports the per-property trailing-12-month actual P&L data.
Each run replaces all existing data in income_statement_actual.

Usage:
    python Scripts/import_daily_actuals.py
    python Scripts/import_daily_actuals.py --dry-run
"""

import os
import sys
import subprocess
from datetime import datetime
from pathlib import Path

# ── Configuration ──────────────────────────────────────────────────────
SOURCE_FILE = r"Z:\BI_Reports\Financial Data\NP - Power BI - Income Statement Trend (Oly.ai) - 12 Month Offset.csv"
PROJECT_DIR = Path(__file__).resolve().parent.parent
PYTHON_EXE = PROJECT_DIR / ".venv" / "Scripts" / "python.exe"
LOG_DIR = PROJECT_DIR / "Scripts" / "logs"


def log(msg):
    timestamp = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    print(f"[{timestamp}] {msg}")


def main():
    dry_run = "--dry-run" in sys.argv

    # Ensure log directory exists
    LOG_DIR.mkdir(exist_ok=True)
    log_file = LOG_DIR / f"daily_actuals_{datetime.now().strftime('%Y%m%d')}.log"

    log("=" * 60)
    log("DAILY IMPORT: Income Statement Actuals")
    log(f"Source: {SOURCE_FILE}")
    log(f"Project: {PROJECT_DIR}")
    if dry_run:
        log("MODE: DRY RUN")
    log("=" * 60)

    # Check source file exists
    if not os.path.exists(SOURCE_FILE):
        log(f"ERROR: Source file not found: {SOURCE_FILE}")
        sys.exit(1)

    # Check file was modified today (optional warning)
    mod_time = datetime.fromtimestamp(os.path.getmtime(SOURCE_FILE))
    log(f"File last modified: {mod_time.strftime('%Y-%m-%d %H:%M:%S')}")
    if mod_time.date() != datetime.now().date():
        log("WARNING: File was not updated today - importing anyway")

    # Build command
    cmd = [
        str(PYTHON_EXE),
        "manage.py",
        "import_income_statement",
        SOURCE_FILE,
    ]
    if dry_run:
        cmd.append("--dry-run")

    log(f"Running: {' '.join(cmd)}")

    # Execute
    result = subprocess.run(
        cmd,
        cwd=str(PROJECT_DIR),
        capture_output=True,
        text=True,
    )

    # Log output
    output = result.stdout + result.stderr
    log(output)

    # Write to log file
    with open(log_file, "a", encoding="utf-8") as f:
        f.write(f"\n{'=' * 60}\n")
        f.write(f"Run: {datetime.now().strftime('%Y-%m-%d %H:%M:%S')}\n")
        f.write(f"Dry run: {dry_run}\n")
        f.write(output)
        f.write(f"\nExit code: {result.returncode}\n")

    if result.returncode != 0:
        log(f"ERROR: Import failed with exit code {result.returncode}")
        sys.exit(result.returncode)
    else:
        log("SUCCESS: Import completed")


if __name__ == "__main__":
    main()
