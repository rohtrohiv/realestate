"""Standalone (no-Django) daily loader: SharePoint renewal workbooks ->
web_ai.renewal_workbook_row.

Phase 1 covers 4 properties via 3 parser classes:
  - Odyssey Lake          (OdysseyLakeParser)
  - Aiya                  (AiyaParser)
  - Cedar Park + Canyon Falls (CedarCanyonParser)

Runs on CCPOLYRM01 via Z:\\app\\scheduler\\scheduler.py (daily 07:30).
Mirrors dashboard/renewal_workbook_parsers.py + dashboard/graph_api.py +
dashboard/management/commands/sync_renewal_workbooks.py in the
olympus-django-app repo. **If you change parsing behavior or schema here,
mirror it there too** (and vice versa).

Requirements on the host: python 3.8+, openpyxl, psycopg2 (already present
for other ETLs). No Django, no repo deployment required.

Usage:
    python import_renewal_workbooks.py
    python import_renewal_workbooks.py --property "Aiya"
    python import_renewal_workbooks.py --dry-run
    python import_renewal_workbooks.py --backfill-months 24
"""
from __future__ import annotations

import argparse
import calendar
import datetime as dt
import hashlib
import io
import json
import logging
import re
import sys
import time
import traceback
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import dataclass
from decimal import Decimal, InvalidOperation
from typing import Any, Iterator, Optional

import openpyxl
# psycopg2 on the report server (matches every other ETL on Z:\), psycopg v3
# on dev laptops (Django default). Basic API is identical for what we use
# (connect/cursor/execute/executemany/commit/rollback/close).
try:
    import psycopg2  # type: ignore
except ImportError:
    import psycopg as psycopg2  # type: ignore


# ── Config ───────────────────────────────────────────────────────────────

DB_CONFIG = {
    "host": "10.200.155.5",
    "port": 5432,
    "dbname": "Olympus_Property",
    "user": "olympus_ai",
    "password": "X7#mK9@pL2$nQ4!wR8^vJ3",
    "options": "-c search_path=web_ai",
}

# Azure AD app credentials (for Microsoft Graph). Same values as olympus-django
# .env — confirm with IT before rotating in only one place.
AZURE_TENANT_ID = "9418f22e-cf78-403a-b72b-b0ac3aabbcf4"
AZURE_CLIENT_ID = "6110a902-3c50-41e9-afee-5eff5d29d11c"
AZURE_CLIENT_SECRET = "RCT8Q~rt1W.cBwTomVaugVzcZyln~jUratiw3aaQ"

SHAREPOINT_SITE_HOST = "olympusproperty.sharepoint.com"
SHAREPOINT_LIBRARY = "Reports"
SHAREPOINT_SITE_PATH_TEMPLATE = "/MyProperties/{slug}"

GRAPH_BASE = "https://graph.microsoft.com/v1.0"


def log(msg: str) -> None:
    print(f"[{dt.datetime.now().strftime('%Y-%m-%d %H:%M:%S')}] {msg}", flush=True)


# ── Graph API: auth + helpers ─────────────────────────────────────────────

_token_cache: dict = {"token": None, "expires_at": 0}


def get_access_token() -> str:
    """Return a Graph bearer token, refreshing within 5 min of expiry."""
    now = time.time()
    if _token_cache["token"] and now < _token_cache["expires_at"] - 300:
        return _token_cache["token"]

    data = urllib.parse.urlencode({
        "grant_type": "client_credentials",
        "client_id": AZURE_CLIENT_ID,
        "client_secret": AZURE_CLIENT_SECRET,
        "scope": "https://graph.microsoft.com/.default",
    }).encode()

    req = urllib.request.Request(
        f"https://login.microsoftonline.com/{AZURE_TENANT_ID}/oauth2/v2.0/token",
        data=data, method="POST",
    )
    with urllib.request.urlopen(req, timeout=15) as resp:
        payload = json.loads(resp.read())

    _token_cache["token"] = payload["access_token"]
    _token_cache["expires_at"] = now + payload.get("expires_in", 3600)
    return _token_cache["token"]


def _graph(path: str, params: Optional[dict] = None) -> dict:
    url = path if path.startswith("http") else f"{GRAPH_BASE}{path}"
    if params:
        url += ("&" if "?" in url else "?") + urllib.parse.urlencode(params)
    token = get_access_token()
    req = urllib.request.Request(url, headers={
        "Authorization": f"Bearer {token}",
        "Accept": "application/json",
        "ConsistencyLevel": "eventual",
    })
    with urllib.request.urlopen(req, timeout=20) as resp:
        return json.loads(resp.read())


_drive_id_cache: dict = {}


def resolve_drive_id(site_path: str) -> str:
    """Resolve a SharePoint site path to its 'Reports' library driveId."""
    key = site_path
    now = time.time()
    cached = _drive_id_cache.get(key)
    if cached and cached["expires_at"] > now:
        return cached["drive_id"]
    try:
        site = _graph(f"/sites/{SHAREPOINT_SITE_HOST}:{site_path}", {"$select": "id"})
        site_id = site.get("id", "")
        if not site_id:
            return ""
        drives = _graph(f"/sites/{site_id}/drives", {"$select": "id,name", "$top": 50})
        drive_id = ""
        for d in drives.get("value", []):
            if d.get("name", "").lower() == SHAREPOINT_LIBRARY.lower():
                drive_id = d.get("id", "")
                break
        if not drive_id and drives.get("value"):
            drive_id = drives["value"][0].get("id", "")
        if drive_id:
            _drive_id_cache[key] = {"drive_id": drive_id, "expires_at": now + 1800}
        return drive_id
    except Exception as e:
        log(f"resolve_drive_id error for {site_path}: {e}")
        return ""


