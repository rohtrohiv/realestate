"""
Management command: lease_expiration_renewal_report

Reads Lease Expiration Renewal Detail XLS files from Z:/BI_Reports/Home Office Groups - BI Reports
and prints a renewal summary table for each property showing:

  Current Month/Year  |  Next Month/Year  |  2 Month Future/Year
  Expirations
  Notices/Move-Outs
  Renewals
  Total Pending Signature
  Undecided
  MTM
  Closing Ratio

Usage:
  python manage.py lease_expiration_renewal_report
  python manage.py lease_expiration_renewal_report --property Aiya
  python manage.py lease_expiration_renewal_report --base-month 2026-02
  python manage.py lease_expiration_renewal_report --output renewal_summary.csv
  python manage.py lease_expiration_renewal_report --output renewal_summary.xlsx
"""

import csv
import glob
import os
from datetime import datetime, date

import xlrd
from dateutil.relativedelta import relativedelta
from django.core.management.base import BaseCommand


REPORTS_DIR = "Z:/BI_Reports/Home Office Groups - BI Reports"
FILE_PATTERN = "*_Lease Expiration Renewal Detail - Excel Report.xls"

DECISION_NOTICES  = {"Vacating", "Moved out", "Transferring"}
DECISION_RENEWED  = {"Renewed"}
DECISION_UNDECIDED = {"Unknown"}
DECISION_MTM      = {"MTM"}
DECISION_PENDING  = {"Pending", "Pending Signature", "Approved"}


def _parse_date(raw, datemode):
    if not raw or str(raw).strip() in ("", "N/A"):
        return None
    try:
        if isinstance(raw, float):
            return xlrd.xldate_as_datetime(raw, datemode).date()
        return datetime.strptime(str(raw).split()[0], "%m/%d/%Y").date()
    except Exception:
        return None


def _month_key(d):
    return date(d.year, d.month, 1)


def _metrics_for_month(rows, month_start):
    month_end = month_start + relativedelta(months=1)
    bucket = [r for r in rows if month_start <= r["lease_end"] < month_end]

    expirations = len(bucket)
    notices     = sum(1 for r in bucket if r["decision"] in DECISION_NOTICES)
    renewals    = sum(1 for r in bucket if r["decision"] in DECISION_RENEWED)
    pending     = sum(1 for r in bucket if r["decision"] in DECISION_PENDING)
    undecided   = sum(1 for r in bucket if r["decision"] in DECISION_UNDECIDED)
    mtm         = sum(1 for r in bucket if r["decision"] in DECISION_MTM)
    closing_ratio = round(renewals / expirations * 100) if expirations else 0

    return {
        "expirations": expirations,
        "notices":     notices,
        "renewals":    renewals,
        "pending":     pending,
        "undecided":   undecided,
        "mtm":         mtm,
        "closing_ratio": closing_ratio,
    }


def _parse_file(path):
    wb = xlrd.open_workbook(path)
    try:
        sh = wb.sheet_by_name("Lease Expiration Detail")
    except xlrd.XLRDError:
        return None, []

    # Extract property name from Table of Contents if available
    prop_name = os.path.basename(path).split("_", 2)[1] if "_" in os.path.basename(path) else "Unknown"
    try:
        toc = wb.sheet_by_name("Table of Contents")
        for r in range(toc.nrows):
            cell = str(toc.cell_value(r, 2))
            if "DBA" in cell or ("Olympus" in cell and "Property" in cell):
                # "...DBA Olympus Property - Aiya"
                parts = cell.split(" - ", 1)
                if len(parts) == 2:
                    prop_name = parts[1].strip()
                break
            elif r == 4 and cell.strip():
                prop_name = cell.split(" - ")[-1].strip()
    except Exception:
        pass

    rows = []
    for r in range(2, sh.nrows):
        end_date = _parse_date(sh.cell_value(r, 14), wb.datemode)
        if end_date is None:
            continue
        decision = str(sh.cell_value(r, 15)).strip()
        rows.append({"lease_end": end_date, "decision": decision})

    return prop_name, rows


