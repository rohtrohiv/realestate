import os, django
os.environ.setdefault('DJANGO_SETTINGS_MODULE', 'olympusproperty.settings')
django.setup()
from django.db import connection
cur = connection.cursor()

# First check actual column names
cur.execute("""SELECT * FROM web_ai.avg_turn_time_drill_through LIMIT 0""")
cols = [c[0] for c in cur.description]
print("Columns:", cols)

# Find line items shared across multiple units - using gl_description + amount + property + invoice_date
cur.execute("""
    SELECT gl_description, sum_of_line_item_total, property_name, invoice_date,
           COUNT(DISTINCT "OneSiteID-Property-Unit") AS unit_count,
           ARRAY_AGG(DISTINCT unit ORDER BY unit) AS units
    FROM web_ai.avg_turn_time_drill_through
    WHERE move_in_date IS NULL
      AND "Previous Lease Move Out" <= CURRENT_DATE
      AND sum_of_line_item_total IS NOT NULL AND sum_of_line_item_total != 0
    GROUP BY gl_description, sum_of_line_item_total, property_name, invoice_date
    HAVING COUNT(DISTINCT "OneSiteID-Property-Unit") > 1
    ORDER BY COUNT(DISTINCT "OneSiteID-Property-Unit") DESC
    LIMIT 15
""")
print("\nLine items appearing on multiple units (same gl + amount + property + invoice_date):")
print(f"{'GL Description':<40} {'Amount':>12} {'#Units':>6} {'Property':<30} {'Units'}")
print("-" * 130)
for r in cur.fetchall():
    gl, amt, prop, inv_date, cnt, units = r
    unit_list = ', '.join(str(u) for u in (units or [])[:6])
    if len(units or []) > 6:
        unit_list += f'... +{len(units)-6} more'
    print(f"{str(gl):<40} ${float(amt or 0):>11,.2f} {cnt:>6} {str(prop):<30} {unit_list}")

# Now check: for a specific unit, do its line items appear on other units too?
print("\n\nChecking Harbour Island unit 1109 line items against other units:")
cur.execute("""
    WITH target_items AS (
        SELECT gl_description, sum_of_line_item_total, invoice_date, cost_type
        FROM web_ai.avg_turn_time_drill_through
        WHERE "OneSiteID-Property-Unit" LIKE '%%Harbour Island%%1109'
          AND move_in_date IS NULL
          AND sum_of_line_item_total IS NOT NULL AND sum_of_line_item_total != 0
    )
    SELECT t.gl_description, t.sum_of_line_item_total, t.cost_type,
           COUNT(DISTINCT a."OneSiteID-Property-Unit") as total_units_with_item
    FROM target_items t
    JOIN web_ai.avg_turn_time_drill_through a
      ON a.gl_description = t.gl_description
      AND a.sum_of_line_item_total = t.sum_of_line_item_total
      AND a.invoice_date = t.invoice_date
      AND a.property_name LIKE '%%Harbour Island%%'
      AND a.move_in_date IS NULL
    GROUP BY t.gl_description, t.sum_of_line_item_total, t.cost_type
    ORDER BY t.cost_type, t.gl_description
""")
print(f"{'Cost Type':<12} {'GL Description':<40} {'Amount':>12} {'Shared w/ # units':>18}")
for r in cur.fetchall():
    gl, amt, ct, cnt = r
    print(f"{str(ct):<12} {str(gl):<40} ${float(amt or 0):>11,.2f} {cnt:>18}")