def list_library(drive_id: str, folder_path: str = "") -> list[dict]:
    try:
        if folder_path:
            path = f"/drives/{drive_id}/root:/{urllib.parse.quote(folder_path)}:/children"
        else:
            path = f"/drives/{drive_id}/root/children"
        result = _graph(path, {
            "$top": 100,
            "$select": "id,name,size,folder,webUrl,lastModifiedDateTime",
        })
        return result.get("value", [])
    except Exception:
        return []


def list_drive_folder_recursive(drive_id: str, root_path: str = "",
                                 max_depth: int = 4, max_items: int = 300) -> list[dict]:
    if not drive_id:
        return []
    results: list[dict] = []

    def _walk(folder_path: str, depth: int) -> None:
        if depth > max_depth or len(results) >= max_items:
            return
        for item in list_library(drive_id, folder_path):
            if len(results) >= max_items:
                return
            child = (folder_path + "/" + item["name"]) if folder_path else item["name"]
            if "folder" in item:
                _walk(child, depth + 1)
            else:
                results.append({
                    "name": item.get("name", ""),
                    "path": child,
                    "id": item.get("id", ""),
                    "size": item.get("size", 0),
                    "lastModified": item.get("lastModifiedDateTime", ""),
                })

    _walk(root_path, 0)
    return results


def download_drive_item(drive_id: str, item_id: str) -> bytes:
    token = get_access_token()
    url = f"{GRAPH_BASE}/drives/{drive_id}/items/{urllib.parse.quote(item_id)}/content"
    req = urllib.request.Request(url, headers={"Authorization": f"Bearer {token}"})
    with urllib.request.urlopen(req, timeout=60) as resp:
        return resp.read()


# ── SharePoint subsite resolution per property ───────────────────────────
# Mirrors dashboard/views.py:_resolve_renewal_slug + settings overrides so the
# importer reads from the SAME /MyProperties/<slug>/Reports/Renewals/ location
# the "Create New" feature writes to. Resolution order: verified override map →
# exact normalized-name match against the live subsite list → legacy strip rule.

# Verified shorthand slugs (kept in sync with RENEWAL_WORKBOOK_SLUG_OVERRIDES
# in olympus-django settings). Each was confirmed against the subsite's files.
_SLUG_OVERRIDES: dict = {
    "1818 Church": "1818",
    "Canopy at Citrus Park": "citruspark",
    "Capital Crest at Godley Station": "capitalcrest",
    "Mirador": "MiradorRiverCity",
    "Nova North Valley": "novanorth",
    "Olympus at Arroyo Verde": "arroyo",
    "Olympus Chandler at the Park": "chandleratthepark",
    "Olympus de Santa Fe": "olympussantafe",
    "Olympus Encantada - San Pedro": "olympusencantada",
    "Olympus Encantada - Santa Monica": "olympusencantada",
    "Primrose at Santa Rosa Beach": "primrose",
    "Stovall": "StovallRiverCity",
    "Tacara at Westover Hills": "Tacara",
    "The Guild North Hollywood": "northhollywood",
    "The Legends at White Oak": "legendsatwhiteoak",
    "The Lock at Flatirons": "flatirons",
    "The Tessera": "encoretessera",
    "Olympus Alameda - Phase l": "zolympusalameda",
    "Olympus Alameda - Phase ll": "zolympusalameda",
    "Tradewinds Apartments": "tradewindsmid",
    "Oceanside Lantana": "townlantana",
}

_RENEWAL_CONNECTIVES = {"the", "at", "on", "of", "a", "an", "and", "in"}
_RENEWAL_SLUG_STOPWORDS = _RENEWAL_CONNECTIVES | {
    "olympus", "apartments", "apartment", "homes", "luxury", "phase",
    "station", "residences",
}


def _sanitize_segment(s: str) -> str:
    clean = re.sub(r'[\\/:*?"<>|#%]', "", (s or "").strip())
    return re.sub(r"\s+", " ", clean).strip()


def _slug_norm(s: str) -> str:
    return re.sub(r"[^a-z0-9]", "", (s or "").lower())


def _name_variants(property_name: str) -> set:
    toks = [t for t in re.split(r"[^a-z0-9]+", (property_name or "").lower()) if t]
    full = "".join(toks)
    connective = "".join(t for t in toks if t not in _RENEWAL_CONNECTIVES)
    stripped = "".join(t for t in toks if t not in _RENEWAL_SLUG_STOPWORDS)
    return {v for v in (full, connective, stripped) if v}


_subsite_cache: dict = {}


def list_property_subsites(parent_path: str = "/MyProperties") -> list:
    """All subsites under <host><parent_path> as [{'slug','webUrl'}], paginated,
    cached 30 min. Used to resolve a property name to its real subsite slug."""
    key = f"{SHAREPOINT_SITE_HOST}|{parent_path}"
    now = time.time()
    cached = _subsite_cache.get(key)
    if cached and cached["expires_at"] > now:
        return cached["subsites"]
    marker = parent_path.rstrip("/") + "/"
    subs: list = []

    def _fetch() -> list:
        out: list = []
        parent = _graph(f"/sites/{SHAREPOINT_SITE_HOST}:{parent_path}", {"$select": "id"})
        pid = parent.get("id")
        if not pid:
            return out
        path = f"/sites/{pid}/sites"
        params = {"$select": "id,name,webUrl", "$top": 200}
        guard = 0
        while path and guard < 25:
            guard += 1
            resp = _graph(path, params)
            for s in resp.get("value", []):
                url = s.get("webUrl", "") or ""
                slug = url.rsplit(marker, 1)[-1] if marker in url else ""
                if slug:
                    out.append({"slug": slug, "webUrl": url})
            nxt = resp.get("@odata.nextLink")
            if not nxt:
                break
            after = urllib.parse.urlparse(nxt)
            path = after.path.split("/v1.0", 1)[-1]
            params = dict(urllib.parse.parse_qsl(after.query))
        return out

    for attempt in (1, 2):  # retry once — cold-start timeouts are common
        try:
            subs = _fetch()
            if subs:
                _subsite_cache[key] = {"subsites": subs, "expires_at": now + 1800}
            return subs
        except Exception as e:
            log(f"list_property_subsites attempt {attempt} error: {e}")
    return []