class Command(BaseCommand):
    help = "Print lease expiration renewal summary (Current / Next / 2-Month-Future) from BI report XLS files"

    def add_arguments(self, parser):
        parser.add_argument(
            "--property",
            type=str,
            default=None,
            help="Filter to a specific property name (case-insensitive, partial match)",
        )
        parser.add_argument(
            "--base-month",
            type=str,
            default=None,
            help="Base month as YYYY-MM (defaults to current month). "
                 "Current=base, Next=base+1, 2-Month-Future=base+2.",
        )
        parser.add_argument(
            "--dir",
            type=str,
            default=REPORTS_DIR,
            help="Path to the BI Reports directory",
        )
        parser.add_argument(
            "--output",
            type=str,
            default=None,
            help="Save results to a file. Use .csv or .xlsx extension.",
        )

    def handle(self, *args, **options):
        prop_filter = (options["property"] or "").lower()
        reports_dir = options["dir"]

        if options["base_month"]:
            try:
                base = datetime.strptime(options["base_month"], "%Y-%m").date()
            except ValueError:
                self.stderr.write("--base-month must be YYYY-MM format")
                return
        else:
            today = date.today()
            base = date(today.year, today.month, 1)

        month0 = base
        month1 = base + relativedelta(months=1)
        month2 = base + relativedelta(months=2)

        labels = [
            f"Current Month/Year  {month0.strftime('%b-%y')}",
            f"Next Month/Year     {month1.strftime('%b-%y')}",
            f"2 Month Future/Year {month2.strftime('%b-%y')}",
        ]

        pattern = os.path.join(reports_dir, FILE_PATTERN)
        files = sorted(glob.glob(pattern))

        if not files:
            self.stderr.write(f"No files found matching: {pattern}")
            return

        if prop_filter:
            files = [f for f in files if prop_filter in os.path.basename(f).lower()]
            if not files:
                self.stderr.write(f"No files matched property filter: {options['property']}")
                return

        ROWS = [
            ("Expirations",            "expirations"),
            ("Notices/Move-Outs",      "notices"),
            ("Renewals",               "renewals"),
            ("Total Pending Signature","pending"),
            ("Undecided",              "undecided"),
            ("MTM",                    "mtm"),
            ("Closing Ratio",          "closing_ratio"),
        ]

        # Collect all results first
        results = []
        for path in files:
            prop_name, rows = _parse_file(path)
            if not rows:
                continue
            m0 = _metrics_for_month(rows, month0)
            m1 = _metrics_for_month(rows, month1)
            m2 = _metrics_for_month(rows, month2)
            results.append((prop_name, m0, m1, m2))

        # Print to terminal
        col_w = 22
        for prop_name, m0, m1, m2 in results:
            self.stdout.write("\n" + "=" * 72)
            self.stdout.write(f"  {prop_name}")
            self.stdout.write("=" * 72)
            self.stdout.write(f"{'':30} {labels[0]:<{col_w}} {labels[1]:<{col_w}} {labels[2]}")
            self.stdout.write("-" * 72)
            for label, key in ROWS:
                v0, v1, v2 = m0[key], m1[key], m2[key]
                if key == "closing_ratio":
                    v0, v1, v2 = f"{v0}%", f"{v1}%", f"{v2}%"
                self.stdout.write(f"{label:30} {str(v0):<{col_w}} {str(v1):<{col_w}} {v2}")
        self.stdout.write("")

        # Save to file if requested
        output_path = options.get("output")
        if output_path and results:
            ext = os.path.splitext(output_path)[1].lower()
            if ext == ".xlsx":
                self._write_xlsx(output_path, results, ROWS, labels, month0, month1, month2)
            else:
                self._write_csv(output_path, results, ROWS, labels, month0, month1, month2)
            self.stdout.write(f"Saved to: {os.path.abspath(output_path)}")

    def _write_csv(self, path, results, rows_def, labels, month0, month1, month2):
        m0_label = month0.strftime("%b-%y")
        m1_label = month1.strftime("%b-%y")
        m2_label = month2.strftime("%b-%y")
        with open(path, "w", newline="", encoding="utf-8") as f:
            w = csv.writer(f)
            w.writerow([
                "Property",
                "Metric",
                f"Current Month ({m0_label})",
                f"Next Month ({m1_label})",
                f"2 Month Future ({m2_label})",
            ])
            for prop_name, m0, m1, m2 in results:
                for label, key in rows_def:
                    v0, v1, v2 = m0[key], m1[key], m2[key]
                    if key == "closing_ratio":
                        v0, v1, v2 = f"{v0}%", f"{v1}%", f"{v2}%"
                    w.writerow([prop_name, label, v0, v1, v2])

    def _write_xlsx(self, path, results, rows_def, labels, month0, month1, month2):
        try:
            import openpyxl
            from openpyxl.styles import Font, PatternFill, Alignment, Border, Side
        except ImportError:
            self.stderr.write("openpyxl not installed. Run: pip install openpyxl")
            self._write_csv(path.replace(".xlsx", ".csv"), results, rows_def, labels, month0, month1, month2)
            self.stdout.write("Fell back to CSV.")
            return

        m0_label = month0.strftime("%b-%y")
        m1_label = month1.strftime("%b-%y")
        m2_label = month2.strftime("%b-%y")

        wb = openpyxl.Workbook()
        ws = wb.active
        ws.title = "Renewal Summary"

        # Styles
        hdr_font   = Font(bold=True, color="FFFFFF")
        hdr_fill   = PatternFill("solid", fgColor="0E555A")
        prop_font  = Font(bold=True, color="FFFFFF")
        prop_fill  = PatternFill("solid", fgColor="1F3639")
        alt_fill   = PatternFill("solid", fgColor="F3F6F8")
        pct_fill   = PatternFill("solid", fgColor="E8F5E9")
        center     = Alignment(horizontal="center", vertical="center")
        thin       = Side(style="thin", color="D1D5DB")
        border     = Border(left=thin, right=thin, top=thin, bottom=thin)

        # Header row
        ws.append(["Property", "Metric",
                   f"Current Month\n{m0_label}",
                   f"Next Month\n{m1_label}",
                   f"2 Month Future\n{m2_label}"])
        for col in range(1, 6):
            cell = ws.cell(row=1, column=col)
            cell.font = hdr_font
            cell.fill = hdr_fill
            cell.alignment = center
            cell.border = border
        ws.row_dimensions[1].height = 30

        row_num = 2
        for prop_name, m0, m1, m2 in results:
            # Property name row
            ws.cell(row=row_num, column=1, value=prop_name).font = prop_font
            ws.cell(row=row_num, column=1).fill = prop_fill
            ws.merge_cells(start_row=row_num, start_column=1, end_row=row_num, end_column=5)
            ws.cell(row=row_num, column=1).alignment = Alignment(horizontal="left", vertical="center")
            row_num += 1

            for i, (label, key) in enumerate(rows_def):
                v0, v1, v2 = m0[key], m1[key], m2[key]
                if key == "closing_ratio":
                    v0, v1, v2 = f"{v0}%", f"{v1}%", f"{v2}%"
                fill = pct_fill if key == "closing_ratio" else (alt_fill if i % 2 == 0 else None)
                ws.append(["", label, v0, v1, v2])
                for col in range(1, 6):
                    cell = ws.cell(row=row_num, column=col)
                    if fill:
                        cell.fill = fill
                    cell.border = border
                    if col >= 3:
                        cell.alignment = center
                row_num += 1

        # Column widths
        ws.column_dimensions["A"].width = 35
        ws.column_dimensions["B"].width = 28
        for col in ["C", "D", "E"]:
            ws.column_dimensions[col].width = 22

        wb.save(path)
