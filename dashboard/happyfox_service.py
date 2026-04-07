"""
HappyFox API client — fetches tickets and aggregates them for the dashboard.
Uses HTTP Basic Auth (API key = username, Auth code = password).
"""
import os
import requests
from collections import Counter, defaultdict
from datetime import datetime, timedelta
from functools import lru_cache

API_KEY   = os.getenv("HAPPYFOX_API_KEY", "")
AUTH_CODE  = os.getenv("HAPPYFOX_AUTH_CODE", "")
SUBDOMAIN  = os.getenv("HAPPYFOX_SUBDOMAIN", "olympusproperty")
BASE_URL   = f"https://{SUBDOMAIN}.happyfox.com/api/1.1/json"


def _get(endpoint, params=None):
    """Authenticated GET against the HappyFox REST API."""
    url = f"{BASE_URL}/{endpoint.lstrip('/')}"
    resp = requests.get(url, auth=(API_KEY, AUTH_CODE), params=params, timeout=30)
    resp.raise_for_status()
    return resp.json()


# ── Reference data (cached for the process lifetime) ─────────────────────────

@lru_cache(maxsize=1)
def get_categories():
    return {c["id"]: c["name"] for c in _get("categories/")}


@lru_cache(maxsize=1)
def get_statuses():
    rows = _get("statuses/")
    return {s["id"]: {"name": s["name"], "behavior": s.get("behavior", "")} for s in rows}


@lru_cache(maxsize=1)
def get_priorities():
    return {p["id"]: p["name"] for p in _get("priorities/")}


# ── Ticket fetching ──────────────────────────────────────────────────────────

def fetch_tickets(size=50, pages=None, since_days=None, category_id=None):
    """
    Yield individual ticket dicts from the HappyFox API.
    `pages`      – max pages to fetch (None = all).
    `since_days` – only tickets created in the last N days.
    `category_id`– filter by category.
    """
    page = 1
    fetched = 0
    while True:
        params = {"size": size, "page": page}
        if category_id:
            params["category"] = category_id
        if since_days:
            cutoff = (datetime.utcnow() - timedelta(days=since_days)).strftime("%Y-%m-%d %H:%M:%S")
            params["created-after"] = cutoff

        data = _get("tickets/", params=params)
        ticket_list = data.get("data", [])
        if not ticket_list:
            break

        for t in ticket_list:
            yield t
            fetched += 1

        page_info = data.get("page_info", {})
        if page_info.get("end_index", 0) >= page_info.get("last_index", 0):
            break
        page += 1
        if pages and page > pages:
            break


def _extract_property(ticket):
    """Pull the property name from the contact's custom field 'Property Code'."""
    user = ticket.get("user") or {}
    for cf in user.get("custom_fields", []):
        name = (cf.get("name") or "").lower()
        if "property" in name:
            val = cf.get("value")
            if val:
                return str(val).strip()
    return "Unknown"


def _parse_dt(dt_str):
    if not dt_str:
        return None
    for fmt in ("%Y-%m-%d %H:%M:%S", "%Y-%m-%dT%H:%M:%S"):
        try:
            return datetime.strptime(dt_str, fmt)
        except ValueError:
            continue
    return None


# ── Dashboard aggregation ─────────────────────────────────────────────────────

