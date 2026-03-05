import os, django
os.environ.setdefault('DJANGO_SETTINGS_MODULE', 'olympusproperty.settings')
django.setup()
from django.db import connection

def run_query(label, sql):
    print(f"\n{'='*80}")
    print(f"  {label}")
    print(f"{'='*80}")
    try:
        with connection.cursor() as cursor:
            cursor.execute(sql)
            if cursor.description:
                cols = [col[0] for col in cursor.description]
                rows = cursor.fetchall()
                if not rows:
                    print("  (no rows returned)")
                    # Still print columns if available
                    if cols:
                        print(f"  Columns: {cols}")
                    return
                # For column-only query
                if label.startswith("1."):
                    print(f"  Total columns: {len(cols)}")
                    for i, c in enumerate(cols, 1):
                        print(f"    {i:3d}. {c}")
                    return
                # Print column headers
                print(f"  Columns: {cols}")
                print(f"  Row count: {len(rows)}")
                print("-" * 80)
                for i, row in enumerate(rows):
                    print(f"  Row {i+1}:")
                    for col, val in zip(cols, row):
                        print(f"    {col}: {val}")
                    print()
            else:
                print("  (no result set)")
    except Exception as e:
        print(f"  ERROR: {e}")

# 1. All column names
run_query(
    "1. All columns in web_ai.avg_turn_time_drill_through",
    "SELECT * FROM web_ai.avg_turn_time_drill_through WHERE 1=0"
)

# 2a. Distinct invoice_status values
run_query(
    "2a. Distinct invoice_status values",
    "SELECT DISTINCT invoice_status FROM web_ai.avg_turn_time_drill_through"
)

# 2b. Distinct process_status values
run_query(
    "2b. Distinct process_status values",
    "SELECT DISTINCT process_status FROM web_ai.avg_turn_time_drill_through"
)

# 3. Count currently vacant units (move_in_date IS NULL)
run_query(
    "3. Count of currently vacant units (move_in_date IS NULL)",
    """SELECT COUNT(DISTINCT "OneSiteID-Property-Unit") as vacant_unit_count
       FROM web_ai.avg_turn_time_drill_through
       WHERE move_in_date IS NULL"""
)

# 4. Sample 5 rows of currently vacant units with key fields
run_query(
    "4. Sample 5 vacant unit rows (move_in_date IS NULL)",
    """SELECT property_name, unit, vacant_days,
            capx_expense, rehab_expense, standard_expense,
            invoice_status, process_status,
            "Previous Lease Move Out", "Make Ready Date", move_in_date,
            category_name, cost_type, sum_of_line_item_total, turn_cost_by_unit
       FROM web_ai.avg_turn_time_drill_through
       WHERE move_in_date IS NULL
       ORDER BY vacant_days DESC NULLS LAST
       LIMIT 5"""
)

# 5. Count pre-leased units (future move_in_date)
run_query(
    "5. Count of pre-leased units (move_in_date > CURRENT_DATE)",
    """SELECT COUNT(DISTINCT "OneSiteID-Property-Unit") as preleased_count
       FROM web_ai.avg_turn_time_drill_through
       WHERE move_in_date > CURRENT_DATE"""
)

# 5b. Sample pre-leased units
run_query(
    "5b. Sample 5 pre-leased units (move_in_date > CURRENT_DATE)",
    """SELECT property_name, unit, vacant_days, move_in_date,
            invoice_status, process_status,
            turn_cost_by_unit
       FROM web_ai.avg_turn_time_drill_through
       WHERE move_in_date > CURRENT_DATE
       ORDER BY move_in_date ASC
       LIMIT 5"""
)

# 6. invoice_status distribution for vacant units
run_query(
    "6. invoice_status distribution (move_in_date IS NULL)",
    """SELECT invoice_status, COUNT(*) as cnt
       FROM web_ai.avg_turn_time_drill_through
       WHERE move_in_date IS NULL
       GROUP BY invoice_status
       ORDER BY cnt DESC"""
)

# 7. process_status distribution for vacant units
run_query(
    "7. process_status distribution (move_in_date IS NULL)",
    """SELECT process_status, COUNT(*) as cnt
       FROM web_ai.avg_turn_time_drill_through
       WHERE move_in_date IS NULL
       GROUP BY process_status
       ORDER BY cnt DESC"""
)

# BONUS: total rows in the view and date range
run_query(
    "BONUS A. Total row count and date ranges",
    """SELECT COUNT(*) as total_rows,
            MIN("Previous Lease Move Out") as earliest_moveout,
            MAX("Previous Lease Move Out") as latest_moveout,
            MIN(move_in_date) as earliest_movein,
            MAX(move_in_date) as latest_movein
       FROM web_ai.avg_turn_time_drill_through"""
)

# BONUS: distinct cost_type values
run_query(
    "BONUS B. Distinct cost_type values",
    "SELECT DISTINCT cost_type FROM web_ai.avg_turn_time_drill_through"
)

# BONUS: distinct category_name values
run_query(
    "BONUS C. Distinct category_name values",
    "SELECT DISTINCT category_name FROM web_ai.avg_turn_time_drill_through ORDER BY category_name"
)

# BONUS: For vacant units, show expense breakdown totals
run_query(
    "BONUS D. Expense totals for vacant units (move_in_date IS NULL)",
    """SELECT
        COUNT(DISTINCT "OneSiteID-Property-Unit") as distinct_units,
        SUM(sum_of_line_item_total) as total_line_items,
        SUM(capx_expense) as total_capx,
        SUM(rehab_expense) as total_rehab,
        SUM(standard_expense) as total_standard,
        AVG(vacant_days) as avg_vacant_days,
        MAX(vacant_days) as max_vacant_days
       FROM web_ai.avg_turn_time_drill_through
       WHERE move_in_date IS NULL"""
)

print("\n\nDone.")
