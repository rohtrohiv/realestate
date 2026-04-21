"""One-shot: rebuild web_ai.exposure_drill_through_v2 from sql/exposure_drill_through_v2.sql."""
import time
from django.db import connection

with open('sql/exposure_drill_through_v2.sql', 'r', encoding='utf-8') as f:
    sql = f.read()

# Workaround: DROP VIEW errors if the object is actually a MATERIALIZED VIEW.
# Reorder so MV drop happens first; the VIEW drop becomes a no-op after that.
sql = sql.replace(
    'DROP VIEW IF EXISTS web_ai.exposure_drill_through_v2;\nDROP MATERIALIZED VIEW IF EXISTS web_ai.exposure_drill_through_v2;',
    'DROP MATERIALIZED VIEW IF EXISTS web_ai.exposure_drill_through_v2;\nDROP VIEW IF EXISTS web_ai.exposure_drill_through_v2;',
)

print(f'SQL length: {len(sql)} chars')
print('Executing rebuild...')
t0 = time.time()
with connection.cursor() as cur:
    cur.execute(sql)
print(f'Rebuild finished in {time.time() - t0:.1f}s')

print()
print('Smoke test:')
with connection.cursor() as cur:
    cur.execute(
        "SELECT DISTINCT property_code, property_code_with_community_name "
        "FROM web_ai.exposure_drill_through_v2 "
        "WHERE property_code IN (113, 402, 140, 143, 139, 345, 348, 369, 120) "
        "ORDER BY property_code"
    )
    print(f'{"property_code":<15}  display')
    print('-' * 60)
    for code, display in cur.fetchall():
        print(f'{code:<15}  {display}')

with connection.cursor() as cur:
    cur.execute('SELECT COUNT(*) FROM web_ai.exposure_drill_through_v2')
    print(f'\nRow count: {cur.fetchone()[0]:,}')
