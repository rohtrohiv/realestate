"""Generate CEO KPI backup workbook + methodology doc.

Outputs:
  - <Desktop>/CEO_KPI_Backup_<DATE>.xlsx   (Summary + 3 detail tabs)
  - <Desktop>/CEO_KPI_Methodology_<DATE>.md
"""
import os
import sys
import django
from datetime import date

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
os.environ.setdefault('DJANGO_SETTINGS_MODULE', 'olympusproperty.settings')
django.setup()

from django.db import connection
from openpyxl import Workbook
from openpyxl.styles import Font, PatternFill, Alignment

START = '2026-01-01'
END = '2026-05-06'
TODAY = date.today().isoformat()

DESKTOP = r'c:\Users\NehalPatel\OneDrive - Olympus Property\Desktop'
XLSX_PATH = os.path.join(DESKTOP, f'CEO_KPI_Backup_{TODAY}.xlsx')
MD_PATH = os.path.join(DESKTOP, f'CEO_KPI_Methodology_{TODAY}.md')


def fetch(sql, params=None):
    with connection.cursor() as c:
        c.execute(sql, params or [])
        cols = [d[0] for d in c.description]
        rows = c.fetchall()
    return cols, rows


def write_sheet(wb, name, cols, rows, header_fill='1C2C4A'):
    ws = wb.create_sheet(name)
    ws.append(cols)
    for cell in ws[1]:
        cell.font = Font(bold=True, color='FFFFFF')
        cell.fill = PatternFill('solid', fgColor=header_fill)
        cell.alignment = Alignment(horizontal='left')
    for r in rows:
        ws.append(r)
    ws.freeze_panes = 'A2'
    for i, col in enumerate(cols, 1):
        max_len = max([len(str(col))] + [len(str(r[i-1])) if r[i-1] is not None else 0 for r in rows[:200]])
        ws.column_dimensions[ws.cell(row=1, column=i).column_letter].width = min(max_len + 2, 50)


# ===== Pull all three datasets =====

# 1. Service Requests — dedupe by unique_key (taking one row per unique_key)
sr_cols, sr_rows = fetch("""
    SELECT DISTINCT ON (unique_key)
        unique_key, request_number, property_code, community_name, unit_number,
        created_date, completed_date_time, status, days_open,
        category, item, issue, requestor, assigned_to
    FROM web_ai.service_request_drill_through
    WHERE created_date BETWEEN %s AND %s
    ORDER BY unique_key, created_date
""", [START, END])

# 2. Make Ready — dedupe by unit, take min make-ready date
mr_cols, mr_rows = fetch("""
    SELECT DISTINCT ON ("OneSiteID-Property-Unit")
        "OneSiteID-Property-Unit", community_name, unit, "Floor Plan",
        "Previous Lease Move Out", "Make Ready Date", number_of_make_ready_days,
        move_in_date, vacant_days, equity_partner, business_manager
    FROM web_ai.avg_turn_time_drill_through
    WHERE "Make Ready Date" BETWEEN %s AND %s
    ORDER BY "OneSiteID-Property-Unit", "Make Ready Date"
""", [START, END])

# 3. Leases signed/renewed
lease_cols, lease_rows = fetch("""
    SELECT property_code, community_name, unit, "Floor Plan",
           "Renewal/New Lease", "Current_lease_App_Signed Date",
           "Current Lease Start Date", "Current Lease End Date",
           "Current Lease Term", "Current Lease Effective Rent",
           "Previous Lease Effective Rent", "Trade Out $", "Trade Out %%",
           equity_partner, business_manager
    FROM web_ai.trade_out_drill_through
    WHERE "Current_lease_App_Signed Date" BETWEEN %s AND %s
    ORDER BY community_name, "Current_lease_App_Signed Date"
""", [START, END])

# Counts for Summary tab
sr_total = len(sr_rows)
sr_completed = sum(1 for r in sr_rows if r[sr_cols.index('status')] == 'Complete')
mr_total = len(mr_rows)
new_count = sum(1 for r in lease_rows if r[lease_cols.index('Renewal/New Lease')] == 'New')
ren_count = sum(1 for r in lease_rows if r[lease_cols.index('Renewal/New Lease')] == 'Renewal')

# ===== Build workbook =====
wb = Workbook()
wb.remove(wb.active)

# Summary tab
ws = wb.create_sheet('Summary', 0)
ws['A1'] = 'Olympus Property — YTD KPI Summary'
ws['A1'].font = Font(bold=True, size=16, color='1C2C4A')
ws.merge_cells('A1:C1')
ws['A2'] = f'Date range: {START} to {END}'
ws['A3'] = f'Scope: 78 OneSite-managed properties'
ws['A4'] = f'Generated: {TODAY}'

