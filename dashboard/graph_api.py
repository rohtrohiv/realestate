"""
Microsoft Graph API client for Olympus Olly AI.

Provides:
  - Access token management (with ~55-min cache)
  - User lookup from Azure AD (real job titles, departments)
  - SharePoint file search and content reading
  - Employee enrichment (supplements OllyEmployee CSV data)
"""
import json
import time
import urllib.request
import urllib.parse
import urllib.error
from django.conf import settings

# ── Token cache ──────────────────────────────────────────────────────────────
_token_cache = {'token': None, 'expires_at': 0}

GRAPH_BASE = 'https://graph.microsoft.com/v1.0'

# Root SharePoint site id (Olympus Connection intranet)
ROOT_SITE_ID = 'olympusproperty.sharepoint.com,93d4079c-69fa-40b7-bb2e-0ede998503e0,58d76797-259e-4927-ba10-05baa793d2b1'


def get_access_token() -> str:
    """Return a valid Graph API bearer token, refreshing if within 5 min of expiry."""
    now = time.time()
    if _token_cache['token'] and now < _token_cache['expires_at'] - 300:
        return _token_cache['token']

    tenant = getattr(settings, 'AZURE_TENANT_ID', '')
    client_id = getattr(settings, 'AZURE_CLIENT_ID', '')
    client_secret = getattr(settings, 'AZURE_CLIENT_SECRET', '')

    if not all([tenant, client_id, client_secret]):
        raise RuntimeError('Azure credentials not configured (AZURE_TENANT_ID / AZURE_CLIENT_ID / AZURE_CLIENT_SECRET)')

    data = urllib.parse.urlencode({
        'grant_type': 'client_credentials',
        'client_id': client_id,
        'client_secret': client_secret,
        'scope': 'https://graph.microsoft.com/.default',
    }).encode()

    req = urllib.request.Request(
        f'https://login.microsoftonline.com/{tenant}/oauth2/v2.0/token',
        data=data, method='POST',
    )
    with urllib.request.urlopen(req, timeout=15) as resp:
        payload = json.loads(resp.read())

    _token_cache['token'] = payload['access_token']
    _token_cache['expires_at'] = now + payload.get('expires_in', 3600)
    return _token_cache['token']


def _graph(path: str, params: dict = None) -> dict:
    """GET a Graph API endpoint and return parsed JSON."""
    url = path if path.startswith('http') else f'{GRAPH_BASE}{path}'
    if params:
        url += ('&' if '?' in url else '?') + urllib.parse.urlencode(params)
    token = get_access_token()
    req = urllib.request.Request(url, headers={
        'Authorization': f'Bearer {token}',
        'Accept': 'application/json',
        'ConsistencyLevel': 'eventual',
    })
    with urllib.request.urlopen(req, timeout=20) as resp:
        return json.loads(resp.read())


# ── User lookup ───────────────────────────────────────────────────────────────

def lookup_user_by_email(email: str) -> dict | None:
    """Return Azure AD user profile for the given email, or None if not found."""
    try:
        encoded = urllib.parse.quote(f"mail eq '{email}'")
        result = _graph(f'/users?$filter={encoded}&$select=displayName,mail,jobTitle,department,officeLocation,mobilePhone,businessPhones')
        users = result.get('value', [])
        return users[0] if users else None
    except Exception:
        return None


def lookup_user_by_name(name: str) -> list[dict]:
    """Search Azure AD users by display name (partial match). Returns up to 10 results."""
    try:
        result = _graph('/users', {
            '$search': f'"displayName:{name}"',
            '$select': 'displayName,mail,jobTitle,department,officeLocation',
            '$top': 10,
        })
        return result.get('value', [])
    except Exception:
        return []


def enrich_user_from_graph(email: str) -> dict:
    """
    Get the freshest user info from Azure AD.
    Returns dict with: display_name, email, job_title, department, office, phone
    Falls back to empty strings on any failure.
    """
    try:
        user = lookup_user_by_email(email)
        if not user:
            return {}
        phones = user.get('businessPhones', [])
        return {
            'display_name': user.get('displayName', ''),
            'email': user.get('mail', ''),
            'job_title': user.get('jobTitle', ''),
            'department': user.get('department', ''),
            'office': user.get('officeLocation', ''),
            'phone': user.get('mobilePhone') or (phones[0] if phones else ''),
        }
    except Exception:
        return {}


# ── SharePoint ────────────────────────────────────────────────────────────────

def search_sharepoint(query: str, top: int = 8) -> list[dict]:
    """
    Full-text search across all SharePoint files the app can access.
    Returns list of dicts: name, webUrl, driveId, itemId, size, lastModified
    """
    try:
        payload = json.dumps({
            'requests': [{
                'entityTypes': ['driveItem'],
                'query': {'queryString': query},
                'fields': ['name', 'webUrl', 'parentReference', 'size', 'lastModifiedDateTime'],
                'size': top,
            }]
        }).encode()
        token = get_access_token()
        req = urllib.request.Request(
            f'{GRAPH_BASE}/search/query',
            data=payload,
            headers={
                'Authorization': f'Bearer {token}',
                'Content-Type': 'application/json',
                'Accept': 'application/json',
            },
            method='POST',
        )
        with urllib.request.urlopen(req, timeout=20) as resp:
            result = json.loads(resp.read())

        hits = []
        for resp_item in result.get('value', []):
            for hit in resp_item.get('hitsContainers', []):
                for h in hit.get('hits', []):
                    res = h.get('resource', {})
                    parent = res.get('parentReference', {})
                    hits.append({
                        'name': res.get('name', ''),
                        'webUrl': res.get('webUrl', ''),
                        'driveId': parent.get('driveId', ''),
                        'itemId': res.get('id', ''),
                        'size': res.get('size', 0),
                        'lastModified': res.get('lastModifiedDateTime', ''),
                    })
        return hits
    except Exception:
        return []


def list_library(drive_id: str, folder_path: str = '') -> list[dict]:
    """List files/folders in a SharePoint document library (top-level or sub-folder)."""
    try:
        if folder_path:
            path = f'/drives/{drive_id}/root:/{urllib.parse.quote(folder_path)}:/children'
        else:
            path = f'/drives/{drive_id}/root/children'
        result = _graph(path, {'$top': 100, '$select': 'id,name,size,folder,webUrl,lastModifiedDateTime'})
        return result.get('value', [])
    except Exception:
        return []


# Known SharePoint drives for Olympus Connection intranet (fallback if discovery fails)
KNOWN_DRIVES = {
    'Shared Documents': 'b!nAfUk_ppt0C7Lg7emYUD4Jdn11ieJSdJuhAFuqeT0rGikqtiGs6QQ7Mau9W-tNbl',
    'Budgets': 'b!nAfUk_ppt0C7Lg7emYUD4Jdn11ieJSdJuhAFuqeT0rGNnj28LtzDR4ZIWeDH0-GS',
    'Onboarding': 'b!nAfUk_ppt0C7Lg7emYUD4Jdn11ieJSdJuhAFuqeT0rFI7f2Bh0QxS6axajKUwoyP',
    'Audit Reports': 'b!nAfUk_ppt0C7Lg7emYUD4Jdn11ieJSdJuhAFuqeT0rFGea-ivLOaQYAxlzgUzHEG',
    'Shout Outs Reports': 'b!nAfUk_ppt0C7Lg7emYUD4Jdn11ieJSdJuhAFuqeT0rGVdICjJF8ARrhmL4gGAjZk',
    # Support Central subsite
    'Support Central - Help Documents': 'b!nAfUk_ppt0C7Lg7emYUD4CNOniAorv9Fs_5w4WasEGP2l6BBL3nZR4GNgYyovJ7M',
    'Support Central - Documents': 'b!nAfUk_ppt0C7Lg7emYUD4CNOniAorv9Fs_5w4WasEGN5JatruOXtTrJaOfeD8LUD',
}

# Subsite paths to include in drive discovery (relative to olympusproperty.sharepoint.com)
SUBSITE_PATHS = [
    '/Support',
    '/people',
    '/olycares',
    '/marketingchannel',
]

# Cache for discovered drives (refreshed every 30 min)
_drives_cache = {'drives': None, 'expires_at': 0}


def get_all_drives() -> dict:
    """
    Discover ALL document libraries across the main Olympus Connection site AND key subsites.
    Returns dict of {library_name: drive_id}.
    Cached for 30 minutes. Falls back to KNOWN_DRIVES on error.
    """
    now = time.time()
    if _drives_cache['drives'] and now < _drives_cache['expires_at']:
        return _drives_cache['drives']

    drives = {}

    def _collect_drives(site_id: str, prefix: str = '') -> None:
        try:
            result = _graph(f'/sites/{site_id}/drives',
                            {'$select': 'id,name,driveType', '$top': 50})
            for d in result.get('value', []):
                if d.get('driveType') == 'documentLibrary':
                    label = (prefix + d.get('name', d['id'])) if prefix else d.get('name', d['id'])
                    drives[label] = d['id']
        except Exception:
            pass

    try:
        # Main site
        _collect_drives(ROOT_SITE_ID)

        # Key subsites
        for subpath in SUBSITE_PATHS:
            try:
                sub = _graph(f'/sites/olympusproperty.sharepoint.com:{subpath}',
                             {'$select': 'id,displayName'})
                sub_id = sub.get('id', '')
                sub_name = sub.get('displayName', subpath.strip('/'))
                if sub_id:
                    _collect_drives(sub_id, prefix=f'{sub_name} — ')
            except Exception:
                pass

        if drives:
            _drives_cache['drives'] = drives
            _drives_cache['expires_at'] = now + 1800  # 30 min
            return drives
    except Exception:
        pass

    # Fallback to hardcoded list
    return KNOWN_DRIVES