def resolve_slug(property_name: str) -> str:
    """Resolve a property name to its subsite slug: override → exact
    normalized-name match vs live subsite list → legacy strip rule."""
    name = (property_name or "").strip()
    if name in _SLUG_OVERRIDES:
        return _SLUG_OVERRIDES[name]
    try:
        want = _name_variants(name)
        for sub in list_property_subsites():
            if _slug_norm(sub.get("slug", "")) in want:
                return sub["slug"]
    except Exception as e:
        log(f"resolve_slug live-match failed for {name!r}: {e}")
    return _sanitize_segment(name).replace(" ", "") or "Unknown"


def site_path_for(property_name: str) -> str:
    return SHAREPOINT_SITE_PATH_TEMPLATE.format(slug=resolve_slug(property_name))


# ── Value normalizers ─────────────────────────────────────────────────────

MONTH_NAME_TO_NUM = {n.lower(): i for i, n in enumerate(calendar.month_name) if n}
MONTH_ABBR_TO_NUM = {n.lower(): i for i, n in enumerate(calendar.month_abbr) if n}
ALL_MONTH_TO_NUM = {**MONTH_NAME_TO_NUM, **MONTH_ABBR_TO_NUM}


def _str_or_blank(v: Any) -> str:
    if v is None:
        return ""
    s = str(v).strip()
    if s.lower() in ("#n/a", "n/a", "none", "null"):
        return ""
    return s


def _decimal_or_none(v: Any) -> Optional[Decimal]:
    if v is None:
        return None
    if isinstance(v, (int, float, Decimal)):
        try:
            d = Decimal(str(v))
            return d if d != Decimal("-1") else None
        except (InvalidOperation, ValueError):
            return None
    s = str(v).strip().replace("$", "").replace(",", "").replace("%", "")
    if not s or s.lower() in ("#n/a", "n/a", "none", "-1"):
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
    s = str(v).strip().replace(",", "")
    if not s or s.lower() in ("#n/a", "n/a"):
        return None
    try:
        return int(float(s))
    except (ValueError, TypeError):
        return None


_DATE_FMTS = ("%Y-%m-%d", "%m/%d/%Y", "%m-%d-%Y", "%m/%d/%y", "%m.%d.%Y")


def _date_or_none(v: Any) -> Optional[dt.date]:
    if v is None:
        return None
    if isinstance(v, dt.datetime):
        return v.date()
    if isinstance(v, dt.date):
        return v
    s = str(v).strip()
    if not s or s.lower() in ("#n/a", "n/a"):
        return None
    if ";" in s or "," in s:
        s = re.split(r"[;,]", s)[0].strip()
    for fmt in _DATE_FMTS:
        try:
            return dt.datetime.strptime(s, fmt).date()
        except ValueError:
            continue
    return None


def _contact_str(v: Any) -> str:
    if v is None:
        return ""
    if isinstance(v, dt.datetime):
        return v.strftime("%m/%d/%Y")
    if isinstance(v, dt.date):
        return v.strftime("%m/%d/%Y")
    s = str(v).strip()
    if not s or s.lower() in ("#n/a", "n/a"):
        return ""
    return s


# ── ParsedRow dataclass ───────────────────────────────────────────────────

@dataclass
class ParsedRow:
    property_name: str
    year: int
    month: int
    apt: str
    resident_name: str = ""
    floorplan: str = ""
    sqft: Optional[int] = None
    move_in_date: Optional[dt.date] = None
    lease_start_date: Optional[dt.date] = None
    lease_end_date: Optional[dt.date] = None
    override_offer: Optional[Decimal] = None
    override_pct: Optional[Decimal] = None
    contact_1: str = ""
    contact_2: str = ""
    contact_3: str = ""
    contact_4: str = ""
    actual_offer: Optional[Decimal] = None
    term_chosen: str = ""
    concession: str = ""
    notes: str = ""
    renewal_decision: str = ""
    agent_assigned: str = ""
    source_sheet: str = ""
    source_row: Optional[int] = None

    def row_hash(self) -> str:
        parts = [
            self.property_name, str(self.year), str(self.month), self.apt,
            self.resident_name, str(self.override_offer or ""),
            str(self.override_pct or ""),
            self.contact_1, self.contact_2, self.contact_3, self.contact_4,
            str(self.actual_offer or ""), self.term_chosen, self.concession,
            self.notes[:500], self.renewal_decision, self.agent_assigned,
        ]
        blob = "\x1f".join(parts).encode("utf-8", errors="replace")
        return hashlib.sha256(blob).hexdigest()


# ── Base parser ───────────────────────────────────────────────────────────