summary = [
    ['Metric', 'Count', 'Notes'],
    ['Service Requests Created (YTD)', sr_total, 'Distinct unique_key, all statuses'],
    ['Service Requests Completed', sr_completed, f'{100*sr_completed/sr_total:.1f}% of total'],
    ['Make Ready Units (YTD)', mr_total, 'Distinct units made-ready in window'],
    ['New Leases Signed (YTD)', new_count, 'By application signed date'],
    ['Renewals (YTD)', ren_count, 'By application signed date'],
    ['Total Signed + Renewed', new_count + ren_count, ''],
]
for i, row in enumerate(summary, start=6):
    for j, val in enumerate(row, start=1):
        cell = ws.cell(row=i, column=j, value=val)
        if i == 6:
            cell.font = Font(bold=True, color='FFFFFF')
            cell.fill = PatternFill('solid', fgColor='1C2C4A')
        elif j == 2 and isinstance(val, int):
            cell.font = Font(bold=True)
            cell.number_format = '#,##0'

ws.column_dimensions['A'].width = 38
ws.column_dimensions['B'].width = 14
ws.column_dimensions['C'].width = 50

# Detail tabs
write_sheet(wb, 'Service Requests', sr_cols, sr_rows)
write_sheet(wb, 'Make Ready Units', mr_cols, mr_rows)
write_sheet(wb, 'Leases Signed & Renewed', lease_cols, lease_rows)

wb.save(XLSX_PATH)
print(f'Workbook saved: {XLSX_PATH}')
print(f'  Service Requests: {sr_total:,} rows ({sr_completed:,} completed)')
print(f'  Make Ready: {mr_total:,} rows')
print(f'  Leases: {len(lease_rows):,} rows ({new_count:,} new + {ren_count:,} renewal)')

# ===== Methodology doc =====
md = f"""# Olympus Property — YTD KPI Methodology

**Date range:** {START} to {END}
**Scope:** 78 OneSite-managed properties
**Generated:** {TODAY}

---

## Final numbers

| Metric | Count |
|---|---|
| Service Requests Created (YTD) | {sr_total:,} |
| Service Requests Completed | {sr_completed:,} ({100*sr_completed/sr_total:.1f}%) |
| Make Ready Units (YTD) | {mr_total:,} |
| New Leases Signed (YTD) | {new_count:,} |
| Renewals (YTD) | {ren_count:,} |
| **Total Signed + Renewed** | **{new_count + ren_count:,}** |

---

## 1. Service Requests

**Source:** `web_ai.service_request_drill_through` (PostgreSQL view, sourced from OneSite)

**Definition:**
- Total = service requests created (any status) during the window
- Completed = subset with status `'Complete'`

**Deduplication:** counted by `DISTINCT unique_key` (site_id + request_number).
Raw row count includes some duplicates in the materialized view; `unique_key` is the proper grain.

**SQL:**
```sql
SELECT
    COUNT(DISTINCT unique_key) AS total,
    COUNT(DISTINCT unique_key) FILTER (WHERE status = 'Complete') AS completed
FROM web_ai.service_request_drill_through
WHERE created_date BETWEEN '{START}' AND '{END}';
```

---

## 2. Make Ready Units

**Source:** `web_ai.avg_turn_time_drill_through` (PostgreSQL materialized view, sourced from OneSite turn data)

**Definition:** distinct units that received a Make Ready Date during the window.

**Deduplication:** counted by `DISTINCT "OneSiteID-Property-Unit"`.
Raw row count is ~12K because the table has one row per turn-cost invoice; the unit grain is what matters.

**SQL:**
```sql
SELECT COUNT(DISTINCT "OneSiteID-Property-Unit")
FROM web_ai.avg_turn_time_drill_through
WHERE "Make Ready Date" BETWEEN '{START}' AND '{END}';
```

---

## 3. Leases Signed & Renewed

**Source:** `web_ai.trade_out_drill_through` (PostgreSQL materialized view, sourced from OneSite lease data)

**Definition:**
- New = lease applications signed in window where `"Renewal/New Lease" = 'New'`
- Renewal = lease applications signed in window where `"Renewal/New Lease" = 'Renewal'`
- Date filter is on `"Current_lease_App_Signed Date"` (when signed, not when effective)

**SQL:**
```sql
SELECT
    COUNT(*) FILTER (WHERE "Renewal/New Lease" = 'New') AS new_signed,
    COUNT(*) FILTER (WHERE "Renewal/New Lease" = 'Renewal') AS renewed
FROM web_ai.trade_out_drill_through
WHERE "Current_lease_App_Signed Date" BETWEEN '{START}' AND '{END}';
```

---

## Caveats

1. **Property scope:** these views cover 78 OneSite-managed properties. They do not include:
   - 45 active SOT properties on a different PMS or recently acquired (~13K units)
   - 71 sold/recapped properties (no longer operating)
2. **MV freshness:** materialized view refresh timestamps were not available; data may lag the live OneSite system by hours-to-days.
3. **Recap-coded properties:** 6 of the 78 properties have a different `property_code` in OneSite than in the source-of-truth view (e.g., Sundance Creek = 131 vs 140). They are still counted; only their join keys differ.

---

## Auditing

Open `CEO_KPI_Backup_{TODAY}.xlsx` to inspect the underlying records.
Each detail tab contains one row per counted item; row counts equal the summary numbers.
"""

with open(MD_PATH, 'w', encoding='utf-8') as f:
    f.write(md)

print(f'Methodology saved: {MD_PATH}')
