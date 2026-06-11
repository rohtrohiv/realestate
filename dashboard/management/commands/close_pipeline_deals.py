"""
Auto-close acquisition pipeline deals once the property lands in the source of
truth (i.e. the acquisition actually closed).

A deal on the Acquisition Pipeline Board lives in web_ai.acquisition_pipeline.
When the deal closes, the property shows up in vw_property_source_of_truth with
a real acquisition_date and is_current_flag = 'Y'.  This command matches active
pipeline deals to those SOT rows and flips their stage to 'closed', recording
the actual acquisition_date in the note.

Matching is by unit_count + purchase_price, NOT by name.  Olympus rebrands
properties at close (e.g. the pipeline deal "Creekside Park The Residences"
becomes SOT "Olympus at the Woodlands"), so the marketing name on the pipeline
card does not match the SOT community_name.  Unit count + price is the reliable
join key: units must match exactly and price must agree within PRICE_TOLERANCE.

This should be scheduled (e.g. daily via Windows Task Scheduler) — see
import_portfolio_excel / send_portfolio_digest for the existing scheduled-job
pattern.

Usage:
    python manage.py close_pipeline_deals
    python manage.py close_pipeline_deals --dry-run
"""

from datetime import date

from django.core.management.base import BaseCommand
from django.db import connection

# Price agreement required between the pipeline list price and the SOT purchase
# price.  List price is usually the final price, but allow a small drift for
# closing adjustments / rounding.
PRICE_TOLERANCE = 0.01  # 1%


class Command(BaseCommand):
    help = 'Mark pipeline deals as closed once their property appears in the source of truth.'

    def add_arguments(self, parser):
        parser.add_argument(
            '--dry-run',
            action='store_true',
            help='Report what would be closed without writing to the database.',
        )

    def handle(self, *args, **options):
        dry_run = options['dry_run']
        today = date.today()

        with connection.cursor() as cur:
            # Active (not-yet-closed) pipeline deals with the data needed to match.
            cur.execute("""
                SELECT id, name, units, price, COALESCE(note, '')
                FROM web_ai.acquisition_pipeline
                WHERE COALESCE(stage, '') != 'closed'
                  AND units IS NOT NULL AND units > 0
                  AND price IS NOT NULL AND price > 0
            """)
            deals = cur.fetchall()

            # Closed/owned properties from the source of truth.
            cur.execute("""
                SELECT community_name, unit_count, purchase_price, acquisition_date
                FROM vw_property_source_of_truth
                WHERE is_current_flag = 'Y'
                  AND acquisition_date IS NOT NULL
                  AND acquisition_date <= %s
                  AND unit_count IS NOT NULL
                  AND purchase_price IS NOT NULL
            """, [today])
            sot_rows = cur.fetchall()

            closed = []
            for deal_id, name, units, price, note in deals:
                match = self._find_match(units, price, sot_rows)
                if not match:
                    continue
                sot_name, _u, _p, acq_date = match
                closed.append((deal_id, name, sot_name, acq_date))

                if dry_run:
                    continue

                close_note = 'Closed %s' % acq_date.isoformat()
                # Don't append the close note twice if re-run before stage flips.
                new_note = note if close_note in note else (
                    (note + ' | ' + close_note).strip(' |') if note else close_note
                )
                cur.execute("""
                    UPDATE web_ai.acquisition_pipeline
                    SET stage = 'closed', note = %s, updated_at = NOW()
                    WHERE id = %s
                """, [new_note, deal_id])

        # ── Report ──
        verb = 'Would close' if dry_run else 'Closed'
        if not closed:
            self.stdout.write('No pipeline deals to close.')
            return
        for _id, name, sot_name, acq_date in closed:
            self.stdout.write('%s: %s -> SOT "%s" (acquired %s)' % (
                verb, name, sot_name, acq_date.isoformat()))
        self.stdout.write(self.style.SUCCESS(
            '%s %d pipeline deal(s).' % (verb, len(closed))))

    @staticmethod
    def _find_match(units, price, sot_rows):
        """Return the SOT row matching this deal by units (exact) + price (within
        tolerance), or None.  Picks the closest price if several qualify."""
        price = float(price)
        candidates = []
        for row in sot_rows:
            _name, sot_units, sot_price, _acq = row
            if sot_units != units:
                continue
            sot_price = float(sot_price)
            if sot_price <= 0:
                continue
            if abs(sot_price - price) / price <= PRICE_TOLERANCE:
                candidates.append((abs(sot_price - price), row))
        if not candidates:
            return None
        candidates.sort(key=lambda c: c[0])
        return candidates[0][1]