class BaseParser:
    properties: list = []
    # 'sharepoint' (default) or 'local' (filesystem path in `local_root`)
    storage_type: str = 'sharepoint'
    local_root: Optional[str] = None

    @staticmethod
    def unit_belongs_to(unit: str, property_name: str) -> bool:
        return True

    def parse(self, wb, source_file: str):
        raise NotImplementedError

    def filename_matches(self, filename: str) -> bool:
        return filename.lower().endswith(".xlsx") and not filename.startswith("~$")

    @staticmethod
    def _cell(ws, row: int, col_letter: str):
        from openpyxl.utils import column_index_from_string
        try:
            col = column_index_from_string(col_letter.upper())
        except Exception:
            return None
        return ws.cell(row=row, column=col).value

    @staticmethod
    def _iter_data_rows(ws, start_row: int, apt_col: str, max_empty: int = 5):
        from openpyxl.utils import column_index_from_string
        try:
            apt_col_idx = column_index_from_string(apt_col.upper())
        except Exception:
            return
        empty_streak = 0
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
    properties = ["Odyssey Lake"]
    main_sheet = "Renewal Worksheet"
    header_row = 12
    apt_col = "B"
    col_map = {
        "apt":              "B",
        "floorplan":        "C",
        "sqft":             "D",
        "resident_name":    "E",
        "move_in_date":     "H",
        "lease_start_date": "I",
        "lease_end_date":   "J",
        "override_offer":   "AT",
        "override_pct":     "AU",
        "contact_1":        "AV",
        "contact_2":        "AW",
        "contact_3":        "AX",
        "contact_4":        "AY",
        "actual_offer":     "AZ",
        "term_chosen":      "BA",
        "concession":       "BB",
        "notes":            "BC",
        "renewal_decision": "BD",
        "agent_assigned":   "BE",
    }
    _filename_re = re.compile(
        r"^(?P<mm>\d{1,2})_.*?(?P<month_name>\w+)\s+(?P<year>20\d\d)\s+Renewals\.xlsx$",
        re.IGNORECASE,
    )

    def filename_matches(self, filename: str) -> bool:
        if not super().filename_matches(filename):
            return False
        return bool(self._filename_re.match(filename))

    def _resolve_year_month(self, source_file: str):
        name = source_file.rsplit("/", 1)[-1].rsplit("\\", 1)[-1]
        m = self._filename_re.match(name)
        if not m:
            return None
        try:
            year = int(m.group("year"))
            mm = int(m.group("mm"))
            if 1 <= mm <= 12:
                return year, mm
            month = ALL_MONTH_TO_NUM.get((m.group("month_name") or "").lower())
            return (year, month) if month else None
        except (ValueError, TypeError):
            return None

    def parse(self, wb, source_file: str):
        prop_name = self.properties[0] if self.properties else ""
        ym = self._resolve_year_month(source_file)
        if not ym:
            log(f"[{prop_name}] cannot parse year/month from {source_file}")
            return
        year, month = ym
        if self.main_sheet not in wb.sheetnames:
            log(f"[{prop_name}] sheet {self.main_sheet!r} missing in {source_file}")
            return
        ws = wb[self.main_sheet]
        for r in self._iter_data_rows(ws, self.header_row + 1, self.apt_col, max_empty=8):
            apt = _str_or_blank(self._cell(ws, r, self.col_map["apt"]))
            if not apt:
                continue
            yield ParsedRow(
                property_name=prop_name,
                year=year, month=month, apt=apt,
                resident_name=_str_or_blank(self._cell(ws, r, self.col_map["resident_name"])),
                floorplan=_str_or_blank(self._cell(ws, r, self.col_map["floorplan"])),
                sqft=_int_or_none(self._cell(ws, r, self.col_map["sqft"])),
                move_in_date=_date_or_none(self._cell(ws, r, self.col_map["move_in_date"])),
                lease_start_date=_date_or_none(self._cell(ws, r, self.col_map["lease_start_date"])),
                lease_end_date=_date_or_none(self._cell(ws, r, self.col_map["lease_end_date"])),
                override_offer=_decimal_or_none(self._cell(ws, r, self.col_map["override_offer"])),
                override_pct=_decimal_or_none(self._cell(ws, r, self.col_map["override_pct"])),
                contact_1=_contact_str(self._cell(ws, r, self.col_map["contact_1"])),
                contact_2=_contact_str(self._cell(ws, r, self.col_map["contact_2"])),
                contact_3=_contact_str(self._cell(ws, r, self.col_map["contact_3"])),
                contact_4=_contact_str(self._cell(ws, r, self.col_map["contact_4"])),
                actual_offer=_decimal_or_none(self._cell(ws, r, self.col_map["actual_offer"])),
                term_chosen=_str_or_blank(self._cell(ws, r, self.col_map["term_chosen"])),
                concession=_str_or_blank(self._cell(ws, r, self.col_map["concession"])),
                notes=_str_or_blank(self._cell(ws, r, self.col_map["notes"])),
                renewal_decision=_str_or_blank(self._cell(ws, r, self.col_map["renewal_decision"])),
                agent_assigned=_str_or_blank(self._cell(ws, r, self.col_map["agent_assigned"])),
                source_sheet=self.main_sheet,
                source_row=r,
            )


# ── AiyaParser ────────────────────────────────────────────────────────────

