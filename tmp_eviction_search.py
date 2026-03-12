import django, os
os.environ.setdefault('DJANGO_SETTINGS_MODULE', 'olympusproperty.settings')
django.setup()

from django.db import connection

with connection.cursor() as cursor:
    # Find ALL eviction columns across accessible tables
    cursor.execute("""
        SELECT n.nspname AS schema, c.relname AS tbl, a.attname AS col,
               CASE c.relkind WHEN 'r' THEN 'table' WHEN 'v' THEN 'view' WHEN 'm' THEN 'mat_view' END AS kind
        FROM pg_attribute a
        JOIN pg_class c ON c.oid = a.attrelid
        JOIN pg_namespace n ON n.oid = c.relnamespace
        WHERE a.attnum > 0 AND NOT a.attisdropped
          AND n.nspname NOT IN ('pg_catalog','information_schema')
          AND a.attname ILIKE '%evict%'
        ORDER BY n.nspname, c.relname, a.attname
    """)
    rows = cursor.fetchall()
    print(f"{'schema':<12} {'table':<55} {'column':<35} {'kind'}")
    print('-'*115)
    for row in rows:
        print(f"{str(row[0]):<12} {str(row[1]):<55} {str(row[2]):<35} {str(row[3] or '')}")

    # Now try to sample values from each accessible mat view / table with eviction column
    print("\n\n=== Sampling eviction column values ===")
    accessible = []
    for schema, tbl, col, kind in rows:
        try:
            cursor.execute(f'SELECT "{col}", COUNT(*) FROM "{schema}"."{tbl}" GROUP BY "{col}" ORDER BY COUNT(*) DESC LIMIT 5')
            results = cursor.fetchall()
            accessible.append((schema, tbl, col, kind))
            print(f"\n{schema}.{tbl}.{col} ({kind}):")
            for r in results:
                print(f"  {repr(r[0]):<30} {r[1]:,}")
        except Exception as e:
            print(f"\n{schema}.{tbl}.{col} -> NO ACCESS: {e}")
