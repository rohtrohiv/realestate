"""Per-property parsers for SharePoint renewal workbooks.

Phase 1 covers 4 properties via 3 parser classes:
  - OdysseyLakeParser  -> Odyssey Lake (monthly_files pattern, "Renewal Worksheet" sheet, header row 12)
  - AiyaParser         -> Aiya         (yearly file, one sheet per month-abbrev tab)
  - CedarCanyonParser  -> Cedar Park + Canyon Falls (yearly file, one sheet per month, combined property)

Each parser declares: which sheet(s) to read, which header row to use, and
which column letters map to which logical fields. The mgmt command iterates
PROPERTY_PARSER_REGISTRY, downloads each file, and lets the parser yield
RenewalWorkbookRow-compatible dicts.

To add a new property: write a new class extending BaseParser, register it,
done.
"""
from __future__ import annotations

import calendar
import datetime as dt
import hashlib
import logging
import re
from dataclasses import dataclass, field
from decimal import Decimal, InvalidOperation
from typing import Any, Iterator, Optional


logger = logging.getLogger(__name__)


MONTH_NAME_TO_NUM = {n.lower(): i for i, n in enumerate(calendar.month_name) if n}
MONTH_ABBR_TO_NUM = {n.lower(): i for i, n in enumerate(calendar.month_abbr) if n}
ALL_MONTH_TO_NUM = {**MONTH_NAME_TO_NUM, **MONTH_ABBR_TO_NUM}


# ── Value normalizers ─────────────────────────────────────────────────────

def _str_or_blank(v: Any) -> str:
    if v is None:
        return ''
    s = str(v).strip()
    if s.lower() in ('#n/a', 'n/a', 'none', 'null'):
        return ''
    return s


def _decimal_or_none(v: Any) -> Optional[Decimal]:
    if v is None:
        return None
    if isinstance(v, (int, float, Decimal)):
        try:
            d = Decimal(str(v))
            return d if d != Decimal('-1') else None  # Cedar Park's sentinel
        except (InvalidOperation, ValueError):
            return None
    s = str(v).strip().replace('$', '').replace(',', '').replace('%', '')
    if not s or s.lower() in ('#n/a', 'n/a', 'none', '-1'):
        return None
    try:
        return Decimal(s)
    except (InvalidOperation, ValueError):
        return None


def _int_or_none(v: Any) -> Optional[int]:
    if v is None:
        return None
    if isinstance(v, int) and not isinstance(v, bool):
        return v
    s = str(v).strip().replace(',', '')
    if not s or s.lower() in ('#n/a', 'n/a'):
        return None
    try:
        return int(float(s))
    except (ValueError, TypeError):
        return None


_DATE_FMTS = ('%Y-%m-%d', '%m/%d/%Y', '%m-%d-%Y', '%m/%d/%y', '%m.%d.%Y')


def _date_or_none(v: Any) -> Optional[dt.date]:
    if v is None:
        return None
    if isinstance(v, dt.datetime):
        return v.date()
    if isinstance(v, dt.date):
        return v
    s = str(v).strip()
    if not s or s.lower() in ('#n/a', 'n/a'):
        return None
    # Handle "4/22/2026; 4/23/2026" — take first
    if ';' in s or ',' in s:
        s = re.split(r'[;,]', s)[0].strip()
    for fmt in _DATE_FMTS:
        try:
            return dt.datetime.strptime(s, fmt).date()
        except ValueError:
            continue
    return None


def _contact_str(v: Any) -> str:
    """Render a contact value as a short string. Excel cell may be a date,
    a string, or a semicolon-separated multi-date. Output: MM/DD/YYYY when
    parseable as date, else verbatim string."""
    if v is None:
        return ''
    if isinstance(v, dt.datetime):
        return v.strftime('%m/%d/%Y')
    if isinstance(v, dt.date):
        return v.strftime('%m/%d/%Y')
    s = str(v).strip()
    if not s or s.lower() in ('#n/a', 'n/a'):
        return ''
    return s


# ── Row dataclass ─────────────────────────────────────────────────────────