class AiyaParser(BaseParser):
    properties = ["Aiya"]
    header_row = 2
    apt_col = "A"
    col_map = {
        "apt":              "A",
        "resident_name":    "B",
        "renewal_decision": "C",
        "notes":            "D",
    }
    _filename_re = re.compile(r"^Renewal\s+Spreadsheet\s+(?P<year>20\d\d)\.xlsx$", re.IGNORECASE)

    def filename_matches(self, filename: str) -> bool:
        if not super().filename_matches(filename):
            return False
        return bool(self._filename_re.match(filename))

    def _resolve_year(self, source_file: str):
        name = source_file.rsplit("/", 1)[-1].rsplit("\\", 1)[-1]
        m = self._filename_re.match(name)
        if not m:
            return None
        try:
            return int(m.group("year"))
        except (ValueError, TypeError):
            return None

    def parse(self, wb, source_file: str):
        year = self._resolve_year(source_file)
        if year is None:
            log(f"[Aiya] cannot parse year from {source_file}")
            return
        for sheet_name in wb.sheetnames:
            month = ALL_MONTH_TO_NUM.get(sheet_name.strip().lower())
            if not month:
                continue
            ws = wb[sheet_name]
            for r in self._iter_data_rows(ws, self.header_row + 1, self.apt_col):
                apt = _str_or_blank(self._cell(ws, r, self.col_map["apt"]))
                if not apt:
                    continue
                yield ParsedRow(
                    property_name="Aiya",
                    year=year, month=month, apt=apt,
                    resident_name=_str_or_blank(self._cell(ws, r, self.col_map["resident_name"])),
                    notes=_str_or_blank(self._cell(ws, r, self.col_map["notes"])),
                    renewal_decision=_str_or_blank(self._cell(ws, r, self.col_map["renewal_decision"])),
                    source_sheet=sheet_name,
                    source_row=r,
                )


# ── CedarCanyonParser ─────────────────────────────────────────────────────

class CedarCanyonParser(BaseParser):
    properties = ["Cedar Park", "Canyon Falls"]
    header_row = 5
    apt_col = "C"
    col_map = {
        "apt":              "C",
        "resident_name":    "D",
        "floorplan":        "E",
        "sqft":             "F",
        "override_offer":   "N",
        "override_pct":     "P",
        "actual_offer":     "V",
        "renewal_decision": "Y",
        "term_chosen":      "Z",
        "contact_1":        "AA",
        "notes":            "AB",
    }
    _filename_re = re.compile(
        r"^(?P<year>20\d\d)_.*?(cedar|canyon).*?\.xlsx$", re.IGNORECASE,
    )
    _unit_property_re = re.compile(r"(?i)(CP|CF)")

    def filename_matches(self, filename: str) -> bool:
        if not super().filename_matches(filename):
            return False
        return bool(self._filename_re.match(filename))

    def _resolve_year(self, source_file: str):
        name = source_file.rsplit("/", 1)[-1].rsplit("\\", 1)[-1]
        m = self._filename_re.match(name)
        if not m:
            return None
        try:
            return int(m.group("year"))
        except (ValueError, TypeError):
            return None

    def parse(self, wb, source_file: str):
        year = self._resolve_year(source_file)
        if year is None:
            log(f"[CedarCanyon] cannot parse year from {source_file}")
            return
        for sheet_name in wb.sheetnames:
            month = MONTH_NAME_TO_NUM.get(sheet_name.strip().lower())
            if not month:
                continue
            ws = wb[sheet_name]
            for r in self._iter_data_rows(ws, self.header_row + 1, self.apt_col):
                apt = _str_or_blank(self._cell(ws, r, self.col_map["apt"]))
                if not apt:
                    continue
                m = self._unit_property_re.search(apt)
                if not m:
                    continue
                tag = m.group(1).upper()
                property_name = {"CP": "Cedar Park", "CF": "Canyon Falls"}.get(tag)
                if not property_name:
                    continue
                yield ParsedRow(
                    property_name=property_name,
                    year=year, month=month, apt=apt,
                    resident_name=_str_or_blank(self._cell(ws, r, self.col_map["resident_name"])),
                    floorplan=_str_or_blank(self._cell(ws, r, self.col_map["floorplan"])),
                    sqft=_int_or_none(self._cell(ws, r, self.col_map["sqft"])),
                    override_offer=_decimal_or_none(self._cell(ws, r, self.col_map["override_offer"])),
                    override_pct=_decimal_or_none(self._cell(ws, r, self.col_map["override_pct"])),
                    contact_1=_contact_str(self._cell(ws, r, self.col_map["contact_1"])),
                    actual_offer=_decimal_or_none(self._cell(ws, r, self.col_map["actual_offer"])),
                    term_chosen=_str_or_blank(self._cell(ws, r, self.col_map["term_chosen"])),
                    notes=_str_or_blank(self._cell(ws, r, self.col_map["notes"])),
                    renewal_decision=_str_or_blank(self._cell(ws, r, self.col_map["renewal_decision"])),
                    source_sheet=sheet_name,
                    source_row=r,
                )


# ── TheEnclaveParser ──────────────────────────────────────────────────────

class TheEnclaveParser(OdysseyLakeParser):
    """The Enclave's monthly workbooks live on the P drive (not SharePoint).
    Same filename + sheet layout as Odyssey Lake — only storage location +
    property identity differ. Inheriting OdysseyLakeParser keeps the col
    map + parse body DRY."""
    properties = ["The Enclave"]
    storage_type = "local"
    local_root = r"P:\The Enclave\Reports\Renewals"


# ── Generic parser (standardized "Create New" workbooks) ───────────────────

class GenericMonthlyParser(OdysseyLakeParser):
    """Parser for ANY property that uses the standardized "Create New" workbook
    (the Odyssey "Renewal Worksheet" layout — same sheet/header/columns/filename
    pattern). One class serves every non-bespoke property; the property name is
    set per instance. Used by the generic phase in main() so every property that
    adopts the standard workbook syncs without a hand-written parser."""

    properties: list = []  # set per instance

    def __init__(self, property_name: str = ""):
        self.properties = [property_name] if property_name else []


# ── Registry ──────────────────────────────────────────────────────────────

PROPERTY_PARSER_REGISTRY: dict = {
    "Odyssey Lake":  OdysseyLakeParser,
    "The Enclave":   TheEnclaveParser,
    "Aiya":          AiyaParser,
    "Cedar Park":    CedarCanyonParser,
    "Canyon Falls":  CedarCanyonParser,
}


