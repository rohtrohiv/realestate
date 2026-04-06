"""
HappyFox API client for Olympus Olly AI.

Provides:
  - KB article search (by keyword)
  - KB article full-text retrieval
  - KB section listing
  - Ticket lookup (by ID or contact email)
"""
import json
import urllib.request
import urllib.parse
import base64
from django.conf import settings

HAPPYFOX_BASE = 'https://{subdomain}.happyfox.com/api/1.1/json'


def _get_credentials():
    api_key = getattr(settings, 'HAPPYFOX_API_KEY', '')
    auth_code = getattr(settings, 'HAPPYFOX_AUTH_CODE', '')
    subdomain = getattr(settings, 'HAPPYFOX_SUBDOMAIN', 'olympusproperty')
    if not api_key or not auth_code:
        raise RuntimeError('HappyFox credentials not configured (HAPPYFOX_API_KEY / HAPPYFOX_AUTH_CODE)')
    return api_key, auth_code, subdomain


def _happyfox(path: str, params: dict = None) -> dict:
    """GET a HappyFox API endpoint and return parsed JSON."""
    api_key, auth_code, subdomain = _get_credentials()
    base = HAPPYFOX_BASE.format(subdomain=subdomain)
    url = f'{base}{path}/'
    if params:
        url += '?' + urllib.parse.urlencode(params)

    # Basic auth: api_key:auth_code
    credentials = base64.b64encode(f'{api_key}:{auth_code}'.encode()).decode()
    req = urllib.request.Request(url, headers={
        'Authorization': f'Basic {credentials}',
        'Accept': 'application/json',
        'Content-Type': 'application/json',
    })
    with urllib.request.urlopen(req, timeout=20) as resp:
        return json.loads(resp.read())


# ── Knowledge Base ────────────────────────────────────────────────────────────

def search_kb_articles(query: str, size: int = 10) -> list[dict]:
    """
    Search HappyFox KB articles by keyword.
    Returns list of dicts: id, title, section, url, content_snippet
    """
    try:
        result = _happyfox('/kb/articles', {'size': 200})
        if isinstance(result, list):
            articles = result
        elif isinstance(result, dict):
            articles = result.get('data', result.get('articles', []))
        else:
            articles = []

        # Client-side keyword filtering (HappyFox API q param doesn't filter)
        terms = [t.lower() for t in query.split() if len(t) > 2]
        scored = []
        for a in articles:
            title = str(a.get('title', a.get('name', ''))).lower()
            body = _strip_html(str(a.get('contents', a.get('content', a.get('body', ''))))).lower()
            score = sum(2 if t in title else (1 if t in body else 0) for t in terms)
            if score > 0:
                scored.append((score, a))
        scored.sort(key=lambda x: x[0], reverse=True)

        out = []
        for _, a in scored[:size]:
            raw_body = str(a.get('contents', a.get('content', a.get('body', ''))))
            out.append({
                'id': a.get('id', ''),
                'title': a.get('title', a.get('name', '')),
                'section': a.get('section_name', a.get('section', {}).get('name', '') if isinstance(a.get('section'), dict) else str(a.get('section', ''))),
                'url': a.get('full_url', f"https://olympusproperty.happyfox.com/kb/article/{a.get('id', '')}/"),
                'snippet': _strip_html(raw_body)[:400],
            })
        return out
    except Exception as e:
        print(f'[HappyFox] search_kb_articles error: {e}')
        return []


def get_kb_article(article_id: int | str) -> dict | None:
    """
    Retrieve full content of a KB article by ID.
    Returns dict: id, title, section, url, content (full text)
    """
    try:
        a = _happyfox(f'/kb/article/{article_id}')
        return {
            'id': a.get('id', ''),
            'title': a.get('title', ''),
            'section': a.get('section_name', ''),
            'url': a.get('full_url', f"https://olympusproperty.happyfox.com/kb/article/{a.get('id', '')}/"),
            'content': _strip_html(str(a.get('contents', a.get('content', a.get('body', ''))))),
        }
    except Exception as e:
        print(f'[HappyFox] get_kb_article error: {e}')
        return None


def list_kb_sections() -> list[dict]:
    """List all KB sections/categories."""
    try:
        result = _happyfox('/kb/sections')
        sections = result.get('data', result) if isinstance(result, dict) else result
        if isinstance(sections, list):
            return [{'id': s.get('id'), 'name': s.get('name', '')} for s in sections]
        return []
    except Exception as e:
        print(f'[HappyFox] list_kb_sections error: {e}')
        return []