def search_files_recursive(query: str, max_results: int = 15, max_depth: int = 5) -> list[dict]:
    """
    Browse ALL SharePoint drives recursively to find files matching the query (by filename).
    Auto-discovers all document libraries via the Sites API.
    Returns list of dicts: name, webUrl, driveId, itemId, libraryName, path, size, lastModified
    """
    terms = [t.lower() for t in query.split() if len(t) > 2]
    if not terms:
        return []

    all_drives = get_all_drives()
    results = []

    def _browse(drive_id: str, library_name: str, folder_path: str = '', depth: int = 0):
        if depth > max_depth or len(results) >= max_results:
            return
        items = list_library(drive_id, folder_path)
        for item in items:
            if len(results) >= max_results:
                return
            name_lower = item.get('name', '').lower()
            is_folder = 'folder' in item
            child_path = (folder_path + '/' if folder_path else '') + item['name']
            if not is_folder:
                if any(t in name_lower for t in terms):
                    results.append({
                        'name': item['name'],
                        'webUrl': item.get('webUrl', ''),
                        'driveId': drive_id,
                        'itemId': item.get('id', ''),
                        'libraryName': library_name,
                        'path': child_path,
                        'size': item.get('size', 0),
                        'lastModified': item.get('lastModifiedDateTime', ''),
                    })
            else:
                _browse(drive_id, library_name, child_path, depth + 1)

    for lib_name, drive_id in all_drives.items():
        if len(results) >= max_results:
            break
        _browse(drive_id, lib_name)

    return results


def olly_search_recursive(query: str) -> str:
    """
    Search ALL SharePoint libraries (auto-discovered) for files matching the query (by filename).
    Returns a formatted string for Olly's system prompt.
    """
    # First list all available drives so Olly knows the full scope
    all_drives = get_all_drives()
    drive_names = list(all_drives.keys())

    hits = search_files_recursive(query, max_results=15)

    lines = [f'SHAREPOINT LIBRARIES AVAILABLE ({len(drive_names)} total): {", ".join(drive_names)}']
    if not hits:
        lines.append(f'FILE SEARCH for "{query}": No files found with that name in any library.')
        lines.append('The file may use a different name — consider asking the user for the exact filename or library.')
    else:
        lines.append(f'FILE SEARCH for "{query}" — {len(hits)} file(s) found:')
        for h in hits:
            size_kb = h['size'] // 1024 if h['size'] else 0
            modified = h['lastModified'][:10] if h['lastModified'] else ''
            lines.append(f'- [{h["libraryName"]}] {h["path"]} ({size_kb} KB, modified {modified})')
            lines.append(f'  URL: {h["webUrl"]}')
            lines.append(f'  driveId: {h["driveId"]} | itemId: {h["itemId"]}')
        lines.append('\nYou CAN read these files — tell the user what you found and offer to open any of them.')
    return '\n'.join(lines) + '\n'


def read_file_text(drive_id: str, item_id: str, max_chars: int = 8000) -> str:
    """
    Download a SharePoint file and extract its text content.
    Supports: .txt, .csv, .json, .md, .html, .xml
    For .xlsx/.pdf, uses Graph API's text conversion where available.
    Returns text string (truncated to max_chars).
    """
    try:
        token = get_access_token()
        # Try the text-content endpoint (works for most Office files & PDFs)
        url = f'{GRAPH_BASE}/drives/{drive_id}/items/{item_id}/content'
        req = urllib.request.Request(url, headers={'Authorization': f'Bearer {token}'})
        with urllib.request.urlopen(req, timeout=30) as resp:
            content_type = resp.headers.get('Content-Type', '')
            raw = resp.read()

        # Decode text formats directly
        if any(ct in content_type for ct in ['text/', 'json', 'csv', 'xml']):
            text = raw.decode('utf-8', errors='replace')
            return text[:max_chars]

        # For Excel, try to parse with openpyxl if available
        if 'spreadsheet' in content_type or 'excel' in content_type:
            try:
                import io, openpyxl
                wb = openpyxl.load_workbook(io.BytesIO(raw), read_only=True, data_only=True)
                lines = []
                for sheet in wb.worksheets[:3]:  # first 3 sheets
                    lines.append(f'[Sheet: {sheet.title}]')
                    for row in sheet.iter_rows(max_row=100, values_only=True):
                        row_str = '\t'.join(str(c) if c is not None else '' for c in row)
                        if row_str.strip():
                            lines.append(row_str)
                return '\n'.join(lines)[:max_chars]
            except ImportError:
                pass

        # For PDFs, try to extract via Graph's /content?format=text
        if 'pdf' in content_type:
            try:
                url2 = f'{GRAPH_BASE}/drives/{drive_id}/items/{item_id}/content?format=text'
                req2 = urllib.request.Request(url2, headers={'Authorization': f'Bearer {token}'})
                with urllib.request.urlopen(req2, timeout=30) as resp2:
                    return resp2.read().decode('utf-8', errors='replace')[:max_chars]
            except Exception:
                pass

        return f'[File downloaded ({len(raw):,} bytes) but format not directly readable as text]'
    except Exception as e:
        return f'[Error reading file: {e}]'


def get_file_download_url(drive_id: str, item_id: str) -> str:
    """Return a short-lived download URL for a SharePoint file."""
    try:
        result = _graph(f'/drives/{drive_id}/items/{item_id}', {'$select': '@microsoft.graph.downloadUrl,webUrl'})
        return result.get('@microsoft.graph.downloadUrl') or result.get('webUrl', '')
    except Exception:
        return ''


# ── Drive item lookup / upload by path (Renewal Tracker workbook UI) ─────────

_drive_id_cache: dict = {}
_subsite_cache: dict = {}


def list_property_subsites(site_host: str, parent_path: str = '/MyProperties') -> list[dict]:
    """List every subsite under <site_host><parent_path>.

    Returns [{'slug', 'name', 'webUrl'}], where slug is the trailing path
    segment (e.g. 'enclave' for /MyProperties/enclave). Follows pagination and
    caches the full list for 30 minutes. Returns [] on any error.

    Used by the Renewal Tracker workbook resolver to match a dashboard property
    name to its actual SharePoint subsite, whose slug is often a shorthand
    marketing name that can't be derived by rule (e.g. 'The Enclave' -> enclave).
    """
    if not site_host or not parent_path:
        return []
    key = f'{site_host}|{parent_path}'
    now = time.time()
    cached = _subsite_cache.get(key)
    if cached and cached['expires_at'] > now:
        return cached['subsites']
    marker = parent_path.rstrip('/') + '/'

    def _fetch() -> list:
        subs: list[dict] = []
        parent = _graph(f'/sites/{site_host}:{parent_path}', {'$select': 'id'})
        pid = parent.get('id')
        if not pid:
            return subs
        path = f'/sites/{pid}/sites'
        params = {'$select': 'id,name,webUrl', '$top': 200}
        guard = 0
        while path and guard < 25:
            guard += 1
            resp = _graph(path, params)
            for s in resp.get('value', []):
                url = s.get('webUrl', '') or ''
                slug = url.rsplit(marker, 1)[-1] if marker in url else ''
                if slug:
                    subs.append({'slug': slug, 'name': s.get('name', ''), 'webUrl': url})
            nxt = resp.get('@odata.nextLink')
            if not nxt:
                break
            after = urllib.parse.urlparse(nxt)
            path = after.path.split('/v1.0', 1)[-1]
            params = dict(urllib.parse.parse_qsl(after.query))
        return subs

    # Retry once — cold-start SSL handshake timeouts are common on the first
    # Graph call and would otherwise make a real subsite look "not configured".
    last_err = None
    for attempt in (1, 2):
        try:
            subs = _fetch()
            if subs:  # only cache a non-empty result
                _subsite_cache[key] = {'subsites': subs, 'expires_at': now + 1800}
            return subs
        except Exception as e:
            last_err = e
            print(f'[Graph] list_property_subsites attempt {attempt} error: {e}')
    print(f'[Graph] list_property_subsites giving up after retry: {last_err}')
    return []


def resolve_drive_id(site_host: str, site_path: str, library_name: str = '') -> str:
    """Resolve a SharePoint site + library name to its driveId.

    Returns '' if anything goes wrong (caller treats as 'not configured').
    Cached for 30 minutes per (host, path, library) tuple.
    """
    if not site_host or not site_path:
        return ''
    cache_key = f'{site_host}|{site_path}|{library_name}'
    now = time.time()
    cached = _drive_id_cache.get(cache_key)
    if cached and cached['expires_at'] > now:
        return cached['drive_id']
    try:
        site = _graph(f'/sites/{site_host}:{site_path}', {'$select': 'id'})
        site_id = site.get('id', '')
        if not site_id:
            return ''
        drives = _graph(f'/sites/{site_id}/drives', {'$select': 'id,name', '$top': 50})
        drive_id = ''
        for d in drives.get('value', []):
            if not library_name or d.get('name', '').lower() == library_name.lower():
                drive_id = d.get('id', '')
                break
        if not drive_id and drives.get('value'):
            drive_id = drives['value'][0].get('id', '')
        if drive_id:
            _drive_id_cache[cache_key] = {'drive_id': drive_id, 'expires_at': now + 1800}
        return drive_id
    except Exception as e:
        print(f'[Graph] resolve_drive_id error: {e}')
        return ''