def fetch_active_properties() -> list:
    """Property universe for the generic phase: currently-managed, non-Livcor,
    non-development communities (matches the dashboard's active set closely
    enough — extra/missing entries just mean a property is scanned or skipped).
    Read with its own short-lived connection so it works in --dry-run too."""
    names: list = []
    try:
        c = psycopg2.connect(**DB_CONFIG)
        try:
            cur = c.cursor()
            cur.execute(
                "SELECT DISTINCT community_name FROM web_ai.vw_property_source_of_truth "
                "WHERE is_current_flag = 'Y' "
                "  AND COALESCE(equity_partner, '') NOT ILIKE '%%livcor%%' "
                "  AND COALESCE(type, '') <> 'Development' "
                "  AND community_name IS NOT NULL AND community_name <> '' "
                "ORDER BY community_name"
            )
            names = [r[0].strip() for r in cur.fetchall() if r[0] and r[0].strip()]
            cur.close()
        finally:
            c.close()
    except Exception as e:
        log(f"fetch_active_properties error: {e}")
    return names


# ── DB writes ─────────────────────────────────────────────────────────────

INSERT_SQL = """
INSERT INTO web_ai.renewal_workbook_row (
    property_name, property_number, year, month, apt, resident_name,
    floorplan, sqft, move_in_date, lease_start_date, lease_end_date,
    override_offer, override_pct, contact_1, contact_2, contact_3, contact_4,
    actual_offer, term_chosen, concession, notes, renewal_decision,
    agent_assigned, source_file, source_sheet, source_row,
    source_row_hash, parser_class
) VALUES (
    %s, %s, %s, %s, %s, %s,
    %s, %s, %s, %s, %s,
    %s, %s, %s, %s, %s, %s,
    %s, %s, %s, %s, %s,
    %s, %s, %s, %s,
    %s, %s
)
ON CONFLICT (source_file, source_sheet, source_row_hash) DO NOTHING
"""

UPSERT_STATE_SQL = """
INSERT INTO web_ai.renewal_workbook_sync_state
  (source_file, property_name, last_sync_at, rows_read, rows_inserted, last_error)
VALUES (%s, %s, NOW(), %s, %s, %s)
ON CONFLICT (source_file) DO UPDATE SET
  property_name = EXCLUDED.property_name,
  last_sync_at  = NOW(),
  rows_read     = web_ai.renewal_workbook_sync_state.rows_read + EXCLUDED.rows_read,
  rows_inserted = web_ai.renewal_workbook_sync_state.rows_inserted + EXCLUDED.rows_inserted,
  last_error    = EXCLUDED.last_error
"""


def find_candidate_files_local(root_path: str, parser_cls, cutoff: dt.datetime) -> list:
    """Walk a local filesystem path (P drive etc.) for files the parser
    accepts. Returns dicts shaped like the Graph-API ones so the rest of
    the pipeline doesn't care which source."""
    import os as _os
    if not _os.path.isdir(root_path):
        log(f"  local_root not accessible: {root_path}")
        return []
    parser = parser_cls()
    out: list = []
    for dirpath, _dirs, files in _os.walk(root_path):
        for name in files:
            if not parser.filename_matches(name):
                continue
            full = _os.path.join(dirpath, name)
            try:
                mtime = dt.datetime.utcfromtimestamp(_os.path.getmtime(full))
            except OSError:
                continue
            if cutoff and mtime < cutoff:
                continue
            out.append({"name": name, "path": full, "mtime": mtime})
    out.sort(key=lambda d: d["mtime"], reverse=True)
    return out


def process_file_local(conn, file_item: dict, parser, parser_cls, *, dry: bool):
    """Read .xlsx bytes from a local filesystem path, parse, upsert.
    source_file is the absolute path."""
    source_file = file_item.get("path") or ""
    # Read the bytes with a few retries. These workbooks live on a synced share, so
    # a file that is briefly locked (open in Excel) or mid-OneDrive-sync when the job
    # hits it raises OSError [Errno 22] on read — a transient condition that clears
    # within seconds. Retrying avoids failing the whole run over a momentary blip.
    raw = None
    for attempt in range(3):
        try:
            with open(source_file, "rb") as fh:
                raw = fh.read()
            break
        except OSError as exc:
            if attempt == 2:
                raise
            log(f"  read retry {attempt + 1}/2 for {file_item.get('name')} "
                f"after {type(exc).__name__}: {exc}")
            time.sleep(3)
    wb = openpyxl.load_workbook(io.BytesIO(raw), data_only=True, read_only=False)

    rows_read = 0
    rows_to_insert: list = []
    for prow in parser.parse(wb, source_file):
        rows_read += 1
        rows_to_insert.append((
            prow.property_name, None, prow.year, prow.month,
            prow.apt, prow.resident_name, prow.floorplan,
            prow.sqft, prow.move_in_date, prow.lease_start_date, prow.lease_end_date,
            prow.override_offer, prow.override_pct,
            prow.contact_1, prow.contact_2, prow.contact_3, prow.contact_4,
            prow.actual_offer, prow.term_chosen, prow.concession,
            prow.notes, prow.renewal_decision, prow.agent_assigned,
            source_file, prow.source_sheet, prow.source_row,
            prow.row_hash(), parser_cls.__name__,
        ))

    if dry or not rows_to_insert:
        return rows_read, 0

    cur = conn.cursor()
    try:
        cur.execute(
            "SELECT COUNT(*) FROM web_ai.renewal_workbook_row WHERE source_file = %s",
            [source_file],
        )
        before = int(cur.fetchone()[0] or 0)
        cur.executemany(INSERT_SQL, rows_to_insert)
        cur.execute(
            "SELECT COUNT(*) FROM web_ai.renewal_workbook_row WHERE source_file = %s",
            [source_file],
        )
        after = int(cur.fetchone()[0] or 0)
        inserted = max(0, after - before)
        _props = getattr(parser, "properties", None) or parser_cls.properties
        primary_name = _props[0] if _props else ""
        cur.execute(UPSERT_STATE_SQL, [source_file, primary_name, rows_read, inserted, None])
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    finally:
        cur.close()

    return rows_read, inserted


