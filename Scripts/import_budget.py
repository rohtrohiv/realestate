"""
Budget Import: Per-property budget data by year
Runs: As needed (new year budget, revised budgets)
Source: Z:\BI_Reports\Financial Data\0 - Budget Report YYYY (Oly.ai).csv

Usage:
    python Scripts/import_budget.py 2026
    python Scripts/import_budget.py 2026 --replace
    python Scripts/import_budget.py 2026 --dry-run
    python Scripts/import_budget.py all --replace       # Re-import all years 2019-2026
"""

import os
import sys
import subprocess
from datetime import datetime
from pathlib import Path

# ── Configuration ──────────────────────────────────────────────────────
SOURCE_DIR = r"Z:\BI_Reports\Financial Data"
PROJECT_DIR = Path(__file__).resolve().parent.parent
PYTHON_EXE = PROJECT_DIR / ".venv" / "Scripts" / "python.exe"
LOG_DIR = PROJECT_DIR / "Scripts" / "logs"

BUDGET_FILES = {
    2019: "0 - Budget Report 2019 (Oly.ai).csv",
    2020: "0 - Budget Report 2020 (Oly.ai).csv",
    2021: "0 - Budget Report 2021 (Oly.ai).csv",
    2022: "0 - Budget Report 2022 (Oly.ai).csv",
    2023: "0 - Budget Report 2023 (Oly.ai).csv",
    2024: "0 - Budget Report 2024 (Oly.ai).csv",
    2025: "0 - Budget Report 2025 (Oly.ai).csv",
    2026: "0 - Budget Report 2026 (Oly.ai).csv",
}


def log(msg):
    timestamp = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    print(f"[{timestamp}] {msg}")


def import_year(year, file_path, replace=False, dry_run=False):
    """Import a single year's budget file."""
    log(f"  Importing {year} from {file_path}")

    cmd = [
        str(PYTHON_EXE),
        "manage.py",
        "import_budget",
        file_path,
        "--year", str(year),
    ]
    if replace:
        cmd.append("--replace")
    if dry_run:
        cmd.append("--dry-run")

    result = subprocess.run(
        cmd,
        cwd=str(PROJECT_DIR),
        capture_output=True,
        text=True,
    )

    output = result.stdout + result.stderr
    log(output)
    return result.returncode, output


def main():
    if len(sys.argv) < 2:
        print("Usage: python Scripts/import_budget.py <year|all> [--replace] [--dry-run]")
        print("Examples:")
        print("  python Scripts/import_budget.py 2026")
        print("  python Scripts/import_budget.py 2026 --replace")
        print("  python Scripts/import_budget.py all --replace")
        sys.exit(1)

    year_arg = sys.argv[1]
    replace = "--replace" in sys.argv
    dry_run = "--dry-run" in sys.argv

    # Ensure log directory exists
    LOG_DIR.mkdir(exist_ok=True)
    log_file = LOG_DIR / f"budget_import_{datetime.now().strftime('%Y%m%d_%H%M%S')}.log"

    log("=" * 60)
    log("BUDGET IMPORT")
    log(f"Source dir: {SOURCE_DIR}")
    log(f"Year(s): {year_arg}")
    log(f"Replace: {replace}")
    if dry_run:
        log("MODE: DRY RUN")
    log("=" * 60)

    # Determine which years to import
    if year_arg.lower() == "all":
        years = sorted(BUDGET_FILES.keys())
    else:
        try:
            years = [int(year_arg)]
        except ValueError:
            log(f"ERROR: Invalid year: {year_arg}")
            sys.exit(1)

    results = []
    for year in years:
        filename = BUDGET_FILES.get(year)
        if not filename:
            log(f"WARNING: No known file for year {year}, skipping")
            continue

        file_path = os.path.join(SOURCE_DIR, filename)
        if not os.path.exists(file_path):
            log(f"WARNING: File not found for {year}: {file_path}")
            continue

        exit_code, output = import_year(year, file_path, replace=replace, dry_run=dry_run)
        results.append((year, exit_code))

        # Write to log
        with open(log_file, "a", encoding="utf-8") as f:
            f.write(f"\n{'=' * 60}\n")
            f.write(f"Year: {year}\n")
            f.write(output)
            f.write(f"\nExit code: {exit_code}\n")

    # Summary
    log("\n" + "=" * 60)
    log("SUMMARY:")
    for year, code in results:
        status = "OK" if code == 0 else f"FAILED (exit {code})"
        log(f"  {year}: {status}")

    failed = [y for y, c in results if c != 0]
    if failed:
        log(f"ERROR: {len(failed)} year(s) failed: {failed}")
        sys.exit(1)
    else:
        log(f"SUCCESS: All {len(results)} year(s) imported")


if __name__ == "__main__":
    main()