@dataclass
class ParsedRow:
    """Output of a parser's row extraction. Maps 1:1 to web_ai.renewal_workbook_row."""
    property_name: str
    year: int
    month: int
    apt: str
    resident_name: str = ''
    floorplan: str = ''
    sqft: Optional[int] = None
    move_in_date: Optional[dt.date] = None
    lease_start_date: Optional[dt.date] = None
    lease_end_date: Optional[dt.date] = None
    override_offer: Optional[Decimal] = None
    override_pct: Optional[Decimal] = None
    contact_1: str = ''
    contact_2: str = ''
    contact_3: str = ''
    contact_4: str = ''
    actual_offer: Optional[Decimal] = None
    term_chosen: str = ''
    concession: str = ''
    notes: str = ''
    renewal_decision: str = ''
    agent_assigned: str = ''
    source_sheet: str = ''
    source_row: Optional[int] = None

    def row_hash(self) -> str:
        """Stable sha256 used as dedup key alongside source_file + source_sheet."""
        parts = [
            self.property_name, str(self.year), str(self.month), self.apt,
            self.resident_name, str(self.override_offer or ''),
            str(self.override_pct or ''),
            self.contact_1, self.contact_2, self.contact_3, self.contact_4,
            str(self.actual_offer or ''), self.term_chosen, self.concession,
            self.notes[:500], self.renewal_decision, self.agent_assigned,
        ]
        blob = '\x1f'.join(parts).encode('utf-8', errors='replace')
        return hashlib.sha256(blob).hexdigest()


# ── Base parser ───────────────────────────────────────────────────────────

class BaseParser:
    """Abstract per-property parser. Subclass + override methods."""

    # Property name(s) this parser handles. Subclass MUST set.
    properties: list[str] = []

    # Storage location for this property's workbooks:
    #   'sharepoint' (default) — discover/read via Microsoft Graph from the
    #                            property's /MyProperties/<slug> subsite
    #   'local'                — discover/read from a local filesystem path
    #                            (e.g. P drive). Subclass MUST set `local_root`.
    storage_type: str = 'sharepoint'
    local_root: Optional[str] = None

    # Per-property unit-filter callback (only used by combined-property parsers).
    @staticmethod
    def unit_belongs_to(unit: str, property_name: str) -> bool:
        return True

    def parse(self, wb, source_file: str) -> Iterator[ParsedRow]:
        """Yield ParsedRow per data row across all relevant sheets."""
        raise NotImplementedError

    def filename_matches(self, filename: str) -> bool:
        """Filter for the workbook(s) this parser cares about. Subclass override
        to reject junk files (e.g. ROS reports in Stone Gables's folder)."""
        return filename.lower().endswith('.xlsx') and not filename.startswith('~$')

    # ── helpers subclasses can use ────────────────────────────────────────

    @staticmethod
    def _cell(ws, row: int, col_letter: str) -> Any:
        """Read a cell value by Excel column letter (case-insensitive)."""
        from openpyxl.utils import column_index_from_string
        try:
            col = column_index_from_string(col_letter.upper())
        except Exception:
            return None
        return ws.cell(row=row, column=col).value

    @staticmethod
    def _iter_data_rows(ws, start_row: int, apt_col: str, max_empty: int = 5) -> Iterator[int]:
        """Yield row numbers starting at start_row, stopping after max_empty
        consecutive blank apt cells (handles ws.max_row=1048576 quirk)."""
        from openpyxl.utils import column_index_from_string
        try:
            apt_col_idx = column_index_from_string(apt_col.upper())
        except Exception:
            return
        empty_streak = 0
        # Cap the scan at ws.max_row OR a sane bound, whichever is smaller.
        upper = min(ws.max_row or 0, start_row + 2000)
        for r in range(start_row, upper + 1):
            val = ws.cell(row=r, column=apt_col_idx).value
            if val is None or (isinstance(val, str) and not val.strip()):
                empty_streak += 1
                if empty_streak >= max_empty:
                    return
                continue
            empty_streak = 0
            yield r


# ── OdysseyLakeParser ─────────────────────────────────────────────────────

