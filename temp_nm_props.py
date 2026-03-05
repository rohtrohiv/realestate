import os, django
os.environ.setdefault('DJANGO_SETTINGS_MODULE', 'olympusproperty.settings')
django.setup()
from dashboard.models import OlympusLeaseTrendAnalysis

props = (OlympusLeaseTrendAnalysis.objects
    .filter(snapshotdate='2026-02-25', percentage_occupacy__gt=0)
    .values_list('property_name', 'property_number', 'total_units', 'market_rent', 'effective_rent')
    .distinct()
    .order_by('property_name'))

print('All properties:')
for p in props:
    mkt = float(p[3] or 0)
    eff = float(p[4] or 0)
    print(f'  [{p[1]}] {p[0]} | {p[2]} units | mkt=${mkt:,.0f} | eff=${eff:,.0f}')
print(f'\nTotal: {len(props)}')