def get_drive_item_by_path(drive_id: str, path: str) -> dict | None:
    """Return the drive item at /<path> in the given drive, or None if not found."""
    if not drive_id or not path:
        return None
    try:
        encoded = urllib.parse.quote(path.lstrip('/'))
        result = _graph(
            f'/drives/{drive_id}/root:/{encoded}',
            {'$select': 'id,name,webUrl,size,lastModifiedDateTime'},
        )
        return result if result.get('id') else None
    except urllib.error.HTTPError as e:
        if e.code == 404:
            return None
        print(f'[Graph] get_drive_item_by_path HTTP {e.code}: {e}')
        return None
    except Exception as e:
        print(f'[Graph] get_drive_item_by_path error: {e}')
        return None


def list_drive_folder_recursive(drive_id: str, root_path: str = '',
                                 max_depth: int = 4, max_items: int = 250) -> list[dict]:
	"""Walk a folder tree starting at `root_path`, returning all FILE items.

	Used by the Renewal Tracker workbook UI to fuzzy-find an existing monthly
	spreadsheet when the property's naming convention doesn't match the
	default path template.

	Each returned dict has: name, path (relative to root_path), webUrl, id,
	size, lastModified. Folders are recursed into but not returned. Returns
	[] if root_path doesn't exist.
	"""
	if not drive_id:
		return []
	results: list[dict] = []

	def _walk(folder_path: str, depth: int) -> None:
		if depth > max_depth or len(results) >= max_items:
			return
		items = list_library(drive_id, folder_path)
		for item in items:
			if len(results) >= max_items:
				return
			child = (folder_path + '/' + item['name']) if folder_path else item['name']
			if 'folder' in item:
				_walk(child, depth + 1)
			else:
				results.append({
					'name': item.get('name', ''),
					'path': child,
					'webUrl': item.get('webUrl', ''),
					'id': item.get('id', ''),
					'size': item.get('size', 0),
					'lastModified': item.get('lastModifiedDateTime', ''),
				})

	_walk(root_path, 0)
	return results


def download_drive_item_content(drive_id: str, item_id: str = '', path: str = '') -> bytes | None:
    """Download the raw bytes of a drive item, by item_id or by /<path>.

    Used by the Renewal Tracker "Refresh data" flow to pull an existing workbook
    down, update its data columns, and re-upload. Returns None on failure.
    """
    if not drive_id or not (item_id or path):
        return None
    try:
        if item_id:
            url = f'{GRAPH_BASE}/drives/{drive_id}/items/{item_id}/content'
        else:
            encoded = urllib.parse.quote(path.lstrip('/'))
            url = f'{GRAPH_BASE}/drives/{drive_id}/root:/{encoded}:/content'
        token = get_access_token()
        req = urllib.request.Request(url, headers={'Authorization': f'Bearer {token}'})
        with urllib.request.urlopen(req, timeout=60) as resp:
            return resp.read()
    except urllib.error.HTTPError as e:
        print(f'[Graph] download_drive_item_content HTTP {e.code}: {e}')
        return None
    except Exception as e:
        print(f'[Graph] download_drive_item_content error: {e}')
        return None


def upload_drive_item_by_path(drive_id: str, path: str, content: bytes,
                              content_type: str = 'application/octet-stream',
                              conflict_behavior: str = 'fail') -> dict | None:
    """PUT bytes to /<path> in the given drive (creates intermediate folders).

    conflict_behavior: 'fail' (refuse to overwrite, default), 'replace', or 'rename'.
    Single-shot upload — only safe for files <4 MB. A blank renewal workbook is ~6 KB.
    Returns the created drive item dict, or None on failure.
    """
    if not drive_id or not path:
        return None
    try:
        encoded = urllib.parse.quote(path.lstrip('/'))
        url = (f'{GRAPH_BASE}/drives/{drive_id}/root:/{encoded}:/content'
               f'?@microsoft.graph.conflictBehavior={conflict_behavior}')
        token = get_access_token()
        req = urllib.request.Request(
            url, data=content, method='PUT',
            headers={'Authorization': f'Bearer {token}', 'Content-Type': content_type},
        )
        with urllib.request.urlopen(req, timeout=30) as resp:
            return json.loads(resp.read())
    except urllib.error.HTTPError as e:
        body = ''
        try:
            body = e.read().decode('utf-8', errors='replace')[:300]
        except Exception:
            pass
        print(f'[Graph] upload_drive_item_by_path HTTP {e.code}: {body}')
        return None
    except Exception as e:
        print(f'[Graph] upload_drive_item_by_path error: {e}')
        return None


# ── Olly integration helpers ──────────────────────────────────────────────────

def olly_search_files(query: str) -> str:
    """
    Search SharePoint for files matching the query.
    Returns a formatted string for inclusion in Olly's system prompt.
    """
    hits = search_sharepoint(query, top=5)
    if not hits:
        return f'SHAREPOINT SEARCH for "{query}": No files found.\n'
    lines = [f'SHAREPOINT SEARCH for "{query}" ({len(hits)} results):']
    for h in hits:
        size_kb = h['size'] // 1024 if h['size'] else 0
        modified = h['lastModified'][:10] if h['lastModified'] else ''
        lines.append(f'- {h["name"]} ({size_kb} KB, modified {modified})')
        lines.append(f'  URL: {h["webUrl"]}')
        lines.append(f'  driveId: {h["driveId"]} | itemId: {h["itemId"]}')
    return '\n'.join(lines) + '\n'


def olly_read_file(drive_id: str, item_id: str, filename: str = '') -> str:
    """
    Read a SharePoint file and return its content formatted for Olly's context.
    """
    text = read_file_text(drive_id, item_id)
    header = f'SHAREPOINT FILE CONTENT ({filename or item_id}):\n'
    return header + text + '\n'


def olly_enrich_user(email: str) -> str:
    """
    Get user info from Azure AD and format it for Olly's system prompt.
    Returns empty string if lookup fails.
    """
    info = enrich_user_from_graph(email)
    if not info:
        return ''
    parts = [f'AZURE AD PROFILE for {email}:']
    for key, val in info.items():
        if val:
            parts.append(f'- {key.replace("_", " ").title()}: {val}')
    return '\n'.join(parts) + '\n'


# ── Mail ──────────────────────────────────────────────────────────────────────

def _graph_post(path: str, payload: dict) -> dict:
    """POST to a Graph API endpoint and return parsed JSON."""
    url = path if path.startswith('http') else f'{GRAPH_BASE}{path}'
    token = get_access_token()
    data = json.dumps(payload).encode()
    req = urllib.request.Request(url, data=data, headers={
        'Authorization': f'Bearer {token}',
        'Content-Type': 'application/json',
        'Accept': 'application/json',
    }, method='POST')
    with urllib.request.urlopen(req, timeout=20) as resp:
        body = resp.read()
        return json.loads(body) if body else {}


def list_user_emails(user_email: str, folder: str = 'inbox', count: int = 10) -> list[dict]:
    """List recent emails for a user from their mailbox."""
    try:
        result = _graph(
            f'/users/{urllib.parse.quote(user_email)}/mailFolders/{folder}/messages',
            {'$top': count, '$select': 'id,subject,from,toRecipients,receivedDateTime,isRead,bodyPreview', '$orderby': 'receivedDateTime desc'}
        )
        out = []
        for m in result.get('value', []):
            out.append({
                'id': m.get('id', ''),
                'subject': m.get('subject', '(no subject)'),
                'from': m.get('from', {}).get('emailAddress', {}).get('address', ''),
                'from_name': m.get('from', {}).get('emailAddress', {}).get('name', ''),
                'to': [r.get('emailAddress', {}).get('address', '') for r in m.get('toRecipients', [])],
                'received': m.get('receivedDateTime', '')[:16].replace('T', ' '),
                'is_read': m.get('isRead', True),
                'preview': m.get('bodyPreview', '')[:200],
            })
        return out
    except Exception as e:
        print(f'[Graph] list_user_emails error: {e}')
        return []


def search_user_emails(user_email: str, query: str, count: int = 10) -> list[dict]:
    """Search a user's emails by keyword."""
    try:
        result = _graph(
            f'/users/{urllib.parse.quote(user_email)}/messages',
            {'$search': f'"{query}"', '$top': count, '$select': 'id,subject,from,toRecipients,receivedDateTime,isRead,bodyPreview'}
        )
        out = []
        for m in result.get('value', []):
            out.append({
                'id': m.get('id', ''),
                'subject': m.get('subject', '(no subject)'),
                'from': m.get('from', {}).get('emailAddress', {}).get('address', ''),
                'from_name': m.get('from', {}).get('emailAddress', {}).get('name', ''),
                'received': m.get('receivedDateTime', '')[:16].replace('T', ' '),
                'is_read': m.get('isRead', True),
                'preview': m.get('bodyPreview', '')[:200],
            })
        return out
    except Exception as e:
        print(f'[Graph] search_user_emails error: {e}')
        return []