class OdysseyLakeParser(BaseParser):
    """Odyssey Lake: monthly_files pattern. One .xlsx per month named
    'MM_Odyssey Lake <Month> <Year> Renewals.xlsx'. Inside, the data sheet
    is 'Renewal Worksheet' with headers at row 12. Sample column map
    documented from the live workbook (see workflow synthesis)."""

    properties = ['Odyssey Lake']
    main_sheet = 'Renewal Worksheet'
    header_row = 12
    apt_col = 'B'
    col_map = {
        'apt':              'B',
        'floorplan':        'C',
        'sqft':             'D',
        'resident_name':    'E',
        'move_in_date':     'H',
        'lease_start_date': 'I',
        'lease_end_date':   'J',
        'override_offer':   'AT',
        'override_pct':     'AU',
        'contact_1':        'AV',
        'contact_2':        'AW',
        'contact_3':        'AX',
        'contact_4':        'AY',
        'actual_offer':     'AZ',
        'term_chosen':      'BA',
        'concession':       'BB',
        'notes':            'BC',
        'renewal_decision': 'BD',
        'agent_assigned':   'BE',
    }
    # MM_Odyssey Lake June 2026 Renewals.xlsx
    _filename_re = re.compile(
        r'^(?P<mm>\d{1,2})_.*?(?P<month_name>\w+)\s+(?P<year>20\d\d)\s+Renewals\.xlsx$',
        re.IGNORECASE,
    )

    def filename_matches(self, filename: str) -> bool:
        if not super().filename_matches(filename):
            return False
        return bool(self._filename_re.match(filename))

    def _resolve_year_month(self, source_file: str) -> Optional[tuple[int, int]]:
        name = source_file.rsplit('/', 1)[-1].rsplit('\\', 1)[-1]
        m = self._filename_re.match(name)
        if not m:
            return None
        try:
            year = int(m.group('year'))
            mm = int(m.group('mm'))
            if 1 <= mm <= 12:
                return year, mm
            # Fall back to month name if MM_ prefix is funky
            month = ALL_MONTH_TO_NUM.get((m.group('month_name') or '').lower())
            return (year, month) if month else None
        except (ValueError, TypeError):
            return None

    def parse(self, wb, source_file: str) -> Iterator[ParsedRow]:
        # Subclass-friendly: take property_name from `properties[0]` so a
        # subclass (like TheEnclaveParser) can reuse this parse() body just
        # by setting `properties = ['The Enclave']`.
        prop_name = self.properties[0] if self.properties else ''
        ym = self._resolve_year_month(source_file)
        if not ym:
            logger.warning('[%s] Cannot parse year/month from %s', prop_name, source_file)
            return
        year, month = ym
        if self.main_sheet not in wb.sheetnames:
            logger.warning('[%s] Sheet %r missing in %s', prop_name, self.main_sheet, source_file)
            return
        ws = wb[self.main_sheet]
        for r in self._iter_data_rows(ws, self.header_row + 1, self.apt_col, max_empty=8):
            apt = _str_or_blank(self._cell(ws, r, self.col_map['apt']))
            if not apt:
                continue
            yield ParsedRow(
                property_name=prop_name,
                year=year, month=month, apt=apt,
                resident_name=_str_or_blank(self._cell(ws, r, self.col_map['resident_name'])),
                floorplan=_str_or_blank(self._cell(ws, r, self.col_map['floorplan'])),
                sqft=_int_or_none(self._cell(ws, r, self.col_map['sqft'])),
                move_in_date=_date_or_none(self._cell(ws, r, self.col_map['move_in_date'])),
                lease_start_date=_date_or_none(self._cell(ws, r, self.col_map['lease_start_date'])),
                lease_end_date=_date_or_none(self._cell(ws, r, self.col_map['lease_end_date'])),
                override_offer=_decimal_or_none(self._cell(ws, r, self.col_map['override_offer'])),
                override_pct=_decimal_or_none(self._cell(ws, r, self.col_map['override_pct'])),
                contact_1=_contact_str(self._cell(ws, r, self.col_map['contact_1'])),
                contact_2=_contact_str(self._cell(ws, r, self.col_map['contact_2'])),
                contact_3=_contact_str(self._cell(ws, r, self.col_map['contact_3'])),
                contact_4=_contact_str(self._cell(ws, r, self.col_map['contact_4'])),
                actual_offer=_decimal_or_none(self._cell(ws, r, self.col_map['actual_offer'])),
                term_chosen=_str_or_blank(self._cell(ws, r, self.col_map['term_chosen'])),
                concession=_str_or_blank(self._cell(ws, r, self.col_map['concession'])),
                notes=_str_or_blank(self._cell(ws, r, self.col_map['notes'])),
                renewal_decision=_str_or_blank(self._cell(ws, r, self.col_map['renewal_decision'])),
                agent_assigned=_str_or_blank(self._cell(ws, r, self.col_map['agent_assigned'])),
                source_sheet=self.main_sheet,
                source_row=r,
            )


