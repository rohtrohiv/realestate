import os, django
os.environ.setdefault('DJANGO_SETTINGS_MODULE', 'olympusproperty.settings')
django.setup()

from django.db import connection
cur = connection.cursor()

# Check how many rows exist per unit for a sample unit (301 had $36k turn cost)
cur.execute("""
    SELECT unit, category_name, cost_type, gl_description,
           capx_expense, rehab_expense, standard_expense,
           turn_cost_by_unit, sum_of_line_item_total
    FROM web_ai.avg_turn_time_drill_through
    WHERE LOWER(property_name) LIKE '%%harbour island%%'
      AND unit = '301'
    ORDER BY unit, category_name, cost_type
""")
cols = [c[0] for c in cur.description]
rows = cur.fetchall()
print(f"Unit 301 - Total rows: {len(rows)}\n")
print(f"{'category_name':<20} {'cost_type':<15} {'gl_description':<30} {'capx':>10} {'rehab':>10} {'standard':>10} {'turn_cost_by_unit':>18} {'line_item_total':>16}")
print("-" * 140)
for r in rows:
    unit, cat, ctype, gl, capx, rehab, std, tcbu, lit = r
    print(f"{str(cat):<20} {str(ctype):<15} {str(gl):<30} {float(capx or 0):>10,.0f} {float(rehab or 0):>10,.0f} {float(std or 0):>10,.0f} {float(tcbu or 0):>18,.0f} {float(lit or 0):>16,.0f}")

print("\n\n--- Checking if capx/rehab/standard are the SAME on every row for a unit ---")
cur.execute("""
    SELECT unit,
           COUNT(*) AS row_count,
           COUNT(DISTINCT capx_expense) AS distinct_capx,
           COUNT(DISTINCT rehab_expense) AS distinct_rehab,
           COUNT(DISTINCT standard_expense) AS distinct_std,
           MIN(capx_expense) AS min_capx, MAX(capx_expense) AS max_capx,
           MIN(standard_expense) AS min_std, MAX(standard_expense) AS max_std,
           MIN(turn_cost_by_unit) AS min_tcbu, MAX(turn_cost_by_unit) AS max_tcbu
    FROM web_ai.avg_turn_time_drill_through
    WHERE LOWER(property_name) LIKE '%%harbour island%%'
      AND unit IN ('301', '407', '1014', '600')
    GROUP BY unit
    ORDER BY unit
""")
print(f"\n{'Unit':<8} {'Rows':>6} {'Dist CapX':>10} {'Dist Rehab':>11} {'Dist Std':>10} {'Min CapX':>10} {'Max CapX':>10} {'Min Std':>10} {'Max Std':>10} {'Min TCBU':>10} {'Max TCBU':>10}")
for r in cur.fetchall():
    u, rc, dc, dr, ds, mnc, mxc, mns, mxs, mnt, mxt = r
    print(f"{u:<8} {rc:>6} {dc:>10} {dr:>11} {ds:>10} {float(mnc or 0):>10,.0f} {float(mxc or 0):>10,.0f} {float(mns or 0):>10,.0f} {float(mxs or 0):>10,.0f} {float(mnt or 0):>10,.0f} {float(mxt or 0):>10,.0f}")