def _normalize_outbound_html(body_html: str) -> str:
    """Defensive normalisation for HTML bodies sent via Graph.

    Three classes of bugs surfaced in the wild (2026-04-26):

    1. Mojibake — when the body contains non-ASCII characters (·, —, →,
       emoji) and Outlook is configured with a non-UTF-8 default codepage,
       the bytes get re-decoded as Latin-1 / Windows-1252 and the user
       sees ``Â·`` for ``·``, ``â€"`` for ``—``, ``ðŸ'¬`` for ``💬``.
       The ``<meta charset>`` tag is one signal but not authoritative —
       Outlook may still mis-decode emoji upstream of the renderer. The
       bulletproof fix is to escape every non-ASCII codepoint to a numeric
       HTML entity (``&#NNN;``) so the bytes leaving the app are pure
       ASCII and there is no charset interpretation step left to fail.

    2. Stray BEL / control bytes — a Windows path like ``Z:\\app\\foo`` that
       was unintentionally written as ``Z:\\app\\foo`` (single backslashes)
       contains a literal ``\\a`` (BEL, 0x07) which Outlook silently strips.
       Result: ``Z:pp\\foo``. Strip C0 control characters from the body
       (other than \\t/\\n/\\r) so the user always sees what was intended.

    3. Belt-and-suspenders charset declaration — even though we now escape
       non-ASCII, also inject a ``<meta charset="utf-8">`` so that any
       pasted-in fragment (e.g. a signature, a quoted reply) that the
       sender already encoded as UTF-8 still renders correctly.
    """
    if body_html is None:
        return ''
    # Drop C0 control characters (except TAB / LF / CR) and DEL.
    cleaned_chars = []
    for ch in body_html:
        cp = ord(ch)
        if cp < 0x20 and ch not in ('\t', '\n', '\r'):
            continue
        if cp == 0x7F:
            continue
        cleaned_chars.append(ch)
    cleaned = ''.join(cleaned_chars)

    # Escape every non-ASCII codepoint to a numeric HTML entity. This makes
    # the body 7-bit ASCII regardless of any upstream/downstream codepage
    # mismatch. Skip codepoints that are already inside an existing entity
    # (the entity itself is ASCII, so this is a no-op for them).
    escaped = []
    for ch in cleaned:
        cp = ord(ch)
        if cp > 0x7F:
            escaped.append(f'&#{cp};')
        else:
            escaped.append(ch)
    cleaned = ''.join(escaped)

    # Belt-and-suspenders: inject a UTF-8 charset declaration if the body
    # doesn't already carry one.
    lower = cleaned.lower()
    if 'charset' not in lower:
        meta = '<meta http-equiv="Content-Type" content="text/html; charset=utf-8">'
        if '<head' in lower:
            idx = lower.find('<head')
            close = cleaned.find('>', idx)
            if close != -1:
                cleaned = cleaned[: close + 1] + meta + cleaned[close + 1 :]
        else:
            cleaned = meta + cleaned
    return cleaned


def send_mail(from_email: str, to_emails: list, subject: str, body_html: str,
              cc_emails: list = None, save_to_sent: bool = True,
              attachments: list = None, bcc_emails: list = None) -> bool:
    """Send an email on behalf of a user via Microsoft Graph (requires Mail.Send).

    attachments: optional list of dicts with 'name' (filename), 'content' (base64 string), 'content_type' (mime type).
    bcc_emails: optional list of blind-copy recipients (not visible to To/Cc recipients).
    """
    try:
        to_recipients = [{'emailAddress': {'address': e}} for e in to_emails]
        cc_recipients = [{'emailAddress': {'address': e}} for e in (cc_emails or [])]
        bcc_recipients = [{'emailAddress': {'address': e}} for e in (bcc_emails or [])]
        message = {
            'subject': subject,
            'body': {'contentType': 'HTML', 'content': _normalize_outbound_html(body_html)},
            'toRecipients': to_recipients,
            'ccRecipients': cc_recipients,
            'bccRecipients': bcc_recipients,
        }
        if attachments:
            message['attachments'] = [
                {
                    '@odata.type': '#microsoft.graph.fileAttachment',
                    'name': att['name'],
                    'contentType': att.get('content_type', 'application/octet-stream'),
                    'contentBytes': att['content'],  # base64 encoded
                }
                for att in attachments
            ]
        payload = {
            'message': message,
            'saveToSentItems': str(save_to_sent).lower(),
        }
        _graph_post(f'/users/{urllib.parse.quote(from_email)}/sendMail', payload)
        return True
    except Exception as e:
        print(f'[Graph] send_mail error: {e}')
        return False


def create_draft(user_email: str, subject: str, body_html: str, inline_images: list = None) -> tuple:
    """Create an email draft in the user's mailbox via Graph API.
    Returns (draft_id, web_link) or (None, None) on failure.
    inline_images: list of dicts with 'content_id', 'content_bytes' (base64 string without data URI prefix), 'name'.
    The body_html should reference images as <img src="cid:{content_id}">.
    When Outlook opens the draft, it auto-appends the user's default signature.
    """
    try:
        message = {
            'subject': subject,
            'body': {'contentType': 'HTML', 'content': body_html},
        }
        if inline_images:
            message['attachments'] = [
                {
                    '@odata.type': '#microsoft.graph.fileAttachment',
                    'name': img.get('name', 'chart.png'),
                    'contentType': 'image/png',
                    'contentBytes': img['content_bytes'],
                    'contentId': img['content_id'],
                    'isInline': True,
                }
                for img in inline_images
            ]
        result = _graph_post(f'/users/{urllib.parse.quote(user_email)}/messages', message)
        return result.get('id'), result.get('webLink')
    except Exception as e:
        print(f'[Graph] create_draft error: {e}')
        return None, None


def get_user_signature(user_email: str) -> str | None:
    """Try to extract the user's email signature from their most recent sent email.
    Returns an HTML string of the signature block, or None if not found.
    """
    import re
    try:
        token = get_access_token()
        url = (f'{GRAPH_BASE}/users/{urllib.parse.quote(user_email)}/mailFolders/SentItems/messages'
               f'?$top=1&$select=body&$orderby=sentDateTime%20desc')
        req = urllib.request.Request(url, headers={
            'Authorization': f'Bearer {token}',
            'Accept': 'application/json',
        })
        with urllib.request.urlopen(req, timeout=10) as resp:
            data = json.loads(resp.read())
        messages = data.get('value', [])
        if not messages:
            return None
        body_html = messages[0].get('body', {}).get('content', '')
        if not body_html:
            return None
        # Outlook Desktop embeds signatures in <div id="Signature">
        sig_match = re.search(
            r'(<div[^>]+id=["\']Signature["\'][^>]*>.*?</div>)',
            body_html, re.IGNORECASE | re.DOTALL
        )
        if sig_match:
            return sig_match.group(1)
        # Fallback: class-based signature divs
        sig_match = re.search(
            r'(<div[^>]+class=["\'][^"\']*signature[^"\']*["\'][^>]*>.*?</div>)',
            body_html, re.IGNORECASE | re.DOTALL
        )
        if sig_match:
            return sig_match.group(1)
        return None
    except Exception as e:
        print(f'[Graph] get_user_signature error: {e}')
        return None


def olly_mail_context(user_email: str, query: str = None) -> str:
    """Get recent mail or search results formatted for Olly's system prompt."""
    try:
        if query:
            emails = search_user_emails(user_email, query, count=8)
            header = f'EMAIL SEARCH for "{query}" ({len(emails)} results):'
        else:
            emails = list_user_emails(user_email, count=8)
            header = f'RECENT INBOX ({len(emails)} messages):'
        if not emails:
            return f'OUTLOOK MAIL: No emails found{f" for query: {query}" if query else ""}.\n'
        lines = [header]
        for e in emails:
            unread = ' [UNREAD]' if not e['is_read'] else ''
            lines.append(f'- [{e["received"]}]{unread} From: {e["from_name"] or e["from"]} | Subject: {e["subject"]}')
            if e['preview']:
                lines.append(f'  Preview: {e["preview"][:150]}')
        return '\n'.join(lines) + '\n'
    except Exception as e:
        return f'[Mail context error: {e}]\n'


# ── Mail Management ───────────────────────────────────────────────────────────

def _graph_patch(path: str, payload: dict) -> dict:
    """PATCH a Graph API endpoint and return parsed JSON."""
    url = path if path.startswith('http') else f'{GRAPH_BASE}{path}'
    token = get_access_token()
    data = json.dumps(payload).encode()
    req = urllib.request.Request(url, data=data, headers={
        'Authorization': f'Bearer {token}',
        'Content-Type': 'application/json',
        'Accept': 'application/json',
    }, method='PATCH')
    with urllib.request.urlopen(req, timeout=20) as resp:
        body = resp.read()
        return json.loads(body) if body else {}


def _graph_delete(path: str) -> bool:
    """DELETE a Graph API resource. Returns True on success."""
    url = path if path.startswith('http') else f'{GRAPH_BASE}{path}'
    token = get_access_token()
    req = urllib.request.Request(url, headers={
        'Authorization': f'Bearer {token}',
    }, method='DELETE')
    try:
        with urllib.request.urlopen(req, timeout=20) as resp:
            return resp.status in (200, 204)
    except Exception:
        return False


def list_mail_folders(user_email: str) -> list[dict]:
    """List all mail folders for a user."""
    try:
        result = _graph(
            f'/users/{urllib.parse.quote(user_email)}/mailFolders',
            {'$select': 'id,displayName,totalItemCount,unreadItemCount', '$top': 50}
        )
        return [{'id': f['id'], 'name': f.get('displayName', ''), 'total': f.get('totalItemCount', 0), 'unread': f.get('unreadItemCount', 0)}
                for f in result.get('value', [])]
    except Exception as e:
        print(f'[Graph] list_mail_folders error: {e}')
        return []


def get_mail_folder_id_by_name(user_email: str, folder_name: str) -> str | None:
    """Return the ID of a top-level mail folder by displayName, or None."""
    try:
        escaped = folder_name.replace("'", "''")
        result = _graph(
            f'/users/{urllib.parse.quote(user_email)}/mailFolders',
            {'$filter': f"displayName eq '{escaped}'", '$select': 'id,displayName', '$top': 1}
        )
        values = result.get('value', [])
        return values[0]['id'] if values else None
    except Exception as e:
        print(f'[Graph] get_mail_folder_id_by_name error: {e}')
        return None


