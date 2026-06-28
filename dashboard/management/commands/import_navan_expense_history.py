r"""
Import historical Navan reimbursement transactions into web_ai.expense_gl_pattern
as an anonymized merchant/category -> GL coding reference.

This is the one-time MIGRATION corpus that seeds Olly's GL suggestions for the
in-house Spend Smart portal (Olympus leaves Navan on 2026-07-01). It is NOT a
recurring live feed. After cutover, the same table is grown by folding approved
Spend Smart expenses back in (source='spend_smart').

Privacy: rows are AGGREGATED and PII-free. We persist only the match key
(merchant name or merchant-category slug), the GL it was coded to, a frequency,
a derived confidence, and one short genericized sample description. No cardholder
name/email, amount, date, trip name, or receipt URL is ever written.

Usage:
    python manage.py import_navan_expense_history "C:/path/Navan Payroll Reimb 05.29.2026.xlsx"
    python manage.py import_navan_expense_history "<file>" --source navan_2026_03
    python manage.py import_navan_expense_history "<file>" --sheet transactions_2026_05_26_14_15_0
    python manage.py import_navan_expense_history "<file>" --dry-run
    python manage.py import_navan_expense_history "<file>" --replace   # clear this source first
"""

import re
from collections import defaultdict

from django.core.management.base import BaseCommand, CommandError
from django.db import transaction

from dashboard.models import ExpenseGLPattern

# Navan column headers we read (header-driven; order-independent).
COL_MERCHANT = 'MERCHANT_NAME'
COL_MCC = 'MERCHANT_CATEGORY'
COL_GL_CODE = 'GL_CODE_NUMBER'
COL_GL_NAME = 'GL_CODE_NAME'
COL_POLICY_CAT = 'POLICY_CATEGORY'
COL_DESC = 'TRANSACTION_DESCRIPTION'

# Mileage / Per diem arrive as pseudo-merchants. They have dedicated UI flows in
# Spend Smart, so we don't want them polluting merchant-name suggestions — but
# their canonical GL defaults are still worth recording as known patterns.
PSEUDO_MERCHANTS = {'mileage', 'per diem', 'perdiem'}

_EMAIL_RE = re.compile(r'\S+@\S+')
_WS_RE = re.compile(r'\s+')


def _norm_merchant(name):
    """Normalize a merchant string into a stable lookup key.

    Lowercase, strip, collapse whitespace, drop trailing store/terminal numbers
    and punctuation noise so 'Chick-fil-A #123' and 'Chick-fil-a' collapse.
    """
    if not name:
        return ''
    s = str(name).strip().lower()
    s = _EMAIL_RE.sub('', s)
    s = re.sub(r'#\s*\d+', '', s)          # store numbers: "#1234"
    s = re.sub(r'[^a-z0-9&\s\'-]', ' ', s)  # keep letters/digits/&/'/-
    s = _WS_RE.sub(' ', s).strip()
    return s


def _clean_desc(desc):
    """Genericize a sample description: strip emails, collapse whitespace, cap."""
    if not desc:
        return ''
    s = _EMAIL_RE.sub('', str(desc)).strip()
    s = _WS_RE.sub(' ', s)
    return s[:255]


