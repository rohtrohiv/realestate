import os, django
os.environ.setdefault('DJANGO_SETTINGS_MODULE', 'olympusproperty.settings')
django.setup()
from django.db import connection
cur = connection.cursor()

# Sample line items for a specific unit
cur.execute("""
    SELECT "OneSiteID-Property-Unit", cost_type, gl_description, sum_of_line_item_total, invoice_status
    FROM web_ai.avg_turn_time_drill_through
    WHERE move_in_date IS NULL
      AND "Previous Lease Move Out" <= CURRENT_DATE
      AND property_name = 'Sundance Creek'
      AND unit = '00112'
    ORDER BY cost_type, gl_description
""")
print("Line items for Sundance Creek unit 00112:")
for r in cur.fetchall():
    oid, ct, gl, amt, inv = r
    print(f"  {str(ct):<15} {str(gl):<40} ${float(amt or 0):>10,.2f}  [{inv}]")

# Also check a unit with more cost types
cur.execute("""
    SELECT "OneSiteID-Property-Unit", cost_type, gl_description, sum_of_line_item_total, invoice_status
    FROM web_ai.avg_turn_time_drill_through
    WHERE move_in_date IS NULL
      AND "Previous Lease Move Out" <= CURRENT_DATE
      AND property_name LIKE '%Harbour Island%'
    ORDER BY unit, cost_type, gl_description
    LIMIT 30
""")
print("\nLine items for Harbour Island (first 30):")
prev_unit = None
for r in cur.fetchall():
    oid, ct, gl, amt, inv = r
    unit = oid.split('-')[-1] if oid else '?'
    if unit != prev_unit:
        print(f"\n  --- Unit {unit} ---")
        prev_unit = unit
    print(f"  {str(ct):<15} {str(gl):<40} ${float(amt or 0):>10,.2f}  [{inv}]")
