import os, django
os.environ.setdefault('DJANGO_SETTINGS_MODULE', 'olympusproperty.settings')
django.setup()
from django.db import connection
cur = connection.cursor()

cur.execute("""
    SELECT property_name, unit, "Previous Lease Move Out", move_in_date, vacant_days,
           COALESCE(capx_expense,0) + COALESCE(rehab_expense,0) + COALESCE(standard_expense,0) AS turn_cost
    FROM web_ai.avg_turn_time_drill_through
    WHERE move_in_date IS NULL
      AND "Previous Lease Move Out" > CURRENT_DATE
    LIMIT 20
""")
rows = cur.fetchall()
print(f"Sample units with future move-out and no move-in ({len(rows)} shown):")
for r in rows:
    prop, unit, mo, mi, vd, tc = r
    print(f"  {prop} | Unit {unit} | MoveOut={mo} | MoveIn={mi} | VacDays={vd} | TurnCost=${float(tc):,.0f}")

cur.execute("""SELECT COUNT(DISTINCT "OneSiteID-Property-Unit") FROM web_ai.avg_turn_time_drill_through WHERE move_in_date IS NULL AND "Previous Lease Move Out" > CURRENT_DATE""")
print(f"\nTotal such units: {cur.fetchone()[0]}")

# Check all columns
cur.execute("""SELECT * FROM web_ai.avg_turn_time_drill_through LIMIT 0""")
print(f"\nAll columns: {[c[0] for c in cur.description]}")