def list_messages_by_subject(user_email: str, folder_id: str,
                             subject_substring: str, count: int = 100) -> list[dict]:
    """List messages in a folder whose subject contains the given substring."""
    try:
        escaped = subject_substring.replace("'", "''")
        result = _graph(
            f'/users/{urllib.parse.quote(user_email)}/mailFolders/{folder_id}/messages',
            {
                '$filter': f"contains(subject, '{escaped}')",
                '$select': 'id,subject,receivedDateTime',
                '$top': count,
            },
        )
        return [
            {'id': m['id'], 'subject': m.get('subject', ''), 'received': m.get('receivedDateTime', '')}
            for m in result.get('value', [])
        ]
    except Exception as e:
        print(f'[Graph] list_messages_by_subject error: {e}')
        return []


def create_mail_folder(user_email: str, folder_name: str, parent_folder_id: str = None) -> dict | None:
    """Create a new mail folder, optionally as a child of another folder."""
    try:
        if parent_folder_id:
            path = f'/users/{urllib.parse.quote(user_email)}/mailFolders/{parent_folder_id}/childFolders'
        else:
            path = f'/users/{urllib.parse.quote(user_email)}/mailFolders'
        result = _graph_post(path, {'displayName': folder_name})
        return {'id': result.get('id', ''), 'name': result.get('displayName', folder_name)}
    except Exception as e:
        print(f'[Graph] create_mail_folder error: {e}')
        return None


def move_message(user_email: str, message_id: str, destination_folder_id: str) -> bool:
    """Move a message to a folder."""
    try:
        _graph_post(
            f'/users/{urllib.parse.quote(user_email)}/messages/{message_id}/move',
            {'destinationId': destination_folder_id}
        )
        return True
    except Exception as e:
        print(f'[Graph] move_message error: {e}')
        return False


def mark_message_read(user_email: str, message_id: str, is_read: bool = True) -> bool:
    """Mark a message as read or unread."""
    try:
        _graph_patch(
            f'/users/{urllib.parse.quote(user_email)}/messages/{message_id}',
            {'isRead': is_read}
        )
        return True
    except Exception as e:
        print(f'[Graph] mark_message_read error: {e}')
        return False


def delete_message(user_email: str, message_id: str) -> bool:
    """Move a message to Deleted Items (soft delete)."""
    try:
        _graph_post(
            f'/users/{urllib.parse.quote(user_email)}/messages/{message_id}/move',
            {'destinationId': 'deleteditems'}
        )
        return True
    except Exception as e:
        print(f'[Graph] delete_message error: {e}')
        return False


def bulk_mark_read(user_email: str, folder: str = 'inbox', sender_filter: str = None,
                   subject_filter: str = None, count: int = 50) -> dict:
    """Mark multiple messages as read, optionally filtered by sender or subject."""
    try:
        params = {'$top': count, '$select': 'id,isRead,from,subject', '$filter': 'isRead eq false'}
        if sender_filter:
            params['$filter'] += f" and contains(from/emailAddress/address, '{sender_filter}')"
        result = _graph(f'/users/{urllib.parse.quote(user_email)}/mailFolders/{folder}/messages', params)
        messages = result.get('value', [])
        marked = 0
        for m in messages:
            if mark_message_read(user_email, m['id'], True):
                marked += 1
        return {'marked': marked, 'total': len(messages)}
    except Exception as e:
        print(f'[Graph] bulk_mark_read error: {e}')
        return {'marked': 0, 'total': 0, 'error': str(e)}


def bulk_move_by_sender(user_email: str, sender_email: str, destination_folder_id: str,
                        count: int = 50) -> dict:
    """Move all emails from a specific sender to a folder."""
    try:
        encoded_sender = sender_email.replace("'", "''")
        result = _graph(
            f'/users/{urllib.parse.quote(user_email)}/messages',
            {'$filter': f"from/emailAddress/address eq '{encoded_sender}'",
             '$top': count, '$select': 'id,subject,from'}
        )
        messages = result.get('value', [])
        moved = 0
        for m in messages:
            if move_message(user_email, m['id'], destination_folder_id):
                moved += 1
        return {'moved': moved, 'total': len(messages)}
    except Exception as e:
        print(f'[Graph] bulk_move_by_sender error: {e}')
        return {'moved': 0, 'total': 0, 'error': str(e)}


def get_inbox_summary(user_email: str) -> dict:
    """Get a summary of the inbox — unread count, top senders, folder list."""
    try:
        folders = list_mail_folders(user_email)
        inbox = next((f for f in folders if f['name'].lower() == 'inbox'), None)
        unread_emails = list_user_emails(user_email, folder='inbox', count=50)
        unread = [e for e in unread_emails if not e['is_read']]

        # Count by sender
        sender_counts = {}
        for e in unread:
            s = e.get('from_name') or e.get('from', 'Unknown')
            sender_counts[s] = sender_counts.get(s, 0) + 1
        top_senders = sorted(sender_counts.items(), key=lambda x: x[1], reverse=True)[:8]

        return {
            'inbox_total': inbox['total'] if inbox else 0,
            'inbox_unread': inbox['unread'] if inbox else 0,
            'folders': folders,
            'top_unread_senders': top_senders,
        }
    except Exception as e:
        print(f'[Graph] get_inbox_summary error: {e}')
        return {}


def olly_inbox_summary(user_email: str) -> str:
    """Format inbox summary for Olly's system prompt."""
    try:
        summary = get_inbox_summary(user_email)
        if not summary:
            return 'INBOX SUMMARY: Could not retrieve inbox data.\n'
        lines = [f'INBOX SUMMARY:',
                 f'- Total messages: {summary.get("inbox_total", 0):,}',
                 f'- Unread: {summary.get("inbox_unread", 0):,}']
        if summary.get('top_unread_senders'):
            lines.append('- Top unread senders:')
            for name, count in summary['top_unread_senders']:
                lines.append(f'    {name}: {count} unread')
        if summary.get('folders'):
            lines.append('- Folders:')
            for f in summary['folders'][:10]:
                lines.append(f'    {f["name"]}: {f["total"]} total, {f["unread"]} unread')
        lines.append('\nINSTRUCTIONS: You can help the user organize their inbox. Actions available: mark as read, move to folder, delete, create folder, bulk-move by sender. Always confirm before bulk deleting. Use the /ai-inbox-action/ endpoint for all actions.\n')
        return '\n'.join(lines) + '\n'
    except Exception as e:
        return f'[Inbox summary error: {e}]\n'


# ── Calendar ──────────────────────────────────────────────────────────────────

def get_next_event(user_email: str, subject_match: str, lookahead_days: int = 14) -> dict | None:
    """Return the next upcoming non-cancelled event matching *subject_match*.

    Scans from now through ``now + lookahead_days`` and returns the FIRST event
    whose end_dt is still in the future.  This lets the daily-focus dispatcher
    skip past meetings that have already ended today and roll forward to the
    next scheduled occurrence on a weekday (e.g. Monday afternoon → Tuesday's
    meeting, since Daily Focus only runs Tue-Fri).
    """
    try:
        from datetime import datetime, timedelta, timezone as _tz
        now_utc = datetime.now(_tz.utc)
        end_window = now_utc + timedelta(days=lookahead_days)
        start_str = now_utc.strftime('%Y-%m-%dT%H:%M:%S')
        end_str   = end_window.strftime('%Y-%m-%dT%H:%M:%S')
        url = (
            f'{GRAPH_BASE}/users/{urllib.parse.quote(user_email)}/calendarView'
            f'?startDateTime={urllib.parse.quote(start_str)}'
            f'&endDateTime={urllib.parse.quote(end_str)}'
            f'&$select=id,subject,start,end,isCancelled,body,attendees'
            f'&$orderby=start/dateTime'
            f'&$top=100'
        )
        token = get_access_token()
        req = urllib.request.Request(url, headers={
            'Authorization': f'Bearer {token}',
            'Accept': 'application/json',
            'Prefer': 'outlook.timezone="Central Standard Time"',
        })
        with urllib.request.urlopen(req, timeout=20) as resp:
            result = json.loads(resp.read())
        for event in result.get('value', []):
            if event.get('subject') != subject_match:
                continue
            if event.get('isCancelled', False):
                continue
            # End-time guard: skip events that have already ended.
            end_iso = event.get('end', {}).get('dateTime')
            if end_iso:
                try:
                    end_dt = datetime.fromisoformat(end_iso.split('.')[0]).replace(tzinfo=_tz.utc)
                    if end_dt <= now_utc:
                        continue
                except ValueError:
                    pass
            return event
        return None
    except Exception as e:
        print(f'[Graph] get_next_event error: {e}')
        return None


def get_event_on_date(user_email: str, target_date, subject_match: str) -> dict | None:
    """Return the first non-cancelled calendar event matching *subject_match* on *target_date*.

    Uses a calendarView query scoped to the user's timezone (Central Standard Time)
    so the day-boundary window aligns with local time, not UTC.  Returns None if
    no matching event is found or on any error.
    """
    try:
        from datetime import datetime
        start_str = f'{target_date.strftime("%Y-%m-%d")}T00:00:00'
        end_str   = f'{target_date.strftime("%Y-%m-%d")}T23:59:59'
        url = (
            f'{GRAPH_BASE}/users/{urllib.parse.quote(user_email)}/calendarView'
            f'?startDateTime={urllib.parse.quote(start_str)}'
            f'&endDateTime={urllib.parse.quote(end_str)}'
            f'&$select=id,subject,start,end,isCancelled,body,attendees'
            f'&$top=50'
        )
        token = get_access_token()
        req = urllib.request.Request(url, headers={
            'Authorization': f'Bearer {token}',
            'Accept': 'application/json',
            'Prefer': 'outlook.timezone="Central Standard Time"',
        })
        with urllib.request.urlopen(req, timeout=20) as resp:
            result = json.loads(resp.read())
        for event in result.get('value', []):
            if event.get('subject') == subject_match and not event.get('isCancelled', False):
                return event
        return None
    except Exception as e:
        print(f'[Graph] get_event_on_date error: {e}')
        return None