# ── AiyaParser ────────────────────────────────────────────────────────────

class AiyaParser(BaseParser):
    """Aiya: one yearly file 'Renewal Spreadsheet <YYYY>.xlsx'. Inside, one
    sheet per month with abbreviated names ('Jan', 'Feb', ..., 'Dec').
    Header at row 2. Only 4 columns: Unit, Name, Decision, Notes."""

    properties = ['Aiya']
    header_row = 2
    apt_col = 'A'
    col_map = {
        'apt':              'A',
        'resident_name':    'B',
        'renewal_decision': 'C',
        'notes':            'D',
    }
    _filename_re = re.compile(r'^Renewal\s+Spreadsheet\s+(?P<year>20\d\d)\.xlsx$', re.IGNORECASE)

    def filename_matches(self, filename: str) -> bool:
        if not super().filename_matches(filename):
            return False
        return bool(self._filename_re.match(filename))

    def _resolve_year(self, source_file: str) -> Optional[int]:
        name = source_file.rsplit('/', 1)[-1].rsplit('\\', 1)[-1]
        m = self._filename_re.match(name)
        if not m:
            return None
        try:
            return int(m.group('year'))
        except (ValueError, TypeError):
            return None

    def parse(self, wb, source_file: str) -> Iterator[ParsedRow]:
        year = self._resolve_year(source_file)
        if year is None:
            logger.warning('[Aiya] Cannot parse year from %s', source_file)
            return
        for sheet_name in wb.sheetnames:
            month = ALL_MONTH_TO_NUM.get(sheet_name.strip().lower())
            if not month:
                continue
            ws = wb[sheet_name]
            for r in self._iter_data_rows(ws, self.header_row + 1, self.apt_col):
                apt = _str_or_blank(self._cell(ws, r, self.col_map['apt']))
                if not apt:
                    continue
                yield ParsedRow(
                    property_name='Aiya',
                    year=year, month=month, apt=apt,
                    resident_name=_str_or_blank(self._cell(ws, r, self.col_map['resident_name'])),
                    notes=_str_or_blank(self._cell(ws, r, self.col_map['notes'])),
                    renewal_decision=_str_or_blank(self._cell(ws, r, self.col_map['renewal_decision'])),
                    source_sheet=sheet_name,
                    source_row=r,
                )


# ── CedarCanyonParser ─────────────────────────────────────────────────────

