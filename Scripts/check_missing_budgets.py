"""One-off: list active properties without 2026 BudgetLineItem rows."""
from django.db import connection
from dashboard.models import BudgetLineItem

budget_codes = set(
    BudgetLineItem.objects.filter(year=2026)
    .values_list('property_code', flat=True).distinct()
)
print(f"Properties with 2026 budget rows: {len(budget_codes)}")

with connection.cursor() as cur:
    cur.execute("""
        SELECT property_code::text, community_name, equity_partner, type
        FROM web_ai.vw_property_source_of_truth
        WHERE is_current_flag = 'Y'
          AND (type IS NULL OR type <> 'Development')
          AND (equity_partner IS NULL OR LOWER(equity_partner) NOT IN ('livcor','bx'))
        ORDER BY property_code
    """)
    active = []
    for r in cur.fetchall():
        if r[0] is None:
            continue
        try:
            code = str(int(float(r[0])))
        except (ValueError, TypeError):
            continue
        active.append((code, r[1] or '', r[2] or '', r[3] or ''))

print(f"Active SOT properties (is_current_flag=Y, not Dev, not LivCor/BX): {len(active)}")

try:
    from dashboard.views import _get_disposed_property_codes
    disposed = _get_disposed_property_codes()
except Exception as e:
    print(f"disposed lookup failed: {e}")
    disposed = set()
print(f"Disposed property codes excluded: {len(disposed)}")

missing = [(c, n, inv, t) for (c, n, inv, t) in active if c not in budget_codes and c not in disposed]
print()
print(f"Active properties MISSING 2026 budget: {len(missing)}")
for c, n, inv, t in missing:
    print(f"  {c:>6}  {n:<40} investor={inv:<18} type={t}")

active_codes = {c for (c, _, _, _) in active}
extra = sorted(c for c in budget_codes if c not in active_codes and c not in disposed)
print()
print(f"2026 budget codes NOT in active SOT (and not disposed): {len(extra)}")

# Look up names for the extras
if extra:
    with connection.cursor() as cur:
        cur.execute(
            "SELECT property_code::text, community_name, equity_partner, type, is_current_flag "
            "FROM web_ai.vw_property_source_of_truth "
            "WHERE property_code::text = ANY(%s)",
            [extra],
        )
        rows = cur.fetchall()
    name_by_code = {}
    for r in rows:
        if r[0] is None:
            continue
        try:
            code = str(int(float(r[0])))
        except (ValueError, TypeError):
            continue
        name_by_code[code] = (r[1] or '', r[2] or '', r[3] or '', r[4] or '')
    for c in extra:
        n, inv, t, flag = name_by_code.get(c, ('(not in SOT)', '', '', ''))
        print(f"  {c:>6}  {n:<40} investor={inv:<18} type={t:<12} is_current={flag}")