def find_candidate_files(drive_id: str, parser_cls, cutoff: dt.datetime,
                         whole_library_fallback: bool = True) -> list:
    root_items = list_library(drive_id, "")
    renewal_roots = [
        it.get("name", "") for it in root_items
        if "folder" in it and "renewal" in (it.get("name") or "").lower()
    ]
    if not renewal_roots:
        # No "Renewals" folder. Bespoke parsers may still want a full-library
        # walk (legacy layouts); the generic phase passes False to avoid an
        # expensive walk of every property that has no standardized workbook.
        renewal_roots = [""] if whole_library_fallback else []

    out: list = []
    for root in renewal_roots:
        try:
            items = list_drive_folder_recursive(drive_id, root, max_depth=4, max_items=300)
        except Exception:
            continue
        parser = parser_cls()
        for it in items:
            name = it.get("name") or ""
            if not parser.filename_matches(name):
                continue
            lm = it.get("lastModified") or ""
            if lm and cutoff:
                try:
                    mod_dt = dt.datetime.fromisoformat(lm.replace("Z", "+00:00")).replace(tzinfo=None)
                    if mod_dt < cutoff:
                        continue
                except (ValueError, TypeError):
                    pass
            full = (root + "/" + (it.get("path") or "")).strip("/") if root else (it.get("path") or "")
            it2 = dict(it)
            it2["path"] = full or name
            out.append(it2)
    return out


def process_file(conn, drive_id: str, file_item: dict, parser, parser_cls, *, dry: bool):
    item_id = file_item.get("id") or ""
    source_file = file_item.get("path") or file_item.get("name") or ""
    if not item_id:
        raise ValueError(f"no item id for {source_file}")

    raw = download_drive_item(drive_id, item_id)
    wb = openpyxl.load_workbook(io.BytesIO(raw), data_only=True, read_only=False)

    rows_read = 0
    rows_to_insert: list = []
    for prow in parser.parse(wb, source_file):
        rows_read += 1
        rows_to_insert.append((
            prow.property_name, None, prow.year, prow.month,
            prow.apt, prow.resident_name, prow.floorplan,
            prow.sqft, prow.move_in_date, prow.lease_start_date, prow.lease_end_date,
            prow.override_offer, prow.override_pct,
            prow.contact_1, prow.contact_2, prow.contact_3, prow.contact_4,
            prow.actual_offer, prow.term_chosen, prow.concession,
            prow.notes, prow.renewal_decision, prow.agent_assigned,
            source_file, prow.source_sheet, prow.source_row,
            prow.row_hash(), parser_cls.__name__,
        ))

    if dry or not rows_to_insert:
        return rows_read, 0

    cur = conn.cursor()
    try:
        cur.execute(
            "SELECT COUNT(*) FROM web_ai.renewal_workbook_row WHERE source_file = %s",
            [source_file],
        )
        before = int(cur.fetchone()[0] or 0)
        cur.executemany(INSERT_SQL, rows_to_insert)
        cur.execute(
            "SELECT COUNT(*) FROM web_ai.renewal_workbook_row WHERE source_file = %s",
            [source_file],
        )
        after = int(cur.fetchone()[0] or 0)
        inserted = max(0, after - before)
        _props = getattr(parser, "properties", None) or parser_cls.properties
        primary_name = _props[0] if _props else ""
        cur.execute(UPSERT_STATE_SQL, [source_file, primary_name, rows_read, inserted, None])
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    finally:
        cur.close()

    return rows_read, inserted


def record_failure(conn, source_file: str, property_name: str, err_msg: str) -> None:
    try:
        cur = conn.cursor()
        try:
            cur.execute(UPSERT_STATE_SQL, [source_file, property_name, 0, 0, err_msg[:500]])
            conn.commit()
        finally:
            cur.close()
    except Exception:
        try:
            conn.rollback()
        except Exception:
            pass


# ── Main ─────────────────────────────────────────────────────────────────