class CedarCanyonParser(BaseParser):
    """Combined-property workbook for Cedar Park + Canyon Falls. Yearly
    file with one sheet per month (full names 'January'..'December'). Year
    is taken from filename prefix '2026_...'. Each row's property is
    derived from a regex on the Unit column: '...CP...' -> Cedar Park,
    '...CF...' -> Canyon Falls. Header at row 5."""

    properties = ['Cedar Park', 'Canyon Falls']
    header_row = 5
    apt_col = 'C'
    col_map = {
        'apt':              'C',
        'resident_name':    'D',
        'floorplan':        'E',
        'sqft':             'F',
        'override_offer':   'N',   # "STANDARD OFFER"
        'override_pct':     'P',   # "STANDARD % INCREASE"
        'actual_offer':     'V',   # "Rate Accepted"
        'renewal_decision': 'Y',
        'term_chosen':      'Z',
        'contact_1':        'AA',  # "Date Letter Sent"
        'notes':            'AB',
    }
    _filename_re = re.compile(
        r'^(?P<year>20\d\d)_.*?(cedar|canyon).*?\.xlsx$', re.IGNORECASE,
    )
    _unit_property_re = re.compile(r'(?i)(CP|CF)')

    def filename_matches(self, filename: str) -> bool:
        if not super().filename_matches(filename):
            return False
        return bool(self._filename_re.match(filename))

    @staticmethod
    def unit_belongs_to(unit: str, property_name: str) -> bool:
        if not unit:
            return False
        m = CedarCanyonParser._unit_property_re.search(unit)
        if not m:
            return False
        tag = m.group(1).upper()
        if tag == 'CP':
            return property_name == 'Cedar Park'
        if tag == 'CF':
            return property_name == 'Canyon Falls'
        return False

    def _resolve_year(self, source_file: str) -> Optional[int]:
        name = source_file.rsplit('/', 1)[-1].rsplit('\\', 1)[-1]
        m = self._filename_re.match(name)
        if not m:
            return None
        try:
            return int(m.group('year'))
        except (ValueError, TypeError):
            return None

    def parse(self, wb, source_file: str) -> Iterator[ParsedRow]:
        year = self._resolve_year(source_file)
        if year is None:
            logger.warning('[CedarCanyon] Cannot parse year from %s', source_file)
            return
        for sheet_name in wb.sheetnames:
            month = MONTH_NAME_TO_NUM.get(sheet_name.strip().lower())
            if not month:
                continue
            ws = wb[sheet_name]
            for r in self._iter_data_rows(ws, self.header_row + 1, self.apt_col):
                apt = _str_or_blank(self._cell(ws, r, self.col_map['apt']))
                if not apt:
                    continue
                m = self._unit_property_re.search(apt)
                if not m:
                    continue  # not tagged — skip
                tag = m.group(1).upper()
                property_name = {'CP': 'Cedar Park', 'CF': 'Canyon Falls'}.get(tag)
                if not property_name:
                    continue
                yield ParsedRow(
                    property_name=property_name,
                    year=year, month=month, apt=apt,
                    resident_name=_str_or_blank(self._cell(ws, r, self.col_map['resident_name'])),
                    floorplan=_str_or_blank(self._cell(ws, r, self.col_map['floorplan'])),
                    sqft=_int_or_none(self._cell(ws, r, self.col_map['sqft'])),
                    override_offer=_decimal_or_none(self._cell(ws, r, self.col_map['override_offer'])),
                    override_pct=_decimal_or_none(self._cell(ws, r, self.col_map['override_pct'])),
                    contact_1=_contact_str(self._cell(ws, r, self.col_map['contact_1'])),
                    actual_offer=_decimal_or_none(self._cell(ws, r, self.col_map['actual_offer'])),
                    term_chosen=_str_or_blank(self._cell(ws, r, self.col_map['term_chosen'])),
                    notes=_str_or_blank(self._cell(ws, r, self.col_map['notes'])),
                    renewal_decision=_str_or_blank(self._cell(ws, r, self.col_map['renewal_decision'])),
                    source_sheet=sheet_name,
                    source_row=r,
                )


# ── TheEnclaveParser ──────────────────────────────────────────────────────

class TheEnclaveParser(OdysseyLakeParser):
    """The Enclave's monthly workbooks live on the P drive (not SharePoint)
    at `P:\\The Enclave\\Reports\\Renewals\\<year>\\` and follow the SAME
    filename + sheet layout as Odyssey Lake (`MM_The Enclave <Month> YYYY
    Renewals.xlsx`, "Renewal Worksheet" sheet, header row 12). So the
    parsing logic is identical — only storage location + property name
    differ. Inheriting OdysseyLakeParser keeps the col_map + parse() body
    DRY; we only override the property identity and storage attrs."""

    properties = ['The Enclave']
    storage_type = 'local'
    local_root = r'P:\The Enclave\Reports\Renewals'


# ── Registry ──────────────────────────────────────────────────────────────

PROPERTY_PARSER_REGISTRY: dict[str, type[BaseParser]] = {
    'Odyssey Lake':  OdysseyLakeParser,
    'The Enclave':   TheEnclaveParser,
    'Aiya':          AiyaParser,
    'Cedar Park':    CedarCanyonParser,
    'Canyon Falls':  CedarCanyonParser,
}


def get_parser(property_name: str) -> Optional[BaseParser]:
    cls = PROPERTY_PARSER_REGISTRY.get(property_name)
    return cls() if cls else None