def build_dashboard_data(since_days=90, max_pages=40):
    """
    Fetch recent tickets and compute aggregates for the dashboard.
    Returns a dict ready to be passed as template context.
    """
    categories = get_categories()
    statuses   = get_statuses()
    priorities = get_priorities()

    # Counters
    total = 0
    by_category   = Counter()
    by_status     = Counter()
    by_priority   = Counter()
    by_property   = Counter()
    by_month      = Counter()
    by_assignee   = Counter()
    by_day_of_week = Counter()
    by_source     = Counter()
    property_category = defaultdict(Counter)   # property → {category: count}
    property_status   = defaultdict(Counter)   # property → {status: count}
    open_count = 0
    closed_count = 0
    avg_age_sum = 0.0
    avg_age_n   = 0
    sla_breach_total = 0
    unresponded_total = 0
    recent_tickets = []

    now = datetime.utcnow()

    for t in fetch_tickets(size=50, pages=max_pages, since_days=since_days):
        total += 1

        cat_name  = (t.get("category") or {}).get("name", "Unknown")
        stat_obj  = t.get("status") or {}
        stat_name = stat_obj.get("name", "Unknown")
        stat_beh  = stat_obj.get("behavior", "")
        pri_name  = (t.get("priority") or {}).get("name", "Unknown")
        prop      = _extract_property(t)
        assignee  = (t.get("assigned_to") or {}).get("name", "Unassigned")
        source    = t.get("source", "Unknown")

        by_category[cat_name] += 1
        by_status[stat_name] += 1
        by_priority[pri_name] += 1
        by_property[prop] += 1
        by_assignee[assignee] += 1
        by_source[source] += 1
        property_category[prop][cat_name] += 1
        property_status[prop][stat_name] += 1

        created = _parse_dt(t.get("created_at"))
        if created:
            by_month[created.strftime("%Y-%m")] += 1
            by_day_of_week[created.strftime("%A")] += 1
            age_days = (now - created).total_seconds() / 86400
            if stat_beh != "completed":
                avg_age_sum += age_days
                avg_age_n += 1

        if stat_beh == "completed":
            closed_count += 1
        else:
            open_count += 1

        sla_breach_total += t.get("sla_breaches", 0) or 0
        if t.get("unresponded"):
            unresponded_total += 1

        # Keep newest 50 for the recent-tickets table
        if len(recent_tickets) < 50:
            recent_tickets.append({
                "id":          t.get("display_id", t.get("id")),
                "subject":     (t.get("subject") or "")[:120],
                "category":    cat_name,
                "status":      stat_name,
                "status_beh":  stat_beh,
                "priority":    pri_name,
                "property":    prop,
                "assignee":    assignee,
                "created_at":  t.get("created_at", ""),
                "updated_at":  t.get("last_updated_at", ""),
            })

    avg_open_age = round(avg_age_sum / avg_age_n, 1) if avg_age_n else 0

    # Sort monthly timeline
    sorted_months = sorted(by_month.items())

    # Top 20 properties
    top_properties = by_property.most_common(20)

    # Property × Category matrix (top 15 properties)
    top_prop_names = [p for p, _ in by_property.most_common(15)]
    cat_names_sorted = sorted(categories.values())
    prop_cat_matrix = []
    for prop in top_prop_names:
        row = {"property": prop}
        for cat in cat_names_sorted:
            row[cat] = property_category[prop].get(cat, 0)
        row["total"] = sum(row[c] for c in cat_names_sorted)
        prop_cat_matrix.append(row)

    # Day-of-week order
    dow_order = ["Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday", "Sunday"]
    dow_data = [{"day": d, "count": by_day_of_week.get(d, 0)} for d in dow_order]

    # Source labels cleanup
    source_labels = {
        "TKT_CREATION_CUSTOMER_PANEL": "Customer Portal",
        "TKT_CREATION_EMAIL": "Email",
        "TKT_CREATION_STAFF_PANEL": "Staff Panel",
        "TKT_CREATION_API": "API",
        "TKT_CREATION_PHONE": "Phone",
    }

    return {
        "total_tickets":     total,
        "open_count":        open_count,
        "closed_count":      closed_count,
        "avg_open_age":      avg_open_age,
        "sla_breaches":      sla_breach_total,
        "unresponded":       unresponded_total,
        "by_category":       sorted(by_category.items(), key=lambda x: -x[1]),
        "by_status":         sorted(by_status.items(), key=lambda x: -x[1]),
        "by_priority":       sorted(by_priority.items(), key=lambda x: -x[1]),
        "by_property":       top_properties,
        "by_assignee":       by_assignee.most_common(15),
        "by_source":         [(source_labels.get(k, k), v) for k, v in by_source.most_common(10)],
        "by_month":          sorted_months,
        "by_day_of_week":    dow_data,
        "prop_cat_matrix":   prop_cat_matrix,
        "cat_names":         cat_names_sorted,
        "recent_tickets":    recent_tickets,
        "since_days":        since_days,
    }