def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--property", default=None,
                    help="Sync one property only (must be registered). Default: all.")
    ap.add_argument("--backfill-months", type=int, default=12,
                    help="How many months back to consider (default 12).")
    ap.add_argument("--dry-run", action="store_true",
                    help="Parse files but do not write to DB.")
    ap.add_argument("--skip-generic", action="store_true",
                    help="Only run the 5 bespoke parsers; skip the all-property "
                         "generic phase (operational safety switch).")
    args = ap.parse_args()

    seen_parsers: set = set()
    plan: list = []
    for prop_name, parser_cls in PROPERTY_PARSER_REGISTRY.items():
        if args.property and prop_name.lower() != args.property.lower():
            continue
        if parser_cls in seen_parsers:
            continue
        seen_parsers.add(parser_cls)
        primary = parser_cls.properties[0] if parser_cls.properties else prop_name
        plan.append((primary, parser_cls))

    if not plan:
        # No bespoke parser matched — that's fine, the generic phase below still
        # runs (unless --skip-generic). Don't early-return or we'd skip it.
        log("No bespoke parser matched the filter; running generic phase only.")

    log(f"Plan: {len(plan)} bespoke run(s). dry_run={args.dry_run} backfill_months={args.backfill_months}")

    cutoff = dt.datetime.utcnow() - dt.timedelta(days=30 * args.backfill_months)
    totals = {"files_ok": 0, "files_failed": 0, "rows_read": 0, "rows_inserted": 0}

    conn = None if args.dry_run else psycopg2.connect(**DB_CONFIG)
    try:
        for primary_name, parser_cls in plan:
            log(f"-- {primary_name} ({parser_cls.__name__}) --")
            storage = getattr(parser_cls, "storage_type", "sharepoint")

            if storage == "local":
                root = getattr(parser_cls, "local_root", None)
                if not root:
                    log(f"  storage_type=local but no local_root; skipping")
                    continue
                files = find_candidate_files_local(root, parser_cls, cutoff)
                log(f"  candidate files: {len(files)} (local: {root})")
                parser = parser_cls()
                for f in files:
                    source_file = f.get("path") or ""
                    try:
                        r_read, r_ins = process_file_local(
                            conn, f, parser, parser_cls, dry=args.dry_run,
                        )
                        totals["files_ok"] += 1
                        totals["rows_read"] += r_read
                        totals["rows_inserted"] += r_ins
                        log(f"  OK  {f.get('name')}: read={r_read} inserted={r_ins}")
                    except Exception as exc:
                        totals["files_failed"] += 1
                        err_msg = f"{type(exc).__name__}: {exc}"
                        log(f"  FAIL {f.get('name')}: {err_msg}")
                        traceback.print_exc()
                        if not args.dry_run and conn is not None:
                            record_failure(conn, source_file, primary_name, err_msg)
                continue

            # SharePoint source (default)
            site_path = site_path_for(primary_name)
            drive_id = resolve_drive_id(site_path)
            if not drive_id:
                log(f"  INACCESSIBLE: {site_path}")
                continue

            files = find_candidate_files(drive_id, parser_cls, cutoff)
            log(f"  candidate files: {len(files)}")
            parser = parser_cls()
            for f in files:
                source_file = f.get("path") or f.get("name") or ""
                try:
                    r_read, r_ins = process_file(
                        conn, drive_id, f, parser, parser_cls, dry=args.dry_run,
                    )
                    totals["files_ok"] += 1
                    totals["rows_read"] += r_read
                    totals["rows_inserted"] += r_ins
                    log(f"  OK  {f.get('name')}: read={r_read} inserted={r_ins}")
                except Exception as exc:
                    totals["files_failed"] += 1
                    err_msg = f"{type(exc).__name__}: {exc}"
                    log(f"  FAIL {f.get('name')}: {err_msg}")
                    traceback.print_exc()
                    if not args.dry_run and conn is not None:
                        record_failure(conn, source_file, primary_name, err_msg)

        # ── Generic phase: every OTHER active property using the standardized
        # "Create New" workbook. Reads /MyProperties/<slug>/Reports/Renewals/.
        # Bespoke (5) properties are skipped here — handled above. ──
        if not args.skip_generic:
            bespoke = {p.lower() for p in PROPERTY_PARSER_REGISTRY}
            if args.property:
                targets = ([] if args.property.lower() in bespoke else [args.property])
            else:
                targets = [p for p in fetch_active_properties() if p.lower() not in bespoke]
            log(f"== Generic phase: {len(targets)} property(ies) ==")
            for prop in targets:
                site_path = site_path_for(prop)
                drive_id = resolve_drive_id(site_path)
                if not drive_id:
                    continue  # no subsite for this property — skip quietly
                # whole_library_fallback=False: only look inside a Renewals
                # folder, so properties with no standardized workbook are cheap.
                files = find_candidate_files(
                    drive_id, GenericMonthlyParser, cutoff, whole_library_fallback=False,
                )
                if not files:
                    continue
                log(f"-- {prop} (Generic) -- candidate files: {len(files)}")
                parser = GenericMonthlyParser(prop)
                for f in files:
                    source_file = f.get("path") or f.get("name") or ""
                    try:
                        r_read, r_ins = process_file(
                            conn, drive_id, f, parser, GenericMonthlyParser, dry=args.dry_run,
                        )
                        totals["files_ok"] += 1
                        totals["rows_read"] += r_read
                        totals["rows_inserted"] += r_ins
                        log(f"  OK  {f.get('name')}: read={r_read} inserted={r_ins}")
                    except Exception as exc:
                        totals["files_failed"] += 1
                        err_msg = f"{type(exc).__name__}: {exc}"
                        log(f"  FAIL {f.get('name')}: {err_msg}")
                        traceback.print_exc()
                        if not args.dry_run and conn is not None:
                            record_failure(conn, source_file, prop, err_msg)
    finally:
        if conn is not None:
            conn.close()

    log(
        f"Done. files_ok={totals['files_ok']} "
        f"files_failed={totals['files_failed']} "
        f"rows_read={totals['rows_read']} rows_inserted={totals['rows_inserted']}"
    )
    # Exit code reflects partial success so a single skipped file doesn't flag the
    # whole run as failed:
    #   0 — every file imported
    #   2 — some files imported, some failed (process_tracker records 'partial'/amber)
    #   1 — nothing imported at all (a real, total failure -> 'failed'/red)
    if totals["files_failed"] == 0:
        return 0
    if totals["files_ok"] > 0:
        return 2
    return 1


if __name__ == "__main__":
    # Real runs are wrapped so the ETL monitor's "Daily Processes" section sees
    # this job's outcome. Tracking is best-effort: it never alters the import
    # logic or its exit code, and if the helper is missing the job runs exactly
    # as before. Dry-runs aren't tracked (no DB writes, exploratory only).
    if "--dry-run" in sys.argv:
        sys.exit(main())
    else:
        try:
            from process_tracker import track_process
        except ImportError:
            track_process = None
        if track_process is None:
            sys.exit(main())
        else:
            with track_process("import_renewal_workbooks", group="Renewals"):
                sys.exit(main())