def update_calendar_event_body(user_email: str, event_id: str, html_body: str) -> bool:
    """PATCH the body of a calendar event owned by *user_email*.

    Returns True on success, False on any error (exception is logged).
    """
    try:
        _graph_patch(
            f'/users/{urllib.parse.quote(user_email)}/events/{event_id}',
            {'body': {'contentType': 'HTML', 'content': html_body}},
        )
        return True
    except Exception as e:
        print(f'[Graph] update_calendar_event_body error: {e}')
        return False


def list_user_events(user_email: str, days: int = 7) -> list[dict]:
    """List upcoming calendar events for a user (next N days)."""
    try:
        from datetime import datetime, timezone, timedelta
        now = datetime.now(timezone.utc)
        end = now + timedelta(days=days)
        start_str = now.strftime('%Y-%m-%dT%H:%M:%SZ')
        end_str = end.strftime('%Y-%m-%dT%H:%M:%SZ')
        result = _graph(
            f'/users/{urllib.parse.quote(user_email)}/calendarView',
            {'startDateTime': start_str, 'endDateTime': end_str,
             '$top': 20, '$select': 'id,subject,start,end,location,organizer,attendees,isOnlineMeeting,onlineMeetingUrl,bodyPreview',
             '$orderby': 'start/dateTime'}
        )
        out = []
        for e in result.get('value', []):
            attendees = [a.get('emailAddress', {}).get('name', '') or a.get('emailAddress', {}).get('address', '')
                         for a in e.get('attendees', [])[:5]]
            out.append({
                'id': e.get('id', ''),
                'subject': e.get('subject', '(no subject)'),
                'start': e.get('start', {}).get('dateTime', '')[:16].replace('T', ' '),
                'end': e.get('end', {}).get('dateTime', '')[:16].replace('T', ' '),
                'location': e.get('location', {}).get('displayName', ''),
                'organizer': e.get('organizer', {}).get('emailAddress', {}).get('name', ''),
                'attendees': attendees,
                'is_online': e.get('isOnlineMeeting', False),
                'meeting_url': e.get('onlineMeetingUrl', ''),
                'preview': e.get('bodyPreview', '')[:150],
            })
        return out
    except Exception as e:
        print(f'[Graph] list_user_events error: {e}')
        return []


def create_calendar_event(user_email: str, subject: str, start_iso: str, end_iso: str,
                           attendees: list = None, location: str = '', body: str = '',
                           is_online: bool = False) -> dict | None:
    """Create a calendar event for a user. start_iso/end_iso in ISO 8601 format."""
    try:
        attendee_list = [
            {'emailAddress': {'address': a if '@' in a else a, 'name': a}, 'type': 'required'}
            for a in (attendees or [])
        ]
        payload = {
            'subject': subject,
            'start': {'dateTime': start_iso, 'timeZone': 'Central Standard Time'},
            'end': {'dateTime': end_iso, 'timeZone': 'Central Standard Time'},
            'location': {'displayName': location},
            'body': {'contentType': 'HTML', 'content': body or subject},
            'attendees': attendee_list,
            'isOnlineMeeting': is_online,
            'onlineMeetingProvider': 'teamsForBusiness' if is_online else 'unknown',
        }
        result = _graph_post(f'/users/{urllib.parse.quote(user_email)}/events', payload)
        return {
            'id': result.get('id', ''),
            'subject': result.get('subject', subject),
            'start': result.get('start', {}).get('dateTime', start_iso),
            'webLink': result.get('webLink', ''),
        }
    except Exception as e:
        print(f'[Graph] create_calendar_event error: {e}')
        return None


def create_calendar_reminder(
    user_email: str,
    subject: str,
    when_dt,
    *,
    duration_minutes: int = 30,
    body_html: str = '',
    reminder_minutes_before: int = 0,
    timezone: str = 'Central Standard Time',
    show_as: str = 'busy',
    sensitivity: str = 'normal',
) -> dict | None:
    """Create an Outlook calendar event with the reminder flag set ON.

    ``when_dt`` is a tz-aware ``datetime`` representing the local wall-clock
    time the reminder should fire. We strip the offset and pass it as a naive
    ISO string with the ``timeZone`` field set to ``timezone`` (a Windows
    timezone id like ``"Central Standard Time"``) — this matches the
    one-off pattern verified manually 2026-04-29 and the existing
    ``create_calendar_event`` precedent.

    Returns ``{'id': ..., 'webLink': ..., 'subject': ...}`` on success,
    ``None`` on failure (logged via stderr the same way ``send_mail`` does).
    """
    try:
        from datetime import timedelta

        end_dt = when_dt + timedelta(minutes=int(duration_minutes))
        # Naive ISO (no offset) — Graph uses the timeZone field for tz info.
        start_iso = when_dt.replace(tzinfo=None).isoformat(timespec='seconds')
        end_iso = end_dt.replace(tzinfo=None).isoformat(timespec='seconds')
        payload = {
            'subject': subject,
            'body': {'contentType': 'HTML', 'content': body_html or ''},
            'start': {'dateTime': start_iso, 'timeZone': timezone},
            'end': {'dateTime': end_iso, 'timeZone': timezone},
            'isReminderOn': True,
            'reminderMinutesBeforeStart': int(reminder_minutes_before),
            'showAs': show_as,
            'sensitivity': sensitivity,
            'categories': ['Olly Reminder'],
        }
        result = _graph_post(f'/users/{urllib.parse.quote(user_email)}/events', payload)
        return {
            'id': result.get('id', ''),
            'subject': result.get('subject', subject),
            'webLink': result.get('webLink', ''),
        }
    except Exception as e:
        # Tolerate the rare "category not allowed in this tenant" 400 by
        # retrying once without the categories field.
        msg = str(e)
        if 'categor' in msg.lower():
            try:
                payload.pop('categories', None)
                result = _graph_post(f'/users/{urllib.parse.quote(user_email)}/events', payload)
                return {
                    'id': result.get('id', ''),
                    'subject': result.get('subject', subject),
                    'webLink': result.get('webLink', ''),
                }
            except Exception as e2:
                print(f'[Graph] create_calendar_reminder error (retry without categories): {e2}')
                return None
        print(f'[Graph] create_calendar_reminder error: {e}')
        return None


def olly_calendar_context(user_email: str, days: int = 7) -> str:
    """Get upcoming calendar events formatted for Olly's system prompt."""
    try:
        events = list_user_events(user_email, days=days)
        if not events:
            return f'CALENDAR: No upcoming events in the next {days} days.\n'
        lines = [f'UPCOMING CALENDAR ({len(events)} events, next {days} days):']
        for e in events:
            online = ' [Teams]' if e['is_online'] else ''
            loc = f' @ {e["location"]}' if e['location'] else ''
            attendees_str = f' | Attendees: {", ".join(e["attendees"][:3])}' if e['attendees'] else ''
            lines.append(f'- {e["start"]} → {e["end"].split(" ")[1] if " " in e["end"] else e["end"]}{online}{loc}')
            lines.append(f'  {e["subject"]}{attendees_str}')
            if e['meeting_url']:
                lines.append(f'  Join: {e["meeting_url"]}')
        return '\n'.join(lines) + '\n'
    except Exception as e:
        return f'[Calendar context error: {e}]\n'


# ── Teams ─────────────────────────────────────────────────────────────────────

def list_user_teams(user_email: str) -> list[dict]:
    """List Teams the user is a member of."""
    try:
        result = _graph(
            f'/users/{urllib.parse.quote(user_email)}/joinedTeams',
            {'$select': 'id,displayName,description'}
        )
        return [{'id': t['id'], 'name': t.get('displayName', ''), 'description': t.get('description', '')}
                for t in result.get('value', [])]
    except Exception as e:
        print(f'[Graph] list_user_teams error: {e}')
        return []


def list_team_channels(team_id: str) -> list[dict]:
    """List channels in a Team."""
    try:
        result = _graph(f'/teams/{team_id}/channels', {'$select': 'id,displayName,description'})
        return [{'id': c['id'], 'name': c.get('displayName', ''), 'description': c.get('description', '')}
                for c in result.get('value', [])]
    except Exception as e:
        print(f'[Graph] list_team_channels error: {e}')
        return []


def get_channel_messages(team_id: str, channel_id: str, count: int = 15) -> list[dict]:
    """Get recent messages from a Teams channel."""
    try:
        result = _graph(
            f'/teams/{team_id}/channels/{channel_id}/messages',
            {'$top': count, '$select': 'id,from,body,createdDateTime,subject'}
        )
        out = []
        for m in result.get('value', []):
            body_content = m.get('body', {}).get('content', '')
            # Strip HTML tags from body
            import re as _re
            body_text = _re.sub(r'<[^>]+>', ' ', body_content).strip()[:300]
            out.append({
                'id': m.get('id', ''),
                'from': m.get('from', {}).get('user', {}).get('displayName', 'Unknown'),
                'created': m.get('createdDateTime', '')[:16].replace('T', ' '),
                'subject': m.get('subject', ''),
                'body': body_text,
            })
        return out
    except Exception as e:
        print(f'[Graph] get_channel_messages error: {e}')
        return []


