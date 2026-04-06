"""
Management command: compare_unit_sources

Compares properties + unit counts between:
  A) web_ai.total_unit_occupancy_drill_through  (Portfolio Overview source)
  B) OlympusLeaseTrendAnalysis.total_units      (Financial Reporting source)

Run:
  python manage.py compare_unit_sources
"""
from django.core.management.base import BaseCommand
from django.db import connection
from dashboard.models import OlympusLeaseTrendAnalysis
from django.db.models import Sum, Max


class Command(BaseCommand):
    help = 'Compare property/unit counts between the two total-units data sources'

    def handle(self, *args, **options):
        # ── Source A: drill-through view (Overview page) ──────────────────
        with connection.cursor() as cur:
            cur.execute("""
                SELECT property_name, COUNT(*) AS units
                FROM web_ai.total_unit_occupancy_drill_through
                WHERE property_name IS NOT NULL AND TRIM(property_name::text) <> ''
                GROUP BY property_name
                ORDER BY property_name
            """)
            drill_rows = cur.fetchall()

        drill_map = {r[0]: r[1] for r in drill_rows}

        # ── Source B: OlympusLeaseTrendAnalysis snapshot (Financial page) ──
        latest_sd = (
            OlympusLeaseTrendAnalysis.objects
            .exclude(investor__iexact='LivCor')
            .aggregate(latest=Max('snapshotdate'))['latest']
        )
        snap_rows = (
            OlympusLeaseTrendAnalysis.objects
            .exclude(investor__iexact='LivCor')
            .filter(snapshotdate=latest_sd)
            .values_list('property_name', 'total_units')
            .order_by('property_name')
        )
        snap_map = {r[0]: r[1] for r in snap_rows}

        # ── Totals ──────────────────────────────────────────────────────────
        drill_total = sum(drill_map.values())
        snap_total = sum(v or 0 for v in snap_map.values())

        self.stdout.write(f'\n{"="*70}')
        self.stdout.write(f'  Drill-through (Overview):    {len(drill_map):>4} properties  {drill_total:>6,} units')
        self.stdout.write(f'  Snapshot      (Financial):   {len(snap_map):>4} properties  {snap_total:>6,} units')
        self.stdout.write(f'{"="*70}\n')

        # ── In snapshot but NOT in drill-through ────────────────────────────
        only_snap = sorted(set(snap_map) - set(drill_map))
        if only_snap:
            self.stdout.write(self.style.WARNING(
                f'Properties in snapshot ONLY (not in drill-through) — {len(only_snap)}:'
            ))
            for name in only_snap:
                self.stdout.write(f'  + {name:<50}  {snap_map[name] or 0:>5} units')
        else:
            self.stdout.write(self.style.SUCCESS('No properties in snapshot only.'))

        # ── In drill-through but NOT in snapshot ────────────────────────────
        only_drill = sorted(set(drill_map) - set(snap_map))
        if only_drill:
            self.stdout.write(self.style.WARNING(
                f'\nProperties in drill-through ONLY (not in snapshot) — {len(only_drill)}:'
            ))
            for name in only_drill:
                self.stdout.write(f'  - {name:<50}  {drill_map[name]:>5} units')
        else:
            self.stdout.write(self.style.SUCCESS('\nNo properties in drill-through only.'))

        # ── Unit count mismatches (in both, but different counts) ───────────
        both = sorted(set(drill_map) & set(snap_map))
        mismatches = [(n, snap_map[n] or 0, drill_map[n]) for n in both if (snap_map[n] or 0) != drill_map[n]]
        if mismatches:
            self.stdout.write(self.style.WARNING(
                f'\nUnit count mismatches (in both sources, different counts) — {len(mismatches)}:'
            ))
            self.stdout.write(f'  {"Property":<50}  {"Snapshot":>8}  {"Drill-thru":>10}  {"Diff":>6}')
            self.stdout.write(f'  {"-"*50}  {"-"*8}  {"-"*10}  {"-"*6}')
            for name, snap_u, drill_u in mismatches:
                diff = snap_u - drill_u
                self.stdout.write(f'  {name:<50}  {snap_u:>8,}  {drill_u:>10,}  {diff:>+6,}')
        else:
            self.stdout.write(self.style.SUCCESS('\nNo unit count mismatches for shared properties.'))

        self.stdout.write('')