class Command(BaseCommand):
    help = 'Import anonymized Navan merchant/category -> GL coding patterns.'

    def add_arguments(self, parser):
        parser.add_argument('path', help='A Navan .xlsx file OR a folder of "Navan Payroll Reimb *.xlsx"')
        parser.add_argument('--source', default='navan_historical',
                            help="Source tag stored on each row (default: navan_historical)")
        parser.add_argument('--sheet', default=None,
                            help="Worksheet name (default: first sheet starting with 'transactions')")
        parser.add_argument('--dry-run', action='store_true',
                            help='Parse and aggregate only; write nothing.')
        parser.add_argument('--replace', action='store_true',
                            help='Delete existing rows for this --source before importing.')

    def handle(self, *args, **opts):
        import glob
        import os
        try:
            import openpyxl
        except ImportError:
            raise CommandError('openpyxl is required (pip install openpyxl).')
        self._openpyxl = openpyxl

        path = opts['path']
        source = opts['source']

        # Resolve to a list of workbook files (single file or whole folder).
        if os.path.isdir(path):
            files = sorted(glob.glob(os.path.join(path, 'Navan Payroll Reimb *.xlsx')))
            if not files:
                files = sorted(glob.glob(os.path.join(path, '*.xlsx')))
            if not files:
                raise CommandError(f'No .xlsx files found in folder {path}')
        else:
            files = [path]
        self.stdout.write(f"Importing {len(files)} workbook(s) into source='{source}'.")

        # Aggregate ACROSS all files into one set of patterns, then write once.
        agg = defaultdict(lambda: {'freq': 0, 'gl_name': '', 'category': '', 'descs': []})
        key_totals = defaultdict(int)   # (match_type, key) -> total freq across all gls
        n_rows = 0
        n_skipped_no_gl = 0

        for f in files:
            r, s = self._parse_file(f, opts['sheet'], agg, key_totals)
            n_rows += r
            n_skipped_no_gl += s

        # Build final rows with derived confidence.
        records = []
        for (match_type, key, gl_code), d in agg.items():
            total = key_totals[(match_type, key)] or 1
            confidence = round(d['freq'] / total, 4)
            # representative sample = shortest non-empty description (least noisy)
            sample = ''
            descs = [x for x in d['descs'] if x]
            if descs:
                sample = min(descs, key=len)
            records.append({
                'match_type': match_type,
                'match_key': key,
                'gl_code': gl_code,
                'gl_name': str(d['gl_name']).strip()[:255],
                'category': str(d['category']).strip()[:100],
                'sample_description': sample,
                'frequency': d['freq'],
                'confidence': confidence,
                'source': source,
            })

        merch = [r for r in records if r['match_type'] == 'merchant']
        mccs = [r for r in records if r['match_type'] == 'mcc']
        self.stdout.write(
            f"Parsed {n_rows} coded rows ({n_skipped_no_gl} skipped, no GL). "
            f"Aggregated {len(merch)} merchant patterns "
            f"({len(set(r['match_key'] for r in merch))} unique merchants), "
            f"{len(mccs)} category patterns, "
            f"{len(set(r['gl_code'] for r in records))} distinct GL codes."
        )

        # PII guard: nothing we keep should look like an email.
        leaks = [r for r in records if '@' in r['sample_description']]
        if leaks:
            self.stdout.write(self.style.WARNING(
                f"{len(leaks)} sample descriptions still contained '@' — scrubbed."))
            for r in leaks:
                r['sample_description'] = _EMAIL_RE.sub('', r['sample_description']).strip()

        # Preview top patterns
        self.stdout.write("\nTop merchant -> GL patterns:")
        for r in sorted(merch, key=lambda x: -x['frequency'])[:15]:
            self.stdout.write(
                f"  {r['frequency']:3}x  {r['match_key'][:26]:26} -> {r['gl_code']:10} "
                f"{r['gl_name'][:26]:26} (conf {r['confidence']:.2f})")

        if opts['dry_run']:
            self.stdout.write(self.style.SUCCESS('\nDRY RUN - no rows written.'))
            return

        with transaction.atomic():
            if opts['replace']:
                deleted, _ = ExpenseGLPattern.objects.filter(source=source).delete()
                self.stdout.write(f"Cleared {deleted} existing rows for source='{source}'.")
            created = updated = 0
            for r in records:
                obj, was_created = ExpenseGLPattern.objects.update_or_create(
                    match_type=r['match_type'], match_key=r['match_key'],
                    gl_code=r['gl_code'], source=r['source'],
                    defaults={
                        'gl_name': r['gl_name'],
                        'category': r['category'],
                        'sample_description': r['sample_description'],
                        'frequency': r['frequency'],
                        'confidence': r['confidence'],
                        'is_active': True,
                    },
                )
                created += was_created
                updated += (not was_created)

        self.stdout.write(self.style.SUCCESS(
            f"Done. {created} created, {updated} updated for source='{source}'."))

    def _parse_file(self, path, sheet_opt, agg, key_totals):
        """Parse one Navan workbook into the shared agg/key_totals.

        Returns (n_coded_rows, n_skipped_no_gl)."""
        try:
            wb = self._openpyxl.load_workbook(path, read_only=True, data_only=True)
        except Exception as e:
            raise CommandError(f'Could not open {path}: {e}')

        # Pick the data sheet by its COLUMNS, not its name (sheet names vary
        # across exports: 'transactions_…', 'export (15)', 'cleaned data', …).
        # Prefer the raw export that carries MERCHANT_CATEGORY (needed for MCC
        # patterns); fall back to any sheet with merchant + GL.
        def header_of(ws):
            for r in ws.iter_rows(min_row=1, max_row=1, values_only=True):
                return [c for c in r]
            return []

        ws = header = None
        if sheet_opt:
            if sheet_opt not in wb.sheetnames:
                wb.close()
                raise CommandError(f"{path}: sheet '{sheet_opt}' not found.")
            ws = wb[sheet_opt]
            header = header_of(ws)
        else:
            best_score = -1
            for cand in wb.worksheets:
                hdr = header_of(cand)
                cols = set(hdr)
                if COL_MERCHANT in cols and COL_GL_CODE in cols:
                    score = 2 if COL_MCC in cols else 1
                    if score > best_score:
                        best_score, ws, header = score, cand, hdr
        if ws is None or not header:
            wb.close()
            raise CommandError(
                f"{path}: no sheet with '{COL_MERCHANT}' + '{COL_GL_CODE}' "
                f"(have {wb.sheetnames}). Pass --sheet.")
        idx = {h: i for i, h in enumerate(header) if h is not None}
        rows = ws.iter_rows(min_row=2, values_only=True)

        def cell(row, name):
            i = idx.get(name)
            if i is None or i >= len(row):
                return None
            return row[i]

        n_rows = 0
        n_skipped = 0
        for row in rows:
            gl_code = cell(row, COL_GL_CODE)
            if gl_code is None or str(gl_code).strip() == '':
                n_skipped += 1
                continue
            gl_code = str(gl_code).strip()
            if gl_code.endswith('.0'):   # floats like 5645.0
                gl_code = gl_code[:-2]
            n_rows += 1
            gl_name = (cell(row, COL_GL_NAME) or '')
            category = (cell(row, COL_POLICY_CAT) or '')
            desc = _clean_desc(cell(row, COL_DESC))

            merchant_norm = _norm_merchant(cell(row, COL_MERCHANT))
            mcc = _norm_merchant(cell(row, COL_MCC))

            if merchant_norm and merchant_norm not in PSEUDO_MERCHANTS:
                self._bump(agg, key_totals, 'merchant', merchant_norm, gl_code, gl_name, category, desc)
            if mcc:
                self._bump(agg, key_totals, 'mcc', mcc, gl_code, gl_name, category, desc)

        wb.close()
        self.stdout.write(f"  {path.split(chr(92))[-1].split('/')[-1]}: {n_rows} coded rows.")
        return n_rows, n_skipped

    @staticmethod
    def _bump(agg, key_totals, match_type, key, gl_code, gl_name, category, desc):
        d = agg[(match_type, key, gl_code)]
        d['freq'] += 1
        if gl_name and not d['gl_name']:
            d['gl_name'] = gl_name
        if category and not d['category']:
            d['category'] = category
        if desc:
            d['descs'].append(desc)
        key_totals[(match_type, key)] += 1