def list_kb_articles(section_id: int | str = None, page: int = 1, size: int = 20) -> list[dict]:
    """List KB articles, optionally filtered by section."""
    try:
        params = {'page': page, 'size': size}
        if section_id:
            params['section'] = section_id
        result = _happyfox('/kb/articles', params)
        if isinstance(result, list):
            articles = result
        elif isinstance(result, dict):
            articles = result.get('data', result.get('articles', []))
        else:
            articles = []
        return [{'id': a.get('id'), 'title': a.get('title', a.get('name', '')),
                 'section': a.get('section', {}).get('name', '') if isinstance(a.get('section'), dict) else ''} for a in articles]
    except Exception as e:
        print(f'[HappyFox] list_kb_articles error: {e}')
        return []


# ── Tickets ───────────────────────────────────────────────────────────────────

def get_ticket(ticket_id: int | str) -> dict | None:
    """Get a ticket by ID."""
    try:
        t = _happyfox(f'/tickets/{ticket_id}')
        return {
            'id': t.get('id'),
            'subject': t.get('subject', ''),
            'status': t.get('status', {}).get('name', '') if isinstance(t.get('status'), dict) else str(t.get('status', '')),
            'priority': t.get('priority', {}).get('name', '') if isinstance(t.get('priority'), dict) else str(t.get('priority', '')),
            'category': t.get('category', {}).get('name', '') if isinstance(t.get('category'), dict) else str(t.get('category', '')),
            'created_at': t.get('created_at', ''),
            'contact': t.get('user', {}).get('email', '') if isinstance(t.get('user'), dict) else '',
            'url': f"https://olympusproperty.happyfox.com/staff/ticket/{t.get('id')}/",
        }
    except Exception as e:
        print(f'[HappyFox] get_ticket error: {e}')
        return None


def search_tickets(query: str, size: int = 10) -> list[dict]:
    """Search tickets by keyword."""
    try:
        result = _happyfox('/tickets', {'q': query, 'size': size})
        tickets = result.get('data', [])
        out = []
        for t in tickets:
            out.append({
                'id': t.get('id'),
                'subject': t.get('subject', ''),
                'status': t.get('status', {}).get('name', '') if isinstance(t.get('status'), dict) else '',
                'contact': t.get('user', {}).get('email', '') if isinstance(t.get('user'), dict) else '',
                'url': f"https://olympusproperty.happyfox.com/staff/ticket/{t.get('id')}/",
            })
        return out
    except Exception as e:
        print(f'[HappyFox] search_tickets error: {e}')
        return []


# ── Olly helpers ──────────────────────────────────────────────────────────────

def _strip_html(text: str) -> str:
    """Remove HTML tags from a string."""
    import re
    clean = re.sub(r'<[^>]+>', ' ', text)
    clean = re.sub(r'&nbsp;', ' ', clean)
    clean = re.sub(r'&amp;', '&', clean)
    clean = re.sub(r'&lt;', '<', clean)
    clean = re.sub(r'&gt;', '>', clean)
    clean = re.sub(r'\s+', ' ', clean).strip()
    return clean


def olly_kb_search(query: str) -> str:
    """
    Search HappyFox KB for articles matching the query.
    Returns formatted string for Olly's system prompt.
    """
    articles = search_kb_articles(query, size=8)
    if not articles:
        return f'HAPPYFOX KB SEARCH for "{query}": No articles found.\n'
    lines = [f'HAPPYFOX KNOWLEDGE BASE — {len(articles)} article(s) found for "{query}":']
    for a in articles:
        lines.append(f'- [{a["section"]}] {a["title"]}')
        lines.append(f'  URL: {a["url"]}')
        if a["snippet"]:
            lines.append(f'  Preview: {a["snippet"][:200]}')
    lines.append('\nYou can offer to read the full content of any article above.')
    return '\n'.join(lines) + '\n'


def olly_kb_read(article_id: int | str) -> str:
    """
    Read a full KB article and return its content for Olly's context.
    """
    article = get_kb_article(article_id)
    if not article:
        return f'[Could not retrieve article {article_id}]\n'
    return (
        f'HAPPYFOX KB ARTICLE: {article["title"]}\n'
        f'Section: {article["section"]}\n'
        f'URL: {article["url"]}\n'
        f'---\n'
        f'{article["content"]}\n'
    )