def create_group_chat(topic: str, member_emails: list[str]) -> dict:
    """Create a named group chat in Teams.

    Returns {'id': chat_id} on success.
    member_emails: list of user emails to add (app + these users).
    """
    try:
        # Look up user IDs from emails
        members = []
        for email in member_emails:
            user_data = _graph(f'/users/{urllib.parse.quote(email)}', {'$select': 'id'})
            uid = user_data.get('id')
            if not uid:
                print(f'[Graph] create_group_chat: could not resolve {email}')
                continue
            members.append({
                '@odata.type': '#microsoft.graph.aadUserConversationMember',
                'roles': ['owner'],
                'user@odata.bind': f"https://graph.microsoft.com/v1.0/users('{uid}')",
            })
        if len(members) < 2:
            print('[Graph] create_group_chat: need at least 2 members')
            return {}
        payload = {
            'chatType': 'group',
            'topic': topic,
            'members': members,
        }
        result = _graph_post('/chats', payload)
        return {'id': result.get('id', '')}
    except Exception as e:
        print(f'[Graph] create_group_chat error: {e}')
        return {}


def send_chat_message(chat_id: str, body_html: str, importance: str = 'normal') -> dict:
    """Send a message to a Teams chat (group or 1:1).

    importance: 'normal', 'urgent', or 'high'.
    Returns {'id': message_id} on success.
    """
    try:
        payload = {
            'body': {
                'contentType': 'html',
                'content': body_html,
            },
            'importance': importance,
        }
        result = _graph_post(f'/chats/{chat_id}/messages', payload)
        return {'id': result.get('id', '')}
    except Exception as e:
        print(f'[Graph] send_chat_message error: {e}')
        return {}


def send_channel_message(team_id: str, channel_id: str, body_html: str, importance: str = 'normal') -> dict:
    """Send a message to a Teams channel.

    importance: 'normal', 'urgent', or 'high'.
    Returns {'id': message_id} on success.
    """
    try:
        payload = {
            'body': {
                'contentType': 'html',
                'content': body_html,
            },
            'importance': importance,
        }
        result = _graph_post(f'/teams/{team_id}/channels/{channel_id}/messages', payload)
        return {'id': result.get('id', '')}
    except Exception as e:
        print(f'[Graph] send_channel_message error: {e}')
        return {}


def list_user_chats(user_email: str, top: int = 50) -> list[dict]:
    """List a user's recent Teams chats (1:1 and group)."""
    try:
        result = _graph(
            f'/users/{urllib.parse.quote(user_email)}/chats',
            {'$top': top, '$select': 'id,topic,chatType,lastUpdatedDateTime'}
        )
        return [{'id': c['id'], 'topic': c.get('topic') or '', 'type': c.get('chatType', ''),
                 'updated': c.get('lastUpdatedDateTime', '')}
                for c in result.get('value', [])]
    except Exception as e:
        print(f'[Graph] list_user_chats error: {e}')
        return []


def get_chat_messages(chat_id: str, count: int = 20) -> list[dict]:
    """Get recent messages from a Teams chat (1:1 or group)."""
    try:
        import re as _re
        result = _graph(
            f'/chats/{chat_id}/messages',
            {'$top': count, '$orderby': 'createdDateTime desc',
             '$select': 'id,from,body,createdDateTime'}
        )
        out = []
        for m in result.get('value', []):
            body_content = m.get('body', {}).get('content', '')
            body_text = _re.sub(r'<[^>]+>', ' ', body_content).strip()[:500]
            if not body_text:
                continue
            # from can be user or application
            _from_obj = m.get('from') or {}
            _from_name = (
                (_from_obj.get('user') or {}).get('displayName')
                or (_from_obj.get('application') or {}).get('displayName')
                or 'Unknown'
            )
            out.append({
                'id': m.get('id', ''),
                'from': _from_name,
                'created': m.get('createdDateTime', '')[:19].replace('T', ' '),
                'body': body_text,
            })
        return list(reversed(out))  # chronological order
    except Exception as e:
        print(f'[Graph] get_chat_messages error: {e}')
        return []


def find_or_create_olly_chat(user_email: str) -> str:
    """Find the 'Olly - AI' Teams chat for a user, or create it.

    Returns the chat_id string, or '' on failure.
    The chat is a group chat with the user as member, topic = 'Olly - AI'.
    """
    # 1. Check Django cache first
    from django.core.cache import cache
    _cache_key = f'olly_chat_id_{user_email}'
    _cached = cache.get(_cache_key)
    if _cached:
        return _cached

    # 2. Search user's existing chats for one with topic 'Olly - AI'
    chats = list_user_chats(user_email, top=50)
    for c in chats:
        if c['topic'].strip().lower() == 'olly - ai':
            cache.set(_cache_key, c['id'], 60 * 60 * 24)  # cache 24h
            return c['id']

    # 3. Not found — create it. Group chats need ≥2 members.
    #    Add the user + a second known user (service/admin account) so
    #    the topic can be set. The app sends messages as itself.
    #    If only one user resolves, try creating anyway (Graph may allow it).
    _service_email = 'nehal.patel@olympusproperty.com'
    _members = [user_email]
    if user_email.lower() != _service_email.lower():
        _members.append(_service_email)
    result = create_group_chat(topic='Olly - AI', member_emails=_members)
    chat_id = result.get('id', '')
    if chat_id:
        cache.set(_cache_key, chat_id, 60 * 60 * 24)
        # Send welcome message
        send_chat_message(chat_id, (
            '<b>Olly - AI</b> is ready! 🎙️<br><br>'
            'You can paste URLs here for me to monitor, or leave me messages '
            'and I\'ll pick them up next time I check in.<br><br>'
            'Just say <b>"Hey Olly, check your Teams"</b> on the web app '
            'to have me read and respond to anything here.'
        ))
    return chat_id


def get_olly_chat_unread(user_email: str, since_minutes: int = 180) -> list[dict]:
    """Get messages from the Olly-AI chat that are recent and from the user (not the app).

    Returns messages from the last `since_minutes` minutes, excluding app-sent messages.
    """
    chat_id = find_or_create_olly_chat(user_email)
    if not chat_id:
        return []
    messages = get_chat_messages(chat_id, count=30)
    if not messages:
        return []

    # Filter to user messages only (exclude app-sent / Olly-sent)
    from datetime import datetime, timezone, timedelta
    cutoff = datetime.now(timezone.utc) - timedelta(minutes=since_minutes)
    user_msgs = []
    for m in messages:
        # Skip messages from the app itself
        if m['from'] in ('Olly - AI', 'Unknown', 'OlympusPropertyDashboard'):
            continue
        # Check recency
        try:
            msg_time = datetime.fromisoformat(m['created'].replace(' ', 'T') + '+00:00')
            if msg_time > cutoff:
                user_msgs.append(m)
        except (ValueError, TypeError):
            user_msgs.append(m)  # include if we can't parse time
    return user_msgs


def olly_teams_context(user_email: str, query: str = None) -> str:
    """Get Teams context (user's teams + channel messages) for Olly's system prompt."""
    try:
        teams = list_user_teams(user_email)
        if not teams:
            return 'MICROSOFT TEAMS: No teams found for this user.\n'
        lines = [f'MICROSOFT TEAMS — {len(teams)} team(s):']
        for t in teams[:5]:
            lines.append(f'- {t["name"]} (id: {t["id"]})')
            channels = list_team_channels(t['id'])
            for ch in channels[:4]:
                lines.append(f'    #{ch["name"]} (id: {ch["id"]})')
                # If query matches channel name, pull recent messages
                if query and any(word in ch['name'].lower() for word in query.lower().split()):
                    msgs = get_channel_messages(t['id'], ch['id'], count=10)
                    for msg in msgs:
                        lines.append(f'      [{msg["created"]}] {msg["from"]}: {msg["body"][:150]}')
        return '\n'.join(lines) + '\n'
    except Exception as e:
        return f'[Teams context error: {e}]\n'


# ── Project Tracker (OlyDev SharePoint List) ─────────────────────────────────

_OLYDEV_SITE_ID = 'olympusproperty.sharepoint.com,17eda965-adb9-4c52-8f49-13497087b1df,0dc50547-3490-4491-b735-62a7f38ade96'
_PROJECT_TRACKER_LIST_ID = '60e2d900-dcbe-47a0-bee8-f699d3c0a515'
_ISSUE_TRACKER_LIST_ID = '65adb7d1-831c-49bb-96ba-565543abee3b'
_FIELDS = 'Title,Description,Category0,Progress,Priority,StartDate,DueDate,Notes,id'


def list_projects(progress_filter: str = None) -> list[dict]:
    """Return all projects from the OlyDev Project Tracker.

    progress_filter: one of 'In progress', 'Testing', 'Completed', 'Not started'
    """
    try:
        url = (f'{GRAPH_BASE}/sites/{_OLYDEV_SITE_ID}/lists/{_PROJECT_TRACKER_LIST_ID}'
               f'/items?expand=fields(select={_FIELDS})&$top=100')
        data = _graph_get(url)
        projects = []
        for item in data.get('value', []):
            f = item.get('fields', {})
            if not f.get('Title'):
                continue
            proj = {
                'id': item['id'],
                'name': f.get('Title', ''),
                'description': f.get('Description', ''),
                'category': f.get('Category0', ''),
                'progress': f.get('Progress', ''),
                'priority': f.get('Priority', ''),
                'start_date': (f.get('StartDate') or '')[:10],
                'due_date': (f.get('DueDate') or '')[:10],
                'notes': f.get('Notes', ''),
            }
            if progress_filter and proj['progress'].lower() != progress_filter.lower():
                continue
            projects.append(proj)
        return projects
    except Exception as e:
        print(f'[Graph] list_projects error: {e}')
        return []


def get_project_by_name(name: str) -> dict | None:
    """Find a project by partial name match."""
    projects = list_projects()
    name_lower = name.lower()
    # Exact match first
    for p in projects:
        if p['name'].lower() == name_lower:
            return p
    # Partial match
    for p in projects:
        if name_lower in p['name'].lower():
            return p
    return None


def update_project(item_id: str, fields: dict) -> bool:
    """Update a project tracker item. fields keys: Progress, Priority, Notes, DueDate."""
    try:
        url = f'{GRAPH_BASE}/sites/{_OLYDEV_SITE_ID}/lists/{_PROJECT_TRACKER_LIST_ID}/items/{item_id}/fields'
        _graph_patch(url, fields)
        return True
    except Exception as e:
        print(f'[Graph] update_project error: {e}')
        return False


def create_project(name: str, description: str = '', category: str = 'Automation / Re...',
                   priority: str = 'Medium', progress: str = 'Not started', notes: str = '') -> dict | None:
    """Create a new project in the OlyDev Project Tracker."""
    try:
        url = f'{GRAPH_BASE}/sites/{_OLYDEV_SITE_ID}/lists/{_PROJECT_TRACKER_LIST_ID}/items'
        payload = {'fields': {
            'Title': name,
            'Description': description,
            'Category0': category,
            'Priority': priority,
            'Progress': progress,
            'Notes': notes,
        }}
        result = _graph_post(url, payload)
        return result
    except Exception as e:
        print(f'[Graph] create_project error: {e}')
        return None


def olly_project_context(query: str = None) -> str:
    """Build a project tracker summary for Olly's system prompt."""
    try:
        projects = list_projects()
        if not projects:
            return 'PROJECT TRACKER: No projects found.\n'

        lines = [f'OLYDEV PROJECT TRACKER — {len(projects)} projects:']
        lines.append('Priority | Progress     | Project Name')
        lines.append('---------|--------------|' + '-' * 50)

        # Group by progress
        order = ['In progress', 'Testing', 'Not started', 'Completed']
        grouped = {s: [] for s in order}
        for p in projects:
            bucket = p['progress'] if p['progress'] in grouped else 'Not started'
            grouped[bucket].append(p)

        for status in order:
            for p in grouped[status]:
                due = f' (due {p["due_date"]})' if p['due_date'] else ''
                lines.append(f'{p["priority"]:8} | {p["progress"]:12} | {p["name"]}{due}')
                if query and any(w in p['name'].lower() for w in query.lower().split() if len(w) > 3):
                    if p['description']:
                        lines.append(f'           |              |   Desc: {p["description"][:200]}')
                    if p['notes']:
                        lines.append(f'           |              |   Notes: {p["notes"][:200]}')

        lines.append('')
        lines.append('You can update project status, priority, notes, or due dates.')
        lines.append('You can create new projects or find details on any project.')
        return '\n'.join(lines) + '\n'
    except Exception as e:
        return f'[Project context error: {e}]\n'


# Phase → Progress mapping for the full automation lifecycle
_PHASE_PROGRESS = {
    'initiating':  'Not started',
    'planning':    'In progress',
    'executing':   'In progress',
    'recording':   'In progress',
    'testing':     'Testing',
    'verified':    'Testing',
    'completed':   'Completed',
}

_PHASE_NOTES = {
    'initiating':  'Project initiated by Olly — gathering requirements.',
    'planning':    'Planning phase — steps mapped, credentials identified.',
    'executing':   'Executing — recording automation steps.',
    'recording':   'Recording session active — capturing Selenium steps.',
    'testing':     'Testing — Olly running step-by-step verification.',
    'verified':    'Verified — all steps passed. Ready to save.',
    'completed':   'Completed — script verified and saved.',
}


def advance_project_phase(item_id: str, phase: str) -> bool:
    """Move a project to the next lifecycle phase, updating Progress and Notes."""
    progress = _PHASE_PROGRESS.get(phase, 'In progress')
    notes = _PHASE_NOTES.get(phase, f'Phase: {phase}')
    return update_project(item_id, {'Progress': progress, 'Notes': notes})


def create_project_full(name: str, description: str = '', system: str = '',
                        priority: str = 'Medium', phase: str = 'initiating') -> dict | None:
    """Create a project and set its initial phase. Returns the created item or None."""
    notes = _PHASE_NOTES.get(phase, '')
    full_desc = description
    if system:
        full_desc = f'[{system}] {description}' if description else f'Automation for {system}'
    result = create_project(
        name=name,
        description=full_desc,
        priority=priority,
        progress=_PHASE_PROGRESS.get(phase, 'Not started'),
        notes=notes,
    )
    return result


# ── Claude reply-loop helpers ─────────────────────────────────────────────────

def get_message_body(user_email: str, message_id: str) -> dict | None:
    """Fetch full message content (body HTML/text + metadata) for a single message.
    Returns dict with keys: id, subject, from, received, body_html, body_text,
    conversation_id, is_read. Returns None on failure."""
    try:
        m = _graph(
            f'/users/{urllib.parse.quote(user_email)}/messages/{message_id}',
            {'$select': 'id,subject,from,toRecipients,receivedDateTime,body,conversationId,isRead'}
        )
        body = m.get('body') or {}
        ctype = body.get('contentType', '')
        content = body.get('content', '') or ''
        return {
            'id': m.get('id', ''),
            'subject': m.get('subject', '') or '',
            'from': (m.get('from') or {}).get('emailAddress', {}).get('address', ''),
            'received': m.get('receivedDateTime', '') or '',
            'body_html': content if ctype == 'html' else '',
            'body_text': content if ctype == 'text' else '',
            'conversation_id': m.get('conversationId', '') or '',
            'is_read': bool(m.get('isRead', False)),
        }
    except Exception as e:
        print(f'[Graph] get_message_body error: {e}')
        return None


def list_claude_replies_since(user_email: str, watermark_iso: str,
                               folder_id: str = 'inbox',
                               max_results: int = 500) -> list[dict]:
    """List messages in a folder with receivedDateTime >= watermark.

    Graph $filter does NOT support contains() on subject for messages
    (returns 400), so caller must client-side filter by subject content.
    Pages via @odata.nextLink up to max_results.
    """
    path = f'/users/{urllib.parse.quote(user_email)}/mailFolders/{folder_id}/messages'
    params = {
        '$filter': f'receivedDateTime ge {watermark_iso}',
        '$orderby': 'receivedDateTime asc',
        '$select': 'id,subject,from,toRecipients,receivedDateTime,isRead,bodyPreview',
        '$top': 100,
    }
    out: list[dict] = []
    try:
        result = _graph(path, params)
        while True:
            for m in result.get('value', []):
                out.append({
                    'id': m.get('id', ''),
                    'subject': m.get('subject', '') or '',
                    'from': (m.get('from') or {}).get('emailAddress', {}).get('address', ''),
                    'received': (m.get('receivedDateTime', '') or '')[:16].replace('T', ' '),
                    'received_dt': m.get('receivedDateTime', '') or '',
                    'is_read': bool(m.get('isRead', True)),
                    'preview': (m.get('bodyPreview', '') or '')[:200],
                })
                if len(out) >= max_results:
                    return out
            next_link = result.get('@odata.nextLink')
            if not next_link:
                break
            result = _graph(next_link)
    except Exception as e:
        print(f'[Graph] list_claude_replies_since error: {e}')
    return out


def claude_subject(kind: str, slug: str, topic: str) -> str:
    """Canonical Claude→Theresa outbound subject format.

    Matches the slug-extraction regex in claude_reply_poller so replies
    to this subject are routable. Use this instead of manual formatting.

    Token `[Claude Pipeline]` is distinctive enough for Theresa's Outlook
    auto-move rule to target pipeline emails specifically without false
    positives from incidental `[Claude]` mentions (changed 2026-04-23).

    kind: 'Approval', 'Question', 'Blocker', 'Update', or 'Decision'.
    """
    return f'[Claude Pipeline] {kind}: {slug} — {topic}'


def create_inbox_rule(user_email: str, rule_name: str,
                       subject_contains: list[str],
                       move_to_folder_id: str,
                       sequence: int = 1) -> dict | None:
    """Create an Outlook inbox rule that auto-moves messages whose subject
    contains any of the given strings to the destination folder.

    Idempotent-safe wrapper: caller should check for existing rule first
    (via list_inbox_rules) to avoid duplicates.
    """
    payload = {
        'displayName': rule_name,
        'sequence': sequence,
        'isEnabled': True,
        'conditions': {
            'subjectContains': subject_contains,
        },
        'actions': {
            'moveToFolder': move_to_folder_id,
            'stopProcessingRules': True,
        },
    }
    try:
        result = _graph_post(
            f'/users/{urllib.parse.quote(user_email)}/mailFolders/inbox/messageRules',
            payload,
        )
        return {
            'id': result.get('id', ''),
            'name': result.get('displayName', rule_name),
            'enabled': result.get('isEnabled', False),
        }
    except Exception as e:
        print(f'[Graph] create_inbox_rule error: {e}')
        return None


def list_inbox_rules(user_email: str) -> list[dict]:
    """List inbox rules for the user's mailbox."""
    try:
        result = _graph(f'/users/{urllib.parse.quote(user_email)}/mailFolders/inbox/messageRules')
        return [{'id': r.get('id', ''),
                 'name': r.get('displayName', ''),
                 'enabled': r.get('isEnabled', False),
                 'conditions': r.get('conditions', {}),
                 'actions': r.get('actions', {})}
                for r in result.get('value', [])]
    except Exception as e:
        print(f'[Graph] list_inbox_rules error: {e}')
        return []
