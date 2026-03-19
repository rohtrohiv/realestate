import logging
import os
import csv
import json
from typing import Dict, List, Optional, Set, Tuple
import requests
import re
import os
import calendar
from datetime import datetime, date, timedelta
from decimal import Decimal, InvalidOperation
from urllib.parse import urlencode
from collections import OrderedDict
from django.core.exceptions import PermissionDenied
from django.shortcuts import render, redirect
from django.contrib.auth.decorators import login_required
from django.db import connection
from django.db.models import Max, Sum, Avg, Count, Q
from django.db.models.functions import ExtractYear, ExtractMonth
from django.urls import reverse
from django.http import HttpResponse, JsonResponse
from django.utils import timezone
from django.core.cache import cache
from django.utils.safestring import mark_safe
from django.views.decorators.csrf import csrf_exempt
try:
	from django_auth_adfs.backend import AdfsBaseBackend
except ImportError:  # pragma: no cover - optional dependency
	AdfsBaseBackend = None
from .models import *  # noqa: F401,F403
from .services import DashboardPageService

GRAPH_GROUP_ENDPOINT = "https://graph.microsoft.com/v1.0/groups/{group_id}?$select=id,displayName"
GRAPH_GROUP_CACHE_PREFIX = "graph_group_name:"
GRAPH_GROUP_CACHE_SECONDS = 3600


def _fetch_graph_group_names(graph_token: str, group_ids: List[str], skip_cache: bool = False) -> Dict[str, str]:
	if not graph_token or not group_ids:
		return {}
	headers = {
		"Authorization": f"Bearer {graph_token}",
		"Accept": "application/json",
	}
	resolved: Dict[str, Optional[str]] = {}
	for group_id in group_ids:
		if not group_id:
			continue
		cache_key = f"{GRAPH_GROUP_CACHE_PREFIX}{group_id}"
		if not skip_cache:
			cached = cache.get(cache_key)
			if cached is not None:
				resolved[group_id] = cached
				continue
		url = GRAPH_GROUP_ENDPOINT.format(group_id=group_id)
		try:
			resp = requests.get(url, headers=headers, timeout=8)
		except requests.RequestException as exc:
			logger.warning("Graph lookup failed for %s due to network error: %s", group_id, exc)
			continue
		if resp.status_code == 200:
			payload = resp.json()
			display_name = payload.get("displayName")
			resolved[group_id] = display_name
			if not skip_cache:
				cache.set(cache_key, display_name, GRAPH_GROUP_CACHE_SECONDS)
		else:
			logger.warning("Graph lookup failed for %s | status=%s | body=%s", group_id, resp.status_code, resp.text)
	return {gid: name for gid, name in resolved.items() if name}

logger = logging.getLogger(__name__)


def _get_user_group_slugs(request) -> set:
    """
    UUID-safe group slug resolution for access decisions.

    Resolution order:
    1. Django mirrored groups (request.user.groups) — may be UUIDs when MIRROR_GROUPS=True
    2. AZURE_GROUP_UUID_MAP in settings.py — maps UUID → slug (e.g. 'spcorporate')
    3. Graph-resolved display names cached in session (fallback supplement)

    Access decisions are always made from this function, never directly from Graph API.
    """
    from django.conf import settings
    uuid_map = {k.lower(): v.lower() for k, v in getattr(settings, 'AZURE_GROUP_UUID_MAP', {}).items()}
    resolved = set()

    # Layer 1: Django mirrored groups (reliable even without Graph API)
    user = getattr(request, 'user', None)
    if user and user.is_authenticated:
        for name in user.groups.values_list('name', flat=True):
            slug = uuid_map.get(str(name).lower(), str(name).lower())
            resolved.add(slug)

        # Superusers always get full developer-level access as a fallback admin override
        if user.is_superuser:
            resolved.add('spdeveloper')
            resolved.add('spcorporate')

    # Layer 2: request.sso_group_names (set by _resolve_sso_context inside views)
    sso_group_names = getattr(request, 'sso_group_names', {}) or {}
    for display_name in sso_group_names.values():
        if display_name:
            slug = uuid_map.get(display_name.lower(), display_name.lower())
            resolved.add(slug)

    # Layer 3: Session-cached SSO groups (available on ALL requests, not just after view processing)
    # This is the reliable path for the AccessControlMiddleware which runs before any view.
    if hasattr(request, 'session'):
        session = request.session
        sso_claims = session.get('sso_claims', {}) or {}
        group_uuids = sso_claims.get('groups', [])
        session_group_names = session.get('sso_group_names', {}) or {}
        for uuid in group_uuids:
            display_name = session_group_names.get(uuid, '') or uuid
            slug = uuid_map.get(display_name.lower(), display_name.lower())
            if slug:
                resolved.add(slug)

        # Also resolve directly from sso_group_names dict (uuid→display_name)
        # which is populated by the SSO callback even when sso_claims is empty.
        for uuid, display_name in session_group_names.items():
            if uuid:
                slug = uuid_map.get(uuid.lower())
                if slug:
                    resolved.add(slug)
            if display_name:
                slug = uuid_map.get(display_name.lower(), display_name.lower())
                resolved.add(slug)

    return resolved


def _resolve_sso_context(request, refresh_graph: bool = False) -> Dict[str, object]:
    """
    Populate SSO profile and group display names.
    Toggle RLS_TESTING = True to override Azure SSO locally.
    """

    if request is None:
        return {'profile': {}, 'groups': [], 'group_names': {}}

    # ==============================
    # RLS TESTING OVERRIDE
    # ==============================
    RLS_TESTING = False   # <-- set False in prod

    if RLS_TESTING:
        test_user = {
            "email": "nicole.harris@olympusproperty.com",
            "name": "Nicole Harris",
            "groups": ["Spcorporate"]
        }

        sso_claims = {
            "email": test_user["email"],
            "name": test_user["name"],
            "groups": test_user["groups"],
        }

        sso_groups = test_user["groups"]

        sso_profile = {
            "email": test_user["email"],
            "name": test_user["name"],
            "groups": sso_groups,
        }

        request.sso_claims = sso_claims
        request.sso_groups = sso_groups
        request.sso_profile = sso_profile
        request.sso_group_names = {g: g for g in sso_groups}

        return {
            "profile": sso_profile,
            "groups": sso_groups,
            "group_names": request.sso_group_names,
            "claims": sso_claims,
        }

    # ==============================
    # ORIGINAL LOGIC
    # ==============================

    session = getattr(request, 'session', None)
    sso_claims = session.get('sso_claims') if session else getattr(request, 'sso_claims', {}) or {}

    sso_groups = sso_claims.get('groups') or []
    if isinstance(sso_groups, str):
        sso_groups = [sso_groups]

    sso_profile = {
        'object_id': sso_claims.get('oid'),
        'tenant_id': sso_claims.get('tid'),
        'upn': sso_claims.get('upn') or sso_claims.get('unique_name'),
        'email': sso_claims.get('email') or sso_claims.get('preferred_username') or sso_claims.get('upn'),
        'name': sso_claims.get('name'),
        'given_name': sso_claims.get('given_name'),
        'family_name': sso_claims.get('family_name'),
        'groups': sso_groups,
    }

    request.sso_claims = sso_claims
    request.sso_groups = sso_groups
    request.sso_profile = sso_profile

    group_display_names: Dict[str, str] = {}
    session_group_names: Dict[str, str] = {}
    if session:
        session_group_names = session.get('sso_group_names') or {}
        for group_id in sso_groups:
            cached_name = session_group_names.get(group_id)
            if cached_name:
                group_display_names[group_id] = cached_name

    session_tokens = session.get('sso_adfs') if session else {}
    access_token = (session_tokens or {}).get('access_token')

    unresolved_groups = [g for g in sso_groups if g and g not in group_display_names]
    if refresh_graph:
        unresolved_groups = [g for g in sso_groups if g]
        group_display_names = {}

    if AdfsBaseBackend and access_token and unresolved_groups:
        try:
            backend = AdfsBaseBackend()
            graph_token = backend.get_obo_access_token(access_token)
            if graph_token:
                resolved = _fetch_graph_group_names(graph_token, unresolved_groups, skip_cache=refresh_graph)
                if resolved:
                    print(f"Resolved group names for user {getattr(request, 'user', None)}: {resolved}")
                    logger.info("Resolved %s group display names via Microsoft Graph", len(resolved))
                    group_display_names.update(resolved)
        except PermissionDenied:
            logger.warning(
                "Graph access denied for user %s when resolving groups",
                getattr(getattr(request, 'user', None), 'username', None),
            )
        except Exception:
            logger.exception(
                "Unexpected error resolving Graph group names for user %s",
                getattr(getattr(request, 'user', None), 'username', None),
            )

    if session is not None:
        combined_group_names = dict(session_group_names)
        combined_group_names.update(group_display_names)
        session['sso_group_names'] = combined_group_names

    request.sso_group_names = {g: group_display_names.get(g) or g for g in sso_groups}

    return {
        'profile': sso_profile,
        'groups': sso_groups,
        'group_names': request.sso_group_names,
        'claims': sso_claims,
    }



def _apply_sso_context(context: Optional[Dict[str, object]], request, refresh_graph: bool = False) -> Dict[str, object]:
	"""Attach SSO metadata to the provided context and request."""
	if context is None:
		context = {}
	if request is None:
		return context

	resolved = _resolve_sso_context(request, refresh_graph=refresh_graph)
	print('resolved>>>>>>>',resolved)
	context['sso_profile'] = request.sso_profile
	context['sso_groups'] = request.sso_groups
	context['sso_group_names'] = request.sso_group_names
	context['sso_claims'] = request.sso_claims
	context['sso_context'] = resolved
	context['sso_group_display_names'] = resolved.get('group_names', {})

	group_set = _get_user_group_slugs(request)
	full_access_groups = {'spcorporate', 'spregionalmanager', 'spdeveloper'}
	context['has_full_access'] = bool(group_set & full_access_groups)
	context['dashboard_only_access'] = 'spbusinessmanager' in group_set and not context['has_full_access']
	context['user_group_slugs'] = list(group_set)
	return context


def _split_community_label(label: str) -> Tuple[str, str]:
	"""Split a community label like '1234 - Example' into numeric and name parts."""
	if not label:
		return '', ''
	text = str(label).strip()
	match = re.match(r'^\s*(\d+)[\s\-_:]+(.*)$', text)
	if match:
		return match.group(1), match.group(2).strip()
	return text, ''


def _get_user_property_access(request) -> Tuple[Optional[List[int]], Optional[List[str]]]:
	"""Resolve allowed property numbers and names for the requesting user.

	Returns (None, None) for groups with unrestricted access (corporate, regional, developer).
	Returns ([], []) when no properties can be resolved (unauthenticated or no mapping).
	"""
	if request is None:
		return [], []

	if not getattr(request, 'sso_profile', None):
		_resolve_sso_context(request)

	# Full-access groups bypass property filtering entirely
	_full_access_groups = {'spcorporate', 'spregionalmanager', 'spdeveloper'}
	if _get_user_group_slugs(request) & _full_access_groups:
		return None, None

	profile = getattr(request, 'sso_profile', {}) or {}
	email = (profile.get('email') or profile.get('upn') or '') if isinstance(profile, dict) else ''
	if not email:
		email = getattr(getattr(request, 'user', None), 'email', '') or ''
	email = email.strip()
	if not email:
		logger.info(
			"_get_user_property_access: no email found for user %s",
			getattr(request.user, 'username', 'unknown'),
		)
		return [], []

	number_set: Set[int] = set()
	property_numbers_qs = (
		UserRoles.objects
		.filter(email__iexact=email)
		.values_list('entity_id', flat=True)
	)
	for pn in property_numbers_qs:
		if pn is None:
			continue
		try:
			number_set.add(int(pn))
		except (TypeError, ValueError):
			continue

	property_numbers = sorted(number_set)
	if not property_numbers:
		print(f"_get_user_property_access: email={email} | property_numbers=[] | property_names=[]")
		return [], []

	property_names: Set[str] = set()
	patterns = [f"{pn}-%" for pn in property_numbers]
	sql = (
		f"SELECT DISTINCT community FROM {TOTAL_UNIT_DRILL_VIEW} "
		"WHERE community IS NOT NULL AND TRIM(community) <> ''"
	)
	params: List[str] = []
	if patterns:
		cleaned_expr = "REPLACE(TRIM(community), ' ', '')"
		clauses = [f"{cleaned_expr} ILIKE %s" for _ in patterns]
		sql += " AND (" + " OR ".join(clauses) + ")"
		params.extend(patterns)

	communities: List[str] = []
	try:
		with connection.cursor() as cur:
			cur.execute(sql, params)
			communities = [row[0] for row in cur.fetchall()]
	except Exception:
		logger.exception("Failed to resolve property communities for user %s", email)

	number_lookup = set(property_numbers)
	for community in communities:
		num_str, name = _split_community_label(community)
		try:
			num_val = int(num_str)
		except (TypeError, ValueError):
			num_val = None
		if num_val is not None and num_val in number_lookup and name:
			property_names.add(name)
		elif community:
			property_names.add(str(community).strip())

	property_names_sorted = sorted(property_names)
	print(
		f"_get_user_property_access: email={email} | property_numbers={property_numbers} | property_names={property_names_sorted}"
	)
	return property_numbers, property_names_sorted


def sample_page(request):
	"""Simple page to test the shared base layout."""
	return render(request, 'sample.html', { 'page_title': 'Sample — Layout Test' })


def sso_login(request):
	"""Local SSO stub that primes the request with the test SSO profile then redirects."""
	_apply_sso_context({}, request, refresh_graph=True)
	next_url = request.GET.get('next') or request.session.pop('post_login_redirect', None) or reverse('dashboard')
	return redirect(next_url)


@login_required
def financial_reporting(request):
	"""Financial reporting page with expandable P&L breakdown.
    
	Displays financial data by community with period comparison,
	expandable categories, and filtering capabilities.
	Fetches data from the FinanceDrillThrough materialized view.
	"""
	from django.db.models import Q, Max
	from dashboard.models import FinanceDrillThrough, PropertyMaster
	from datetime import datetime, date
	from django.core.serializers.json import DjangoJSONEncoder
	import calendar
	import json

	_apply_sso_context({}, request)
	raw_allowed_numbers, raw_allowed_names = _get_user_property_access(request)
	if raw_allowed_numbers is None and raw_allowed_names is None:
		allowed_numbers = []
		allowed_names = []
		rls_active = False
	else:
		allowed_number_set = set()
		for num in (raw_allowed_numbers or []):
			try:
				if num is None:
					continue
				allowed_number_set.add(int(num))
			except (TypeError, ValueError):
				continue
		allowed_numbers = sorted(allowed_number_set)
		allowed_name_set = {
			str(name).strip()
			for name in (raw_allowed_names or [])
			if name and str(name).strip()
		}
		if allowed_numbers:
			try:
				number_name_matches = PropertyMaster.objects.filter(
					property_number__in=allowed_numbers
				).values_list('property_name', flat=True)
				for raw_name in number_name_matches:
					name = (raw_name or '').strip()
					if name:
						allowed_name_set.add(name)
			except Exception as exc:
				print(f"financial_reporting: failed to map property numbers to names: {exc}")
		allowed_names = sorted(allowed_name_set)
		rls_active = True

	no_property_access = rls_active and not (allowed_numbers or allowed_names)

	def apply_property_security(qs):
		if not rls_active:
			return qs
		property_conditions = Q()
		model_fields = set()
		if hasattr(qs, 'model') and qs.model is not None:
			try:
				model_fields = {field.name for field in qs.model._meta.get_fields()}
			except Exception:
				model_fields = set()
		has_property_id = 'property_id' in model_fields
		if allowed_numbers:
			if has_property_id:
				property_conditions |= Q(property_id__in=allowed_numbers)
			else:
				number_clauses = Q()
				for num in allowed_numbers:
					num_str = str(num).strip()
					if not num_str:
						continue
					number_clauses |= Q(community__istartswith=num_str)
				if number_clauses:
					property_conditions |= number_clauses
		if allowed_names:
			name_clauses = Q()
			for raw_name in allowed_names:
				name = (raw_name or '').strip()
				if not name:
					continue
				name_clauses |= Q(community__iexact=name)
				name_clauses |= Q(community__iendswith=name)
			if name_clauses:
				property_conditions |= name_clauses
		if property_conditions:
			return qs.filter(property_conditions)
		return qs.none()

	def normalize_community_name(name):
		return re.sub(r'\s+', ' ', (name or '').strip()).lower()

	def to_numeric(value):
		if value is None:
			return 0.0
		if isinstance(value, (int, float)):
			return float(value)
		if isinstance(value, Decimal):
			return float(value)
		text = str(value).strip()
		if not text:
			return 0.0
		text = text.replace('$', '').replace(',', '')
		if text.startswith('(') and text.endswith(')'):
			text = f"-{text[1:-1]}"
		try:
			return float(Decimal(text))
		except (InvalidOperation, ValueError):
			return 0.0

	def compute_baseline_from_variance(actual_value, variance_value):
		"""Derive the baseline value (comparison period) using actual + percentage variance."""
		if variance_value in (None, ''):
			return None
		variance = to_numeric(variance_value)
		denominator = 1 + (variance / 100.0)
		if abs(denominator) < 1e-6:
			return None
		actual = to_numeric(actual_value)
		return actual / denominator

	base_qs = apply_property_security(FinanceDrillThrough.objects.all())
	
	# Get filter parameters from request (support multi-select)
	investor_filter = request.GET.getlist('investor') if request.GET.getlist('investor') else None
	regional_manager_filter = request.GET.getlist('regional_manager') if request.GET.getlist('regional_manager') else None
	community_filter = request.GET.getlist('community') if request.GET.getlist('community') else None
	default_investor_exclusion = investor_filter is None
	
	# Period filtering - support multi-select for comparison
	period_mode = request.GET.get('period_mode', 'month')
	selected_months = request.GET.getlist('period_month') if request.GET.getlist('period_month') else []
	selected_years = request.GET.getlist('period_year') if request.GET.getlist('period_year') else []
	selected_quarters = request.GET.getlist('period_quarter') if request.GET.getlist('period_quarter') else []
	quarter_mode_active = period_mode == 'quarter' and bool(selected_quarters)
	
	# Get latest available date from database (needed for month options)
	latest_date = base_qs.aggregate(Max('month_end_date'))['month_end_date__max']
	
	# If no periods specified, default to the latest month with data
	if not selected_months and not selected_years and not selected_quarters:
		if latest_date:
			selected_months = [latest_date.strftime('%b-%Y')]
	
	# Parse selected periods into target dates for multi-period comparison
	target_dates = []
	period_labels = []
	
	if selected_years:
		# Years: e.g., "2025" -> expand to all 12 months
		for year_str in selected_years:
			try:
				target_year = int(year_str)
			except Exception:
				# Skip invalid year strings
				continue
			for month in range(1, 13):
				label = datetime(target_year, month, 1).strftime('%b-%Y')
				target_dates.append({'year': target_year, 'month': month, 'label': label})
				period_labels.append(label)

	# Handle explicit month selections (e.g., 'Jan-2026') — add to target dates
	if selected_months:
		for m in selected_months:
			try:
				dt = datetime.strptime(m, '%b-%Y')
				target_dates.append({'year': dt.year, 'month': dt.month, 'label': m})
				# avoid duplicate labels
				if m not in period_labels:
					period_labels.append(m)
			except Exception:
				print(f"financial_reporting: failed parsing month '{m}'")

	# Handle quarter selections (e.g., 'Q1-2025' or 'Q1 2025')
	quarter_months_map = {1: [1, 2, 3], 2: [4, 5, 6], 3: [7, 8, 9], 4: [10, 11, 12]}
	if selected_quarters:
		for q in selected_quarters:
			m = re.match(r'Q([1-4])[-\s/_]?(\d{4})', q, re.I)
			if m:
				qnum = int(m.group(1))
				year = int(m.group(2))
				months = quarter_months_map.get(qnum, [])
				if quarter_mode_active:
					if not months:
						continue
					label = f"Q{qnum}-{year}"
					entry = {'year': year, 'month': months[-1], 'label': label, 'quarter': qnum}
					target_dates.append(entry)
					if label not in period_labels:
						period_labels.append(label)
				else:
					for month in months:
						label = datetime(year, month, 1).strftime('%b-%Y')
						entry = {'year': year, 'month': month, 'label': label}
						if entry not in target_dates:
							target_dates.append(entry)
						if label not in period_labels:
							period_labels.append(label)
			else:
				print(f"financial_reporting: failed parsing quarter '{q}'")

	# Debug: show selected periods and parsed targets
	print(f"financial_reporting: selected_months={selected_months}, selected_years={selected_years}, selected_quarters={selected_quarters}")
	print(f"financial_reporting: period_labels={period_labels}, target_dates={target_dates}")
	
	# Build optimized query for drill-through data
	queryset = base_qs

	period_pairs = []
	period_lookup = {}
	selected_dates: List[date] = []
	if target_dates:
		for target_date in target_dates:
			try:
				last_day = calendar.monthrange(target_date['year'], target_date['month'])[1]
				target_dt = date(target_date['year'], target_date['month'], last_day)
			except Exception:
				continue
			label = target_date['label']
			if label not in period_lookup:
				period_lookup[label] = target_dt
				period_pairs.append((label, target_dt))

	if not period_pairs and latest_date:
		fallback_label = latest_date.strftime('%b-%Y')
		period_lookup[fallback_label] = latest_date
		period_pairs.append((fallback_label, latest_date))

	if period_pairs:
		period_labels = [label for label, _ in period_pairs]
		selected_dates = [dt for _, dt in period_pairs]
		queryset = queryset.filter(month_end_date__in=selected_dates)
	else:
		queryset = queryset.none()

	date_to_label = {period_dt: label for label, period_dt in period_pairs}

	# Apply other filters
	if investor_filter:
		queryset = queryset.filter(investor__in=investor_filter)
	elif default_investor_exclusion:
		queryset = queryset.exclude(investor__iexact='LivCor')
	if regional_manager_filter:
		queryset = queryset.filter(regional_area_manager__in=regional_manager_filter)
	if community_filter:
		queryset = queryset.filter(community__in=community_filter)

	def select_period_value(record: dict, quarterly_field: Optional[str], monthly_field: Optional[str]):
		if quarter_mode_active and quarterly_field:
			return record.get(quarterly_field)
		return record.get(monthly_field) if monthly_field else None

	community_structure: Dict[str, OrderedDict] = {}
	breakdown_metrics: Dict[str, Dict[str, dict]] = {}
	community_display_lookup: OrderedDict[str, str] = OrderedDict()
	preferred_parent_order = [
		'Income',
		'Total Operating Revenue',
		'Operating Expense',
		'Total Operating Expense',
		'Net Operating Income',
		'Interest Expense',
		'Total Operating Cash Flow',
		'Partnership & Other Expenses',
		'Capital Expenditures',
		'Net Income',
	]
	preferred_parent_lookup = {name.strip().lower(): idx for idx, name in enumerate(preferred_parent_order)}
	zero_threshold = 1e-6

	queryset = queryset.order_by(
		'community',
		'parent_category_name',
		'sub_category_name',
		'sub_sub_category_name',
	)

	breakdown_fields = [
		'community',
		'month_end_date',
		'parent_category_name',
		'parent_category_total',
		'parent_total_per_unit',
		'parent_period_pct',
		'parent_quarter_actual_total',
		'parent_quarter_total_per_unit',
		'parent_quarter_period_pct',
		'sub_category_name',
		'sub_category_total',
		'sub_category_total_per_unit',
		'sub_category_period_pct',
		'sub_category_quarter_actual_total',
		'sub_category_quarter_total_per_unit',
		'sub_category_quarter_period_pct',
		'sub_sub_category_name',
		'sub_sub_category_period_pct',
		'sub_sub_category_quarter_actual_total',
		'sub_sub_category_quarter_total_per_unit',
		'sub_sub_category_quarter_period_pct',
		'actual',
		'per_unit',
	]

	breakdown_records = list(queryset.values(*breakdown_fields))
	print(f"financial_reporting: loaded {len(breakdown_records)} FinanceDrillThrough rows for breakdown")

	for record in breakdown_records:
		community_label = (record.get('community') or '').strip()
		if not community_label:
			continue
		community_key = normalize_community_name(community_label)
		if community_key not in community_display_lookup:
			community_display_lookup[community_key] = community_label
		record_date = record.get('month_end_date')
		if hasattr(record_date, 'date'):
			record_date = record_date.date()
		period_label = date_to_label.get(record_date)
		if not period_label:
			continue
		parent_name = (record.get('parent_category_name') or 'Uncategorized').strip() or 'Uncategorized'
		sub_name = (record.get('sub_category_name') or 'Other').strip() or 'Other'
		item_name = (record.get('sub_sub_category_name') or 'Detail').strip() or 'Detail'

		structure = community_structure.setdefault(community_key, OrderedDict())
		if parent_name not in structure:
			structure[parent_name] = OrderedDict()
		if sub_name not in structure[parent_name]:
			structure[parent_name][sub_name] = OrderedDict()
		if item_name not in structure[parent_name][sub_name]:
			structure[parent_name][sub_name][item_name] = None

		period_bucket = breakdown_metrics.setdefault(community_key, {}).setdefault(period_label, {})
		parent_bucket = period_bucket.setdefault(
			parent_name,
			{'actual': 0.0, 'per_unit': 0.0, 'variance': 0.0, 'sub_categories': {}},
		)
		sub_bucket = parent_bucket['sub_categories'].setdefault(
			sub_name,
			{'actual': 0.0, 'per_unit': 0.0, 'variance': 0.0, 'items': {}},
		)
		item_bucket = sub_bucket['items'].setdefault(
			item_name,
			{'name': item_name, 'actual': 0.0, 'per_unit': 0.0, 'variance': 0.0},
		)

		parent_total = select_period_value(record, 'parent_quarter_actual_total', 'parent_category_total')
		if parent_total is not None:
			parent_bucket['actual'] = to_numeric(parent_total)
		parent_per_unit = select_period_value(record, 'parent_quarter_total_per_unit', 'parent_total_per_unit')
		if parent_per_unit is not None:
			parent_bucket['per_unit'] = to_numeric(parent_per_unit)
		parent_variance = select_period_value(record, 'parent_quarter_period_pct', 'parent_period_pct')
		if parent_variance is not None:
			parent_bucket['variance'] = to_numeric(parent_variance)

		sub_total = select_period_value(record, 'sub_category_quarter_actual_total', 'sub_category_total')
		if sub_total is not None:
			sub_bucket['actual'] = to_numeric(sub_total)
		sub_per_unit = select_period_value(record, 'sub_category_quarter_total_per_unit', 'sub_category_total_per_unit')
		if sub_per_unit is not None:
			sub_bucket['per_unit'] = to_numeric(sub_per_unit)
		sub_variance = select_period_value(record, 'sub_category_quarter_period_pct', 'sub_category_period_pct')
		if sub_variance is not None:
			sub_bucket['variance'] = to_numeric(sub_variance)

		line_actual = select_period_value(record, 'sub_sub_category_quarter_actual_total', 'actual')
		if line_actual is not None:
			item_bucket['actual'] = to_numeric(line_actual)
		line_per_unit = select_period_value(record, 'sub_sub_category_quarter_total_per_unit', 'per_unit')
		if line_per_unit is not None:
			item_bucket['per_unit'] = to_numeric(line_per_unit)
		line_variance = select_period_value(record, 'sub_sub_category_quarter_period_pct', 'sub_sub_category_period_pct')
		if line_variance is not None:
			item_bucket['variance'] = to_numeric(line_variance)

	community_data = []
	for community_key, display_name in community_display_lookup.items():
		period_payloads = {}
		structure = community_structure.get(community_key)
		for label in period_labels:
			period_payload = {
				'actual': 0.0,
				'variance': 0.0,
				'per_unit': 0.0,
				'breakdown': []
			}
			if not structure:
				period_payloads[label] = period_payload
				continue
			parent_period_metrics = breakdown_metrics.get(community_key, {}).get(label, {})
			breakdown_rows = []
			net_income_row = None
			total_actual = 0.0
			total_per_unit = 0.0
			total_baseline = 0.0
			baseline_available = False
			parent_items = [
				(idx, parent_name, sub_structure)
				for idx, (parent_name, sub_structure) in enumerate(structure.items())
			]
			parent_items.sort(
				key=lambda data: (
					preferred_parent_lookup.get(data[1].strip().lower(), len(preferred_parent_lookup) + data[0]),
					data[0],
				)
			)
			for _, parent_name, sub_structure in parent_items:
				parent_metrics = parent_period_metrics.get(parent_name, {})
				sub_metrics = parent_metrics.get('sub_categories', {})
				parent_actual = to_numeric(parent_metrics.get('actual', 0.0))
				parent_variance = parent_metrics.get('variance', 0.0)
				parent_per_unit = to_numeric(parent_metrics.get('per_unit', 0.0))
				parent_row = {
					'parent': parent_name,
					'actual': parent_actual,
					'variance': parent_variance,
					'per_unit': parent_per_unit,
					'sub_categories': []
				}
				total_actual += parent_actual
				total_per_unit += parent_per_unit
				baseline_value = compute_baseline_from_variance(parent_actual, parent_variance)
				if baseline_value is not None:
					total_baseline += baseline_value
					baseline_available = True
				for sub_name, item_structure in sub_structure.items():
					sub_metric = sub_metrics.get(sub_name, {})
					item_metrics = sub_metric.get('items', {})
					sub_actual = to_numeric(sub_metric.get('actual', 0.0))
					sub_per_unit = to_numeric(sub_metric.get('per_unit', 0.0))
					sub_row = {
						'name': sub_name,
						'actual': sub_actual,
						'variance': sub_metric.get('variance', 0.0),
						'per_unit': sub_per_unit,
						'items': []
					}
					for item_name in item_structure.keys():
						line_metric = item_metrics.get(item_name, {})
						item_actual = to_numeric(line_metric.get('actual', 0.0))
						item_per_unit = to_numeric(line_metric.get('per_unit', 0.0))
						if abs(item_actual) < zero_threshold:
							continue
						sub_row['items'].append({
							'name': item_name,
							'actual': item_actual,
							'variance': line_metric.get('variance', 0.0),
							'per_unit': item_per_unit,
						})
					if abs(sub_actual) < zero_threshold and not sub_row['items']:
						continue
					parent_row['sub_categories'].append(sub_row)
				if 'net income' in parent_name.strip().lower():
					net_income_row = parent_row
				breakdown_rows.append(parent_row)
			period_payload['breakdown'] = breakdown_rows
			if net_income_row:
				period_payload['actual'] = net_income_row.get('actual', 0.0)
				period_payload['per_unit'] = net_income_row.get('per_unit', 0.0)
				period_payload['variance'] = net_income_row.get('variance', 0.0)
			elif breakdown_rows:
				period_payload['actual'] = total_actual
				period_payload['per_unit'] = total_per_unit
				if baseline_available and abs(total_baseline) > 1e-9:
					period_payload['variance'] = ((total_actual - total_baseline) / total_baseline) * 100.0
				else:
					period_payload['variance'] = period_payload.get('variance', 0.0)
			period_payloads[label] = period_payload
		community_data.append({'name': display_name, 'periods': period_payloads})

	if period_labels and community_data:
		first_label = period_labels[0]
		community_data.sort(key=lambda item: abs(item['periods'].get(first_label, {}).get('actual', 0.0)), reverse=True)
	for entry in community_data:
		for period_payload in entry['periods'].values():
			if period_payload.get('breakdown') is None:
				period_payload['breakdown'] = []

	community_data_json = json.dumps(community_data, cls=DjangoJSONEncoder)
	print(f"financial_reporting: built community_data count={len(community_data)}")
	
	# Get filter options - Optimize with caching and limits
	# Cache dropdown options for 1 hour to reduce database load
	use_cache = not rls_active
	if not investor_filter:
		cache_key = 'financial_reporting_investors'
		investors = cache.get(cache_key) if use_cache else None
		if investors is None:
			investors = list(base_qs.values_list('investor', flat=True).distinct().order_by('investor')[:50])
			investors = [inv for inv in investors if inv]
			if use_cache:
				cache.set(cache_key, investors, 3600)  # Cache for 1 hour
	else:
		investors = investor_filter
	
	if not regional_manager_filter:
		cache_key = 'financial_reporting_managers'
		managers = cache.get(cache_key) if use_cache else None
		if managers is None:
			managers = list(base_qs.values_list('regional_area_manager', flat=True).distinct().order_by('regional_area_manager')[:50])
			managers = [mgr for mgr in managers if mgr]
			if use_cache:
				cache.set(cache_key, managers, 3600)
	else:
		managers = regional_manager_filter
	
	if not community_filter:
		cache_key = 'financial_reporting_communities'
		communities_list = cache.get(cache_key) if use_cache else None
		if communities_list is None:
			communities_list = list(base_qs.values_list('community', flat=True).distinct().order_by('community')[:100])
			communities_list = [comm for comm in communities_list if comm]
			if use_cache:
				cache.set(cache_key, communities_list, 3600)
	else:
		communities_list = community_filter
	
	# Build month options for dropdown - fetch actual dates from database with caching
	cache_key = 'financial_reporting_month_options'
	month_options = cache.get(cache_key) if use_cache else None
	if month_options is None:
		distinct_dates = base_qs.dates('month_end_date', 'month', order='DESC')
		month_options = [date.strftime('%b-%Y') for date in distinct_dates]
		if use_cache:
			cache.set(cache_key, month_options, 3600)  # Cache for 1 hour
	
	# Build period_options structure for year/quarter dropdowns - fetch actual years from database with caching
	cache_key = 'financial_reporting_period_options'
	period_options = cache.get(cache_key) if use_cache else None
	if period_options is None:
		distinct_years = base_qs.dates('month_end_date', 'year', order='DESC')
		period_options = {}
		for year_date in distinct_years:
			year = year_date.year
			period_options[str(year)] = {
				'quarters': {
					'Q1': ['Jan', 'Feb', 'Mar'],
					'Q2': ['Apr', 'May', 'Jun'],
					'Q3': ['Jul', 'Aug', 'Sep'],
					'Q4': ['Oct', 'Nov', 'Dec']
				}
			}
		if use_cache:
			cache.set(cache_key, period_options, 3600)  # Cache for 1 hour
	
	# Build a concise period indicator for the header (prefer years if selected)
	if selected_years:
		display_labels = selected_years
	elif selected_quarters:
		display_labels = selected_quarters
	elif selected_months:
		display_labels = selected_months
	else:
		display_labels = period_labels

	# Normalize to strings and truncate if too long
	display_labels = [str(x) for x in display_labels]
	max_show = 10
	if len(display_labels) > max_show:
		period_indicator = ', '.join(display_labels[:max_show]) + f', +{len(display_labels)-max_show} more'
	else:
		period_indicator = ', '.join(display_labels)

	# Tooltip/title should show the full list
	period_indicator_title = 'Currently viewing financial data for these periods: ' + (', '.join(display_labels) if display_labels else '')

	# Total units from latest trend snapshot for the selected communities
	total_units = 0
	try:
		from dashboard.models import OlympusLeaseTrendAnalysis
		trend_orm = {}
		if investor_filter:
			trend_orm['investor__in'] = investor_filter
		if community_filter:
			prop_nums = []
			for cv in community_filter:
				m = re.match(r'^(\d+)-', str(cv))
				if m:
					prop_nums.append(int(m.group(1)))
			if prop_nums:
				trend_orm['property_number__in'] = prop_nums
		if rls_active and allowed_numbers:
			trend_orm.setdefault('property_number__in', allowed_numbers)
		trend_qs = OlympusLeaseTrendAnalysis.objects.filter(**trend_orm)
		if default_investor_exclusion:
			trend_qs = trend_qs.exclude(investor__iexact='LivCor')
		latest_sd = trend_qs.aggregate(latest=Max('snapshotdate'))['latest']
		if latest_sd:
			total_units = trend_qs.filter(snapshotdate=latest_sd).aggregate(tu=Sum('total_units'))['tu'] or 0
	except Exception as exc:
		print(f'financial_reporting: total_units query failed: {exc}')
		total_units = 0

	# ── Build dynamic financial data (D object) from database tables ──────
	# Cache for 30 minutes to avoid 5s DB build on every page load
	from dashboard.financial_data_builder import build_financial_data
	_req_year = request.GET.get('year')
	_sel_year = int(_req_year) if _req_year and _req_year.isdigit() else None
	cache_key = f'financial_reporting_d_object_{_sel_year or "default"}'
	# Force rebuild if ?rebuild=1 in URL
	if request.GET.get('rebuild') == '1':
		cache.delete(cache_key)
	financial_data_json = cache.get(cache_key)
	if financial_data_json is None:
		try:
			financial_data = build_financial_data(investor_exclude='LivCor', year=_sel_year)
			financial_data_json = json.dumps(financial_data, cls=DjangoJSONEncoder)
			cache.set(cache_key, financial_data_json, 1800)  # 30 min
			print(f"financial_reporting: built D object with {len(financial_data.get('props', []))} properties ({len(financial_data_json)//1024} KB)")
		except Exception as exc:
			print(f"financial_reporting: failed to build financial data: {exc}")
			import traceback
			traceback.print_exc()
			financial_data_json = '{"portfolio":{},"props":[]}'
	else:
		print("financial_reporting: using cached D object")

	context = {
		'page_title': 'Financial Reporting',
		'communities': community_data,
		'communities_json': community_data_json,
		'financial_data_json': financial_data_json,
		'total_communities': len(community_data),
		'period_options': period_options,  # For year/quarter dropdowns
		'month_options': month_options,  # Pre-formatted month options
		'investors': investors,
		'regional_managers': managers,
		'all_communities': communities_list,
		'selected_investors': investor_filter or [],  # Multi-select
		'selected_regional_managers': regional_manager_filter or [],  # Multi-select
		'selected_communities': community_filter or [],  # Multi-select
		'selected_months': selected_months,  # Multi-select months
		'selected_years': selected_years,  # Multi-select years
		'selected_quarters': selected_quarters,  # Multi-select quarters
		'period_mode': period_mode,
		'period_labels': period_labels,  # List of period labels for table headers (e.g., ['Q1-2025', 'Q2-2025'])
		'period_indicator': period_indicator,
		'period_indicator_title': period_indicator_title,
		'rls_active': rls_active,
		'allowed_property_numbers': allowed_numbers,
		'allowed_property_names': allowed_names,
		'no_property_access': no_property_access,
		'total_units': total_units,
	}

	context = _apply_sso_context(context, request)
	# NOTE: financial_dashboard.html is the canonical template (served at /investor/).
	# financial_reporting.html is a legacy duplicate — do NOT add features there.
	response = render(request, 'dashboard/financial_reporting.html', context)
	response['Cache-Control'] = 'no-store, no-cache, must-revalidate, max-age=0'
	response['Pragma'] = 'no-cache'
	return response


@login_required
def property_analytics(request):
	"""Simple property analytics placeholder page.

	This page will be expanded later with charts and filters. For now it
	renders a template that extends `base.html` so the topbar/drawer behavior
	can be tested and the page is reachable from the header links.
	"""
	context = {
		'page_title': 'Property Analytics',
		# provide small example stats to render in the template
		'summary': {
			'properties_monitored': 124,
			'active_leases': 987,
			'avg_occupancy': '92.4%'
		}
	}

	return render(request, 'property_analytics.html', context)


@login_required
def advanced_analytics(request):
	"""Advanced analytics page with comprehensive data analysis tools.
	
	Provides filtering, grouping, charting, and export capabilities for 
	property data analysis using all available columns from the model.
	"""
	_apply_sso_context({}, request)
	allowed_property_numbers, allowed_property_names = _get_user_property_access(request)
	rls_active = not (allowed_property_numbers is None and allowed_property_names is None)
	allowed_name_set = set(allowed_property_names or []) if allowed_property_names is not None else None

	# Load real filter options from the database
	try:
		# Try to reuse cached filter options/maps (single source of truth)
		cache_ttl = 60 * 60  # 1 hour
		use_cached = allowed_name_set is None
		cached_filters = cache.get('analytics_filter_options') if use_cached else None
		if cached_filters:
			properties = cached_filters.get('properties', [])
			investors = cached_filters.get('investors', [])
			managers = cached_filters.get('managers', [])
			investor_properties = cached_filters.get('investor_properties', {})
			investor_managers = cached_filters.get('investor_managers', {})
			property_managers = cached_filters.get('property_managers', {})
		else:
			# Fetch all distinct (investor, regional_area_manager, property_name) tuples once
			distinct_rows = list(OlympusLeaseTrendAnalysis.objects.values('investor','regional_area_manager','property_name').distinct())
			# Build unique sets
			prop_set = set()
			inv_set = set()
			mgr_set = set()
			investor_properties = {}
			investor_managers = {}
			property_managers = {}
			for row in distinct_rows:
				inv = (row.get('investor') or '').strip()
				rm = (row.get('regional_area_manager') or '').strip()
				prop = (row.get('property_name') or '').strip()
				if prop:
					prop_set.add(prop)
				if inv:
					inv_set.add(inv)
				if rm:
					mgr_set.add(rm)
				# populate mappings
				if inv:
					investor_properties.setdefault(inv, set()).add(prop)
					investor_managers.setdefault(inv, set()).add(rm)
				if prop:
					property_managers.setdefault(prop, set()).add(rm)
			# Convert sets to sorted lists and remove empties
			properties = sorted([p for p in prop_set if p])
			investors = sorted([i for i in inv_set if i])
			managers = sorted([m for m in mgr_set if m])
			investor_properties = {k: sorted([p for p in v if p]) for k, v in investor_properties.items()}
			investor_managers = {k: sorted([m for m in v if m]) for k, v in investor_managers.items()}
			property_managers = {k: sorted([m for m in v if m]) for k, v in property_managers.items()}
			# Cache for faster subsequent page loads (only when unrestricted)
			if use_cached:
				cache.set('analytics_filter_options', {
					'properties': properties,
					'investors': investors,
					'managers': managers,
					'investor_properties': investor_properties,
					'investor_managers': investor_managers,
					'property_managers': property_managers
				}, timeout=cache_ttl)
		
	except Exception:
		# Fallback to empty lists if database query fails
		properties = []
		investors = []
		managers = []
		investor_properties = {}
		investor_managers = {}
		property_managers = {}

	# Apply RLS filtering to cached/computed options
	if allowed_name_set is not None:
		if not allowed_name_set:
			properties = []
			investors = []
			managers = []
			investor_properties = {}
			investor_managers = {}
			property_managers = {}
		else:
			property_managers = {
				prop: sorted({rm for rm in (rms or []) if rm})
				for prop, rms in property_managers.items()
				if prop in allowed_name_set
			}
			properties = sorted(property_managers.keys())
			investor_properties = {
				inv: sorted([prop for prop in (props or []) if prop in allowed_name_set])
				for inv, props in investor_properties.items()
			}
			investor_properties = {inv: props for inv, props in investor_properties.items() if props}
			investor_managers = {
				inv: sorted({rm for prop in props for rm in property_managers.get(prop, [])})
				for inv, props in investor_properties.items()
			}
			investor_managers = {inv: rms for inv, rms in investor_managers.items() if rms}
			investors = sorted(investor_properties.keys())
			managers = sorted({rm for rms in property_managers.values() for rm in rms})
	
	# Get period options for filter panel (years with quarters and months)
	# Use DashboardPageService to get properly formatted period options
	# Pass empty params to get all available periods
	period_service = DashboardPageService(
		{},
		allowed_property_numbers=allowed_property_numbers,
		allowed_property_names=allowed_property_names,
	)
	period_context = period_service.get_context()
	
	# Serialize to JSON for JavaScript
	import json
	context = {
		'page_title': 'Advanced Property Analytics',
		'properties': properties,
		'investors': investors,
		'managers': managers,
		'rls_active': rls_active,
		'allowed_property_numbers': allowed_property_numbers,
		'allowed_property_names': allowed_property_names,
		'investor_properties_json': json.dumps(investor_properties),
		'investor_managers_json': json.dumps(investor_managers),
		'property_managers_json': json.dumps(property_managers),
		'properties_json': json.dumps(properties),
		'managers_json': json.dumps(managers),
		# Filter panel required context
		'period_options': period_context.get('periods'),
		'selected_year': period_context.get('period_year'),
		'selected_quarter': period_context.get('period_quarter'),
		'selected_month': period_context.get('period_month'),
		'selected_period_mode': period_context.get('period_mode', 'year'),
		'investors_list': investors,  # For filter panel dropdown
		'regional_managers': managers,  # For filter panel dropdown
		'communities': [{'property_name': p} for p in properties],  # For filter panel dropdown
		'inv_to_regional_json': json.dumps(investor_managers),
		'inv_reg_to_communities_json': json.dumps(investor_properties),
		'no_property_access': allowed_name_set is not None and not allowed_name_set,
	}
	context = _apply_sso_context(context, request)
	return render(request, 'property_analytics_advanced.html', context)


@login_required
def analytics_query(request):
	"""API endpoint for advanced analytics queries.
	
	Processes filter parameters and returns aggregated data for charts,
	tables, and summary statistics. Supports various groupings and metrics.
	Accepts filters from both the filter panel and inline form controls.
	"""
	if request.method != 'POST':
		return JsonResponse({'error': 'POST method required'}, status=405)
	
	try:
		# Debug logging
		import logging
		logger = logging.getLogger(__name__)
		logger.info(f"Analytics query received - POST data: {dict(request.POST.lists())}")
		_apply_sso_context({}, request)
		allowed_property_numbers, allowed_property_names = _get_user_property_access(request)
		rls_active = not (allowed_property_numbers is None and allowed_property_names is None)
		if rls_active:
			allowed_numbers_set = set(allowed_property_numbers or [])
			allowed_names_set = set(allowed_property_names or [])
		else:
			allowed_numbers_set = None
			allowed_names_set = None
		
		# Get filter parameters - support both filter panel and inline form
		# Filter panel parameters
		period_years = request.POST.getlist('period_year')
		period_quarters = request.POST.getlist('period_quarter')
		period_months = request.POST.getlist('period_month')
		period_mode = request.POST.get('period_mode', '')
		filter_investors = request.POST.getlist('investor')  # from filter panel
		filter_managers = request.POST.getlist('regional_manager')  # from filter panel
		filter_communities = request.POST.getlist('community')  # from filter panel
		
		logger.info(f"Period mode: {period_mode}, Years: {period_years}, Quarters: {period_quarters}, Months: {period_months}")
		logger.info(f"Filters - Investors: {filter_investors}, Managers: {filter_managers}, Communities: {filter_communities}")
		
		# Inline form parameters (legacy)
		date_range = request.POST.get('date_range', 'last_30_days')
		start_date = request.POST.get('start_date')
		end_date = request.POST.get('end_date') 
		properties = request.POST.getlist('properties')
		investors = request.POST.getlist('investors')
		managers = request.POST.getlist('managers')
		
		# Merge filter panel and inline parameters
		if filter_investors:
			investors = filter_investors
		if filter_managers:
			managers = filter_managers
		if filter_communities:
			properties = filter_communities
			
		group_by = request.POST.get('group_by', '')
		metrics = request.POST.getlist('metrics')
		aggregation = request.POST.get('aggregation', 'sum')
		
		# Build base queryset
		qs = OlympusLeaseTrendAnalysis.objects.all()
		if allowed_numbers_set is not None:
			if not allowed_numbers_set and not (allowed_names_set or set()):
				qs = qs.none()
			elif allowed_numbers_set:
				qs = qs.filter(property_number__in=list(allowed_numbers_set))
			elif allowed_names_set:
				qs = qs.filter(property_name__in=list(allowed_names_set))
		elif allowed_names_set is not None:
			if not allowed_names_set:
				qs = qs.none()
			else:
				qs = qs.filter(property_name__in=list(allowed_names_set))
		
		# Apply period filters from filter panel if present
		if period_mode and (period_years or period_quarters or period_months):
			logger.info(f"Applying period filters - Mode: {period_mode}")
			from datetime import datetime, timedelta
			if period_mode == 'year' and period_years:
				if 'all' not in period_years:
					# Year filtering: snapshotdate is typically stored as "Mon-YYYY" format
					# Build Q objects for each year to match any month in that year
					year_queries = Q()
					for year in period_years:
						if year and year != 'all':
							# Match any date containing the year (e.g., "Jan-2024", "Feb-2024", etc.)
							year_queries |= Q(snapshotdate__contains=f'-{year}')
							logger.info(f"Adding year filter for: {year}")
					
					if year_queries:
						qs = qs.filter(year_queries)
						logger.info(f"Queryset filtered by years, count: {qs.count()}")
			elif period_mode == 'quarter' and period_quarters:
				# Quarter filtering: Parse quarter format like "Q1-2024" or "2024-Q1"
				if 'all' not in period_quarters:
					quarter_queries = Q()
					for quarter in period_quarters:
						if quarter and quarter != 'all':
							# Parse quarter (e.g., "Q1-2024" or "2024-Q1")
							if '-Q' in quarter or 'Q' in quarter:
								parts = quarter.replace('Q', '').split('-')
								if len(parts) == 2:
									q_num = parts[0] if parts[0].isdigit() and int(parts[0]) <= 4 else parts[1]
									year = parts[1] if parts[0].isdigit() and int(parts[0]) <= 4 else parts[0]
									
									# Map quarter to months
									quarter_months = {
										'1': ['Jan', 'Feb', 'Mar'],
										'2': ['Apr', 'May', 'Jun'],
										'3': ['Jul', 'Aug', 'Sep'],
										'4': ['Oct', 'Nov', 'Dec']
									}
									
									months = quarter_months.get(str(q_num), [])
									for month in months:
										quarter_queries |= Q(snapshotdate__startswith=f'{month}-{year}')
					
					if quarter_queries:
						qs = qs.filter(quarter_queries)
			elif period_mode == 'month' and period_months:
				if 'all' not in period_months:
					# Period months format: "Oct-2025", exact match
					qs = qs.filter(snapshotdate__in=period_months)
		# Apply date filters from inline form if no period filters
		elif date_range:
			from datetime import datetime, timedelta
			if date_range == 'custom' and start_date and end_date:
				# Handle both date formats: YYYY-MM-DD and Mon-YYYY
				qs = qs.filter(
					Q(snapshotdate__gte=start_date, snapshotdate__lte=end_date) |
					Q(snapshotdate__contains=start_date[:4]) |
					Q(snapshotdate__contains=end_date[:4])
				)
			elif date_range == 'last_30_days':
				thirty_days_ago = datetime.now() - timedelta(days=30)
				cutoff_date = thirty_days_ago.strftime('%Y-%m-%d')
				cutoff_month = thirty_days_ago.strftime('%b-%Y')
				qs = qs.filter(
					Q(snapshotdate__gte=cutoff_date) |
					Q(snapshotdate__contains=cutoff_month)
				)
			elif date_range == 'last_90_days':
				ninety_days_ago = datetime.now() - timedelta(days=90)
				cutoff_date = ninety_days_ago.strftime('%Y-%m-%d')
				cutoff_month = ninety_days_ago.strftime('%b-%Y')
				# Include exact-date rows and month-year formatted rows
				qs = qs.filter(
					Q(snapshotdate__gte=cutoff_date) |
					Q(snapshotdate__contains=cutoff_month)
				)
			elif date_range == 'last_6_months':
				six_months_ago = datetime.now() - timedelta(days=180)
				cutoff_date = six_months_ago.strftime('%Y-%m-%d')
				cutoff_month = six_months_ago.strftime('%b-%Y')
				qs = qs.filter(
					Q(snapshotdate__gte=cutoff_date) |
					Q(snapshotdate__contains=cutoff_month)
				)
			elif date_range == 'current_year':
				# Return rows for the current calendar year up to today. Some rows
				# may be stored as 'Mon-YYYY' strings so include both year-lookup
				# (works for DateField values) and a simple contains fallback.
				this_year = datetime.now().year
				today = datetime.now().date()
				qs = qs.filter(
					Q(snapshotdate__year=this_year, snapshotdate__lte=today) |
					Q(snapshotdate__contains=str(this_year))
				)
			elif date_range == 'last_year':
				# Interpret 'last_year' as the previous calendar year (Jan 1 - Dec 31 of prior year)
				prev_year = datetime.now().year - 1
				# Use __year lookup for DateFields and a contains fallback for string-stored month-year values
				qs = qs.filter(
					Q(snapshotdate__year=prev_year) |
					Q(snapshotdate__contains=str(prev_year))
				)
		
		# Apply other filters
		if properties and 'all' not in properties:
			qs = qs.filter(property_name__in=properties)
		if investors and 'all' not in investors:
			qs = qs.filter(investor__in=investors) 
		if managers and 'all' not in managers:
			qs = qs.filter(regional_area_manager__in=managers)
			
		# Prepare response data structure
		response_data = {
			'summary': {},
			'chart_data': {},
			'table_data': [],
			'insights': []
		}
		
		# Helper function to safely convert to numeric
		def safe_float(value, default=0.0):
			try:
				if value in ['', None, 'None', 'null']:
					return default
				return float(str(value).replace('$', '').replace(',', '').replace('%', ''))
			except (ValueError, TypeError):
				return default
		
		def safe_int(value, default=0):
			try:
				if value in ['', None, 'None', 'null']:
					return default
				return int(float(str(value).replace('$', '').replace(',', '').replace('%', '')))
			except (ValueError, TypeError):
				return default

		# Shared date parsing helper used for both cache and DB-derived rows
		def _to_date_generic(dv):
			if dv is None:
				return None
			if isinstance(dv, date):
				return dv
			# string handling: try ISO YYYY-MM-DD first
			try:
				return datetime.strptime(str(dv), '%Y-%m-%d').date()
			except Exception:
				pass
			# try Mon-YYYY like 'Jan-2024' -> return first day of month
			m = str(dv)
			if '-' in m:
				parts = m.split('-')
				if len(parts) == 2 and len(parts[1]) == 4:
					mn = parts[0]
					try:
						month_num = list(calendar.month_abbr).index(mn)
						return date(int(parts[1]), month_num, 1)
					except Exception:
						pass
			# fallback: try parsing generic date
			try:
				return datetime.fromisoformat(str(dv)).date()
			except Exception:
				return None
		
		# Prefer cached full dataset only when the user is unrestricted
		cached_full = cache.get('lease_trend_full_data') if not rls_active else None
		use_cached = cached_full is not None
		all_data = []
		if use_cached:
			# Filter cached rows in Python according to incoming filters to avoid DB round-trips
			# compute date thresholds
			now = datetime.now().date()
			thirty = now - timedelta(days=30)
			ninety = now - timedelta(days=90)
			six_months = now - timedelta(days=180)
			one_year = now - timedelta(days=365)

			for item in cached_full:
				# Apply filters: properties, investors, managers
				if properties and 'all' not in properties:
					pval = item.get('property_name') or item.get('property_name')
					if pval not in properties:
						continue
				if investors and 'all' not in investors:
					ival = item.get('investor')
					if ival not in investors:
						continue
				if managers and 'all' not in managers:
					mval = item.get('regional_area_manager')
					if mval not in managers:
						continue

				# Period filtering from filter panel (takes priority)
				snapshot_str = str(item.get('snapshotdate', ''))
				period_match = True
				
				if period_mode and (period_years or period_quarters or period_months):
					if period_mode == 'year' and period_years and 'all' not in period_years:
						# Check if snapshot contains any selected year (e.g., "Jan-2024" contains "2024")
						period_match = any(f'-{year}' in snapshot_str for year in period_years if year)
					elif period_mode == 'quarter' and period_quarters and 'all' not in period_quarters:
						# Check if snapshot month is in selected quarters
						quarter_match = False
						for quarter in period_quarters:
							if quarter and quarter != 'all':
								# Parse quarter (e.g., "Q1-2024")
								if '-Q' in quarter or 'Q' in quarter:
									parts = quarter.replace('Q', '').split('-')
									if len(parts) == 2:
										q_num = parts[0] if parts[0].isdigit() and int(parts[0]) <= 4 else parts[1]
										year = parts[1] if parts[0].isdigit() and int(parts[0]) <= 4 else parts[0]
										
										# Map quarter to months
										quarter_months = {
											'1': ['Jan', 'Feb', 'Mar'],
											'2': ['Apr', 'May', 'Jun'],
											'3': ['Jul', 'Aug', 'Sep'],
											'4': ['Oct', 'Nov', 'Dec']
										}
										
										months = quarter_months.get(str(q_num), [])
										for month in months:
											if snapshot_str.startswith(f'{month}-{year}'):
												quarter_match = True
												break
						period_match = quarter_match
					elif period_mode == 'month' and period_months and 'all' not in period_months:
						# Exact match for months (e.g., "Oct-2025")
						period_match = snapshot_str in period_months
				# Date range filtering (only if no period filters)
				elif date_range:
					sd = _to_date_generic(item.get('snapshotdate'))
					if sd is None:
						period_match = False
					else:
						if date_range == 'last_30_days' and sd < thirty:
							period_match = False
						elif date_range == 'last_90_days' and sd < ninety:
							period_match = False
						elif date_range == 'last_6_months' and sd < six_months:
							period_match = False
						elif date_range == 'last_year' and sd < one_year:
							period_match = False
						elif date_range == 'custom' and start_date and end_date:
							# parse provided start/end
							try:
								start_d = datetime.strptime(start_date, '%Y-%m-%d').date()
								ex_d = datetime.strptime(end_date, '%Y-%m-%d').date()
								if sd < start_d or sd > ex_d:
									period_match = False
							except Exception:
								pass
				
				if not period_match:
					continue

				all_data.append(item)

		# If cache was not used, pull data from DB into all_data
		if not use_cached:
			# Get all data and calculate stats manually due to mixed data types.
			# IMPORTANT: the underlying DB table/view does not have an implicit
			# `id` primary key column. Calling qs.values() without field names
			# causes Django to include the model pk ("id") in the SELECT which
			# raises a ProgrammingError. Explicitly request only fields that
			# exist on the model / DB to avoid that error.
			db_fields = [
				'snapshotdate', 'property_number', 'property_name', 'investor',
				'regional_area_manager', 'regional_director', 'asst_manager',
				'total_units', 'occupied_units', 'percentage_occupacy',
				'total_move_ins', 'total_move_outs', 'applications',
				'vacant_units_without_down_admin', 'effective_rent', 'market_rent',
				'avg_amount_per_sqft'
			]
			all_data = list(qs.values(*db_fields))

		# Calculate summary statistics
		# Only proceed if we have any data (either cached or from DB)
		if all_data:
			# Deduplicate by property and use latest snapshot per property to avoid double-counting
			# Build a map of property -> (snapshotdate, row)
			prop_latest = {}
			for item in all_data:
				# key off property_number_id when available, else property_number, else property_name
				pkey = item.get('property_number_id') if item.get('property_number_id') is not None else (item.get('property_number') or item.get('property_name'))
				if pkey is None:
					continue
				# parse snapshot date
				sd = _to_date_generic(item.get('snapshotdate'))
				# Use epoch zero for missing dates to ensure they are treated as older
				if sd is None:
					sd = date(1970,1,1)
				current = prop_latest.get(pkey)
				if current is None or sd > current[0]:
					prop_latest[pkey] = (sd, item)

		total_properties = len(prop_latest)
		# Sum totals from latest-per-property rows only
		total_units = 0
		occupied_units = 0
		occupancy_rates = []
		for sd, row in prop_latest.values():
			total_units += safe_int(row.get('total_units'))
			occupied_units += safe_int(row.get('occupied_units'))
			if row.get('percentage_occupacy') not in (None, '', 'None'):
				occupancy_rates.append(safe_float(row.get('percentage_occupacy')))
		avg_occupancy = sum(occupancy_rates) / len(occupancy_rates) if occupancy_rates else 0

		# Move ins/outs (from latest-per-property rows to avoid double-counting across snapshots)
		move_ins = sum(safe_int(row.get('total_move_ins')) for _, row in prop_latest.values() if row.get('total_move_ins'))
		move_outs = sum(safe_int(row.get('total_move_outs')) for _, row in prop_latest.values() if row.get('total_move_outs'))

		# Applications and other metrics (from latest-per-property rows)
		applications = sum(safe_int(row.get('applications')) for _, row in prop_latest.values() if row.get('applications'))
		vacant_units = sum(safe_int(row.get('vacant_units_without_down_admin')) for _, row in prop_latest.values() if row.get('vacant_units_without_down_admin'))
			
		response_data['summary'] = {
			'totalProperties': total_properties,
			'totalUnits': total_units,
			'occupiedUnits': occupied_units,
			'avgOccupancy': round(avg_occupancy, 1),
			'totalMoveIns': move_ins,
			'totalMoveOuts': move_outs,
			'totalApplications': applications,
			'vacantUnits': vacant_units
		}

		# Generate insights
		insights = []
		if avg_occupancy > 0:
			if avg_occupancy > 95:
				insights.append(f"Exceptional occupancy rate of {avg_occupancy:.1f}% - consider rent optimization")
			elif avg_occupancy > 90:
				insights.append(f"Excellent occupancy performance at {avg_occupancy:.1f}%")
			elif avg_occupancy > 85:
				insights.append(f"Good occupancy levels at {avg_occupancy:.1f}%")
			else:
				insights.append(f"Occupancy at {avg_occupancy:.1f}% - improvement opportunities available")

		if move_ins > 0 and move_outs > 0:
			net_change = move_ins - move_outs
			if net_change > 0:
				insights.append(f"Strong leasing activity: +{net_change} net move-ins")
			elif net_change < 0:
				insights.append(f"Higher turnover: {net_change} net move-outs")
			else:
				insights.append("Balanced tenant turnover activity")

		if applications > 0:
			insights.append(f"Strong demand with {applications:,} applications received")

		if vacant_units > 0:
			insights.append(f"{vacant_units:,} vacant units available for lease-up")

		response_data['insights'] = insights

		# Generate table data with proper field mapping
		table_fields = {
			'property_name': 'Property Name',
			'investor': 'Investor', 
			'regional_area_manager': 'Regional Manager',
			'regional_director': 'Regional Director',
			'total_units': 'Total Units',
			'occupied_units': 'Occupied Units', 
			'percentage_occupacy': 'Occupancy %',
			'total_move_ins': 'Move Ins',
			'total_move_outs': 'Move Outs',
			'applications': 'Applications',
			'effective_rent': 'Effective Rent',
			'market_rent': 'Market Rent',
			'vacant_units_without_down_admin': 'Vacant Units'
		}
			
		# Build field list based on selected metrics or default
		selected_fields = ['property_name', 'investor', 'regional_area_manager']
		if metrics:
			selected_fields.extend([field for field in table_fields.keys() if field in metrics])
		else:
			selected_fields.extend(['total_units', 'occupied_units', 'percentage_occupacy'])

		# Remove duplicates while preserving order
		seen = set()
		selected_fields = [x for x in selected_fields if not (x in seen or seen.add(x))]

		# If grouping, put group field first
		if group_by and group_by in table_fields:
			if group_by in selected_fields:
				selected_fields.remove(group_by)
			selected_fields.insert(0, group_by)

		# Include snapshot date when custom date range is used
		if date_range == 'custom' and 'snapshotdate' not in selected_fields:
			selected_fields.insert(0, 'snapshotdate')

		table_data = []
		for item in all_data[:100]:  # Limit to 100 rows for performance
			table_row = {}
			for field in selected_fields:
				if field in table_fields:
					display_name = table_fields[field]
					raw_value = item[field]

					# Format values based on field type
					if field in ['total_units', 'occupied_units', 'total_move_ins', 'total_move_outs', 'applications', 'vacant_units_without_down_admin']:
						table_row[display_name] = safe_int(raw_value)
					elif field == 'percentage_occupacy':
						table_row[display_name] = f"{safe_float(raw_value):.1f}%"
					elif field in ['effective_rent', 'market_rent', 'avg_amount_per_sqft']:
						table_row[display_name] = f"${safe_float(raw_value):,.2f}" if raw_value else "-"
					else:
						table_row[display_name] = str(raw_value) if raw_value else "-"

			table_data.append(table_row)

		response_data['table_data'] = table_data

		# Generate chart data
		# Classification of metrics: snapshot/state metrics need latest-per-property treatment,
		# event/flow metrics should be summed across the selected window.
		SNAPSHOT_METRICS = set(['total_units','occupied_units','vacant_units_without_down_admin','percentage_occupacy','effective_rent','market_rent','avg_amount_per_sqft'])
		EVENT_METRICS = set(['total_move_ins','total_move_outs','applications','visit','cancelled','denied'])

		from collections import defaultdict

		def latest_per_property_map(rows):
			"""Return map property_key -> latest_row (by parsed snapshotdate) from rows."""
			m = {}
			for r in rows:
				pkey = r.get('property_number') or r.get('property_name')
				if pkey is None:
					continue
				sd = _to_date_generic(r.get('snapshotdate'))
				if sd is None:
					sd = date(1970,1,1)
				cur = m.get(pkey)
				if cur is None or sd > cur[0]:
					m[pkey] = (sd, r)
			# return only rows (not the date)
			return {k: v[1] for k, v in m.items()}

		def latest_per_property_as_of(all_rows, as_of_date):
			"""Return list of latest rows per property with snapshotdate <= as_of_date."""
			m = {}
			for r in all_rows:
				pkey = r.get('property_number') or r.get('property_name')
				if pkey is None:
					continue
				sd = _to_date_generic(r.get('snapshotdate'))
				if sd is None:
					continue
				if sd <= as_of_date:
					cur = m.get(pkey)
					if cur is None or sd > cur[0]:
						m[pkey] = (sd, r)
			return [v[1] for v in m.values()]

		# Helper to aggregate a metric for a group of rows
		def aggregate_metric_for_group(rows, metric, aggregation_method):
			# rows: raw rows for group (all snapshots within window)
			# For snapshot metrics, operate on latest-per-property rows
			if metric in SNAPSHOT_METRICS:
				latest_rows = list(latest_per_property_map(rows).values())
				# Special handling for occupancy %: compute weighted portfolio occupancy
				if metric == 'percentage_occupacy':
					total_units = sum(safe_int(r.get('total_units')) for r in latest_rows)
					occupied = sum(safe_int(r.get('occupied_units')) for r in latest_rows)
					if aggregation_method == 'count':
						return len(latest_rows)
					# For sum/avg: return weighted occupancy percentage
					return (occupied / total_units * 100) if total_units else 0
				# For other snapshot numeric metrics
				values = []
				for r in latest_rows:
					val = r.get(metric)
					if val is None or val == '':
						continue
					if metric in ['avg_amount_per_sqft','effective_rent','market_rent']:
						values.append(safe_float(val))
					else:
						values.append(safe_int(val))
			else:
				# Event metrics operate over all rows in the window for the group
				values = []
				for r in rows:
					val = r.get(metric)
					if val is None or val == '':
						continue
					if metric in ['avg_amount_per_sqft','effective_rent','market_rent']:
						values.append(safe_float(val))
					else:
						values.append(safe_int(val))

			if not values:
				return 0
			if aggregation_method == 'sum':
				return sum(values)
			if aggregation_method == 'avg':
				return sum(values) / len(values)
			if aggregation_method == 'max':
				return max(values)
			if aggregation_method == 'min':
				return min(values)
			if aggregation_method == 'count':
				# For snapshot metrics, count distinct properties (values built from latest_rows)
				if metric in SNAPSHOT_METRICS:
					return len(latest_per_property_map(rows))
				# For event metrics, count rows
				return len(values)
			# default
			return sum(values)

		if group_by and group_by in table_fields:
			# Group data for chart
			grouped_data = defaultdict(list)

			for item in all_data:
				group_value = str(item.get(group_by) or '')
				if group_value:
					grouped_data[group_value].append(item)

			chart_labels = list(grouped_data.keys())
			datasets = []
			selected_metrics = metrics if metrics else ['percentage_occupacy']
			palette = ['#1E40AF', '#059669', '#5B21B6', '#EA580C', '#7C2D12']
			negative_color = '#DC2626'
			always_positive_metrics = set(['percentage_occupacy', 'occupied_units', 'total_units', 'total_move_ins', 'applications', 'effective_rent', 'market_rent', 'avg_amount_per_sqft'])
			always_negative_metrics = set(['total_move_outs', 'vacant_units_without_down_admin', 'vacant_units'])

			for i, metric in enumerate(selected_metrics[:6]):
				metric_label = table_fields.get(metric, metric.replace('_', ' ').title())
				chart_values = []
				for group_name in chart_labels:
					rows = grouped_data.get(group_name, [])
					val = aggregate_metric_for_group(rows, metric, aggregation)
					chart_values.append(round(val, 2))

				aggregation_label = aggregation.capitalize()
				dataset_label = f'{aggregation_label} {metric_label}'
				negative_flag = any(v < 0 for v in chart_values)
				if metric in always_positive_metrics:
					negative_flag = False
				if metric in always_negative_metrics:
					negative_flag = True
				color = negative_color if negative_flag else palette[i % len(palette)]
				bg_color = 'rgba(30, 64, 175, 0.8)'
				if color == '#059669': bg_color = 'rgba(5, 150, 105, 0.8)'
				elif color == '#5B21B6': bg_color = 'rgba(91, 33, 182, 0.8)'
				elif color == '#EA580C': bg_color = 'rgba(234, 88, 12, 0.8)'
				elif color == '#7C2D12': bg_color = 'rgba(124, 45, 18, 0.8)'

				datasets.append({
					'label': dataset_label,
					'data': chart_values,
					'borderColor': color,
					'backgroundColor': bg_color,
				})
		
			# Create a dataset for each selected metric
			palette = ['#1E40AF', '#059669', '#5B21B6', '#EA580C', '#7C2D12']  # calm, readable colors
			negative_color = '#DC2626'
			always_positive_metrics = set(['percentage_occupacy', 'occupied_units', 'total_units', 'total_move_ins', 'applications', 'effective_rent', 'market_rent', 'avg_amount_per_sqft'])
			always_negative_metrics = set(['total_move_outs', 'vacant_units_without_down_admin', 'vacant_units'])

			for i, metric in enumerate(selected_metrics[:6]):  # Limit to 6 metrics for readability
				metric_label = table_fields.get(metric, metric.replace('_', ' ').title())
				chart_values = []
				# ensure date_rows and final_date_keys exist (some fallback branches build them earlier)
				if 'final_date_keys' not in locals():
					final_date_keys = []
				if 'date_rows' not in locals():
					date_rows = {}
				for date_key in final_date_keys:
					# For each date bucket, collect rows and compute aggregate using helpers
					rows_for_bucket = date_rows.get(date_key, []) if date_rows else []
					if not rows_for_bucket:
						chart_values.append(0)
						continue
					# If metric is a snapshot metric, compute latest-as-of for that date and aggregate
					try:
						# convert date_key to date for comparisons when needed
						as_of = None
						if isinstance(date_key, str) and len(date_key) >= 8 and '-' in date_key:
							try:
								as_of = datetime.strptime(date_key, '%Y-%m-%d').date()
							except Exception:
								as_of = None
						# For monthly buckets, date_key may be 'YYYY-MM' — treat as month-end
						if as_of is None and isinstance(date_key, str) and re.match(r'^\d{4}-\d{2}$', str(date_key)):
							try:
								month_end = datetime.strptime(date_key + '-01', '%Y-%m-%d')
								# move to last day of month
								last_day = calendar.monthrange(month_end.year, month_end.month)[1]
								as_of = date(month_end.year, month_end.month, last_day)
							except Exception:
								as_of = None
						# If we have an as_of date, get latest rows as-of that date
						if as_of:
							bucket_rows = latest_per_property_as_of(all_data, as_of)
						else:
							# fallback: use the rows that are in the bucket
							bucket_rows = rows_for_bucket
						val = aggregate_metric_for_group(bucket_rows, metric, aggregation)
					except Exception:
						# on any error, fallback to previous numeric-list approach (safe)
						try:
							metric_values = []
							for r in rows_for_bucket:
								if metric == 'percentage_occupacy':
									metric_values.append(safe_float(r.get(metric)))
								else:
									metric_values.append(safe_int(r.get(metric)))
							if metric_values:
								val = sum(metric_values) if aggregation == 'sum' else (sum(metric_values) / len(metric_values) if aggregation == 'avg' else len(metric_values) if aggregation == 'count' else sum(metric_values))
							else:
								val = 0
						except Exception:
							val = 0
					chart_values.append(round(val, 2))
				
				aggregation_label = aggregation.capitalize()
				dataset_label = f'{aggregation_label} {metric_label}'
				
				negative_flag = any(v < 0 for v in chart_values)
				if metric in always_positive_metrics:
					negative_flag = False
				if metric in always_negative_metrics:
					negative_flag = True

				if negative_flag:
					color = negative_color
				else:
					color = palette[i % len(palette)]

				if color == '#1E40AF':
					bg_color = 'rgba(30, 64, 175, 0.8)'
				elif color == '#059669':
					bg_color = 'rgba(5, 150, 105, 0.8)'
				elif color == '#5B21B6':
					bg_color = 'rgba(91, 33, 182, 0.8)'
				elif color == '#EA580C':
					bg_color = 'rgba(234, 88, 12, 0.8)'
				elif color == '#7C2D12':
					bg_color = 'rgba(124, 45, 18, 0.8)'
				elif color == negative_color:
					bg_color = 'rgba(220, 38, 38, 0.8)'
				else:
					bg_color = 'rgba(30, 64, 175, 0.8)'

				datasets.append({
					'label': dataset_label,
					'data': chart_values,
					'borderColor': color, 
					'backgroundColor': bg_color,
					'tension': 0.4
				})
			
			response_data['chart_data'] = {
				'labels': chart_labels,
				'datasets': datasets
			}
		
		# Safety: if summary appears empty (all zeros) but we have table rows or raw data,
		# recompute summary from deduplicated latest-per-property rows so UI cards show valid numbers.
		try:
			summary = response_data.get('summary', {})
			if summary and (summary.get('totalUnits') in (0, None)):
				# attempt to rebuild from all_data if available
				if 'all_data' in locals() and all_data:
					prop_latest = {}
					for item in all_data:
						pkey = item.get('property_number_id') if item.get('property_number_id') is not None else (item.get('property_number') or item.get('property_name'))
						if pkey is None:
							continue
						sd = _to_date_generic(item.get('snapshotdate'))
						if sd is None:
							sd = date(1970,1,1)
						cur = prop_latest.get(pkey)
						if cur is None or sd > cur[0]:
							prop_latest[pkey] = (sd, item)
					# compute sums
					total_units = sum(int(r.get('total_units') or 0) for (_, r) in prop_latest.values())
					occupied_units = sum(int(r.get('occupied_units') or 0) for (_, r) in prop_latest.values())
					occupancy_rates = [safe_float(r.get('percentage_occupacy')) for (_, r) in prop_latest.values() if r.get('percentage_occupacy') not in (None, '', 'None')]
					avg_occupancy = sum(occupancy_rates) / len(occupancy_rates) if occupancy_rates else 0
					response_data['summary'].update({
						'totalProperties': len(prop_latest),
						'totalUnits': total_units,
						'occupiedUnits': occupied_units,
						'avgOccupancy': round(avg_occupancy, 1)
					})

					# Activity metrics (move-ins/move-outs/applications) should be
					# aggregated across the selected date window (all_data). Vacant
					# units are a snapshot metric and should come from the latest
					# per-property row.
					move_ins = sum(int((r.get('total_move_ins') or 0)) for r in all_data)
					move_outs = sum(int((r.get('total_move_outs') or 0)) for r in all_data)
					applications = sum(int((r.get('applications') or 0)) for r in all_data)
					vacant_units = sum(int(r.get('vacant_units_without_down_admin') or 0) for (_, r) in prop_latest.values())
					response_data['summary'].update({
						'totalMoveIns': move_ins,
						'totalMoveOuts': move_outs,
						'totalApplications': applications,
						'vacantUnits': vacant_units
					})
		except Exception:
			# if any error here, swallow so we still return the existing response
			import traceback
			traceback.print_exc()

		# Fallback: if chart_data is effectively empty but we have table rows or a populated summary,
		# synthesize a simple chart and friendly insights so the UI isn't left blank.
		try:
			chart = response_data.get('chart_data') or {}
			needs_fallback = False
			if not chart.get('labels') or not chart.get('datasets'):
				needs_fallback = True
			elif isinstance(chart.get('datasets'), list) and len(chart.get('datasets')) > 0 and chart['datasets'][0].get('label') == 'No Data':
				needs_fallback = True
			# Only build fallback when we have table data or a non-empty summary
			if needs_fallback and response_data.get('table_data'):
				# If the request is for last_30_days, prefer to synthesize a daily occupancy
				# time-series from `all_data` so the chart x-axis is dates. Only fall back to
				# a property-based chart if synthesis fails.
				table = response_data['table_data']
				if date_range == 'last_30_days' and all_data:
					try:
						# Build last-30-days keys
						from datetime import datetime as _dt, timedelta as _td
						today = _dt.now().date()
						final_date_keys = []
						chart_labels = []
						for i in range(29, -1, -1):
							d = today - _td(days=i)
							final_date_keys.append(d.strftime('%Y-%m-%d'))
							chart_labels.append(d.strftime('%m/%d'))
						# Aggregate occupancy per day by matching snapshot date or month-year
						metric = 'percentage_occupacy'
						values = []
						last_val = None
						for dk in final_date_keys:
							key_date = None
							try:
								key_date = _dt.strptime(dk, '%Y-%m-%d').date()
							except Exception:
								pass
							# collect matching values from all_data
							matches = []
							for item in all_data:
								raw = item.get('snapshotdate')
								dt_parsed = _to_date_generic(raw)
								if dt_parsed is None:
									continue
								if key_date and (dt_parsed == key_date or (dt_parsed.year == key_date.year and dt_parsed.month == key_date.month)):
									val = safe_float(item.get(metric))
									matches.append(val)
							if matches:
								last_val = sum(matches) / len(matches)
								values.append(round(last_val, 2))
							else:
								values.append(round(last_val or 0, 2))
						# If we got non-zero points, use this time-series
						if any(values):
							response_data['chart_data'] = {
								'labels': chart_labels,
								'datasets': [{
									'label': 'Occupancy %',
									'data': values,
									'borderColor': '#1E40AF',
									'backgroundColor': 'rgba(30, 64, 175, 0.1)',
									'tension': 0.4
								}]
							}
							# Build simple insights from summary
							s = response_data.get('summary', {})
							ins = []
							if s.get('totalProperties'):
								ins.append(f"{s.get('totalProperties'):,} properties included in this analysis.")
							if s.get('totalUnits'):
								ins.append(f"{s.get('totalUnits'):,} total units across the selected set.")
							if s.get('totalMoveIns'):
								ins.append(f"{s.get('totalMoveIns'):,} move-ins in the selected period.")
							if s.get('totalApplications'):
								ins.append(f"{s.get('totalApplications'):,} applications received.")
							if not ins:
								ins.append('Data is available but not enough time-series points to build a trend. Try a wider date range or different grouping.')
							response_data['insights'] = ins
					except Exception:
						# if synthesis fails, fall back to property-based chart below
						import traceback; traceback.print_exc()
				# if synthesis did not set chart_data, proceed to property-based chart
				if not response_data.get('chart_data'):
					# Prefer occupancy percentage if present, otherwise total units per property
					labels = [row.get('Property Name') or row.get('property_name') or f"Property {i+1}" for i, row in enumerate(table[:10])]
					if table and 'Occupancy %' in table[0]:
						values = []
						for row in table[:10]:
							v = row.get('Occupancy %')
							try:
								values.append(float(str(v).replace('%','')))
							except Exception:
								values.append(0)
						dataset_label = 'Occupancy %'
					else:
						values = [int(row.get('Total Units') or 0) for row in table[:10]]
						dataset_label = 'Total Units'
					response_data['chart_data'] = {
						'labels': labels,
						'datasets': [{
							'label': dataset_label,
							'data': values,
							'borderColor': '#1E40AF',
							'backgroundColor': 'rgba(30, 64, 175, 0.1)',
							'tension': 0.4
						}]
					}
				# Build simple insights from summary so the key insights card is useful
				s = response_data.get('summary', {})
				ins = []
				if s.get('totalProperties'):
					ins.append(f"{s.get('totalProperties'):,} properties included in this analysis.")
				if s.get('totalUnits'):
					ins.append(f"{s.get('totalUnits'):,} total units across the selected set.")
				if s.get('totalMoveIns'):
					ins.append(f"{s.get('totalMoveIns'):,} move-ins in the selected period.")
				if s.get('totalApplications'):
					ins.append(f"{s.get('totalApplications'):,} applications received.")
				if not ins:
					ins.append('Data is available but not enough time-series points to build a trend. Try a wider date range or different grouping.')
				response_data['insights'] = ins
		except Exception:
			# Never fail the API for UI rendering issues; swallow and return whatever we have.
			import traceback; traceback.print_exc()
		
		return JsonResponse(response_data)
		
	except Exception as e:
		import traceback
		traceback.print_exc()
		return JsonResponse({'error': f'Analysis error: {str(e)}'}, status=500)


def parse_period(period):
	# period: 'Jun-2025', '2025', '2025-Q1', etc.
	if re.match(r'\d{4}-Q[1-4]', period):
		year, q = period.split('-Q')
		q = int(q)
		months = {
			1: ['Jan', 'Feb', 'Mar'],
			2: ['Apr', 'May', 'Jun'],
			3: ['Jul', 'Aug', 'Sep'],
			4: ['Oct', 'Nov', 'Dec']
		}[q]
		return year, months
	elif re.match(r'\d{4}', period):
		return period, None
	elif re.match(r'[A-Za-z]{3}-\d{4}', period):
		m, y = period.split('-')
		return y, [m]
	return None, None


def _extract_filter_list(request, params, key):
	"""Return list of values for a multi-select filter key from request/params."""
	values = []
	if request is not None and hasattr(request, 'GET') and hasattr(request.GET, 'getlist'):
		values = request.GET.getlist(key)
	if not values:
		if hasattr(params, 'getlist'):
			values = params.getlist(key)
		else:
			param_val = params.get(key) if hasattr(params, 'get') else None
			if isinstance(param_val, (list, tuple)):
				values = list(param_val)
			elif param_val:
				values = [param_val]
	return [v for v in values if v]


def _month_label_to_date(label):
	if not label:
		return None
	for fmt in ('%b-%Y', '%Y-%m'):
		try:
			dt = datetime.strptime(label, fmt)
			return date(dt.year, dt.month, 1)
		except Exception:
			continue
	return None


def _quarter_label_to_months(label):
	if not label:
		return []
	label_norm = label.replace(' ', '').upper()
	match = re.match(r'Q([1-4])-(\d{4})', label_norm)
	if not match:
		match = re.match(r'(\d{4})-Q([1-4])', label_norm)
	if not match:
		return []
	if label_norm.startswith('Q'):
		q = int(match.group(1))
		year = int(match.group(2))
	else:
		year = int(match.group(1))
		q = int(match.group(2))
	start_month = (q - 1) * 3 + 1
	return [date(year, start_month + offset, 1) for offset in range(3)]


def _resolve_selected_month_starts(request, params, svc_ctx):
	"""Return list of month-start dates matching the current period selection."""
	sel_mode = svc_ctx.get('period_mode') or (params.get('period_mode') if hasattr(params, 'get') else None)
	months = []
	if sel_mode == 'month':
		labels = _extract_filter_list(request, params, 'period_month')
		if not labels:
			fallback = svc_ctx.get('selected_period') or svc_ctx.get('period_month')
			if fallback:
				labels = [fallback]
		for lbl in labels:
			dt = _month_label_to_date(lbl)
			if dt:
				months.append(dt)
	elif sel_mode == 'quarter':
		labels = _extract_filter_list(request, params, 'period_quarter')
		if not labels:
			fallback = svc_ctx.get('period_quarter') or svc_ctx.get('selected_period')
			if fallback:
				labels = [fallback]
		for lbl in labels:
			months.extend(_quarter_label_to_months(lbl))
	elif sel_mode == 'year':
		labels = _extract_filter_list(request, params, 'period_year')
		if not labels:
			fallback = svc_ctx.get('period_year') or svc_ctx.get('selected_period')
			if fallback:
				labels = [fallback]
		normalized = [l for l in labels if l]
		if normalized and not any(str(l).lower() == 'all' for l in normalized):
			for lbl in normalized:
				try:
					yr = int(lbl)
					for m in range(1, 13):
						months.append(date(yr, m, 1))
				except Exception:
					continue
	else:
		fallback = svc_ctx.get('selected_period')
		dt = _month_label_to_date(fallback)
		if dt:
			months.append(dt)
	return sorted({m for m in months})


def _quote_ident(identifier):
	ident = identifier.replace('"', '""').replace('%', '%%')
	return '"' + ident + '"'


def _get_finance_scorecard_columns():
	columns = []
	try:
		with connection.cursor() as cur:
			cur.execute(
				"""
				SELECT column_name
				FROM information_schema.columns
				WHERE table_schema = %s AND table_name = %s
				ORDER BY ordinal_position
				""",
				['web_ai', 'finance_kpi_scorecard']
			)
			columns = [row[0] for row in cur.fetchall()]
	except Exception as exc:
		print('Finance KPI scorecard column introspection failed:', exc)

	if columns:
		return columns

	try:
		with connection.cursor() as cur:
			cur.execute(
				"""
				SELECT attname
				FROM pg_attribute
				WHERE attrelid = 'web_ai.finance_kpi_scorecard'::regclass
				  AND attnum > 0
				  AND NOT attisdropped
				ORDER BY attnum
				"""
			)
			columns = [row[0] for row in cur.fetchall()]
	except Exception as exc:
		print('Finance KPI scorecard pg_attribute introspection failed:', exc)
	return columns


_KEYWORD_SYNONYMS = {
	'operating': ['operating', 'oper', 'op'],
	'revenue': ['revenue', 'rev'],
	'expense': ['expense', 'exp'],
	'yoy': ['yoy', 'yo_y', 'yy', 'yearover', 'year_over_year', 'year-over-year'],
	'executed': ['executed', 'exec'],
	'rent': ['rent'],
	'noi': ['noi'],
	'place': ['place', 'inplace', 'in_place'],
	'sq': ['sq', 'sqft', 'psf', 'per_sq', 'per_sqft'],
}


def _keyword_matches_column(name, keyword):
	options = _KEYWORD_SYNONYMS.get(keyword, [keyword])
	return any(opt in name for opt in options)


def _find_column_by_keywords(columns, keywords):
	for col in columns:
		name = (col or '').lower()
		if all(_keyword_matches_column(name, keyword) for keyword in keywords):
			return col
	return None


def _find_column_by_keywords_excluding(columns, keywords, exclude=None):
	exclude_set = set(exclude or [])
	for col in columns:
		if not col or col in exclude_set:
			continue
		name = (col or '').lower()
		if all(_keyword_matches_column(name, keyword) for keyword in keywords):
			return col
	return None


def _find_exact_column(columns, target):
	for col in columns:
		if col and col.lower() == target.lower():
			return col
	return None


TOTAL_UNIT_DRILL_VIEW = 'web_ai.total_unit_occupancy_drill_through'
TOTAL_UNIT_DRILL_PAGE_SIZE = 500

TOTAL_UNIT_FILTER_FIELDS = [
	{'key': 'community', 'label': 'Community', 'keywords': ['community']},
	{'key': 'regional_manager', 'label': 'Regional Manager', 'keywords': ['regional', 'manager']},
	{'key': 'regional_vp', 'label': 'Regional VP | Sr. VP', 'keywords': ['regional', 'vp']},
	{'key': 'investor', 'label': 'Investor', 'keywords': ['investor']},
	{'key': 'unit', 'label': 'Unit', 'exact': 'unit', 'keywords': ['unit']},
]

TOTAL_UNIT_TABLE_FIELDS = [
	{'key': 'property_name', 'label': 'Property Name', 'keywords': ['property', 'name']},
	{'key': 'unit_identifier', 'label': 'Unit', 'keywords': ['unit']},
	{'key': 'floor_plan', 'label': 'Floor Plan', 'keywords': ['floor', 'plan']},
	{'key': 'beds_baths', 'label': 'Beds / Baths', 'keywords': ['bed', 'bath']},
	{'key': 'amenity_value', 'label': 'Amenity Value', 'keywords': ['amenity', 'value']},
	{'key': 'move_in_date', 'label': 'Move In', 'keywords': ['move', 'in']},
	{'key': 'lease_start', 'label': 'Lease Start', 'keywords': ['lease', 'start']},
	{'key': 'lease_end', 'label': 'Lease End', 'keywords': ['lease', 'end']},
	{'key': 'lease_term', 'label': 'Lease Term', 'keywords': ['lease', 'term']},
	{'key': 'resident_name', 'label': 'Resident Name', 'keywords': ['resident', 'name']},
	{'key': 'effective_rent', 'label': 'Effective Rent', 'keywords': ['effective', 'rent']},
	{'key': 'market_rent', 'label': 'Market Rent', 'keywords': ['market', 'rent']},
	{'key': 'type', 'label': 'Type', 'keywords': ['type']},
	{'key': 'site_unit_id', 'label': 'Site / Unit Id', 'keywords': ['site', 'unit', 'id']},
]

TOTAL_UNIT_METRIC_HINTS = {
	'resident_name': ['resident', 'name'],
	'ntv_flag': ['ntv'],
	'exposure_8_weeks': ['exposure', '8'],
	'unit_type': ['type'],
	'move_out_date': ['move', 'out'],
	'scheduled_move_in': ['scheduled', 'move', 'in'],
}

VACANT_NOT_LEASED_STATUSES = (
	'Vacant Not Leased Not Ready',
	'Vacant Not Leased Ready',
)
VACANT_LEASED_STATUSES = (
	'Vacant Leased Ready',
	'Vacant Leased Not Ready',
)
NTV_NOT_LEASED_STATUS = 'NTV Not Leased'
NTV_LEASED_STATUS = 'NTV Leased'
VACANT_NOT_LEASED_TYPES = (
	'Vacant Not Leased Not Ready',
	'Vacant Not Leased Ready',
)
VACANT_LEASED_TYPES = (
	'Vacant Leased Ready',
	'Vacant Leased Not Ready',
)
NTV_TYPES = (
	NTV_LEASED_STATUS,
	NTV_NOT_LEASED_STATUS,
)

TOTAL_UNIT_CURRENCY_FIELDS = {'amenity_value', 'effective_rent', 'market_rent'}
TOTAL_UNIT_DATE_FIELDS = {'move_in_date', 'lease_start', 'lease_end'}


def _clean_numeric_expr(column_name):
	ident = _quote_ident(column_name)
	return f"NULLIF(REGEXP_REPLACE({ident}::text, '[^0-9.-]', '', 'g'), '')::numeric"


def _get_total_unit_drill_columns():
	columns = []
	try:
		with connection.cursor() as cur:
			cur.execute(
				"""
				SELECT column_name
				FROM information_schema.columns
				WHERE table_schema = %s AND table_name = %s
				ORDER BY ordinal_position
				""",
				['web_ai', 'total_unit_occupancy_drill_through']
			)
			columns = [row[0] for row in cur.fetchall()]
	except Exception as exc:
		print('Total unit drill-through column introspection failed:', exc)

	if columns:
		return columns

	try:
		with connection.cursor() as cur:
			cur.execute(
				"""
				SELECT attname
				FROM pg_attribute
				WHERE attrelid = 'web_ai.total_unit_occupancy_drill_through'::regclass
				  AND attnum > 0
				  AND NOT attisdropped
				ORDER BY attnum
				"""
			)
			columns = [row[0] for row in cur.fetchall()]
	except Exception as exc:
		print('Total unit drill-through pg_attribute introspection failed:', exc)
	return columns


def _format_total_unit_value(alias, value):
	if value is None:
		return '--'
	if isinstance(value, (datetime, date)):
		return value.strftime('%b %d, %Y')
	if isinstance(value, Decimal):
		value = float(value)
	if alias in TOTAL_UNIT_CURRENCY_FIELDS:
		try:
			return f"${float(value):,.2f}"
		except Exception:
			# Value may already be formatted (e.g. "$1,771.00") coming from the view.
			# Avoid prefixing another dollar sign — normalize sensible cases.
			s = str(value).strip()
			# If value already contains a dollar sign, assume it's formatted correctly.
			if '$' in s:
				return s
			# Try stripping commas/non-breaking spaces and format if numeric-like
			try:
				s2 = s.replace(',', '').replace('\u00A0', '')
				# Handle parentheses negative format
				if s2.startswith('(') and s2.endswith(')'):
					s2 = '-' + s2[1:-1]
				num = float(s2)
				return f"${num:,.2f}"
			except Exception:
				# Fallback: return the raw string (no extra $ prefix)
				return s
	if alias in TOTAL_UNIT_DATE_FIELDS:
		try:
			parsed = datetime.strptime(str(value), '%Y-%m-%d').date()
			return parsed.strftime('%b %d, %Y')
		except Exception:
			return str(value)
	text = str(value).strip()
	return text or '--'


def _fetch_total_unit_filter_options(columns, property_number_col=None, property_name_col=None, community_col=None, allowed_numbers=None, allowed_names=None):
	allowed_numbers = list(allowed_numbers or [])
	allowed_names = [str(name).strip() for name in (allowed_names or []) if name]
	restrict_clauses = []
	restrict_params = []
	if allowed_numbers and property_number_col:
		number_params = [str(num) for num in allowed_numbers]
		placeholders = ','.join(['%s'] * len(number_params))
		restrict_clauses.append(f"TRIM({_quote_ident(property_number_col)}::text) IN ({placeholders})")
		restrict_params.extend(number_params)
	elif allowed_numbers and community_col:
		community_ident = _quote_ident(community_col)
		number_params = [f"{num}-%" for num in allowed_numbers]
		clause = ' OR '.join([f"TRIM({community_ident}::text) ILIKE %s" for _ in number_params])
		restrict_clauses.append('(' + clause + ')')
		restrict_params.extend(number_params)
	if allowed_names and property_name_col:
		name_params = [str(name) for name in allowed_names]
		placeholders = ','.join(['%s'] * len(name_params))
		restrict_clauses.append(f"TRIM({_quote_ident(property_name_col)}::text) IN ({placeholders})")
		restrict_params.extend(name_params)
	rls_active = bool(allowed_numbers or allowed_names)
	if rls_active and not restrict_clauses:
		restrict_clauses = ['1=0']
	restrict_sql = ''
	if restrict_clauses:
		if restrict_clauses == ['1=0']:
			restrict_sql = ' AND 1=0'
		else:
			restrict_sql = ' AND (' + ' OR '.join(restrict_clauses) + ')'

	options = {}
	for field in TOTAL_UNIT_FILTER_FIELDS:
		col = _find_column_by_keywords(columns, field['keywords'])
		if not col:
			options[field['key']] = []
			continue
		ident = _quote_ident(col)
		sql = (
			f"SELECT DISTINCT {ident} FROM {TOTAL_UNIT_DRILL_VIEW} "
			f"WHERE {ident} IS NOT NULL AND TRIM({ident}::text) <> ''"
			f"{restrict_sql} ORDER BY {ident} ASC LIMIT 400"
		)
		try:
			with connection.cursor() as cur:
				params = list(restrict_params)
				cur.execute(sql, params)
				vals = [row[0] for row in cur.fetchall()]
		except Exception as exc:
			print(f"Total unit drill filter options failed for {field['key']}:", exc)
			vals = []
		options[field['key']] = [str(v).strip() for v in vals if v]
	return options


def _get_trade_out_columns():
	columns = []
	try:
		with connection.cursor() as cur:
			cur.execute(
				"""
				SELECT column_name
				FROM information_schema.columns
				WHERE table_schema = %s AND table_name = %s
				ORDER BY ordinal_position
				""",
				['web_ai', 'trade_out_drill_through']
			)
			columns = [row[0] for row in cur.fetchall()]
	except Exception as exc:
		print('Trade out drill-through column introspection failed:', exc)
	if columns:
		return columns
	try:
		with connection.cursor() as cur:
			cur.execute(
				"""
				SELECT attname
				FROM pg_attribute
				WHERE attrelid = 'web_ai.trade_out_drill_through'::regclass
				  AND attnum > 0
				  AND NOT attisdropped
				ORDER BY attnum
				"""
			)
			columns = [row[0] for row in cur.fetchall()]
	except Exception as exc:
		print('Trade out drill-through pg_attribute introspection failed:', exc)
	return columns


def _fetch_total_unit_summary(filter_clauses, filter_params, metric_columns):
	summary = {
		'unit_count': 0,
		'occupancy_pct': None,
		'exposure_8_weeks': None,
		'vacant_units': None,
		'ntv_units': None,
		'exposure_units': None,
	}

	# Count unit records directly so drill-through totals reflect every matching row.
	cols_for_count = _get_total_unit_drill_columns()
	site_id_col = _find_exact_column(cols_for_count, 'site_id_property_unit_number') or _find_exact_column(cols_for_count, 'OneSiteID-Property-Unit') or _find_column_by_keywords(cols_for_count, ['site', 'unit', 'id'])
	if site_id_col:
		sql_parts = [f"COUNT({_quote_ident(site_id_col)}) AS total_units"]
	else:
		sql_parts = ["COUNT(unit) AS total_units"]
	resident_col = metric_columns.get('resident_name')
	if resident_col:
		ident = _quote_ident(resident_col)
		sql_parts.append(
			f"COUNT(*) FILTER (WHERE COALESCE(NULLIF({ident}::text, ''), NULL) IS NOT NULL) AS occupied_units"
		)
		sql_parts.append(
			f"COUNT(*) FILTER (WHERE COALESCE(NULLIF({ident}::text, ''), NULL) IS NULL) AS vacant_units"
		)
	ntv_col = metric_columns.get('ntv_flag')
	if ntv_col:
		ntv_ident = _quote_ident(ntv_col)
		sql_parts.append(
			f"COUNT(*) FILTER (WHERE COALESCE(NULLIF({ntv_ident}::text, ''), NULL) IS NOT NULL) AS ntv_units"
		)
	exposure_col = metric_columns.get('exposure_8_weeks')
	if exposure_col:
		sql_parts.append(f"AVG({_clean_numeric_expr(exposure_col)}) AS exposure_8_weeks")

	sql = f"SELECT {', '.join(sql_parts)} FROM {TOTAL_UNIT_DRILL_VIEW}"
	# Always exclude Livcor properties from the Unit Count to be consistent
	# with dashboard KPI expectations. Add the investor exclusion clause
	# in a normalized (lower/trim) form.
	cols_for_count2 = cols_for_count
	inv_col = _find_column_by_keywords(cols_for_count2, ['investor'])
	local_clauses = list(filter_clauses) if filter_clauses else []
	local_params = list(filter_params) if filter_params else []
	if inv_col:
		inv_ident = _quote_ident(inv_col)
		local_clauses.append(f"LOWER(TRIM({inv_ident}::text)) NOT LIKE %s")
		local_params.append('%livcor%')
	if local_clauses:
		sql += ' WHERE ' + ' AND '.join(local_clauses)

	try:
		with connection.cursor() as cur:
			cur.execute(sql, local_params)
			row = cur.fetchone()
			col_names = [desc[0] for desc in cur.description]
			data = dict(zip(col_names, row if row else []))
	except Exception as exc:
		print('Total unit drill summary query failed:', exc)
		return summary

	total_units = data.get('total_units') or 0
	summary['unit_count'] = total_units
	occupied_units = data.get('occupied_units')
	vacant_units = data.get('vacant_units')
	if vacant_units is not None:
		summary['vacant_units'] = int(vacant_units)
	if data.get('ntv_units') is not None:
		summary['ntv_units'] = int(data['ntv_units'])
	if total_units and occupied_units is not None:
		summary['occupancy_pct'] = round((occupied_units / total_units) * 100, 2)
	elif total_units and vacant_units is not None:
		occupied = total_units - vacant_units
		summary['occupancy_pct'] = round((occupied / total_units) * 100, 2)
	if data.get('exposure_8_weeks') is not None:
		try:
			summary['exposure_8_weeks'] = float(data['exposure_8_weeks'])
		except Exception:
			summary['exposure_8_weeks'] = data['exposure_8_weeks']
	exposure_units, exposure_ratio = _compute_exposure_8_weeks(filter_clauses, filter_params, metric_columns, total_units)
	if exposure_units is not None:
		summary['exposure_units'] = exposure_units
		if exposure_ratio is not None:
			summary['exposure_8_weeks'] = round(exposure_ratio * 100, 2)
	vacancy_metrics = _compute_vacancy_ntv_metrics(filter_clauses, filter_params, metric_columns, total_units)
	if vacancy_metrics:
		vacant_count = vacancy_metrics.get('vacant_total')
		if vacant_count is None:
			vacant_count = (vacancy_metrics.get('vacant_not_leased') or 0) + (vacancy_metrics.get('vacant_leased') or 0)
		ntv_count = vacancy_metrics.get('ntv_total') or 0
		summary['vacant_units'] = vacant_count
		summary['ntv_units'] = ntv_count
		if total_units:
			summary['occupancy_pct'] = round(((total_units - vacant_count) / total_units) * 100, 2)
	return summary


def _fetch_total_unit_property_snapshot(filter_clauses, filter_params, metric_columns):
	"""Per-property breakdown of unit metrics for property snapshot modal."""
	cols = _get_total_unit_drill_columns()
	prop_col = _find_exact_column(cols, 'property_name') or _find_column_by_keywords(cols, ['property', 'name']) or _find_column_by_keywords(cols, ['community'])
	if not prop_col:
		return []
	resident_col = metric_columns.get('resident_name')
	ntv_col = metric_columns.get('ntv_flag')
	inv_col = _find_column_by_keywords(cols, ['investor'])
	pident = _quote_ident(prop_col)
	parts = [f"{pident} AS property_name", "COUNT(*) AS unit_count"]
	if resident_col:
		rident = _quote_ident(resident_col)
		parts.append(f"COUNT(*) FILTER (WHERE COALESCE(NULLIF({rident}::text, ''), NULL) IS NOT NULL) AS occupied_units")
		parts.append(f"COUNT(*) FILTER (WHERE COALESCE(NULLIF({rident}::text, ''), NULL) IS NULL) AS vacant_units")
	if ntv_col:
		nident = _quote_ident(ntv_col)
		parts.append(f"COUNT(*) FILTER (WHERE COALESCE(NULLIF({nident}::text, ''), NULL) IS NOT NULL) AS ntv_units")
	local_clauses = list(filter_clauses) if filter_clauses else []
	local_params = list(filter_params) if filter_params else []
	if inv_col:
		local_clauses.append(f"LOWER(TRIM({_quote_ident(inv_col)}::text)) NOT LIKE %s")
		local_params.append('%livcor%')
	where_sql = ' WHERE ' + ' AND '.join(local_clauses) if local_clauses else ''
	sql = f"SELECT {', '.join(parts)} FROM {TOTAL_UNIT_DRILL_VIEW}{where_sql} GROUP BY {pident} ORDER BY {pident}"
	try:
		with connection.cursor() as cur:
			cur.execute(sql, local_params)
			col_names = [d[0] for d in cur.description]
			return [dict(zip(col_names, r)) for r in cur.fetchall()]
	except Exception as exc:
		print('Property snapshot query failed:', exc)
		return []


def _compute_exposure_8_weeks(filter_clauses, filter_params, metric_columns, total_units):
	if not total_units:
		return None, None
	unit_type_col = metric_columns.get('unit_type')
	move_out_col = metric_columns.get('move_out_date')
	if not unit_type_col or not move_out_col:
		return None, None
	where_sql = ' WHERE ' + ' AND '.join(filter_clauses) if filter_clauses else ''
	cutoff = (date.today() + timedelta(days=56)).strftime('%Y-%m-%d')
	sql = f"""
		SELECT
			COUNT(*) FILTER (
				WHERE {_quote_ident(unit_type_col)} IN (%s, %s)
				  AND {_quote_ident(move_out_col)}::date <= %s
			) AS vacant_not_leased,
			COUNT(*) FILTER (
				WHERE {_quote_ident(unit_type_col)} = %s
				  AND {_quote_ident(move_out_col)}::date <= %s
			) AS ntv_not_leased
		FROM {TOTAL_UNIT_DRILL_VIEW}
	{where_sql}
	"""
	params = [
		VACANT_NOT_LEASED_STATUSES[0],
		VACANT_NOT_LEASED_STATUSES[1],
		cutoff,
		NTV_NOT_LEASED_STATUS,
		cutoff,
	] + list(filter_params)
	try:
		with connection.cursor() as cur:
			cur.execute(sql, params)
			row = cur.fetchone()
	except Exception as exc:
		print('Total unit drill exposure calculation failed:', exc)
		row = None
	if not row:
		return None, None
	vacant_count = row[0] or 0
	ntv_count = row[1] or 0
	exposure_units = vacant_count + ntv_count
	if exposure_units and total_units:
		ratio = exposure_units / total_units
	else:
		ratio = 0 if total_units else None
	return exposure_units, ratio



def _compute_vacancy_ntv_metrics(filter_clauses, filter_params, metric_columns, total_units):
	unit_type_col = metric_columns.get('unit_type')
	if not unit_type_col:
		return {}
	type_ident = _quote_ident(unit_type_col)
	scheduled_move_in_col = metric_columns.get('scheduled_move_in')
	schedule_ident = _quote_ident(scheduled_move_in_col) if scheduled_move_in_col else None
	vacant_not_placeholders = ', '.join(['%s'] * len(VACANT_NOT_LEASED_TYPES))
	vacant_leased_placeholders = ', '.join(['%s'] * len(VACANT_LEASED_TYPES))
	ntv_placeholders = ', '.join(['%s'] * len(NTV_TYPES))
	where_sql = ' WHERE ' + ' AND '.join(filter_clauses) if filter_clauses else ''
	leased_condition = f"{type_ident} IN ({vacant_leased_placeholders})"
	params = list(VACANT_NOT_LEASED_TYPES) + list(VACANT_LEASED_TYPES)
	if schedule_ident:
		leased_condition += f" AND {schedule_ident}::date >= %s"
		params.append(date.today().strftime('%Y-%m-%d'))
	params += list(NTV_TYPES) + list(filter_params)
	sql = f"""
		SELECT
			COUNT(*) FILTER (WHERE {type_ident} IN ({vacant_not_placeholders})) AS vacant_not_leased,
			COUNT(*) FILTER (WHERE {leased_condition}) AS vacant_leased,
			COUNT(*) FILTER (WHERE {type_ident} IN ({ntv_placeholders})) AS ntv_total
		FROM {TOTAL_UNIT_DRILL_VIEW}
	{where_sql}
	"""
	try:
		with connection.cursor() as cur:
			cur.execute(sql, params)
			row = cur.fetchone()
	except Exception as exc:
		print('Total unit drill vacancy metrics failed:', exc)
		return {}
	if not row:
		return {}
	return {
		'vacant_not_leased': row[0] or 0,
		'vacant_leased': row[1] or 0,
		'vacant_total': (row[0] or 0) + (row[1] or 0),
		'ntv_total': row[2] or 0,
	}

def _prepare_total_unit_drill_query(request):
	columns = _get_total_unit_drill_columns()
	if not columns:
		return {
			'error': True,
			'error_context': {
				'table_columns': [],
				'table_rows': [],
				'metrics': {'unit_count': 0},
				'filter_options': {},
				'filters': {},
				'error': 'The total unit drill-through view is currently unavailable.',
			},
		}
	_apply_sso_context({}, request)
	allowed_property_numbers, allowed_property_names = _get_user_property_access(request)
	if allowed_property_numbers is None and allowed_property_names is None:
		allowed_numbers = []
		allowed_names = []
		rls_active = False
	else:
		allowed_numbers = sorted({int(p) for p in (allowed_property_numbers or []) if p is not None})
		allowed_names = sorted({str(name).strip() for name in (allowed_property_names or []) if name})
		rls_active = True

	select_parts = []
	display_columns = []
	alias_order = []
	alias_to_source = {}
	for field in TOTAL_UNIT_TABLE_FIELDS:
		col = _find_column_by_keywords(columns, field['keywords'])
		if not col:
			continue
		alias = field['key']
		alias_to_source[alias] = col
		alias_order.append(alias)
		display_columns.append({'key': alias, 'label': field['label']})
		select_parts.append(f"{_quote_ident(col)} AS {alias}")

	dedup_columns = list(alias_to_source.values())
	property_number_col = (
		_find_exact_column(columns, 'property_number')
		or _find_column_by_keywords(columns, ['property', 'number'])
	)
	property_name_col = (
		_find_exact_column(columns, 'property_name')
		or _find_column_by_keywords(columns, ['property', 'name'])
		or _find_column_by_keywords(columns, ['community'])
	)
	community_col = _find_column_by_keywords(columns, ['community'])
	investor_col = _find_exact_column(columns, 'investor') or _find_column_by_keywords(columns, ['investor'])
	filter_options = _fetch_total_unit_filter_options(
		columns,
		property_number_col=property_number_col,
		property_name_col=property_name_col,
		community_col=community_col,
		allowed_numbers=allowed_numbers,
		allowed_names=allowed_names,
	)

	if not select_parts:
		return {
			'error': True,
			'error_context': {
				'table_columns': [],
				'table_rows': [],
				'metrics': {'unit_count': 0},
				'filter_options': filter_options,
				'filters': {},
				'error': 'No recognizable columns were found for the total unit drill-through dataset.',
				'rls_active': rls_active,
				'allowed_numbers': allowed_numbers,
				'allowed_names': allowed_names,
			},
		}

	filter_clauses = []
	filter_params = []
	active_filters = {}
	for field in TOTAL_UNIT_FILTER_FIELDS:
		values = _extract_filter_list(request, request.GET, field['key'])
		clean = [v.strip() for v in values if v and v.strip() and v.strip().lower() != 'all'] if values else []
		active_filters[field['key']] = values[0] if values else ''
		if not clean:
			continue
		col = _find_column_by_keywords(columns, field['keywords'])
		if not col:
			continue
		clause_parts = []
		for val in clean:
			clause_parts.append(f"{_quote_ident(col)} ILIKE %s")
			filter_params.append(f"%{val}%")
		if clause_parts:
			filter_clauses.append('(' + ' OR '.join(clause_parts) + ')')

	property_filter_clauses = []
	property_filter_params = []
	if allowed_numbers and property_number_col:
		number_params = [str(num) for num in allowed_numbers]
		placeholders = ','.join(['%s'] * len(number_params))
		property_filter_clauses.append(f"TRIM({_quote_ident(property_number_col)}::text) IN ({placeholders})")
		property_filter_params.extend(number_params)
	elif allowed_numbers and community_col:
		number_params = [f"{num}-%" for num in allowed_numbers]
		community_ident = _quote_ident(community_col)
		clause = ' OR '.join([f"TRIM({community_ident}::text) ILIKE %s" for _ in number_params])
		property_filter_clauses.append('(' + clause + ')')
		property_filter_params.extend(number_params)
	if allowed_names and property_name_col:
		name_params = [str(name) for name in allowed_names]
		placeholders = ','.join(['%s'] * len(name_params))
		property_filter_clauses.append(f"TRIM({_quote_ident(property_name_col)}::text) IN ({placeholders})")
		property_filter_params.extend(name_params)
	if rls_active:
		if property_filter_clauses:
			filter_clauses.append('(' + ' OR '.join(property_filter_clauses) + ')')
			filter_params.extend(property_filter_params)
		else:
			filter_clauses.append('1=0')

	# Exclude Livcor unless user explicitly selected it
	if investor_col:
		inv_selected = active_filters.get('investor', [])
		inv_selected_upper = [str(v).upper() for v in inv_selected] if inv_selected else []
		livcor_selected = any(x in inv_selected_upper for x in ['BLACKSTONE/LIVCOR', 'LIVCOR'])
		if not livcor_selected:
			inv_ident = _quote_ident(investor_col)
			filter_clauses.append(f"({inv_ident} IS NULL OR ({inv_ident}::text NOT ILIKE %s AND {inv_ident}::text NOT ILIKE %s))")
			filter_params.extend(['%BLACKSTONE/LIVCOR%', '%LIVCOR%'])

	return {
		'error': False,
		'columns': columns,
		'display_columns': display_columns,
		'alias_order': alias_order,
		'alias_to_source': alias_to_source,
		'dedup_columns': dedup_columns,
		'select_parts': select_parts,
		'filter_clauses': filter_clauses,
		'filter_params': filter_params,
		'active_filters': active_filters,
		'filter_options': filter_options,
		'rls_active': rls_active,
		'allowed_numbers': allowed_numbers,
		'allowed_names': allowed_names,
	}


def _build_total_unit_drill_context(request):
	query_info = _prepare_total_unit_drill_query(request)
	if query_info.get('error'):
		return query_info['error_context']

	columns = query_info['columns']
	display_columns = query_info['display_columns']
	alias_order = query_info['alias_order']
	alias_to_source = query_info['alias_to_source']
	select_parts = query_info['select_parts']
	filter_clauses = query_info['filter_clauses']
	filter_params = query_info['filter_params']
	active_filters = query_info['active_filters']
	filter_options = query_info['filter_options']

	metric_columns = {}
	for key, keywords in TOTAL_UNIT_METRIC_HINTS.items():
		if key in alias_to_source:
			metric_columns[key] = alias_to_source[key]
		else:
			metric_columns[key] = _find_column_by_keywords(columns, keywords)

	summary = _fetch_total_unit_summary(filter_clauses, filter_params, metric_columns)
	property_snapshot_rows = _fetch_total_unit_property_snapshot(filter_clauses, filter_params, metric_columns)
	total_units = summary.get('unit_count') or 0
	page_size = TOTAL_UNIT_DRILL_PAGE_SIZE
	page_param = request.GET.get('page') if hasattr(request, 'GET') else None
	try:
		requested_page = int(page_param) if page_param else 1
	except Exception:
		requested_page = 1
	if requested_page < 1:
		requested_page = 1
	if total_units:
		total_pages = (total_units + page_size - 1) // page_size
		page = min(requested_page, total_pages)
	else:
		total_pages = 1
		page = 1
	offset = (page - 1) * page_size if total_units else 0

	where_sql = ' WHERE ' + ' AND '.join(filter_clauses) if filter_clauses else ''
	order_alias = 'property_name' if 'property_name' in alias_order else (alias_order[0] if alias_order else None)
	data_sql = f"SELECT {', '.join(select_parts)} FROM {TOTAL_UNIT_DRILL_VIEW}{where_sql}"
	if order_alias:
		data_sql += f" ORDER BY {order_alias} NULLS LAST"
	data_sql += " LIMIT %s OFFSET %s"
	data_params = list(filter_params) + [page_size, offset]

	rows = []
	try:
		with connection.cursor() as cur:
			cur.execute(data_sql, data_params)
			result = cur.fetchall()
	except Exception as exc:
		print('Total unit drill-through data query failed:', exc)
		result = []
	for raw in result:
		row_dict = dict(zip(alias_order, raw))
		ordered_values = [_format_total_unit_value(alias, row_dict.get(alias)) for alias in alias_order]
		detail_url = ''
		unit_identifier = row_dict.get('site_unit_id') or row_dict.get('unit_identifier') or row_dict.get('unit')
		if unit_identifier:
			try:
				detail_path = reverse('total_unit_detail', kwargs={'unit_token': unit_identifier})
			except Exception:
				detail_path = ''
			if detail_path:
				query_pairs = []
				property_name_value = row_dict.get('property_name')
				if property_name_value:
					query_pairs.append(('property', property_name_value))
				return_param = request.get_full_path() if hasattr(request, 'get_full_path') else ''
				if return_param:
					query_pairs.append(('return_url', return_param))
				if query_pairs:
					detail_url = f"{detail_path}?{urlencode(query_pairs, doseq=True)}"
				else:
					detail_url = detail_path
		rows.append({'values': ordered_values, 'detail_url': detail_url})

	start_index = offset + 1 if total_units and rows else 0
	end_index = offset + len(rows)
	if total_units and end_index > total_units:
		end_index = total_units

	base_query_pairs = []
	if hasattr(request.GET, 'lists'):
		for key, values in request.GET.lists():
			if key == 'page':
				continue
			for val in values:
				if val:
					base_query_pairs.append((key, val))
	base_drill_url = reverse('total_units_drillthrough')

	def _build_page_url(target_page):
		pairs = list(base_query_pairs)
		if target_page > 1:
			pairs.append(('page', target_page))
		query = urlencode(pairs, doseq=True)
		return f"{base_drill_url}?{query}" if query else base_drill_url

	pagination = {
		'page': page,
		'page_size': page_size,
		'total_pages': total_pages,
		'has_prev': page > 1,
		'has_next': bool(total_units and page < total_pages),
		'prev_url': _build_page_url(page - 1) if page > 1 else '',
		'next_url': _build_page_url(page + 1) if total_units and page < total_pages else '',
		'start_index': start_index,
		'end_index': end_index,
		'total_results': total_units,
		'total_count': total_units,
	}

	export_pairs = [(k, v) for (k, v) in base_query_pairs if k != 'return_url']
	# Do not include 'page' parameter — export should return the full filtered dataset
	export_base = reverse('total_units_drillthrough_export')
	export_query = urlencode(export_pairs, doseq=True)
	export_url = f"{export_base}?{export_query}" if export_query else export_base

	rls_active = query_info.get('rls_active', False)
	allowed_numbers_info = query_info.get('allowed_numbers', [])
	allowed_names_info = query_info.get('allowed_names', [])
	no_access = rls_active and not (allowed_numbers_info or allowed_names_info)
	try:
		property_snapshot_json = json.dumps(property_snapshot_rows)
	except Exception:
		property_snapshot_json = '[]'
	return {
		'table_columns': display_columns,
		'table_rows': rows,
		'metrics': summary,
		'filter_options': filter_options,
		'filters': active_filters,
		'limit_reached': bool(pagination['has_next'] or (pagination['start_index'] > 1)),
		'row_count': len(rows),
		'pagination': pagination,
		'export_url': export_url,
		'rls_active': rls_active,
		'allowed_property_numbers': allowed_numbers_info,
		'allowed_property_names': allowed_names_info,
		'no_property_access': no_access,
		'property_snapshot_json': property_snapshot_json,
	}



def _fetch_finance_scorecard_metrics_orm(request, params, svc_ctx, allowed_property_numbers=None, allowed_property_names=None):
	"""Try fetching finance KPIs via the Django ORM."""
	# Django's ORM struggles with identifiers that contain percent signs (e.g., "noi_as_%_of_revenue").
	# When such columns exist, skip the ORM path altogether to avoid noisy errors and rely on SQL fallback.
	columns = _get_finance_scorecard_columns()
	if any('%' in (col or '') for col in columns):
		return {}
	try:
		qs = FinanceKpiScorecard.objects.all()
	except Exception as exc:
		print('Finance KPI ORM base query failed:', exc)
		return {}

	if allowed_property_numbers is not None:
		if not allowed_property_numbers and not (allowed_property_names or []):
			return {}
		prop_filter = Q()
		if allowed_property_numbers:
			prop_filter |= Q(property_id__in=allowed_property_numbers)
		if allowed_property_names:
			prop_filter |= Q(community__in=allowed_property_names)
		if prop_filter:
			qs = qs.filter(prop_filter)
		else:
			return {}
	elif allowed_property_names is not None:
		if not allowed_property_names:
			return {}
		qs = qs.filter(community__in=allowed_property_names)

	inv_values = _extract_filter_list(request, params, 'investor')
	if inv_values:
		qs = qs.filter(investor__in=inv_values)

	manager_values = _extract_filter_list(request, params, 'regional_manager')
	if manager_values:
		qs = qs.filter(regional_area_manager__in=manager_values)

	community_values = _extract_filter_list(request, params, 'community')
	if community_values:
		qs = qs.filter(community__in=community_values)

	month_starts = _resolve_selected_month_starts(request, params, svc_ctx)
	if month_starts:
		month_ends = []
		for dt in month_starts:
			if not dt:
				continue
			last_day = calendar.monthrange(dt.year, dt.month)[1]
			month_ends.append(date(dt.year, dt.month, last_day))
		qs = qs.filter(month_end_date__in=month_ends)
	else:
		latest_period = qs.order_by('-month_end_date').values_list('month_end_date', flat=True).first()
		if latest_period:
			qs = qs.filter(month_end_date=latest_period)

	try:
		field_map = [
			('yoy_change_operating_revenue', 'yoy_operating_revenue'),
			('yoy_change_expense', 'yoy_operating_expense'),
			('noi_percent_revenue', 'noi_percent_revenue'),
			('executed_rent_yoy', 'executed_rent_yoy'),
			('in_place_rent_per_sqft', 'in_place_rent_per_sqft'),
		]
		rows = list(qs.values_list(*[field for _, field in field_map]))
		if not rows:
			return {}
		metrics = {}
		for idx, (alias, _) in enumerate(field_map):
			values = [row[idx] for row in rows if row[idx] is not None]
			metrics[alias] = (sum(values) / len(values)) if values else None
		return metrics
	except Exception as exc:
		print('Finance KPI ORM aggregation failed:', exc)
		return {}


def _fetch_finance_scorecard_metrics_sql(request, params, svc_ctx, allowed_property_numbers=None, allowed_property_names=None):
	"""Fetch aggregated finance KPI metrics from the scorecard view via raw SQL."""
	columns = _get_finance_scorecard_columns()
	if not columns:
		return {}

	metric_specs = [
		('yoy_change_operating_revenue', ['operating', 'revenue', 'yoy']),
		('yoy_change_expense', ['expense', 'yoy']),
		('noi_percent_revenue', ['noi', 'revenue']),
		('executed_rent_yoy', ['executed', 'rent', 'yoy']),
		('in_place_rent_per_sqft', ['place', 'rent', 'sq'])
	]
	selected_metrics = []
	for alias, keywords in metric_specs:
		col = _find_column_by_keywords(columns, keywords)
		if col:
			selected_metrics.append((alias, col))

	if not selected_metrics:
		return {}

	select_clause = ', '.join([f"AVG({_quote_ident(col)}) AS {alias}" for alias, col in selected_metrics])
	sql = f"SELECT {select_clause} FROM web_ai.finance_kpi_scorecard"
	filter_clauses = []
	filter_params = []
	
	# Add data quality filter: exclude extreme NOI outliers (>100% or <-100%)
	# that indicate data issues (negative/zero revenue). Normal NOI ranges 30-80%.
	noi_col = _find_column_by_keywords(columns, ['noi', 'revenue'])
	if noi_col:
		filter_clauses.append(f"({_quote_ident(noi_col)} BETWEEN -100 AND 100 OR {_quote_ident(noi_col)} IS NULL)")

	investor_col = _find_exact_column(columns, 'investor') or _find_column_by_keywords(columns, ['investor'])
	manager_col = _find_exact_column(columns, 'regional_area_manager') or _find_column_by_keywords(columns, ['regional', 'manager'])
	property_id_col = _find_exact_column(columns, 'property_id') or _find_column_by_keywords(columns, ['property', 'id'])
	community_col = (
		_find_exact_column(columns, 'community')
		or _find_exact_column(columns, 'property_name')
		or _find_column_by_keywords(columns, ['community'])
		or _find_column_by_keywords(columns, ['property', 'name'])
	)
	date_col = None
	for patterns in (['month', 'end', 'date'], ['enddateofmonth'], ['snapshot', 'date'], ['period', 'date']):
		candidate = _find_column_by_keywords(columns, patterns)
		if candidate:
			date_col = candidate
			break

	def _build_in_clause(col_name, values):
		if not values:
			return None, []
		placeholders = ','.join(['%s'] * len(values))
		return f"{_quote_ident(col_name)} IN ({placeholders})", list(values)

	inv_values = _extract_filter_list(request, params, 'investor')
	if investor_col and inv_values:
		investor_clauses = []
		investor_params = []
		for val in inv_values:
			text = (val or '').strip()
			if not text or text.lower() == 'all':
				continue
			investor_clauses.append(f"{_quote_ident(investor_col)} ILIKE %s")
			investor_params.append(f"%{text}%")
		if investor_clauses:
			filter_clauses.append('(' + ' OR '.join(investor_clauses) + ')')
			filter_params.extend(investor_params)
		else:
			inv_values = []

	manager_values = _extract_filter_list(request, params, 'regional_manager')
	if manager_col and manager_values:
		clause, vals = _build_in_clause(manager_col, manager_values)
		if clause:
			filter_clauses.append(clause)
			filter_params.extend(vals)

	community_values = _extract_filter_list(request, params, 'community')
	if community_col and community_values:
		community_clauses = []
		community_params = []
		for val in community_values:
			text = (val or '').strip()
			if not text:
				continue
			community_clauses.append(f"{_quote_ident(community_col)} ILIKE %s")
			community_params.append(f"%{text}%")
		if community_clauses:
			filter_clauses.append('(' + ' OR '.join(community_clauses) + ')')
			filter_params.extend(community_params)

	where_clauses = list(filter_clauses)
	sql_params = list(filter_params)

	def _append_property_filters():
		if allowed_property_numbers is not None:
			if not allowed_property_numbers and not (allowed_property_names or []):
				return 'abort'
			if property_id_col and allowed_property_numbers:
				placeholders = ','.join(['%s'] * len(allowed_property_numbers))
				where_clauses.append(f"{_quote_ident(property_id_col)} IN ({placeholders})")
				sql_params.extend(allowed_property_numbers)
				return None
			if allowed_property_names and community_col:
				placeholders = ','.join(['%s'] * len(allowed_property_names))
				where_clauses.append(f"{_quote_ident(community_col)} IN ({placeholders})")
				sql_params.extend(allowed_property_names)
				return None
			return 'abort'
		elif allowed_property_names is not None:
			if not allowed_property_names:
				return 'abort'
			if community_col:
				placeholders = ','.join(['%s'] * len(allowed_property_names))
				where_clauses.append(f"{_quote_ident(community_col)} IN ({placeholders})")
				sql_params.extend(allowed_property_names)
				return None
			return 'abort'
		return None

	property_filter_status = _append_property_filters()
	if property_filter_status == 'abort':
		return {}

	def _latest_month_for_filters():
		if not date_col:
			return None
			
		base_sql = f"SELECT DATE_TRUNC('month', MAX({_quote_ident(date_col)}))::date FROM web_ai.finance_kpi_scorecard"
		if filter_clauses:
			base_sql += ' WHERE ' + ' AND '.join(filter_clauses)
		try:
			with connection.cursor() as cur:
				cur.execute(base_sql, filter_params)
				row = cur.fetchone()
		except Exception as exc:
			print('Finance KPI scorecard latest month lookup failed:', exc)
			return None
		return row[0] if row and row[0] else None

	month_starts = _resolve_selected_month_starts(request, params, svc_ctx)
	date_params = []
	if date_col and month_starts:
		placeholders = ','.join(['%s'] * len(month_starts))
		where_clauses.append(f"DATE_TRUNC('month', {_quote_ident(date_col)})::date IN ({placeholders})")
		date_params.extend([dt.strftime('%Y-%m-01') for dt in month_starts])
	elif date_col:
		latest_month = _latest_month_for_filters()
		if latest_month:
			where_clauses.append(f"DATE_TRUNC('month', {_quote_ident(date_col)})::date = %s")
			date_params.append(latest_month.strftime('%Y-%m-%d'))

	if date_params:
		sql_params.extend(date_params)

	# Business rule: exclude BLACKSTONE/LIVCOR for periods after June 2025
	# unless explicitly selected by the user via investor filter
	if investor_col and month_starts:
		# Check if any selected month is after June 2025
		jun_2025 = date(2025, 6, 1)
		has_post_june = any(ms > jun_2025 for ms in month_starts)
		
		if has_post_june:
			# Check if LivCor is explicitly selected
			inv_values_upper = [str(v).upper() for v in inv_values] if inv_values else []
			livcor_selected = any(x in inv_values_upper for x in ['BLACKSTONE/LIVCOR', 'LIVCOR'])
			
			if not livcor_selected:
				# Exclude LivCor properties
				where_clauses.append(f"({_quote_ident(investor_col)} NOT ILIKE %s AND {_quote_ident(investor_col)} NOT ILIKE %s)")
				sql_params.extend(['%BLACKSTONE/LIVCOR%', '%LIVCOR%'])

	if where_clauses:
		sql += ' WHERE ' + ' AND '.join(where_clauses)

	try:
		with connection.cursor() as cur:
			cur.execute(sql, sql_params)
			row = cur.fetchone()
	except Exception as exc:
		print('Finance KPI scorecard query failed:', exc)
		return {}

	if not row:
		return {}

	metrics = {}
	for idx, (alias, _) in enumerate(selected_metrics):
		value = row[idx] if idx < len(row) else None
		if value is not None:
			try:
				metrics[alias] = float(value)
			except Exception:
				metrics[alias] = value
		else:
			metrics[alias] = None
	return metrics


def fetch_finance_scorecard_metrics(request, params, svc_ctx, allowed_property_numbers=None, allowed_property_names=None):
	if allowed_property_numbers is not None and not allowed_property_numbers and not (allowed_property_names or []):
		return {}
	metrics = _fetch_finance_scorecard_metrics_orm(
		request,
		params,
		svc_ctx,
		allowed_property_numbers=allowed_property_numbers,
		allowed_property_names=allowed_property_names,
	)
	if metrics and any(value is not None for value in metrics.values()):
		return metrics
	return _fetch_finance_scorecard_metrics_sql(
		request,
		params,
		svc_ctx,
		allowed_property_numbers=allowed_property_numbers,
		allowed_property_names=allowed_property_names,
	)


def format_finance_kpi_values(raw_values, request=None, params=None, svc_ctx=None):
	"""Return display-ready strings for finance KPIs.

	DAX rule for NOI: return 'N/A' when the selected period includes the
	current month OR when the NOI value is blank/None.
	
	Note: All percentage values from finance_kpi_scorecard are already stored
	as percentages (e.g., 61.5 means 61.5%, not 0.615), so we do NOT multiply by 100.
	"""
	def fmt_percent(val):
		if val is None:
			return '--'
		try:
			val = float(val)
		except Exception:
			return '--'
		# Values are already stored as percentages, so no multiplication needed
		return f"{val:.2f}%"

	def fmt_currency(val):
		if val is None:
			return '--'
		try:
			val = float(val)
		except Exception:
			return '--'
		return f"${val:,.2f}"

	# Determine whether NOI should be displayed as 'N/A' per DAX rule.
	noi_raw = raw_values.get('noi_percent_revenue')
	noi_na = False
	if noi_raw is None:
		noi_na = True
	else:
		# If caller passed enough context, check whether selected period
		# includes the current month. If so, return 'N/A'.
		try:
			if request is not None and (params is not None or svc_ctx is not None):
				month_starts = _resolve_selected_month_starts(request, params, svc_ctx)
				if month_starts:
					today_month_start = date.today().replace(day=1)
					# If any selected month equals current month, hide NOI
					if any(ms == today_month_start for ms in month_starts):
						noi_na = True
		except Exception:
			# Be conservative: do not fail the whole formatting if resolution fails
			noi_na = noi_na or False

	return {
		'in_place_rent_per_sqft': fmt_currency(raw_values.get('in_place_rent_per_sqft')),
		'yoy_change_operating_revenue': fmt_percent(raw_values.get('yoy_change_operating_revenue')),
		'yoy_change_expense': fmt_percent(raw_values.get('yoy_change_expense')),
		'noi_percent_revenue': 'N/A' if noi_na else fmt_percent(raw_values.get('noi_percent_revenue')),
		'executed_rent_yoy': fmt_percent(raw_values.get('executed_rent_yoy')),
	}


@login_required
def total_units_drillthrough(request):
	context = _build_total_unit_drill_context(request)
	context = _apply_sso_context(context, request)
	context.setdefault('rls_active', False)
	context.setdefault('no_property_access', False)
	context['filter_fields'] = [{'key': field['key'], 'label': field['label']} for field in TOTAL_UNIT_FILTER_FIELDS]
	context['page_title'] = 'Total Unit Drill-Through'
	context['drillthrough_page_title'] = 'Total Unit Drill-Through'
	context['row_limit'] = TOTAL_UNIT_DRILL_PAGE_SIZE
	context.setdefault('error', '')
	context.setdefault('export_url', '')
	dashboard_return_url = request.GET.get('return_url') or reverse('dashboard')
	context['dashboard_return_url'] = dashboard_return_url
	reset_base = reverse('total_units_drillthrough')
	if request.GET.get('return_url'):
		context['drill_reset_url'] = f"{reset_base}?{urlencode({'return_url': request.GET.get('return_url')})}"
	else:
		context['drill_reset_url'] = reset_base
	filters = context.get('filters') or {}
	filter_options = context.get('filter_options') or {}
	filter_blocks = []
	for field in context['filter_fields']:
		key = field['key']
		filter_blocks.append({
			'key': key,
			'label': field['label'],
			'options': filter_options.get(key, []),
			'selected': filters.get(key, ''),
		})
	context['filter_blocks'] = filter_blocks
	return render(request, 'dashboard/total_units_drillthrough.html', context)


@login_required
def total_units_drillthrough_export(request):
	query_info = _prepare_total_unit_drill_query(request)
	if query_info.get('error'):
		message = query_info['error_context'].get('error') if query_info.get('error_context') else 'The dataset is unavailable.'
		return HttpResponse(message or 'The dataset is unavailable.', status=400)

	alias_order = query_info['alias_order']
	select_parts = query_info['select_parts']
	if not alias_order or not select_parts:
		return HttpResponse('No columns are available for export.', status=400)

	filter_clauses = query_info['filter_clauses']
	filter_params = query_info['filter_params']
	display_columns = query_info['display_columns']
	export_format = request.GET.get('format', 'csv').lower()

	from django.utils import timezone
	# Build SQL and fetch all filtered rows (no pagination)
	where_sql = ' WHERE ' + ' AND '.join(filter_clauses) if filter_clauses else ''
	order_alias = 'property_name' if 'property_name' in alias_order else (alias_order[0] if alias_order else None)
	data_sql = f"SELECT {', '.join(select_parts)} FROM {TOTAL_UNIT_DRILL_VIEW}{where_sql}"
	if order_alias:
		data_sql += f" ORDER BY {order_alias} NULLS LAST"

	rows = []
	try:
		with connection.cursor() as cur:
			cur.execute(data_sql, list(filter_params))
			rows = cur.fetchall()
	except Exception as exc:
		print('Occupancy drill-through export failed:', exc)
		return HttpResponse('Failed to export data.', status=500)

	headers = [col['label'] for col in display_columns]
	timestamp = timezone.now().strftime('%Y%m%d_%H%M%S')

	def _build_row(raw):
		row_dict = dict(zip(alias_order, raw))
		return [_format_total_unit_value(alias, row_dict.get(alias)) for alias in alias_order]

	# ── Excel export ──
	if export_format == 'xlsx':
		import openpyxl
		from openpyxl.utils import get_column_letter
		from openpyxl.styles import Font
		from io import BytesIO

		wb = openpyxl.Workbook()
		ws = wb.active
		ws.title = 'Total Units'

		bold_font = Font(bold=True)
		for col_idx, h in enumerate(headers, 1):
			cell = ws.cell(row=1, column=col_idx, value=h)
			cell.font = bold_font

		# Aliases that must be text (prevent Excel date interpretation)
		text_aliases = {'unit', 'unit_identifier', 'beds_baths', 'floor_plan',
						'lease_term', 'best_term', 'unit_condition', 'type',
						'previous_lease_term', 'onesite_id'}
		text_col_indices = set()
		for i, alias in enumerate(alias_order):
			if alias in text_aliases:
				text_col_indices.add(i + 1)  # 1-based

		for row_idx, raw in enumerate(rows, 2):
			vals = _build_row(raw)
			for col_idx, val in enumerate(vals, 1):
				cell = ws.cell(row=row_idx, column=col_idx)
				if col_idx in text_col_indices:
					cell.number_format = '@'
					cell.value = str(val) if val not in ('', None) else ''
				else:
					cell.value = val

		for col_idx in range(1, len(headers) + 1):
			col_letter = get_column_letter(col_idx)
			max_len = len(headers[col_idx - 1])
			for row_idx in range(2, min(len(rows) + 2, 52)):
				cell_val = ws.cell(row=row_idx, column=col_idx).value
				if cell_val is not None:
					max_len = max(max_len, len(str(cell_val)))
			ws.column_dimensions[col_letter].width = min(max_len + 3, 40)

		ws.freeze_panes = 'A2'

		buf = BytesIO()
		wb.save(buf)
		buf.seek(0)
		response = HttpResponse(
			buf.getvalue(),
			content_type='application/vnd.openxmlformats-officedocument.spreadsheetml.sheet',
		)
		response['Content-Disposition'] = f'attachment; filename="total_units_drillthrough_{timestamp}.xlsx"'
		return response

	# ── CSV export (default) ──
	filename = f"total_units_drillthrough_{timestamp}.csv"
	response = HttpResponse(content_type='text/csv')
	response['Content-Disposition'] = f'attachment; filename="{filename}"'

	writer = csv.writer(response)
	writer.writerow(headers)
	for raw in rows:
		writer.writerow(_build_row(raw))

	return response


@login_required
def card_transactions_analytics(request):
	"""Interactive analytics for corporate card spend."""
	from decimal import Decimal
	import json

	_apply_sso_context({}, request)

	date_format = '%Y-%m-%d'
	default_end = timezone.now().date()
	default_start = default_end - timedelta(days=180)

	def parse_date(value, fallback):
		try:
			return datetime.strptime(value, date_format).date()
		except (TypeError, ValueError):
			return fallback

	start_date = parse_date(request.GET.get('start'), default_start)
	end_date = parse_date(request.GET.get('end'), default_end)

	if start_date and end_date and start_date > end_date:
		start_date, end_date = end_date, start_date

	import csv as _csv
	import os as _os
	from collections import defaultdict

	CSV_PATH = _os.path.join(_os.path.dirname(_os.path.dirname(_os.path.abspath(__file__))), 'JPM P-Card Spend Data 2024 - 2025.csv')
	csv_date_fmt = '%m/%d/%Y'

	# Parse CSV — header row has Transaction Amount; sub-rows have Line Item Total only
	_txn_dict = {}
	with open(CSV_PATH, newline='', encoding='utf-8-sig') as _f:
		for _row in _csv.DictReader(_f):
			_tid = _row.get('Transaction ID', '').strip()
			if not _tid:
				continue
			_amt_str = _row.get('Transaction Amount', '').strip().replace(',', '').replace('$', '')
			_is_header = bool(_amt_str)
			if _tid not in _txn_dict or _is_header:
				_date_str = _row.get('Transaction Date', '').strip()
				try:
					_txn_date = datetime.strptime(_date_str, csv_date_fmt).date()
				except (ValueError, TypeError):
					_txn_date = None
				try:
					_amount = Decimal(_amt_str) if _amt_str else None
				except Exception:
					_amount = None
				_tax_str = _row.get('Sales Tax', '').strip().replace(',', '').replace('$', '')
				try:
					_tax = Decimal(_tax_str) if _tax_str else Decimal('0')
				except Exception:
					_tax = Decimal('0')
				_first = _row.get('Cardholder First Name', '').strip()
				_last = _row.get('Cardholder Last Name', '').strip()
				_cardholder = f"{_first} {_last}".strip() if (_first or _last) else ''
				_txn_dict[_tid] = {
					'transaction_id': _tid,
					'effective_date': _txn_date,
					'transaction_amount': _amount,
					'merchant_name': _row.get('Merchant Name', '').strip(),
					'merchant_city': _row.get('Merchant City', '').strip(),
					'merchant_state_province': _row.get('Merchant State/Province', '').strip(),
					'merchant_country': _row.get('Merchant Country', '').strip(),
					'cardholder': _cardholder,
					'mcc_description': _row.get('MCC Description', '').strip(),
					'sales_tax': _tax,
					'transaction_type': _row.get('Transaction Code', '').strip(),
					'dispute_indicator': _row.get('Dispute Indicator', '').strip(),
					'transaction_approval_status': _row.get('Transaction Approval Status', '').strip(),
				}

	all_txns = list(_txn_dict.values())

	# Apply date filter
	if start_date:
		all_txns = [t for t in all_txns if t['effective_date'] and t['effective_date'] >= start_date]
	if end_date:
		all_txns = [t for t in all_txns if t['effective_date'] and t['effective_date'] <= end_date]

	# Core metrics
	_amounts = [t['transaction_amount'] for t in all_txns if t['transaction_amount'] is not None]
	total_spend = sum(_amounts) if _amounts else Decimal('0')
	total_transactions = len(_amounts)
	avg_ticket = total_spend / total_transactions if total_transactions else Decimal('0')
	sales_tax_total = sum(t['sales_tax'] for t in all_txns)

	unique_merchants = len({t['merchant_name'] for t in all_txns if t['merchant_name']})
	unique_cardholders = len({t['cardholder'] for t in all_txns if t['cardholder']})

	# Top merchants
	_merch_agg = defaultdict(lambda: {'total_spend': Decimal('0'), 'txn_count': 0})
	for t in all_txns:
		if t['transaction_amount'] is not None:
			_k = t['merchant_name'] or 'Unspecified'
			_merch_agg[_k]['total_spend'] += t['transaction_amount']
			_merch_agg[_k]['txn_count'] += 1
	top_merchants = sorted(
		[{'name': k, 'total_spend': v['total_spend'], 'txn_count': v['txn_count'],
		  'share': float(v['total_spend'] / total_spend * 100) if total_spend else 0}
		 for k, v in _merch_agg.items()],
		key=lambda x: x['total_spend'], reverse=True
	)[:10]

	# Top cardholders
	_ch_agg = defaultdict(lambda: {'total_spend': Decimal('0'), 'txn_count': 0})
	for t in all_txns:
		if t['transaction_amount'] is not None:
			_k = t['cardholder'] or 'Unspecified'
			_ch_agg[_k]['total_spend'] += t['transaction_amount']
			_ch_agg[_k]['txn_count'] += 1
	top_cardholders = sorted(
		[{'name': k, 'total_spend': v['total_spend'], 'txn_count': v['txn_count'],
		  'share': float(v['total_spend'] / total_spend * 100) if total_spend else 0}
		 for k, v in _ch_agg.items()],
		key=lambda x: x['total_spend'], reverse=True
	)[:10]

	# Category spend
	_cat_agg = defaultdict(Decimal)
	for t in all_txns:
		if t['transaction_amount'] is not None and t['mcc_description']:
			_cat_agg[t['mcc_description']] += t['transaction_amount']
	category_spend = sorted(
		[{'label': k, 'value': round(float(v), 2)} for k, v in _cat_agg.items()],
		key=lambda x: x['value'], reverse=True
	)[:8]

	# State spend
	_state_agg = defaultdict(Decimal)
	for t in all_txns:
		if t['transaction_amount'] is not None and t['merchant_state_province']:
			_state_agg[t['merchant_state_province']] += t['transaction_amount']
	state_spend = sorted(
		[{'state': k, 'total_spend': v} for k, v in _state_agg.items()],
		key=lambda x: x['total_spend'], reverse=True
	)[:8]

	# Monthly trend
	_month_agg = defaultdict(Decimal)
	for t in all_txns:
		if t['effective_date'] and t['transaction_amount'] is not None:
			_mk = t['effective_date'].replace(day=1)
			_month_agg[_mk] += t['transaction_amount']
	monthly_labels = []
	monthly_values = []
	for _mk in sorted(_month_agg):
		monthly_labels.append(_mk.strftime('%b %Y'))
		monthly_values.append(round(float(_month_agg[_mk]), 2))

	merchant_chart_labels = [m['name'] for m in top_merchants[:5]]
	merchant_chart_values = [round(float(m['total_spend'] or 0), 2) for m in top_merchants[:5]]

	category_labels = [c['label'] for c in category_spend]
	category_values = [c['value'] for c in category_spend]

	monthly_chart = {
		'labels': monthly_labels,
		'datasets': [{
			'label': 'Total Spend',
			'data': monthly_values,
			'borderColor': '#0E555A',
			'backgroundColor': 'rgba(89, 230, 246, 0.35)',
			'tension': 0.35,
			'fill': True,
		}]
	}

	merchant_chart = {
		'labels': merchant_chart_labels,
		'datasets': [{
			'label': 'Top Merchants',
			'data': merchant_chart_values,
			'backgroundColor': '#59E6F6',
			'borderColor': '#0E555A',
			'borderWidth': 1.5,
		}]
	}

	category_chart = {
		'labels': category_labels,
		'datasets': [{
			'label': 'Spend by Category',
			'data': category_values,
			'backgroundColor': ['#59E6F6', '#C69A58', '#0E555A', '#95A3B3', '#7BD3EA', '#4F46E5', '#F59E0B', '#0EA5E9'][:len(category_values)],
		}]
	}

	transactions_table = sorted(
		[{k: t[k] for k in ('effective_date', 'transaction_id', 'merchant_name', 'transaction_amount', 'cardholder', 'merchant_city', 'transaction_type')}
		 for t in all_txns if t['transaction_amount'] is not None],
		key=lambda x: (x['effective_date'] or datetime.min.date(), x['transaction_amount'] or Decimal('0')),
		reverse=True
	)[:25]

	range_days = max((end_date - start_date).days + 1, 1)
	daily_average = total_spend / range_days if range_days else Decimal('0')
	merchant_surcharge_total = Decimal('0')
	dispute_count = sum(1 for t in all_txns if t['dispute_indicator'].upper() == 'Y')
	pending_approvals = sum(1 for t in all_txns if t['transaction_approval_status'].lower() == 'pending')
	_us = {'US', 'USA', 'UNITED STATES', ''}
	international_total = sum(
		t['transaction_amount'] for t in all_txns
		if t['transaction_amount'] is not None and t['merchant_country'].upper() not in _us
	) or Decimal('0')

	# Flagged / high-risk transactions
	_HIGH_VALUE = Decimal('2500')
	flagged_transactions = []
	for t in all_txns:
		flags = []
		if t['dispute_indicator'].upper() == 'Y':
			flags.append('Disputed')
		if t['transaction_approval_status'].lower() == 'pending':
			flags.append('Pending Approval')
		if t['transaction_amount'] is not None and t['transaction_amount'] >= _HIGH_VALUE:
			flags.append('High Value')
		if t['merchant_country'] and t['merchant_country'].upper() not in _us:
			flags.append(f"International ({t['merchant_country']})")
		if t['effective_date'] and t['effective_date'].weekday() >= 5:
			flags.append('Weekend')
		if flags:
			flagged_transactions.append({**t, 'flags': flags, 'flag_str': ', '.join(flags)})

	def _flag_sort(x):
		return (
			1 if 'Disputed' in x['flags'] else 0,
			1 if 'Pending Approval' in x['flags'] else 0,
			float(x['transaction_amount'] or 0)
		)
	flagged_transactions.sort(key=_flag_sort, reverse=True)
	flagged_count = len(flagged_transactions)
	flagged_total = sum(t['transaction_amount'] for t in flagged_transactions if t['transaction_amount'] is not None) or Decimal('0')

	context = {
		'total_spend': total_spend,
		'total_transactions': total_transactions,
		'avg_ticket': avg_ticket,
		'sales_tax_total': sales_tax_total,
		'unique_merchants': unique_merchants,
		'unique_cardholders': unique_cardholders,
		'top_merchants': top_merchants,
		'top_cardholders': top_cardholders,
		'category_spend': category_spend,
		'state_spend': state_spend,
		'monthly_chart_json': json.dumps(monthly_chart),
		'merchant_chart_json': json.dumps(merchant_chart),
		'category_chart_json': json.dumps(category_chart),
		'transactions_table': transactions_table,
		'start_date': start_date.strftime(date_format) if start_date else '',
		'end_date': end_date.strftime(date_format) if end_date else '',
		'daily_average': daily_average,
		'merchant_surcharge_total': merchant_surcharge_total,
		'dispute_count': dispute_count,
		'pending_approvals': pending_approvals,
		'international_total': international_total,
		'flagged_transactions': flagged_transactions[:50],
		'flagged_count': flagged_count,
		'flagged_total': flagged_total,
	}

	context = _apply_sso_context(context, request)
	return render(request, 'dashboard/card_transactions.html', context)


@login_required
def total_unit_detail(request, unit_token):
	"""Render a unit-level detail page with lease history and related activity."""
	columns = _get_total_unit_drill_columns()
	return_url = request.GET.get('return_url') or reverse('total_units_drillthrough')
	unit_token = (unit_token or '').strip()
	if not columns or not unit_token:
		context = {
			'error': 'No unit identifier was provided or the dataset is unavailable.',
			'return_url': return_url,
			'page_title': 'Unit Detail',
		}
		return render(request, 'dashboard/unit_detail.html', context)

	property_filter = (request.GET.get('property') or '').strip()
	unit_id_col = _find_column_by_keywords(columns, ['site', 'unit', 'id']) or _find_column_by_keywords(columns, ['unit'])
	if not unit_id_col:
		context = {
			'error': 'The unit detail view could not locate the unit identifier column.',
			'return_url': return_url,
			'page_title': 'Unit Detail',
		}
		return render(request, 'dashboard/unit_detail.html', context)

	property_col = _find_column_by_keywords(columns, ['property', 'name'])

	select_specs = [
		{'key': 'property_name', 'keywords': ['property', 'name'], 'unique': True},
		{'key': 'community', 'keywords': ['community'], 'unique': True},
		{'key': 'unit_identifier', 'exact': 'unit_identifier', 'keywords': ['unit'], 'unique': True},
		{'key': 'site_unit_id', 'keywords': ['site', 'unit', 'id'], 'unique': True},
		{'key': 'floor_plan', 'keywords': ['floor', 'plan'], 'unique': True},
		{'key': 'beds_baths', 'keywords': ['bed', 'bath'], 'unique': True},
		{'key': 'unit_status', 'keywords': ['status'], 'unique': True},
		{'key': 'availability_date', 'keywords': ['available', 'date'], 'unique': True},
		{'key': 'move_in_date', 'keywords': ['move', 'in'], 'unique': True},
		{'key': 'lease_start', 'keywords': ['lease', 'start'], 'unique': True},
		{'key': 'lease_end', 'keywords': ['lease', 'end'], 'unique': True},
		{'key': 'lease_term', 'keywords': ['lease', 'term'], 'unique': True},
		{'key': 'previous_lease_term', 'keywords': ['previous', 'lease', 'term'], 'unique': True},
		{'key': 'resident_name', 'keywords': ['resident', 'name'], 'unique': True},
		{'key': 'effective_rent', 'keywords': ['effective', 'rent'], 'unique': True},
		{'key': 'market_rent', 'keywords': ['market', 'rent'], 'unique': True},
		{'key': 'occupancy_pct', 'keywords': ['occupancy'], 'unique': True},
		{'key': 'lease_id', 'keywords': ['lease', 'id'], 'unique': True},
		{'key': 'move_out_date', 'keywords': ['move', 'out'], 'unique': True},
		{'key': 'move_out_reason', 'keywords': ['move', 'out', 'reason'], 'unique': True},
		{'key': 'notice_for_date', 'keywords': ['notice'], 'unique': True},
		{'key': 'days_occupied', 'keywords': ['days', 'occupied'], 'unique': True},
		{'key': 'amenity_value', 'keywords': ['amenity', 'value'], 'unique': True},
	]

	used_columns = set()
	select_parts = []
	select_aliases = []
	for spec in select_specs:
		col = None
		exact = spec.get('exact')
		if exact:
			col = _find_exact_column(columns, exact)
		if not col and spec.get('keywords'):
			exclude = used_columns if spec.get('unique', True) else None
			col = _find_column_by_keywords_excluding(columns, spec['keywords'], exclude)
		if not col:
			continue
		alias = spec['key']
		select_aliases.append(alias)
		select_parts.append(f"{_quote_ident(col)} AS {alias}")
		if spec.get('unique', True):
			used_columns.add(col)

	if not select_parts:
		context = {
			'error': 'No readable columns were found for the unit detail view.',
			'return_url': return_url,
			'page_title': 'Unit Detail',
		}
		return render(request, 'dashboard/unit_detail.html', context)

	identifier_columns = []
	seen_columns = set()
	if unit_id_col:
		ident = _quote_ident(unit_id_col)
		identifier_columns.append(ident)
		seen_columns.add(unit_id_col)
	unit_alias_col = _find_column_by_keywords(columns, ['unit'])
	if unit_alias_col and unit_alias_col not in seen_columns:
		identifier_columns.append(_quote_ident(unit_alias_col))
		seen_columns.add(unit_alias_col)
	onesite_alias_col = _find_column_by_keywords(columns, ['onesite', 'property'])
	if onesite_alias_col and onesite_alias_col not in seen_columns:
		identifier_columns.append(_quote_ident(onesite_alias_col))

	token_candidates = []
	seen_tokens = set()
	for candidate in [unit_token, request.GET.get('fallback_site_id', ''), request.GET.get('fallback_onesite_id', ''), request.GET.get('fallback_unit', '')]:
		value = (candidate or '').strip()
		if value and value not in seen_tokens:
			token_candidates.append(value)
			seen_tokens.add(value)

	order_clause = ''
	if 'lease_start' in select_aliases:
		order_clause = ' ORDER BY lease_start DESC NULLS LAST'
	elif 'move_in_date' in select_aliases:
		order_clause = ' ORDER BY move_in_date DESC NULLS LAST'
	else:
		order_clause = f" ORDER BY {select_aliases[0]} ASC"

	unit_records = []
	for ident in identifier_columns:
		for token_value in token_candidates:
			where_parts = [f"{ident} = %s"]
			params = [token_value]
			if property_filter and property_col:
				where_parts.append(f"{_quote_ident(property_col)} = %s")
				params.append(property_filter)
			where_sql = ' WHERE ' + ' AND '.join(where_parts)
			data_sql = f"SELECT {', '.join(select_parts)} FROM {TOTAL_UNIT_DRILL_VIEW}{where_sql}{order_clause} LIMIT 200"
			try:
				with connection.cursor() as cur:
					cur.execute(data_sql, params)
					rows = cur.fetchall()
			except Exception as exc:
				print('Unit detail query failed:', exc)
				rows = []
			if rows:
				for raw in rows:
					unit_records.append(dict(zip(select_aliases, raw)))
				break
		if unit_records:
			break

	date_extra_fields = {
		'availability_date', 'notice_for_date', 'move_out_date', 'current_lease_start_date', 'current_lease_end_date'
	}
	currency_extra_fields = {
		'trade_out_dollar', 'current_lease_effective_rent', 'previous_lease_effective_rent'
	}
	percent_fields = {'occupancy_pct', 'trade_out_pct'}
	integer_fields = {'lease_term', 'previous_lease_term', 'days_occupied'}

	def format_value(key, value):
		if value is None:
			return '--'
		if key in TOTAL_UNIT_CURRENCY_FIELDS or key in TOTAL_UNIT_DATE_FIELDS:
			return _format_total_unit_value(key, value)
		if key in {'lease_term', 'previous_lease_term', 'resident_name', 'property_name', 'unit_identifier', 'site_unit_id', 'floor_plan', 'beds_baths', 'lease_id', 'move_out_reason', 'unit_status', 'community'}:
			return _format_total_unit_value(key, value)
		if isinstance(value, (datetime, date)):
			return value.strftime('%b %d, %Y')
		if key in date_extra_fields:
			s = str(value).strip()
			if not s:
				return '--'
			try:
				parsed = datetime.strptime(s[:10], '%Y-%m-%d').date()
				return parsed.strftime('%b %d, %Y')
			except Exception:
				return s
		if key in currency_extra_fields:
			s = str(value).strip()
			try:
				if isinstance(value, Decimal):
					num = float(value)
				else:
					s_clean = s.replace('$', '').replace(',', '').replace('\u00A0', '')
					if s_clean.startswith('(') and s_clean.endswith(')'):
						s_clean = '-' + s_clean[1:-1]
					num = float(s_clean)
			except Exception:
				return s or '--'
			return f"${num:,.2f}"
		if key in percent_fields:
			try:
				num = float(value)
				if abs(num) <= 1:
					num *= 100
				return f"{num:.1f}%"
			except Exception:
				s = str(value).strip()
				if s.endswith('%'):
					return s
				return s or '--'
		if key in integer_fields:
			try:
				num = int(round(float(value)))
				return str(num)
			except Exception:
				return str(value)
		s = str(value).strip()
		return s or '--'

	primary_row = unit_records[0] if unit_records else {}
	property_name_raw = primary_row.get('property_name') or property_filter
	property_name_filter = str(property_name_raw).strip() if property_name_raw else ''
	unit_identifier_raw = primary_row.get('unit_identifier') or primary_row.get('site_unit_id') or unit_token
	unit_identifier_filter = str(unit_identifier_raw).strip() if unit_identifier_raw else ''

	unit_profile = {
		'property_name': property_name_filter or '--',
		'community': primary_row.get('community') or '--',
		'unit_identifier': unit_identifier_filter or '--',
		'site_unit_id': primary_row.get('site_unit_id') or unit_token,
		'floor_plan': primary_row.get('floor_plan') or '--',
		'beds_baths': primary_row.get('beds_baths') or '--',
		'unit_status': format_value('unit_status', primary_row.get('unit_status')),
		'amenity_value': format_value('amenity_value', primary_row.get('amenity_value')),
		'resident_name': format_value('resident_name', primary_row.get('resident_name')),
		'availability_date': format_value('availability_date', primary_row.get('availability_date')),
		'lease_term': format_value('lease_term', primary_row.get('lease_term')),
		'occupancy_pct': format_value('occupancy_pct', primary_row.get('occupancy_pct')),
	}

	fallback_values = {
		'unit_identifier': (request.GET.get('fallback_unit') or '').strip(),
		'floor_plan': (request.GET.get('fallback_floor_plan') or '').strip(),
		'beds_baths': (request.GET.get('fallback_beds_baths') or '').strip(),
		'unit_status': (request.GET.get('fallback_unit_status') or '').strip(),
		'availability_date': (request.GET.get('fallback_availability_date') or '').strip(),
		'amenity_value': (request.GET.get('fallback_amenity_value') or '').strip(),
		'lease_term': (request.GET.get('fallback_lease_term') or '').strip(),
	}

	if unit_profile['unit_identifier'] in ('', '--'):
		if fallback_values['unit_identifier']:
			unit_profile['unit_identifier'] = fallback_values['unit_identifier']
		elif unit_token:
			unit_profile['unit_identifier'] = unit_token

	if unit_profile.get('site_unit_id') in ('', '--', None) and unit_profile['unit_identifier'] not in ('', '--'):
		unit_profile['site_unit_id'] = unit_profile['unit_identifier']

	if unit_profile['floor_plan'] in ('', '--') and fallback_values['floor_plan']:
		unit_profile['floor_plan'] = fallback_values['floor_plan']

	if unit_profile['beds_baths'] in ('', '--'):
		if fallback_values['beds_baths']:
			unit_profile['beds_baths'] = fallback_values['beds_baths']

	if unit_profile['unit_status'] in ('', '--') and fallback_values['unit_status']:
		unit_profile['unit_status'] = format_value('unit_status', fallback_values['unit_status'])

	if unit_profile['availability_date'] in ('', '--') and fallback_values['availability_date']:
		unit_profile['availability_date'] = format_value('availability_date', fallback_values['availability_date'])

	if unit_profile['amenity_value'] in ('', '--') and fallback_values['amenity_value']:
		unit_profile['amenity_value'] = format_value('amenity_value', fallback_values['amenity_value'])

	if unit_profile['lease_term'] in ('', '--') and fallback_values['lease_term']:
		unit_profile['lease_term'] = format_value('lease_term', fallback_values['lease_term'])

	if unit_profile['property_name'] in ('', '--') and property_filter:
		unit_profile['property_name'] = property_filter

	# Ensure we have a unit-level lookup identifier available for navigation and MV queries
	unit_level_lookup = unit_profile.get('site_unit_id') or unit_token

	prev_unit_token = None
	next_unit_token = None
	prev_unit_label = None
	next_unit_label = None
	unit_nav_identifier_col = _find_exact_column(columns, 'unit_identifier') or _find_column_by_keywords(columns, ['unit', 'identifier'])
	unit_nav_list = []
	if property_name_filter and property_col and unit_level_lookup:
		unit_token_ident = _quote_ident(unit_id_col)
		unit_label_ident = _quote_ident(unit_nav_identifier_col if unit_nav_identifier_col else unit_id_col)
		property_ident = _quote_ident(property_col)
		nav_sql = (
			f"SELECT DISTINCT {unit_token_ident} AS unit_token, {unit_label_ident} AS unit_label "
			f"FROM {TOTAL_UNIT_DRILL_VIEW} "
			f"WHERE {property_ident} = %s "
			f"AND {unit_token_ident} IS NOT NULL "
			f"ORDER BY unit_label ASC LIMIT 1000"
		)
		try:
			with connection.cursor() as cur:
				cur.execute(nav_sql, [property_name_filter])
				nav_rows = cur.fetchall()
		except Exception as exc:
			print('Unit navigation query failed:', exc)
			nav_rows = []
		for row in nav_rows:
			token_raw = row[0] if len(row) > 0 else None
			label_raw = row[1] if len(row) > 1 else token_raw
			if token_raw in (None, ''):
				continue
			token_str = str(token_raw).strip()
			if not token_str:
				continue
			label_str = str(label_raw).strip() if label_raw not in (None, '') else token_str
			unit_nav_list.append((token_str, label_str))
		current_token = str(unit_level_lookup or '').strip()
		for idx, (token_str, label_str) in enumerate(unit_nav_list):
			if token_str == current_token:
				if idx > 0:
					prev_unit_token, prev_unit_label = unit_nav_list[idx - 1]
				if idx < len(unit_nav_list) - 1:
					next_unit_token, next_unit_label = unit_nav_list[idx + 1]
				break

	renewal_count = 0
	new_lease_count = 0
	latest_trade_out_value = None
	history_column_specs = [
		{
			'label': 'Lease ID',
			'mv_keys': ['lease_id'],
			'trade_keys': ['lease_id'],
			'total_keys': ['lease_id'],
		},
		{
			'label': 'Move-in Date',
			'mv_keys': ['move_in_date'],
			'trade_keys': ['move_in_date'],
			'total_keys': ['move_in_date'],
		},
		{
			'label': 'Lease Start Date',
			'mv_keys': ['lease_start_date', 'effective_lease_start_date'],
			'trade_keys': ['current_lease_start_date', 'lease_start_date'],
			'total_keys': ['lease_start'],
		},
		{
			'label': 'Lease End Date',
			'mv_keys': ['actual_lease_end', 'scheduled_lease_end'],
			'trade_keys': ['current_lease_end_date', 'lease_end', 'actual_lease_end'],
			'total_keys': ['lease_end'],
		},
		{
			'label': 'Lease Term',
			'mv_keys': ['lease_term'],
			'trade_keys': ['current_lease_term', 'lease_term'],
			'total_keys': ['lease_term'],
		},
		{
			'label': 'Previous Lease Term',
			'mv_keys': ['previous_term', 'previous_lease_term'],
			'trade_keys': ['previous_lease_term', 'previous_term'],
			'total_keys': ['previous_lease_term'],
		},
		{
			'label': 'Lease Effective Rent',
			'mv_keys': ['effective_rent'],
			'trade_keys': ['current_lease_effective_rent', 'effective_rent'],
			'total_keys': ['effective_rent'],
		},
		{
			'label': 'Previous Lease Effective Rent',
			'mv_keys': ['previous_lease_effective_rent'],
			'trade_keys': ['previous_lease_effective_rent'],
			'total_keys': ['previous_lease_effective_rent'],
		},
		{
			'label': 'Trade Out $',
			'mv_keys': ['trade_out_dollars'],
			'trade_keys': ['trade_out_dollar', 'trade_out_dollars'],
			'total_keys': ['trade_out_dollar'],
		},
		{
			'label': 'Trade Out %',
			'mv_keys': ['trade_out_pct'],
			'trade_keys': ['trade_out_pct'],
			'total_keys': ['trade_out_pct'],
		},
		{
			'label': 'Notice For Date',
			'mv_keys': ['move_out_notice_date'],
			'trade_keys': ['notice_for_date', 'move_out_notice_date'],
			'total_keys': ['notice_for_date'],
		},
		{
			'label': 'Moved Out Date',
			'mv_keys': ['actual_move_out_date'],
			'trade_keys': ['move_out_date', 'actual_move_out_date'],
			'total_keys': ['move_out_date'],
		},
		{
			'label': 'Lease Type',
			'mv_keys': ['rate_type'],
			'trade_keys': ['renewal_new_lease', 'rate_type'],
			'total_keys': ['lease_type', 'rate_type'],
		},
		{
			'label': 'Move Out Reason',
			'mv_keys': ['move_out_reason'],
			'trade_keys': ['move_out_reason'],
			'total_keys': ['move_out_reason'],
		},
		{
			'label': 'Days occupied',
			'mv_keys': ['days_occupied', 'effective_days_occupied'],
			'trade_keys': ['days_occupied'],
			'total_keys': ['days_occupied'],
		},
		{
			'label': 'Is Employee Lease',
			'mv_keys': ['is_employee_lease'],
			'trade_keys': ['is_employee_lease'],
			'total_keys': ['is_employee_lease'],
		},
	]
	history_columns = [{'key': spec['label'], 'label': spec['label']} for spec in history_column_specs]
	history_rows = []
	amenity_rows = []
	amenity_total_display = '--'
	amenity_columns = [
		{'key': 'amenity_type', 'label': 'Amenity Type'},
		{'key': 'amenity', 'label': 'Amenity'},
		{'key': 'amenity_level', 'label': 'Amenity Level'},
		{'key': 'amenity_cost', 'label': 'Amenity Cost'},
	]
	service_request_columns = []
	service_request_rows = []
	effective_days_occupied_total = 0.0
	total_days_since_unit_acquired_value = None
	occupancy_lease_ids = set()

	unit_level_mv_records = []
	if unit_level_lookup:
		try:
			unit_level_mv_records = list(UnitLevelDrillThrough.objects.filter(site_id_property_unit_number=unit_level_lookup))
		except Exception as exc:
			print('Unit level drill query failed:', exc)
			unit_level_mv_records = []

	if unit_level_mv_records:
		mv_currency_fields = {'effective_rent', 'previous_lease_effective_rent', 'trade_out_dollars', 'amenity_cost'}
		mv_percent_fields = {'trade_out_pct'}
		mv_date_fields = {
			'move_in_date', 'lease_start_date', 'effective_lease_start_date', 'scheduled_lease_end',
			'actual_lease_end', 'move_out_notice_date', 'actual_move_out_date'
		}
		mv_datetime_fields = {'created_date_time', 'completed_date_time'}
		mv_bool_fields = {'is_employee_lease'}

		def format_unit_level_value(key, value):
			if value is None:
				return '--'
			if key in mv_date_fields:
				if isinstance(value, (datetime, date)):
					return value.strftime('%b %d, %Y')
				if isinstance(value, str):
					s = value.strip()
					if not s:
						return '--'
					for fmt in ('%Y-%m-%d', '%Y-%m-%d %H:%M:%S'):
						try:
							parsed = datetime.strptime(s[:len(fmt)], fmt)
							return parsed.strftime('%b %d, %Y')
						except Exception:
							continue
					return s
			if key in mv_datetime_fields:
				if isinstance(value, datetime):
					return value.strftime('%b %d, %Y %I:%M %p')
				if isinstance(value, date):
					return value.strftime('%b %d, %Y')
				if isinstance(value, str):
					s = value.strip()
					if not s:
						return '--'
					for fmt in ('%Y-%m-%d %H:%M:%S', '%Y-%m-%dT%H:%M:%S'):
						try:
							parsed = datetime.strptime(s[:len(fmt)], fmt)
							return parsed.strftime('%b %d, %Y %I:%M %p')
						except Exception:
							continue
					return s
			if key in mv_currency_fields:
				try:
					if isinstance(value, Decimal):
						amount = float(value)
					else:
						s = str(value).strip()
						s_clean = s.replace('$', '').replace(',', '').replace('\u00A0', '')
						if s_clean.startswith('(') and s_clean.endswith(')'):
							s_clean = '-' + s_clean[1:-1]
						amount = float(s_clean)
					return f"${amount:,.2f}"
				except Exception:
					s = str(value).strip()
					return s or '--'
			if key in mv_percent_fields:
				try:
					num = float(value)
					if abs(num) <= 1:
						num *= 100
					return f"{num:.2f}%"
				except Exception:
					s = str(value).strip()
					if s.endswith('%'):
						return s
					return s or '--'
			if key in mv_bool_fields:
				return 'Yes' if bool(value) else 'No'
			if isinstance(value, (datetime, date)):
				return value.strftime('%b %d, %Y')
			s = str(value).strip()
			return s or '--'

		amenity_map = OrderedDict()
		service_request_map = {}
		history_map = OrderedDict()

		for record in unit_level_mv_records:
			if record is None:
				continue
			lease_identifier_raw = getattr(record, 'lease_id', None)
			lease_identifier = str(lease_identifier_raw or '').strip()
			has_lease = bool(lease_identifier)
			if has_lease and lease_identifier not in occupancy_lease_ids:
				occupancy_lease_ids.add(lease_identifier)
				eff_days_val = getattr(record, 'effective_days_occupied', None)
				if eff_days_val not in (None, ''):
					try:
						effective_days_occupied_total += float(eff_days_val)
					except Exception:
						pass
				total_days_val = getattr(record, 'total_days_since_unit_acquired', None)
				if total_days_val not in (None, ''):
					try:
						total_candidate = float(total_days_val)
						if total_candidate > 0:
							if total_days_since_unit_acquired_value is None or total_candidate > total_days_since_unit_acquired_value:
								total_days_since_unit_acquired_value = total_candidate
					except Exception:
						pass
			# Amenity aggregation
			if record.amenity or record.amenity_type or record.amenity_level or record.amenity_cost is not None:
				amenity_key = (
					(str(record.amenity_type or '').strip()),
					(str(record.amenity or '').strip()),
					(str(record.amenity_level or '').strip()),
				)
				entry = amenity_map.get(amenity_key)
				if not entry:
					entry = {
						'amenity_type': record.amenity_type,
						'amenity': record.amenity,
						'amenity_level': record.amenity_level,
						'amenity_cost': record.amenity_cost,
					}
					amenity_map[amenity_key] = entry
				else:
					for field in ('amenity_type', 'amenity', 'amenity_level', 'amenity_cost'):
						value = getattr(record, field, None)
						if field == 'amenity_cost':
							if entry.get(field) is None and value is not None:
								entry[field] = value
						else:
							if (entry.get(field) in (None, '') and value not in (None, '')):
								entry[field] = value

			# Service request aggregation
			if record.request_number:
				sr_entry = service_request_map.get(record.request_number)
				if not sr_entry:
					sr_entry = {
						'request_number': record.request_number,
						'item': record.item,
						'created_date_time': record.created_date_time,
						'completed_date_time': record.completed_date_time,
						'status': record.status,
					}
					service_request_map[record.request_number] = sr_entry
				else:
					for field in ('item', 'created_date_time', 'completed_date_time', 'status'):
						value = getattr(record, field, None)
						if sr_entry.get(field) in (None, '') and value not in (None, ''):
							sr_entry[field] = value

			# Lease history aggregation
			lease_key = (
				record.lease_id or '',
				record.lease_start_date,
				record.move_in_date,
				record.actual_lease_end,
			)
			if any(lease_key):
				history_entry = history_map.get(lease_key)
				if not history_entry:
					history_entry = {}
					history_map[lease_key] = history_entry
				for field in (
					'lease_id', 'move_in_date', 'lease_start_date', 'effective_lease_start_date',
					'scheduled_lease_end', 'actual_lease_end', 'rate_type', 'move_out_notice_date',
					'actual_move_out_date', 'move_out_reason', 'days_occupied', 'effective_days_occupied',
					'total_days_since_unit_acquired', 'is_employee_lease', 'effective_rent',
					'previous_lease_effective_rent', 'trade_out_dollars', 'trade_out_pct',
					'lease_term', 'previous_term'
				):
					value = getattr(record, field, None)
					if history_entry.get(field) in (None, '') and value not in (None, ''):
						history_entry[field] = value

		# Build amenity rows and totals
		if amenity_map:
			amenity_total_raw = 0.0
			for entry in amenity_map.values():
				cost_val = entry.get('amenity_cost')
				if cost_val not in (None, ''):
					try:
						amenity_total_raw += float(cost_val)
					except Exception:
						pass
				amenity_rows.append([
					format_unit_level_value('amenity_type', entry.get('amenity_type')),
					format_unit_level_value('amenity', entry.get('amenity')),
					format_unit_level_value('amenity_level', entry.get('amenity_level')),
					format_unit_level_value('amenity_cost', entry.get('amenity_cost')),
				])
			amenity_total_display = format_unit_level_value('amenity_cost', amenity_total_raw)

		# Build service request rows
		if service_request_map:
			service_request_columns = [
				{'key': 'request_number', 'label': 'Request Number'},
				{'key': 'item', 'label': 'Item'},
				{'key': 'created_date_time', 'label': 'Created Date'},
				{'key': 'completed_date_time', 'label': 'Completed Date'},
				{'key': 'status', 'label': 'Status'},
			]
			def _sr_sort(entry):
				val = entry.get('created_date_time')
				if isinstance(val, datetime):
					return val
				if isinstance(val, date):
					return datetime.combine(val, datetime.min.time())
				return datetime.min
			for entry in sorted(service_request_map.values(), key=_sr_sort, reverse=True):
				service_request_rows.append([
					entry.get('request_number') or '--',
					format_unit_level_value('item', entry.get('item')),
					format_unit_level_value('created_date_time', entry.get('created_date_time')),
					format_unit_level_value('completed_date_time', entry.get('completed_date_time')),
					format_unit_level_value('status', entry.get('status')),
				])

		# Build history rows from MV
		if history_map:
			def _history_sort(entry):
				val = entry.get('lease_start_date') or entry.get('move_in_date') or entry.get('effective_lease_start_date')
				if isinstance(val, (datetime, date)):
					return val
				if isinstance(val, str):
					try:
						return datetime.strptime(val[:10], '%Y-%m-%d')
					except Exception:
						return datetime.min
				return datetime.min

			for entry in sorted(history_map.values(), key=_history_sort, reverse=True):
				rate_lower = str(entry.get('rate_type') or '').lower()
				if 'renewal' in rate_lower:
					renewal_count += 1
				elif 'new' in rate_lower:
					new_lease_count += 1
				if latest_trade_out_value is None and entry.get('trade_out_dollars') is not None:
					try:
						latest_trade_out_value = float(entry['trade_out_dollars'])
					except Exception:
						latest_trade_out_value = entry['trade_out_dollars']
				row_values = []
				for spec in history_column_specs:
					value_key = None
					value = None
					for candidate in spec['mv_keys']:
						candidate_value = entry.get(candidate)
						if candidate_value not in (None, ''):
							value_key = candidate
							value = candidate_value
							break
					if value_key is None:
						row_values.append('--')
					else:
						row_values.append(format_unit_level_value(value_key, value))
				history_rows.append(row_values)

		primary_level_info = unit_level_mv_records[0]
		if unit_profile['unit_identifier'] in ('', '--'):
			alt_identifier = (
				getattr(primary_level_info, 'site_id_property_unit_number', None)
				or getattr(primary_level_info, 'unit_number', None)
			)
			if alt_identifier:
				resolved = str(alt_identifier).strip()
				if resolved:
					unit_profile['unit_identifier'] = resolved
					if unit_profile.get('site_unit_id') in ('', '--', None):
						unit_profile['site_unit_id'] = resolved
		if unit_profile['beds_baths'] in ('', '--'):
			alt_beds = getattr(primary_level_info, 'bedrooms_bathrooms', None)
			if alt_beds not in (None, ''):
				unit_profile['beds_baths'] = str(alt_beds).strip()
		if unit_profile['resident_name'] in ('', '--'):
			alt_resident = getattr(primary_level_info, 'resident_name', None)
			if alt_resident not in (None, ''):
				unit_profile['resident_name'] = str(alt_resident).strip()

	# Fallback: if no amenity detail rows from MV but the unit has an amenity_value
	# from the main query, show a single row with that aggregate value.
	if not amenity_rows:
		raw_amenity_val = primary_row.get('amenity_value')
		if raw_amenity_val is not None:
			try:
				amenity_cost_num = float(raw_amenity_val)
			except (TypeError, ValueError):
				amenity_cost_num = None
			if amenity_cost_num is not None:
				amenity_rows.append([
					'--',
					'Amenity Value',
					'--',
					f"${amenity_cost_num:,.2f}",
				])
				amenity_total_display = f"${amenity_cost_num:,.2f}"

	trade_columns = _get_trade_out_columns()
	trade_rows = []
	trade_aliases = []
	trade_chart = {'labels': [], 'values': []}
	trade_renewal_count = 0
	trade_new_lease_count = 0

	if trade_columns and unit_identifier_filter:
		trade_specs = [
			{'key': 'lease_id', 'exact': 'Lease ID'},
			{'key': 'move_in_date', 'exact': 'Move-In Date'},
			{'key': 'current_lease_start_date', 'exact': 'Current Lease Start Date'},
			{'key': 'current_lease_end_date', 'exact': 'Current Lease End Date'},
			{'key': 'trade_out_dollar', 'exact': 'Trade Out $', 'numeric': True},
			{'key': 'trade_out_pct', 'exact': 'Trade Out %', 'numeric': True, 'keywords': ['trade', 'percent']},
			{'key': 'current_lease_effective_rent', 'exact': 'Current Lease Effective Rent', 'numeric': True},
			{'key': 'previous_lease_effective_rent', 'exact': 'Previous Lease Effective Rent', 'numeric': True},
			{'key': 'current_lease_term', 'exact': 'Current Lease Term'},
			{'key': 'previous_lease_term', 'exact': 'Previous Lease Term'},
			{'key': 'renewal_new_lease', 'exact': 'Renewal/New Lease'},
			{'key': 'notice_for_date', 'exact': 'Notice For Date'},
			{'key': 'move_out_date', 'exact': 'Move-Out Date'},
			{'key': 'move_out_reason', 'exact': 'Move-Out Reason'},
			{'key': 'days_occupied', 'exact': 'Days Occupied'},
		]
		trade_select_parts = []
		trade_aliases = []
		for spec in trade_specs:
			col = None
			if spec.get('exact'):
				col = _find_exact_column(trade_columns, spec['exact'])
			if not col and spec.get('keywords'):
				col = _find_column_by_keywords(trade_columns, spec['keywords'])
			if not col:
				continue
			alias = spec['key']
			if spec.get('numeric'):
				expr = _clean_numeric_expr(col)
				trade_select_parts.append(f"{expr} AS {alias}")
			else:
				trade_select_parts.append(f"{_quote_ident(col)} AS {alias}")
			trade_aliases.append(alias)
		unit_col = _find_exact_column(trade_columns, 'unit') or _find_column_by_keywords(trade_columns, ['unit'])
		property_col_trade = _find_exact_column(trade_columns, 'property_name') or _find_column_by_keywords(trade_columns, ['property', 'name'])
		if trade_select_parts and unit_col:
			where_filters = [f"{_quote_ident(unit_col)} = %s"]
			trade_params = [unit_identifier_filter]
			if property_name_filter and property_col_trade:
				where_filters.append(f"{_quote_ident(property_col_trade)} = %s")
				trade_params.append(property_name_filter)
			where_clause = ' WHERE ' + ' AND '.join(where_filters)
			order_field = 'current_lease_start_date' if 'current_lease_start_date' in trade_aliases else trade_aliases[0]
			trade_sql = f"SELECT {', '.join(trade_select_parts)} FROM web_ai.trade_out_drill_through{where_clause} ORDER BY {order_field} ASC LIMIT 300"
			try:
				with connection.cursor() as cur:
					cur.execute(trade_sql, trade_params)
					trade_raw = cur.fetchall()
			except Exception as exc:
				print('Unit detail trade-out query failed:', exc)
				trade_raw = []
			for raw in trade_raw:
				row = dict(zip(trade_aliases, raw))
				trade_rows.append(row)
				start_date = row.get('current_lease_start_date')
				parsed_date = None
				if isinstance(start_date, (datetime, date)):
					parsed_date = start_date
				elif isinstance(start_date, str):
					try:
						parsed_date = datetime.strptime(start_date[:10], '%Y-%m-%d').date()
					except Exception:
						parsed_date = None
				if parsed_date:
					value = row.get('trade_out_dollar')
					try:
						float_val = float(value) if value is not None else 0.0
					except Exception:
						float_val = 0.0
					trade_chart['labels'].append(parsed_date.strftime('%b %Y'))
					trade_chart['values'].append(float_val)
				if row.get('trade_out_dollar') is not None:
					try:
						latest_trade_out_value = float(row.get('trade_out_dollar'))
					except Exception:
						pass
				type_val = str(row.get('renewal_new_lease') or '').lower()
				if 'renewal' in type_val:
					trade_renewal_count += 1
				elif 'new' in type_val:
					trade_new_lease_count += 1

		if renewal_count == 0 and new_lease_count == 0:
			renewal_count = trade_renewal_count
			new_lease_count = trade_new_lease_count

	if trade_rows:
		def _trade_sort(row):
			val = row.get('current_lease_start_date') or row.get('lease_start')
			if isinstance(val, (datetime, date)):
				return val
			if isinstance(val, str):
				try:
					return datetime.strptime(val[:10], '%Y-%m-%d')
				except Exception:
					return datetime.min
			return datetime.min
		for row in sorted(trade_rows, key=_trade_sort, reverse=True):
			row_values = []
			for spec in history_column_specs:
				value_key = None
				value = None
				for candidate in spec['trade_keys']:
					if candidate in row and row[candidate] not in (None, ''):
						value_key = candidate
						value = row[candidate]
						break
				if value_key is None:
					row_values.append('--')
				else:
					row_values.append(format_value(value_key, value))
			history_rows.append(row_values)
	elif unit_records:
		for row in unit_records:
			row_values = []
			for spec in history_column_specs:
				value_key = None
				value = None
				for candidate in spec['total_keys']:
					if candidate in row and row[candidate] not in (None, ''):
						value_key = candidate
						value = row[candidate]
						break
				if value_key is None:
					row_values.append('--')
				else:
					row_values.append(format_value(value_key, value))
			history_rows.append(row_values)

	if history_rows:
		history_rows = [row for row in history_rows if row and str(row[0]).strip() not in ('', '--')]

	if not service_request_rows:
		sr_columns = _get_service_request_drill_columns()
		if sr_columns and unit_identifier_filter:
			sr_specs = [
				{'key': 'request_number', 'label': 'Request #', 'keywords': ['request', 'number']},
				{'key': 'item', 'label': 'Item', 'keywords': ['item']},
				{'key': 'category', 'label': 'Category', 'keywords': ['category']},
				{'key': 'status', 'label': 'Status', 'keywords': ['status']},
				{'key': 'created_date', 'label': 'Created', 'keywords': ['created', 'date']},
				{'key': 'completed_date_time', 'label': 'Completed', 'keywords': ['completed', 'date']},
			]
			used_sr_cols = set()
			sr_select_parts = []
			sr_aliases = []
			sr_headers = []
			for spec in sr_specs:
				col = _find_column_by_keywords_excluding(sr_columns, spec.get('keywords', []), used_sr_cols)
				if not col and spec.get('exact'):
					col = _find_exact_column(sr_columns, spec['exact'])
				if not col:
					continue
				used_sr_cols.add(col)
				sr_select_parts.append(f"{_quote_ident(col)} AS {spec['key']}")
				sr_aliases.append(spec['key'])
				sr_headers.append({'key': spec['key'], 'label': spec['label']})
			unit_col_sr = _find_column_by_keywords(sr_columns, ['unit', 'number']) or _find_column_by_keywords(sr_columns, ['unit'])
			property_col_sr = _find_column_by_keywords(sr_columns, ['property', 'name']) or _find_column_by_keywords(sr_columns, ['community'])
			if sr_select_parts and unit_col_sr:
				where_segments = [f"{_quote_ident(unit_col_sr)} = %s"]
				sr_params = [unit_identifier_filter]
				if property_name_filter and property_col_sr:
					where_segments.append(f"{_quote_ident(property_col_sr)} = %s")
					sr_params.append(property_name_filter)
				where_clause_sr = ' WHERE ' + ' AND '.join(where_segments)
				order_field_sr = 'created_date' if 'created_date' in sr_aliases else sr_aliases[0]
				sr_sql = f"SELECT {', '.join(sr_select_parts)} FROM {SERVICE_REQUEST_DRILL_VIEW}{where_clause_sr} ORDER BY {order_field_sr} DESC NULLS LAST LIMIT 50"
				try:
					with connection.cursor() as cur:
						cur.execute(sr_sql, sr_params)
						sr_raw = cur.fetchall()
				except Exception as exc:
					print('Unit detail service request query failed:', exc)
					sr_raw = []
				for raw in sr_raw:
					row = dict(zip(sr_aliases, raw))
					service_request_rows.append([_format_service_request_value(alias, row.get(alias)) for alias in sr_aliases])
				service_request_columns = sr_headers

	availability_display = unit_profile.get('availability_date')
	if not availability_display or availability_display == '--':
		availability_display = timezone.localdate().strftime('%b %d, %Y')

	average_occupancy_display = '--'
	if total_days_since_unit_acquired_value and total_days_since_unit_acquired_value > 0:
		# Mirror the Power BI measure: SUM(effective_days_occupied) / total_days_since_unit_acquired
		ratio = effective_days_occupied_total / total_days_since_unit_acquired_value
		ratio = max(0.0, min(ratio, 1.0))
		average_occupancy_display = f"{ratio * 100:.1f}%"
	elif primary_row:
		average_occupancy_display = format_value('occupancy_pct', primary_row.get('occupancy_pct'))

	metrics = {
		'availability_as_of': availability_display,
		'average_occupancy': average_occupancy_display,
		'new_leases_total': str(new_lease_count),
		'renewal_total': str(renewal_count),
		'latest_trade_out': format_value('trade_out_dollar', latest_trade_out_value) if latest_trade_out_value is not None else '--',
		'beds_baths': unit_profile.get('beds_baths') or '--',
	}

	trade_chart_payload = {
		'labels': trade_chart['labels'],
		'values': [round(float(v), 2) for v in trade_chart['values']] if trade_chart['values'] else [],
	}
	has_trade_chart_data = bool(trade_chart_payload['values'])

	context = {
		'page_title': 'Unit Detail',
		'unit_profile': unit_profile,
		'unit_metrics': metrics,
		'amenity_columns': amenity_columns,
		'amenity_rows': amenity_rows,
		'amenity_total_display': amenity_total_display,
		'history_columns': history_columns,
		'history_rows': history_rows,
		'service_request_columns': service_request_columns,
		'service_request_rows': service_request_rows,
		'trade_chart_json': json.dumps(trade_chart_payload),
		'has_trade_chart_data': has_trade_chart_data,
		'property_name': unit_profile.get('property_name'),
		'unit_identifier': unit_profile.get('unit_identifier'),
		'property_filter_param': property_name_filter,
		'prev_unit_token': prev_unit_token,
		'prev_unit_label': prev_unit_label,
		'next_unit_token': next_unit_token,
		'next_unit_label': next_unit_label,
		'return_url': return_url,
		'error': '' if (unit_records or unit_level_mv_records) else 'No unit records were found for the selected filters.',
	}

	return render(request, 'dashboard/unit_detail.html', context)


# ============================================================================
# OCCUPANCY DRILL-THROUGH VIEWS
# ============================================================================

OCCUPANCY_DRILL_VIEW = 'web_ai.total_unit_occupancy_drill_through'
OCCUPANCY_DRILL_PAGE_SIZE = 500

OCCUPANCY_FILTER_FIELDS = [
	{'key': 'community', 'label': 'Community', 'keywords': ['community'], 'multi': True},
	{'key': 'regional_manager', 'label': 'Regional Manager', 'keywords': ['regional', 'manager'], 'multi': True},
	{'key': 'regional_vp', 'label': 'Regional VP | Sr. VP', 'keywords': ['regional', 'vp'], 'multi': True},
	{'key': 'investor', 'label': 'Investor', 'keywords': ['investor'], 'multi': True},
	{'key': 'floor_plan', 'label': 'Floor Plan', 'keywords': ['floor', 'plan'], 'multi': True},
]

OCCUPANCY_TABLE_FIELDS = [
	{'key': 'property_name', 'label': 'Property Name', 'keywords': ['property', 'name']},
	{'key': 'type', 'label': 'Type', 'keywords': ['type']},
	{'key': 'unit', 'label': 'Unit', 'exact': 'unit', 'keywords': ['unit']},
	{'key': 'floor_plan', 'label': 'Floor Plan', 'keywords': ['floor', 'plan']},
	{'key': 'beds_baths', 'label': 'Beds / Baths', 'keywords': ['bed', 'bath']},
	{'key': 'floor_level', 'label': 'Floor Level', 'keywords': ['floor', 'level']},
	{'key': 'amenity_value', 'label': 'Amenity Value', 'keywords': ['amenity', 'value']},
	{'key': 'move_out', 'label': 'Move Out', 'exact': 'move_out_date', 'keywords': ['move', 'out', 'date']},
	{'key': 'turn_time', 'label': 'Turn Time', 'keywords': ['turn', 'time']},
	{'key': 'make_ready_date', 'label': 'Make Ready Date', 'exact': 'Make Ready Date', 'keywords': ['make', 'ready', 'date']},
	{'key': 'status', 'label': 'Status', 'keywords': ['status']},
	{'key': 'not_ready_past_dates', 'label': 'Not Ready / Past Dates', 'keywords': ['not', 'ready', 'past']},
	{'key': 'mr_day_variance', 'label': 'MR Day Variance', 'keywords': ['variance', 'mr']},
	{'key': 'leased_not_leased', 'label': 'Leased/Not Leased', 'keywords': ['leased']},
	{'key': 'days_on_market', 'label': 'Days on Market', 'keywords': ['days', 'market']},
	{'key': 'market_rent', 'label': 'Market Rent', 'keywords': ['market', 'rent']},
	{'key': 'lease_rent', 'label': 'Lease Rent', 'keywords': ['lease', 'rent']},
	{'key': 'lease_term', 'label': 'Lease Term', 'keywords': ['lease', 'term']},
	{'key': '12_month_price', 'label': '12 Month Price', 'keywords': ['12', 'month', 'price']},
	{'key': 'best_term', 'label': 'Best Term', 'keywords': ['best', 'term']},
	{'key': 'best_price', 'label': 'Best Price', 'keywords': ['best', 'price']},
	{'key': 'forecasted_trade_out', 'label': 'Forecasted Trade out', 'keywords': ['forecasted', 'trade']},
	{'key': 'days_until_vacant', 'label': 'Days Until Vacant', 'keywords': ['days', 'until', 'vacant']},
	{'key': 'move_out_reason', 'label': 'Move out Reason', 'keywords': ['move', 'out', 'reason']},
	{'key': 'onesite_id', 'label': 'OneSiteID | Property # | Unit #', 'keywords': ['onesite', 'id']},
]

OCCUPANCY_CURRENCY_FIELDS = {'amenity_value', 'market_rent', 'lease_rent', '12_month_price', 'best_price', 'forecasted_trade_out'}
OCCUPANCY_DATE_FIELDS = {'move_out', 'make_ready_date'}


def _get_occupancy_drill_columns():
	"""Get all columns from the occupancy drill-through materialized view."""
	columns = []
	try:
		with connection.cursor() as cur:
			cur.execute(
				"""
				SELECT column_name
				FROM information_schema.columns
				WHERE table_schema = %s AND table_name = %s
				ORDER BY ordinal_position
				""",
				['web_ai', 'total_unit_occupancy_drill_through']
			)
			columns = [row[0] for row in cur.fetchall()]
	except Exception as exc:
		print('Occupancy drill-through column introspection failed:', exc)

	if columns:
		return columns

	try:
		with connection.cursor() as cur:
			cur.execute(
				"""
				SELECT attname
				FROM pg_attribute
				WHERE attrelid = 'web_ai.total_unit_occupancy_drill_through'::regclass
				  AND attnum > 0
				  AND NOT attisdropped
				ORDER BY attnum
				"""
			)
			columns = [row[0] for row in cur.fetchall()]
	except Exception as exc:
		print('Occupancy drill-through pg_attribute introspection failed:', exc)
	return columns


def _format_occupancy_value(alias, value):
	"""Format occupancy drill-through values for display."""
	if value is None:
		return '--'
	if isinstance(value, (datetime, date)):
		return value.strftime('%m/%d/%Y')
	if isinstance(value, Decimal):
		value = float(value)
	if alias in OCCUPANCY_CURRENCY_FIELDS:
		try:
			return f"${float(value):,.0f}"
		except Exception:
			s = str(value).strip()
			try:
				s2 = s.replace('$', '').replace(',', '').replace('\u00A0', '')
				if s2.startswith('(') and s2.endswith(')'):
					s2 = '-' + s2[1:-1]
				num = float(s2)
				return f"${num:,.0f}"
			except Exception:
				return s
	if alias in OCCUPANCY_DATE_FIELDS:
		try:
			parsed = datetime.strptime(str(value), '%Y-%m-%d').date()
			return parsed.strftime('%m/%d/%Y')
		except Exception:
			return str(value)
	# Lease Term / Best Term — round to whole number
	if alias in ('lease_term', 'best_term'):
		try:
			return str(int(round(float(value))))
		except Exception:
			return str(value).strip() or '--'
	# Days Until Vacant — extract just the number of days
	if alias == 'days_until_vacant':
		# Handle timedelta objects directly
		if hasattr(value, 'days'):
			return str(value.days)
		text = str(value).strip()
		if not text:
			return '--'
		# Handle PostgreSQL interval format: "X days, HH:MM:SS.ffffff" or "X days"
		m = re.match(r'(-?\d+)\s*day', text)
		if m:
			return m.group(1)
		# Try to parse as a number
		try:
			return str(int(round(float(text))))
		except Exception:
			return text
	text = str(value).strip()
	return text or '--'


def _fetch_occupancy_filter_options(
	columns,
	property_number_col=None,
	property_name_col=None,
	community_col=None,
	allowed_numbers=None,
	allowed_names=None,
):
	"""Fetch distinct filter options for occupancy drill-through filters."""
	options = {}

	allowed_numbers = list(allowed_numbers or [])
	allowed_names = [str(name).strip() for name in (allowed_names or []) if name]
	restrict_clauses = []
	restrict_params = []
	if allowed_numbers and property_number_col:
		number_params = [str(num) for num in allowed_numbers]
		placeholders = ','.join(['%s'] * len(number_params))
		restrict_clauses.append(f"TRIM({_quote_ident(property_number_col)}::text) IN ({placeholders})")
		restrict_params.extend(number_params)
	elif allowed_numbers and community_col:
		community_ident = _quote_ident(community_col)
		number_params = [f"{num}-%" for num in allowed_numbers]
		clause = ' OR '.join([f"TRIM({community_ident}::text) ILIKE %s" for _ in number_params])
		restrict_clauses.append('(' + clause + ')')
		restrict_params.extend(number_params)
	if allowed_names and property_name_col:
		name_params = [str(name) for name in allowed_names]
		placeholders = ','.join(['%s'] * len(name_params))
		restrict_clauses.append(f"TRIM({_quote_ident(property_name_col)}::text) IN ({placeholders})")
		restrict_params.extend(name_params)

	rls_active = bool(allowed_numbers or allowed_names)
	if rls_active and not restrict_clauses:
		restrict_clauses = ['1=0']

	restrict_sql = ''
	if restrict_clauses:
		if restrict_clauses == ['1=0']:
			restrict_sql = ' AND 1=0'
		else:
			restrict_sql = ' AND (' + ' OR '.join(restrict_clauses) + ')'

	# Find unit_condition (snake_case) column for base filtering
	unit_condition_col = _find_exact_column(columns, 'unit_condition')
	if not unit_condition_col:
		unit_condition_col = _find_column_by_keywords(columns, ['unit', 'condition'])

	unit_condition_filter = ''
	if unit_condition_col:
		unit_condition_ident = _quote_ident(unit_condition_col)
		unit_condition_filter = f" AND {unit_condition_ident} IS NOT NULL AND TRIM({unit_condition_ident}::text) <> ''"

	for field in OCCUPANCY_FILTER_FIELDS:
		col = _find_column_by_keywords(columns, field['keywords'])
		if not col:
			options[field['key']] = []
			continue
		ident = _quote_ident(col)
		sql = (
			f"SELECT DISTINCT {ident} FROM {OCCUPANCY_DRILL_VIEW} "
			f"WHERE {ident} IS NOT NULL AND TRIM({ident}::text) <> ''{unit_condition_filter}{restrict_sql} "
			f"ORDER BY {ident} ASC LIMIT 400"
		)
		try:
			with connection.cursor() as cur:
				params = list(restrict_params)
				cur.execute(sql, params)
				vals = [row[0] for row in cur.fetchall()]
		except Exception as exc:
			print(f"Occupancy drill filter options failed for {field['key']}:", exc)
			vals = []
		options[field['key']] = [str(v).strip() for v in vals if v]
	return options


def _fetch_occupancy_summary(filter_clauses, filter_params, columns):
	"""Calculate summary metrics for occupancy drill-through.
	
	NOTE: Unit Count should reflect TOTAL units in the view, not just those with valid unit_condition.
	Other metrics (units_available, avg_vacant_days, etc.) should use the filtered data.
	"""
	from datetime import datetime
	
	summary = {
		'unit_count': 0,
		'available_as_of': None,
		'units_available': 0,
		'avg_vacant_days': None,
		'vacant_ready_30_days': 0,
	}

	# Find relevant columns
	condition_col = _find_column_by_keywords(columns, ['unit', 'condition', 'status'])
	turn_time_col = _find_column_by_keywords(columns, ['turn', 'time'])
	days_vacant_col = _find_column_by_keywords(columns, ['days', 'until', 'vacant'])
	date_available_col = _find_column_by_keywords(columns, ['date', 'available', 'unit'])
	
	# Calculate TOTAL unit count excluding the base unit_condition IS NOT NULL filter
	# but keeping user-selected filters (community, investor, etc.)
	# This matches total_units behavior: filtered by user selections, not by data completeness
	try:
		# Strip out the automatic unit_condition IS NOT NULL filter that's added in _prepare_occupancy_drill_query
		# but keep all user-selected filters
		user_filter_clauses = []
		user_filter_params = []
		
		param_idx = 0
		for clause in filter_clauses:
			# Skip the base unit_condition IS NOT NULL filter (no params, just a null check)
			if 'IS NOT NULL' in clause and clause.count('%s') == 0:
				continue
			# Keep other filters (user selections)
			user_filter_clauses.append(clause)
			# Count params needed for this clause
			param_count = clause.count('%s')
			user_filter_params.extend(filter_params[param_idx:param_idx + param_count])
			param_idx += param_count
		
		# Prefer counting distinct site/unit identifier for total units
		cols = _get_occupancy_drill_columns()
		site_id_col = _find_exact_column(cols, 'site_id_property_unit_number') or _find_exact_column(cols, 'OneSiteID-Property-Unit') or _find_column_by_keywords(cols, ['site', 'unit', 'id'])
		if site_id_col:
			count_sql = f"SELECT COUNT(DISTINCT {_quote_ident(site_id_col)}) FROM {OCCUPANCY_DRILL_VIEW}"
		else:
			count_sql = f"SELECT COUNT(DISTINCT unit) FROM {OCCUPANCY_DRILL_VIEW}"
		
		# Apply user filters AND exclude Livcor
		inv_col = _find_column_by_keywords(cols, ['investor'])
		local_clauses = list(user_filter_clauses)
		local_params = list(user_filter_params)
		if inv_col:
			inv_ident = _quote_ident(inv_col)
			local_clauses.append(f"LOWER(TRIM({inv_ident}::text)) NOT LIKE %s")
			local_params.append('%livcor%')
		
		if local_clauses:
			count_sql += ' WHERE ' + ' AND '.join(local_clauses)
		
		with connection.cursor() as cur:
			cur.execute(count_sql, local_params)
			total_units = cur.fetchone()[0] or 0
			summary['unit_count'] = total_units
	except Exception as exc:
		print('Occupancy total unit count query failed:', exc)
		import traceback
		traceback.print_exc()
		summary['unit_count'] = 0
	
	# For other metrics, use the FULL filter (including unit_condition)
	sql_parts = []
	
	# Units Available: COUNT distinct unit identifier WHERE "Leased/Not Leased" = 'Not Leased'
	# Prefer the canonical site/unit identifier to avoid duplicates between similarly named units.
	leased_col = _find_exact_column(columns, 'Leased/Not Leased')
	unit_col = _find_exact_column(columns, 'unit')
	unit_ident_expr = None
	if leased_col:
		site_id_col = (
			_find_exact_column(columns, 'site_id_property_unit_number')
			or _find_exact_column(columns, 'OneSiteID-Property-Unit')
			or _find_column_by_keywords(columns, ['site', 'unit', 'id'])
		)
		if site_id_col:
			unit_ident_expr = _quote_ident(site_id_col)
		elif unit_col:
			unit_ident_expr = _quote_ident(unit_col)

	if leased_col and unit_ident_expr:
		leased_ident = _quote_ident(leased_col)
		sql_parts.append(
			f"COUNT(DISTINCT {unit_ident_expr}) FILTER (WHERE LOWER(TRIM({leased_ident}::text)) = 'not leased') AS units_available"
		)
	elif condition_col:
		# Fallback to old logic if Leased/Not Leased column not found
		ident = _quote_ident(condition_col)
		sql_parts.append(
			f"COUNT(*) FILTER (WHERE {ident}::text ILIKE '%Vacant%' AND {ident}::text ILIKE '%Ready%') AS units_available"
		)
		
	# Average vacant days for units not ready
	if turn_time_col:
		turn_ident = _quote_ident(turn_time_col)
		if condition_col:
			cond_ident = _quote_ident(condition_col)
			sql_parts.append(
				f"AVG({turn_ident}) FILTER (WHERE {cond_ident}::text ILIKE '%Not Ready%') AS avg_vacant_days"
			)
		else:
			sql_parts.append(f"AVG({turn_ident}) AS avg_vacant_days")
	
	# Vacant Units Ready > 30 days
	# Prefer explicit unit_vacant_over_30 + unit_available_flag combination from MV
	vacant_over_30_col = _find_exact_column(columns, 'unit_vacant_over_30')
	unit_available_flag_col = _find_exact_column(columns, 'unit_available_flag')

	if vacant_over_30_col and unit_available_flag_col:
		vacant_expr = _clean_numeric_expr(vacant_over_30_col)
		available_expr = _clean_numeric_expr(unit_available_flag_col)
		sql_parts.append(
			f"COUNT(*) FILTER (WHERE COALESCE({vacant_expr}, 0) = 1 AND COALESCE({available_expr}, 0) = 1) AS vacant_ready_30_days"
		)
	else:
		# Fallback to previous heuristic when new fields are unavailable
		vacant_status_col = _find_exact_column(columns, 'Vacant Status')
		days_on_market_col = _find_exact_column(columns, 'days_on_market')
		if vacant_status_col and days_on_market_col:
			vacant_status_ident = _quote_ident(vacant_status_col)
			days_market_ident = _quote_ident(days_on_market_col)
			sql_parts.append(
				f"COUNT(*) FILTER (WHERE {vacant_status_ident}::text = 'Ready' AND {days_market_ident} > 30) AS vacant_ready_30_days"
			)
		elif condition_col and days_vacant_col:
			cond_ident = _quote_ident(condition_col)
			days_ident = _quote_ident(days_vacant_col)
			sql_parts.append(
				f"COUNT(*) FILTER (WHERE {cond_ident}::text ILIKE '%Vacant%' AND {cond_ident}::text ILIKE '%Ready%' AND {days_ident} > 30) AS vacant_ready_30_days"
			)
	
	# Get latest snapshot date
	if date_available_col:
		date_ident = _quote_ident(date_available_col)
		sql_parts.append(f"MAX({date_ident}) AS latest_date")

	# Query other metrics WITH full filters (including unit_condition)
	sql = f"SELECT {', '.join(sql_parts)} FROM {OCCUPANCY_DRILL_VIEW}"
	if filter_clauses:
		sql += ' WHERE ' + ' AND '.join(filter_clauses)

	try:
		with connection.cursor() as cur:
			cur.execute(sql, filter_params)
			row = cur.fetchone()
			col_names = [desc[0] for desc in cur.description]
			data = dict(zip(col_names, row if row else []))
	except Exception as exc:
		print('Occupancy drill summary query failed:', exc)
		# Keep the total_units from earlier query
		data = {}

	# Don't override unit_count from the earlier total query
	units_available = data.get('units_available') or 0
	avg_vacant_days = data.get('avg_vacant_days')
	vacant_ready_30_days = data.get('vacant_ready_30_days') or 0
	latest_date = data.get('latest_date')
	
	summary['units_available'] = units_available
	summary['vacant_ready_30_days'] = vacant_ready_30_days
	
	# Format average vacant days
	if avg_vacant_days is not None:
		try:
			summary['avg_vacant_days'] = int(round(float(avg_vacant_days)))
		except Exception:
			summary['avg_vacant_days'] = None
	
	# Format available as of date
	if latest_date:
		try:
			if isinstance(latest_date, str):
				date_obj = datetime.strptime(latest_date, '%Y-%m-%d').date()
			else:
				date_obj = latest_date
			summary['available_as_of'] = date_obj.strftime('%m/%d/%Y')
		except Exception:
			summary['available_as_of'] = str(latest_date)
	else:
		# Default to today's date
		summary['available_as_of'] = datetime.now().strftime('%m/%d/%Y')
	
	return summary


def _fetch_occupancy_property_snapshot(filter_clauses, filter_params, columns):
	"""Per-property breakdown of unit availability metrics for property snapshot modal."""
	import json as _json

	prop_col = _find_column_by_keywords(columns, ['property', 'name'])
	if not prop_col:
		return '[]'

	prop_ident = _quote_ident(prop_col)

	# Build per-property metric expressions
	leased_col = _find_exact_column(columns, 'Leased/Not Leased')
	site_id_col = (
		_find_exact_column(columns, 'site_id_property_unit_number')
		or _find_exact_column(columns, 'OneSiteID-Property-Unit')
		or _find_column_by_keywords(columns, ['site', 'unit', 'id'])
	)
	unit_col = _find_exact_column(columns, 'unit')
	unit_ident_expr = _quote_ident(site_id_col) if site_id_col else (_quote_ident(unit_col) if unit_col else None)

	condition_col = _find_column_by_keywords(columns, ['unit', 'condition', 'status'])
	turn_time_col = _find_column_by_keywords(columns, ['turn', 'time'])
	vacant_over_30_col = _find_exact_column(columns, 'unit_vacant_over_30')
	unit_available_flag_col = _find_exact_column(columns, 'unit_available_flag')

	select_parts = [f"{prop_ident} AS property_name", "COUNT(*) AS total_units"]

	# Units available
	if leased_col and unit_ident_expr:
		leased_ident = _quote_ident(leased_col)
		select_parts.append(
			f"COUNT(DISTINCT {unit_ident_expr}) FILTER (WHERE LOWER(TRIM({leased_ident}::text)) = 'not leased') AS units_available"
		)
	elif condition_col:
		cond_ident = _quote_ident(condition_col)
		select_parts.append(
			f"COUNT(*) FILTER (WHERE {cond_ident}::text ILIKE '%Vacant%' AND {cond_ident}::text ILIKE '%Ready%') AS units_available"
		)
	else:
		select_parts.append("0 AS units_available")

	# Avg vacant days (not ready)
	if turn_time_col:
		turn_ident = _quote_ident(turn_time_col)
		if condition_col:
			cond_ident = _quote_ident(condition_col)
			select_parts.append(
				f"ROUND(AVG({turn_ident}) FILTER (WHERE {cond_ident}::text ILIKE '%Not Ready%'))::int AS avg_vacant_days"
			)
		else:
			select_parts.append(f"ROUND(AVG({turn_ident}))::int AS avg_vacant_days")
	else:
		select_parts.append("NULL AS avg_vacant_days")

	# Vacant ready > 30 days
	if vacant_over_30_col and unit_available_flag_col:
		vacant_expr = _clean_numeric_expr(vacant_over_30_col)
		available_expr = _clean_numeric_expr(unit_available_flag_col)
		select_parts.append(
			f"COUNT(*) FILTER (WHERE COALESCE({vacant_expr}, 0) = 1 AND COALESCE({available_expr}, 0) = 1) AS vacant_ready_30"
		)
	else:
		select_parts.append("0 AS vacant_ready_30")

	where_sql = ' WHERE ' + ' AND '.join(filter_clauses) if filter_clauses else ''
	sql = (
		f"SELECT {', '.join(select_parts)} FROM {OCCUPANCY_DRILL_VIEW}"
		f"{where_sql} GROUP BY {prop_ident} ORDER BY {prop_ident}"
	)

	rows = []
	try:
		with connection.cursor() as cur:
			cur.execute(sql, filter_params)
			col_names = [desc[0] for desc in cur.description]
			for r in cur.fetchall():
				rows.append(dict(zip(col_names, r)))
	except Exception as exc:
		print('Occupancy property snapshot query failed:', exc)

	# Serialise Decimals to float
	for row in rows:
		for k, v in row.items():
			if isinstance(v, Decimal):
				row[k] = float(v)

	return _json.dumps(rows)


def _prepare_occupancy_drill_query(request):
	"""Prepare occupancy drill-through query components."""
	columns = _get_occupancy_drill_columns()
	if not columns:
		return {
			'error': True,
			'error_context': {
				'table_columns': [],
				'table_rows': [],
				'metrics': {'unit_count': 0},
				'filter_options': {},
				'filters': {},
				'error': 'The occupancy drill-through view is currently unavailable.',
			},
		}

	_apply_sso_context({}, request)
	allowed_property_numbers, allowed_property_names = _get_user_property_access(request)
	if allowed_property_numbers is None and allowed_property_names is None:
		allowed_numbers = []
		allowed_names = []
		rls_active = False
	else:
		allowed_numbers = sorted({int(p) for p in (allowed_property_numbers or []) if p is not None})
		allowed_names = sorted({str(name).strip() for name in (allowed_property_names or []) if name})
		rls_active = True

	select_parts = []
	display_columns = []
	alias_order = []
	alias_to_source = {}
	detail_aliases = {}
	
	for field in OCCUPANCY_TABLE_FIELDS:
		col = None
		if 'exact' in field:
			col = _find_exact_column(columns, field['exact'])
		if not col:
			col = _find_column_by_keywords(columns, field['keywords'])
		if not col:
			continue
		alias = field['key']
		alias_to_source[alias] = col
		alias_order.append(alias)
		display_columns.append({'key': alias, 'label': field['label']})
		select_parts.append(f"{_quote_ident(col)} AS {alias}")

	site_token_col = _find_column_by_keywords(columns, ['site', 'unit', 'id'])
	if site_token_col and 'site_unit_id' not in alias_order:
		alias = '__detail_site_unit_id'
		detail_aliases['site_unit_id'] = alias
		select_parts.append(f"{_quote_ident(site_token_col)} AS {alias}")

	onesite_token_col = _find_column_by_keywords(columns, ['onesite', 'property'])
	if onesite_token_col and 'onesite_id' not in alias_order:
		alias = '__detail_onesite_id'
		detail_aliases['onesite_id'] = alias
		select_parts.append(f"{_quote_ident(onesite_token_col)} AS {alias}")

	dedup_columns = list(alias_to_source.values())
	property_number_col = (
			_find_exact_column(columns, 'property_number')
			or _find_column_by_keywords(columns, ['property', 'number'])
	)
	property_name_col = (
			_find_exact_column(columns, 'property_name')
			or _find_column_by_keywords(columns, ['property', 'name'])
			or _find_column_by_keywords(columns, ['community'])
	)
	community_col = _find_column_by_keywords(columns, ['community'])
	filter_options = _fetch_occupancy_filter_options(
			columns,
			property_number_col=property_number_col,
			property_name_col=property_name_col,
			community_col=community_col,
			allowed_numbers=allowed_numbers,
			allowed_names=allowed_names,
	)

	if not select_parts:
		return {
				'error': True,
				'error_context': {
						'table_columns': [],
						'table_rows': [],
						'metrics': {'unit_count': 0},
						'filter_options': filter_options,
						'filters': {},
						'error': 'No recognizable columns were found for the occupancy drill-through dataset.',
						'rls_active': rls_active,
						'allowed_numbers': allowed_numbers,
						'allowed_names': allowed_names,
				},
		}

	filter_clauses = []
	filter_params = []
	active_filters = {}
	
	for field in OCCUPANCY_FILTER_FIELDS:
		values = _extract_filter_list(request, request.GET, field['key'])
		clean = [v.strip() for v in values if v and v.strip() and v.strip().lower() != 'all'] if values else []
		if field.get('multi'):
			active_filters[field['key']] = [v for v in values if v] if values else []
		else:
			active_filters[field['key']] = values[0] if values else ''
		if not clean:
			continue
		col = _find_column_by_keywords(columns, field['keywords'])
		if not col:
			continue
		clause_parts = []
		for val in clean:
			clause_parts.append(f"{_quote_ident(col)} ILIKE %s")
			filter_params.append(f"%{val}%")
		if clause_parts:
			filter_clauses.append('(' + ' OR '.join(clause_parts) + ')')

	unit_condition_col = _find_column_by_keywords(columns, ['unit', 'condition'])
	if unit_condition_col:
		filter_clauses.append(f"{_quote_ident(unit_condition_col)} IS NOT NULL")

	property_filter_clauses = []
	property_filter_params = []
	if allowed_numbers and property_number_col:
		number_params = [str(num) for num in allowed_numbers]
		placeholders = ','.join(['%s'] * len(number_params))
		property_filter_clauses.append(f"TRIM({_quote_ident(property_number_col)}::text) IN ({placeholders})")
		property_filter_params.extend(number_params)
	elif allowed_numbers and community_col:
		number_params = [f"{num}-%" for num in allowed_numbers]
		community_ident = _quote_ident(community_col)
		clause = ' OR '.join([f"TRIM({community_ident}::text) ILIKE %s" for _ in number_params])
		property_filter_clauses.append('(' + clause + ')')
		property_filter_params.extend(number_params)
	if allowed_names and property_name_col:
		name_params = [str(name) for name in allowed_names]
		placeholders = ','.join(['%s'] * len(name_params))
		property_filter_clauses.append(f"TRIM({_quote_ident(property_name_col)}::text) IN ({placeholders})")
		property_filter_params.extend(name_params)
	if rls_active:
		if property_filter_clauses:
			filter_clauses.append('(' + ' OR '.join(property_filter_clauses) + ')')
			filter_params.extend(property_filter_params)
		else:
			filter_clauses.append('1=0')

	return {
			'error': False,
			'columns': columns,
			'display_columns': display_columns,
			'alias_order': alias_order,
			'alias_to_source': alias_to_source,
			'dedup_columns': dedup_columns,
			'select_parts': select_parts,
			'detail_aliases': detail_aliases,
			'filter_clauses': filter_clauses,
			'filter_params': filter_params,
			'active_filters': active_filters,
			'filter_options': filter_options,
			'rls_active': rls_active,
			'allowed_numbers': allowed_numbers,
			'allowed_names': allowed_names,
	}


def _build_occupancy_drill_context(request):
	"""Build complete context for occupancy drill-through view."""
	query_info = _prepare_occupancy_drill_query(request)
	if query_info.get('error'):
		return query_info['error_context']

	columns = query_info['columns']
	display_columns = query_info['display_columns']
	alias_order = query_info['alias_order']
	select_parts = query_info['select_parts']
	filter_clauses = query_info['filter_clauses']
	filter_params = query_info['filter_params']
	active_filters = query_info['active_filters']
	filter_options = query_info['filter_options']
	detail_aliases = query_info.get('detail_aliases') or {}

	summary = _fetch_occupancy_summary(filter_clauses, filter_params, columns)
	
	# Calculate FILTERED count for table pagination (includes ALL filters including unit_condition)
	# This is separate from the metric card unit_count which shows overall total
	filtered_count = 0
	try:
		cols = _get_occupancy_drill_columns()
		site_id_col = _find_exact_column(cols, 'site_id_property_unit_number') or _find_exact_column(cols, 'OneSiteID-Property-Unit') or _find_column_by_keywords(cols, ['site', 'unit', 'id'])
		if site_id_col:
			count_sql = f"SELECT COUNT(DISTINCT {_quote_ident(site_id_col)}) FROM {OCCUPANCY_DRILL_VIEW}"
		else:
			count_sql = f"SELECT COUNT(DISTINCT unit) FROM {OCCUPANCY_DRILL_VIEW}"
		
		# Use ALL filters (including unit_condition) for table pagination
		if filter_clauses:
			count_sql += ' WHERE ' + ' AND '.join(filter_clauses)
		
		with connection.cursor() as cur:
			cur.execute(count_sql, filter_params)
			filtered_count = cur.fetchone()[0] or 0
	except Exception as exc:
		print('Occupancy filtered count query failed:', exc)
		filtered_count = 0
	
	page_size = OCCUPANCY_DRILL_PAGE_SIZE
	page_param = request.GET.get('page') if hasattr(request, 'GET') else None
	try:
		requested_page = int(page_param) if page_param else 1
	except Exception:
		requested_page = 1
	if requested_page < 1:
		requested_page = 1
	if filtered_count:
		total_pages = (filtered_count + page_size - 1) // page_size
		page = min(requested_page, total_pages)
	else:
		total_pages = 1
		page = 1
	offset = (page - 1) * page_size if filtered_count else 0

	where_sql = ' WHERE ' + ' AND '.join(filter_clauses) if filter_clauses else ''
	order_alias = 'property_name' if 'property_name' in alias_order else (alias_order[0] if alias_order else None)
	data_sql = f"SELECT {', '.join(select_parts)} FROM {OCCUPANCY_DRILL_VIEW}{where_sql}"
	if order_alias:
		data_sql += f" ORDER BY {order_alias} NULLS LAST"
	data_sql += " LIMIT %s OFFSET %s"
	data_params = list(filter_params) + [page_size, offset]

	rows = []
	result_columns = None
	try:
		with connection.cursor() as cur:
			cur.execute(data_sql, data_params)
			result = cur.fetchall()
			description = getattr(cur, 'description', None)
			if description:
				result_columns = [col[0] for col in description]
	except Exception as exc:
		print('Occupancy drill-through data query failed:', exc)
		result = []
		result_columns = None

	def _serialize_detail_param(value):
		if value is None:
			return ''
		if isinstance(value, datetime):
			return value.isoformat()
		if isinstance(value, date):
			return value.isoformat()
		if isinstance(value, Decimal):
			return format(value, 'f')
		return str(value)

	if result_columns is None:
		result_columns = list(alias_order)
		for extra_alias in detail_aliases.values():
			if extra_alias not in result_columns:
				result_columns.append(extra_alias)

	for raw in result:
		full_row = dict(zip(result_columns, raw))
		row_dict = {alias: full_row.get(alias) for alias in alias_order}
		ordered_values = []
		# Inline SVGs for icons (avoid external static dependencies)
		check_svg = '<svg xmlns="http://www.w3.org/2000/svg" width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="#10b981" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><path d="M20 6L9 17l-5-5"/></svg>'
		flag_svg = '<svg xmlns="http://www.w3.org/2000/svg" width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="#ef4444" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><path d="M4 22V6"/><path d="M4 6c4 0 6-2 10-2s6 2 6 2-2 4-6 4-6-2-10-2"/></svg>'
		for alias in alias_order:
			# Special-case: show icons for Not Ready / Past Dates based on mr_day_variance
			if alias == 'not_ready_past_dates':
				mr_val = row_dict.get('mr_day_variance')
				# Treat any non-empty value as presence of MR Day Variance
				if mr_val is not None and str(mr_val).strip() not in ('', 'None'):
					ordered_values.append(mark_safe(flag_svg))
				else:
					ordered_values.append(mark_safe(check_svg))
			else:
				ordered_values.append(_format_occupancy_value(alias, row_dict.get(alias)))
		detail_url = ''
		detail_values = {key: full_row.get(alias) for key, alias in detail_aliases.items()}
		unit_token_candidate = (
			detail_values.get('site_unit_id')
			or detail_values.get('onesite_id')
			or row_dict.get('unit_identifier')
			or row_dict.get('unit')
		)
		if unit_token_candidate:
			try:
				detail_path = reverse('total_unit_detail', kwargs={'unit_token': unit_token_candidate})
			except Exception:
				detail_path = ''
			if detail_path:
				query_pairs = []
				property_name_value = row_dict.get('property_name')
				if property_name_value:
					query_pairs.append(('property', property_name_value))
				return_param = request.get_full_path() if hasattr(request, 'get_full_path') else ''
				if return_param:
					query_pairs.append(('return_url', return_param))
				fallback_map = {
					'fallback_site_id': detail_values.get('site_unit_id'),
					'fallback_onesite_id': detail_values.get('onesite_id'),
					'fallback_unit': row_dict.get('unit') or row_dict.get('unit_identifier') or detail_values.get('onesite_id'),
					'fallback_floor_plan': row_dict.get('floor_plan'),
					'fallback_beds_baths': row_dict.get('beds_baths'),
					'fallback_unit_status': row_dict.get('status') or row_dict.get('leased_not_leased'),
					'fallback_availability_date': row_dict.get('date_unit_available') or row_dict.get('move_in_date'),
					'fallback_amenity_value': row_dict.get('amenity_value'),
					'fallback_market_rent': row_dict.get('market_rent'),
					'fallback_lease_rent': row_dict.get('lease_rent'),
					'fallback_lease_term': row_dict.get('lease_term'),
					'fallback_move_out_reason': row_dict.get('move_out_reason'),
				}
				for key, raw_value in fallback_map.items():
					serialized = _serialize_detail_param(raw_value)
					if serialized:
						query_pairs.append((key, serialized))
				if query_pairs:
					detail_url = f"{detail_path}?{urlencode(query_pairs, doseq=True)}"
				else:
					detail_url = detail_path
		rows.append({'values': ordered_values, 'detail_url': detail_url})

	start_index = offset + 1 if filtered_count and rows else 0
	end_index = offset + len(rows)
	if filtered_count and end_index > filtered_count:
		end_index = filtered_count

	base_query_pairs = []
	if hasattr(request.GET, 'lists'):
		for key, values in request.GET.lists():
			if key == 'page':
				continue
			for val in values:
				if val:
					base_query_pairs.append((key, val))
	
	base_drill_url = reverse('occupancy_drillthrough')

	def _build_page_url(target_page):
		pairs = list(base_query_pairs)
		if target_page > 1:
			pairs.append(('page', target_page))
		query = urlencode(pairs, doseq=True)
		return f"{base_drill_url}?{query}" if query else base_drill_url

	pagination = {
		'page': page,
		'page_size': page_size,
		'total_pages': total_pages,
		'has_prev': page > 1,
		'has_next': bool(filtered_count and page < total_pages),
		'prev_url': _build_page_url(page - 1) if page > 1 else '',
		'next_url': _build_page_url(page + 1) if filtered_count and page < total_pages else '',
		'start_index': start_index,
		'end_index': end_index,
		'total_results': filtered_count,
		'total_count': filtered_count,
	}

	export_pairs = [(k, v) for (k, v) in base_query_pairs if k != 'return_url']
	export_base = reverse('occupancy_drillthrough_export')
	export_query = urlencode(export_pairs, doseq=True)
	export_url = f"{export_base}?{export_query}" if export_query else export_base

	rls_active = query_info.get('rls_active', False)
	allowed_numbers_info = query_info.get('allowed_numbers', [])
	allowed_names_info = query_info.get('allowed_names', [])
	no_access = rls_active and not (allowed_numbers_info or allowed_names_info)

	# Fetch distinct property list for the properties modal
	property_list = []
	total_properties = 0
	try:
		prop_name_col = _find_column_by_keywords(columns, ['property', 'name'])
		if prop_name_col:
			pn_ident = _quote_ident(prop_name_col)
			plist_sql = (
				f"SELECT DISTINCT {pn_ident} FROM {OCCUPANCY_DRILL_VIEW}"
				f" WHERE {pn_ident} IS NOT NULL AND TRIM({pn_ident}::text) <> ''"
			)
			if filter_clauses:
				plist_sql += ' AND ' + ' AND '.join(filter_clauses)
			plist_sql += f" ORDER BY {pn_ident}"
			with connection.cursor() as cur:
				cur.execute(plist_sql, filter_params)
				property_list = [r[0] for r in cur.fetchall()]
			total_properties = len(property_list)
	except Exception:
		property_list = []
		total_properties = 0

	# ── Year-over-Year comparison for metric cards ──────────────────────
	yoy = {}
	try:
		af = active_filters or {}
		trend_orm = {}
		if af.get('investor'):
			val = af['investor']
			if isinstance(val, list):
				trend_orm['investor__in'] = val
			else:
				trend_orm['investor'] = val
		if af.get('regional_manager'):
			val = af['regional_manager']
			if isinstance(val, list):
				trend_orm['regional_area_manager__in'] = val
			else:
				trend_orm['regional_area_manager'] = val
		if af.get('regional_vp'):
			val = af['regional_vp']
			if isinstance(val, list):
				trend_orm['senior_regional__in'] = val
			else:
				trend_orm['senior_regional'] = val
		if af.get('community'):
			community_list = af['community']
			if isinstance(community_list, str):
				community_list = [community_list]
			prop_nums = []
			prop_names = []
			for community_raw in community_list:
				m = re.match(r'^(\d+)-', str(community_raw))
				if m:
					prop_nums.append(int(m.group(1)))
				else:
					prop_names.append(re.sub(r'^\d+-', '', str(community_raw)).strip())
			if prop_nums:
				key = 'property_number' if len(prop_nums) == 1 else 'property_number__in'
				trend_orm[key] = prop_nums[0] if len(prop_nums) == 1 else prop_nums
			elif prop_names:
				key = 'property_name' if len(prop_names) == 1 else 'property_name__in'
				trend_orm[key] = prop_names[0] if len(prop_names) == 1 else prop_names

		today = date.today()
		latest_sd = (
			OlympusLeaseTrendAnalysis.objects
			.filter(**trend_orm)
			.aggregate(latest=Max('snapshotdate'))
		)['latest'] or today
		ref_year, ref_month = latest_sd.year, latest_sd.month
		py_year, py_month = ref_year - 1, ref_month

		def _run_occ_agg(filters, year, month):
			latest_in_month = (
				OlympusLeaseTrendAnalysis.objects
				.filter(**filters, snapshotdate__year=year, snapshotdate__month=month)
				.aggregate(latest=Max('snapshotdate'))
			)['latest']
			if not latest_in_month:
				return None
			qs = OlympusLeaseTrendAnalysis.objects.filter(**filters, snapshotdate=latest_in_month)
			agg = qs.aggregate(
				total_units=Sum('total_units'),
				occupied_units=Sum('occupied_units'),
				vacant_units=Sum('vacant_units_without_down_admin'),
				make_ready=Sum('make_ready'),
			)
			return agg

		py_agg = _run_occ_agg(trend_orm, py_year, py_month)
		if py_agg and py_agg.get('total_units'):
			py_tot = py_agg['total_units'] or 0
			py_occ = py_agg['occupied_units'] or 0
			py_vacant = py_agg.get('vacant_units')
			# Prior year units available = vacant units (or total - occupied as fallback)
			py_available = py_vacant if py_vacant is not None else (py_tot - py_occ)
			curr_available = summary.get('units_available') or 0

			def _yoy_val(current, prior, fmt='num'):
				try:
					c, p = float(current), float(prior)
					if p == 0:
						return None
					pct = round((c - p) / abs(p) * 100, 1)
					if fmt == 'dec':
						c_str = f"{c:.1f}"; p_str = f"{p:.1f}"
					else:
						c_str = f"{c:,.0f}"; p_str = f"{p:,.0f}"
					return {'pct': abs(pct), 'up': pct >= 0, 'curr': c_str, 'prior': p_str}
				except Exception:
					return None

			yoy['units_available'] = _yoy_val(curr_available, py_available)

			# Vacant Ready > 30 Days YoY — use make_ready from trend table
			py_make_ready = py_agg.get('make_ready')
			if py_make_ready is not None:
				curr_vacant_ready = summary.get('vacant_ready_30_days') or 0
				yoy['vacant_ready_30_days'] = _yoy_val(curr_vacant_ready, py_make_ready)

			# Avg Vacant Days — use average_turn_time from KPI monthly table as proxy
			try:
				# Build matching KPI ORM filters
				kpi_orm = {}
				if af.get('investor'):
					val = af['investor']
					if isinstance(val, list):
						kpi_orm['investor__in'] = val
					else:
						kpi_orm['investor'] = val
				if af.get('community'):
					community_list_kpi = af['community']
					if isinstance(community_list_kpi, str):
						community_list_kpi = [community_list_kpi]
					kpi_nums = []
					for cv in community_list_kpi:
						m_kpi = re.match(r'^(\d+)-', str(cv))
						if m_kpi:
							kpi_nums.append(int(m_kpi.group(1)))
					if kpi_nums:
						k = 'property_number' if len(kpi_nums) == 1 else 'property_number__in'
						kpi_orm[k] = kpi_nums[0] if len(kpi_nums) == 1 else kpi_nums
				py_turn = (
					OlympusLeaseKpisTrendMonthly.objects
					.filter(**kpi_orm, enddateofmonth__year=py_year, enddateofmonth__month=py_month)
					.aggregate(avg_turn=Avg('average_turn_time'))
				)['avg_turn']
				if py_turn is not None:
					curr_vacant_days = summary.get('avg_vacant_days')
					if curr_vacant_days is not None:
						py_turn_rounded = round(float(py_turn))
						yoy['avg_vacant_days'] = _yoy_val(curr_vacant_days, py_turn_rounded, 'dec')
			except Exception:
				pass

			yoy['py_label'] = date(py_year, py_month, 1).strftime('%b %Y')
	except Exception as exc:
		print('Occupancy YoY calculation failed:', exc)
		yoy = {}
	summary['yoy'] = yoy

	# Per-property snapshot for house icon modal
	property_snapshot_json = _fetch_occupancy_property_snapshot(filter_clauses, filter_params, columns)

	return {
			'table_columns': display_columns,
			'table_rows': rows,
			'metrics': summary,
			'filter_options': filter_options,
			'filters': active_filters,
			'limit_reached': bool(pagination['has_next'] or (pagination['start_index'] > 1)),
			'row_count': len(rows),
			'pagination': pagination,
			'export_url': export_url,
			'rls_active': rls_active,
			'allowed_property_numbers': allowed_numbers_info,
			'allowed_property_names': allowed_names_info,
			'no_property_access': no_access,
			'property_list': property_list,
			'total_properties': total_properties,
			'property_snapshot_json': property_snapshot_json,
	}


def _fetch_occupancy_chart_data(filter_clauses, filter_params, columns):
	"""Generate chart data for occupancy drill-through visualizations.
	
	Uses snake_case 'unit_condition' column which contains:
	- Leased
	- Non Revenue
	- On Notice
	- Vacant
	"""
	import json
	
	chart_data = {
		'availability': {'labels': [], 'values': []},
		'vacant_status': {'labels': [], 'values': []}
	}
	
	# Use exact column name to get snake_case 'unit_condition' (not title case 'Unit Condition')
	condition_col = _find_exact_column(columns, 'unit_condition')
	
	if not condition_col:
		# Fallback: try finding by keywords
		condition_col = _find_column_by_keywords(columns, ['unit', 'condition'])
	
	if not condition_col:
		return json.dumps(chart_data)
	
	condition_ident = _quote_ident(condition_col)
	where_sql = ' WHERE ' + ' AND '.join(filter_clauses) if filter_clauses else ''
	
	# Availability by Unit Status - Use actual distinct unit_condition values
	# This will show all real categories from the database
	availability_sql = f"""
		SELECT 
			{condition_ident}::text as condition,
			COUNT(*) as cnt
		FROM {OCCUPANCY_DRILL_VIEW}
		{where_sql}
		GROUP BY {condition_ident}::text
		ORDER BY cnt DESC
	"""
	
	try:
		with connection.cursor() as cur:
			if filter_params:
				cur.execute(availability_sql, filter_params)
			else:
				cur.execute(availability_sql)
			for row in cur.fetchall():
				condition, count = row
				if condition and condition.strip():
					chart_data['availability']['labels'].append(condition.strip())
					chart_data['availability']['values'].append(count)
	except Exception as exc:
		print(f'Availability chart data query failed: {exc}')
	
	# Vacant Unit Make Ready Status Chart
	# Uses type_not_ready_past_dates column which contains:
	# - Various type values (NTV Not Leased, Vacant Leased Ready, etc.)
	# - "Not Ready / Past Date" (when not_ready_past_dates = 1)
	# Only show specific categories matching Power BI dashboard:
	# 1. Vacant Not Leased Ready
	# 2. Not Ready / Past Date
	# 3. Vacant Leased Ready
	# 4. Vacant Not Leased Not Ready
	# 5. Vacant Leased Not Ready
	
	type_col = _find_exact_column(columns, 'type_not_ready_past_dates')
	
	if type_col:
		type_ident = _quote_ident(type_col)
		
		# Specific categories to display (matching Power BI)
		target_categories = [
			'Vacant Not Leased Ready',
			'Not Ready / Past Date',
			'Vacant Leased Ready',
			'Vacant Not Leased Not Ready',
			'Vacant Leased Not Ready'
		]
		
		# Get chart data grouped by type_not_ready_past_dates, filtered to specific categories
		make_ready_sql = f"""
			SELECT
				{type_ident}::text as category,
				COUNT(*) as cnt
			FROM {OCCUPANCY_DRILL_VIEW}
			{where_sql}
			GROUP BY {type_ident}::text
			HAVING {type_ident}::text = ANY(%s)
			ORDER BY cnt DESC
		"""

		try:
			with connection.cursor() as cur:
				# Add target categories to params
				params = list(filter_params) if filter_params else []
				params.append(list(target_categories))
				
				cur.execute(make_ready_sql, params)
				for row in cur.fetchall():
					category, count = row
					if category and category.strip():
						chart_data['vacant_status']['labels'].append(category.strip())
						chart_data['vacant_status']['values'].append(count)
		except Exception as exc:
			print(f'Make ready status chart data query failed: {exc}')
	
	return json.dumps(chart_data)


@login_required
def occupancy_drillthrough(request):
	"""Main occupancy drill-through view."""
	context = _build_occupancy_drill_context(request)
	context = _apply_sso_context(context, request)
	context['filter_fields'] = [{'key': field['key'], 'label': field['label'], 'multi': field.get('multi', False)} for field in OCCUPANCY_FILTER_FIELDS]
	context['page_title'] = 'Occupancy Drill-Through'
	context['drillthrough_page_title'] = 'Occupancy Drill-Through'
	context['row_limit'] = OCCUPANCY_DRILL_PAGE_SIZE
	context.setdefault('error', '')
	context.setdefault('export_url', '')
	
	dashboard_return_url = request.GET.get('return_url') or reverse('dashboard')
	context['dashboard_return_url'] = dashboard_return_url
	
	reset_base = reverse('occupancy_drillthrough')
	if request.GET.get('return_url'):
		context['drill_reset_url'] = f"{reset_base}?{urlencode({'return_url': request.GET.get('return_url')})}"
	else:
		context['drill_reset_url'] = reset_base
	
	filters = context.get('filters') or {}
	filter_options = context.get('filter_options') or {}
	filter_blocks = []

	for field in context['filter_fields']:
		key = field['key']
		is_multi = field.get('multi', False)
		filter_blocks.append({
			'key': key,
			'label': field['label'],
			'options': filter_options.get(key, []),
			'selected': filters.get(key, [] if is_multi else ''),
			'multi': is_multi,
		})
	context['filter_blocks'] = filter_blocks
	
	# Generate chart data
	query_info = _prepare_occupancy_drill_query(request)
	if not query_info.get('error'):
		columns = query_info['columns']
		filter_clauses = query_info['filter_clauses']
		filter_params = query_info['filter_params']
		context['chart_data'] = _fetch_occupancy_chart_data(filter_clauses, filter_params, columns)
	else:
		context['chart_data'] = '{"availability": {"labels": [], "values": []}, "vacant_status": {"labels": [], "values": []}}'
	
	return render(request, 'dashboard/occupancy_drillthrough.html', context)


@login_required
def move_out_reasons_drillthrough(request):
	"""Move-Out Reasons drill-through page.

	Queries the materialized view `web_ai.move_out_reasons_drill_through` and
	returns context in the standardized drill-through format (table_columns,
	table_rows, pagination, filters, filter_blocks, export_url).
    
	Defaults to showing the latest month of move-out data if no dates are specified.
	"""
	from django.db import connection
	from datetime import datetime
	from decimal import Decimal

	_apply_sso_context({}, request)

	allowed_property_numbers, allowed_property_names = _get_user_property_access(request)
	if allowed_property_numbers is None and allowed_property_names is None:
		allowed_numbers: List[int] = []
		allowed_names: List[str] = []
		rls_active = False
	else:
		allowed_number_set: Set[int] = set()
		for num in (allowed_property_numbers or []):
			try:
				if num is None:
					continue
				allowed_number_set.add(int(num))
			except (TypeError, ValueError):
				continue
		allowed_numbers = sorted(allowed_number_set)
		allowed_names = sorted({str(name).strip() for name in (allowed_property_names or []) if name and str(name).strip()})
		rls_active = True

	no_property_access = rls_active and not (allowed_numbers or allowed_names)

	rls_condition_parts: List[str] = []
	rls_params: List[str] = []
	if allowed_numbers:
		cleaned_expr = "REPLACE(TRIM(community), ' ', '')"
		number_clause = ' OR '.join([f"{cleaned_expr} ILIKE %s" for _ in allowed_numbers])
		rls_condition_parts.append('(' + number_clause + ')')
		rls_params.extend([f"{num}-%" for num in allowed_numbers])
	if allowed_names:
		placeholders = ','.join(['%s'] * len(allowed_names))
		rls_condition_parts.append(f"TRIM(property_name)::text IN ({placeholders})")
		rls_params.extend(list(allowed_names))

	rls_filter_params = list(rls_params)
	rls_combined_clause = '(' + ' OR '.join(rls_condition_parts) + ')' if rls_condition_parts else ''

	# Get latest available move-out date to default to latest month
	latest_move_out = None
	try:
		with connection.cursor() as cursor:
			cursor.execute('SELECT MAX("Move-Out Date") FROM "web_ai"."move_out_reasons_drill_through" WHERE "Move-Out Date" IS NOT NULL')
			result = cursor.fetchone()
			if result and result[0]:
				latest_move_out = result[0]
	except Exception:
		pass

	# Read filters from request
	community = request.GET.get('community', '')
	regional_vp = request.GET.get('regional_vp', '')
	regional_manager = request.GET.get('regional_manager', '')
	start_date = request.GET.get('start_date', '')
	end_date = request.GET.get('end_date', '')

	# Default to latest month if no dates specified
	if not start_date and not end_date and latest_move_out:
		# Set to first and last day of the latest month
		if isinstance(latest_move_out, str):
			latest_move_out = datetime.strptime(latest_move_out, '%Y-%m-%d').date()
		end_date = latest_move_out.strftime('%Y-%m-%d')
		first_day_of_month = latest_move_out.replace(day=1)
		start_date = first_day_of_month.strftime('%Y-%m-%d')

	filter_clauses = []
	params: List[str] = []
	if community:
		filter_clauses.append('community = %s')
		params.append(community)
	if regional_vp:
		filter_clauses.append('"Regional VP  | Sr. VP" = %s')
		params.append(regional_vp)
	if regional_manager:
		filter_clauses.append('regional_area_manager = %s')
		params.append(regional_manager)
	# Use Move-Out Date as the date filter column
	if start_date:
		filter_clauses.append('"Move-Out Date" >= %s')
		params.append(start_date)
	if end_date:
		filter_clauses.append('"Move-Out Date" <= %s')
		params.append(end_date)

	# Exclude records without a Move-Out Date — this drill-through only shows move-outs
	filter_clauses.append('"Move-Out Date" IS NOT NULL')

	if rls_combined_clause:
		filter_clauses.append(rls_combined_clause)
		params.extend(rls_params)

	where_sql = (' WHERE ' + ' AND '.join(filter_clauses)) if filter_clauses else ''

	with connection.cursor() as cursor:
		# distinct options for filters
		try:
			community_sql = 'SELECT DISTINCT community FROM "web_ai"."move_out_reasons_drill_through" WHERE community IS NOT NULL'
			if rls_combined_clause:
				community_sql += f" AND {rls_combined_clause}"
			community_sql += ' ORDER BY community'
			cursor.execute(community_sql, rls_filter_params if rls_combined_clause else [])
			communities = [row[0] for row in cursor.fetchall()]
		except Exception:
			communities = []
		try:
			vp_sql = 'SELECT DISTINCT "Regional VP  | Sr. VP" FROM "web_ai"."move_out_reasons_drill_through" WHERE "Regional VP  | Sr. VP" IS NOT NULL'
			if rls_combined_clause:
				vp_sql += f" AND {rls_combined_clause}"
			vp_sql += ' ORDER BY "Regional VP  | Sr. VP"'
			cursor.execute(vp_sql, rls_filter_params if rls_combined_clause else [])
			regional_vps = [row[0] for row in cursor.fetchall()]
		except Exception:
			regional_vps = []
		try:
			manager_sql = 'SELECT DISTINCT regional_area_manager FROM "web_ai"."move_out_reasons_drill_through" WHERE regional_area_manager IS NOT NULL'
			if rls_combined_clause:
				manager_sql += f" AND {rls_combined_clause}"
			manager_sql += ' ORDER BY regional_area_manager'
			cursor.execute(manager_sql, rls_filter_params if rls_combined_clause else [])
			regional_managers = [row[0] for row in cursor.fetchall()]
		except Exception:
			regional_managers = []

		# Count for pagination
		try:
			cursor.execute(f'SELECT COUNT(*) FROM "web_ai"."move_out_reasons_drill_through" {where_sql}', params)
			total_records = cursor.fetchone()[0] or 0
		except Exception:
			total_records = 0

		# Calculate metrics for executive summary
		metrics = {
			'total_move_outs': total_records,
			'date_range': f"{start_date} to {end_date}" if start_date and end_date else 'All dates',
			'category_breakdown': [],
			'community_count': 0,
			'avg_per_community': '—',
		}

		# Distinct community count for the filtered period
		try:
			cursor.execute(
				f'SELECT COUNT(DISTINCT community) FROM "web_ai"."move_out_reasons_drill_through" {where_sql}',
				params
			)
			comm_count = cursor.fetchone()[0] or 0
			metrics['community_count'] = comm_count
			if comm_count and total_records:
				metrics['avg_per_community'] = round(total_records / comm_count, 1)
		except Exception:
			pass

		# Get category and reason breakdown for expandable table
		try:
			cursor.execute(f'''
				SELECT
					"Move-Out Category",
					"Move-Out Reason",
					COUNT(*) as cnt
				FROM "web_ai"."move_out_reasons_drill_through"
				{where_sql}
				GROUP BY "Move-Out Category", "Move-Out Reason"
				ORDER BY "Move-Out Category", cnt DESC
			''', params)
			results = cursor.fetchall()

			# Organize by category with nested reasons
			category_dict = {}
			for row in results:
				category = row[0] or 'Unknown'
				reason = row[1] or 'Not specified'
				count = row[2]

				if category not in category_dict:
					category_dict[category] = {
						'name': category,
						'count': 0,
						'reasons': []
					}

				category_dict[category]['count'] += count
				category_dict[category]['reasons'].append({
					'name': reason,
					'count': count
				})

			# Convert to list and sort by total count
			metrics['category_breakdown'] = sorted(
				category_dict.values(),
				key=lambda x: x['count'],
				reverse=True
			)
		except Exception as exc:
			logger.warning('Move-out category breakdown query failed: %s', exc)

		# Top communities by move-out count (for chart)
		metrics['top_communities'] = []
		try:
			cursor.execute(f'''
				SELECT property_name, COUNT(*) as cnt
				FROM "web_ai"."move_out_reasons_drill_through"
				{where_sql}
				GROUP BY property_name
				ORDER BY cnt DESC
				LIMIT 15
			''', params)
			metrics['top_communities'] = [
				{'name': row[0] or 'Unknown', 'count': row[1]}
				for row in cursor.fetchall()
			]
		except Exception as exc:
			logger.warning('Move-out top communities query failed: %s', exc)

		# Per-category community breakdown (for interactive filtering)
		metrics['category_communities'] = {}
		try:
			cursor.execute(f'''
				SELECT "Move-Out Category", property_name, COUNT(*) as cnt
				FROM "web_ai"."move_out_reasons_drill_through"
				{where_sql}
				GROUP BY "Move-Out Category", property_name
				ORDER BY "Move-Out Category", cnt DESC
			''', params)
			from collections import defaultdict
			cat_comm = defaultdict(list)
			for row in cursor.fetchall():
				cat_comm[row[0] or 'Unknown'].append({'name': row[1] or 'Unknown', 'count': row[2]})
			# Keep top 15 per category
			metrics['category_communities'] = {k: v[:15] for k, v in cat_comm.items()}
		except Exception as exc:
			logger.warning('Move-out category communities query failed: %s', exc)

		# State-level move-out counts (for map) — join with property state mapping
		metrics['state_breakdown'] = {}
		metrics['category_state_breakdown'] = {}
		try:
			from collections import defaultdict as _ddict
			cursor.execute(f'''
				SELECT property_name, "Move-Out Category", COUNT(*) as cnt
				FROM "web_ai"."move_out_reasons_drill_through"
				{where_sql}
				GROUP BY property_name, "Move-Out Category"
				ORDER BY property_name, cnt DESC
			''', params)
			_prop_cat_rows = cursor.fetchall()

			# Map property names to states using _PROPERTY_STATE_MAP
			_state_totals = _ddict(int)
			_cat_state = _ddict(lambda: _ddict(int))
			for _pname, _cat, _cnt in _prop_cat_rows:
				_st = _PROPERTY_STATE_MAP.get((_pname or '').strip(), '')
				if not _st:
					# Try partial match
					for _k, _v in _PROPERTY_STATE_MAP.items():
						if _k and _pname and (_k.lower() in (_pname or '').lower() or (_pname or '').lower() in _k.lower()):
							_st = _v
							break
				if _st:
					_state_totals[_st] += _cnt
					_cat_state[_cat or 'Unknown'][_st] += _cnt
			metrics['state_breakdown'] = dict(_state_totals)
			metrics['category_state_breakdown'] = {k: dict(v) for k, v in _cat_state.items()}
		except Exception as exc:
			logger.warning('Move-out state breakdown query failed: %s', exc)

		page_size = 100
		try:
			page = int(request.GET.get('page', 1))
		except Exception:
			page = 1
		if page < 1:
			page = 1
		offset = (page - 1) * page_size
		total_pages = (total_records + page_size - 1) // page_size if total_records else 1

		data_sql = f'''
			SELECT property_name, community, "Regional VP  | Sr. VP", regional_area_manager,
				   "Lease ID", unit, "Beds/Baths", "Lease Rent", "Lease Term",
				   "Move-In Date", "Move-Out Date", "Move-Out Category", "Move-Out Reason", "OneSiteID-Property-Unit"
			FROM "web_ai"."move_out_reasons_drill_through"
			{where_sql}
			ORDER BY "Move-Out Date" DESC
			LIMIT %s OFFSET %s
		'''
		try:
			cursor.execute(data_sql, params + [page_size, offset])
			raw_rows = cursor.fetchall()
		except Exception as exc:
			print('Move-out drill-through data query failed:', exc)
			raw_rows = []

	# Format rows
	table_rows = []
	def _format_money_field(v):
		"""Return formatted money string like "$1,234.56" for various input types."""
		if v is None:
			return '-'
		# numeric types
		try:
			if isinstance(v, Decimal):
				num = float(v)
			elif isinstance(v, (int, float)):
				num = float(v)
			else:
				s = str(v).strip()
				# remove common currency formatting
				s = s.replace('$', '').replace(',', '').replace('\u00A0', '')
				# handle parentheses for negative values
				if s.startswith('(') and s.endswith(')'):
					s = '-' + s[1:-1]
				# strip any spaces
				s = s.strip()
				num = float(s)
		except Exception:
			return str(v)
		return f"${num:,.2f}"

	for r in raw_rows:
		# r: property_name, community, Regional VP, regional_area_manager, Lease ID, unit,
		#    Beds/Baths, Lease Rent, Lease Term, Move-In Date, Move-Out Date, Move-Out Category, Move-Out Reason, OneSiteID
		formatted = [
			r[0] or '-',
			r[1] or '-',
			r[2] or '-',
			r[3] or '-',
			r[4] or '-',
			r[5] or '-',
			r[6] or '-',
			_format_money_field(r[7]),
			(str(r[8]) if r[8] is not None else '-'),
			(r[9].strftime('%Y-%m-%d') if hasattr(r[9], 'strftime') else (str(r[9]) if r[9] else '-')),
			(r[10].strftime('%Y-%m-%d') if hasattr(r[10], 'strftime') else (str(r[10]) if r[10] else '-')),
			r[11] or '-',
			r[12] or '-',
			r[13] or '-',
		]
		table_rows.append(formatted)

	table_columns = [
		{'label': 'Property Name'},
		{'label': 'Community'},
		{'label': 'Regional VP'},
		{'label': 'Regional Manager'},
		{'label': 'Lease ID'},
		{'label': 'Unit'},
		{'label': 'Beds/Baths'},
		{'label': 'Lease Rent'},
		{'label': 'Lease Term'},
		{'label': 'Move-In Date'},
		{'label': 'Move-Out Date'},
		{'label': 'Move-Out Category'},
		{'label': 'Move-Out Reason'},
		{'label': 'OneSiteID'},
	]

	# build pagination urls
	base_query_pairs = []
	for key in ['community','regional_vp','regional_manager','start_date','end_date','return_url']:
		v = request.GET.get(key)
		if v:
			base_query_pairs.append((key, v))

	from django.urls import reverse
	from urllib.parse import urlencode
	base_drill_url = reverse('move_out_reasons_drillthrough')
	def _build_page_url(tp):
		pairs = list(base_query_pairs)
		if tp > 1:
			pairs.append(('page', tp))
		q = urlencode(pairs, doseq=True)
		return f"{base_drill_url}?{q}" if q else base_drill_url

	start_index = offset + 1 if total_records and table_rows else 0
	end_index = offset + len(table_rows)
	if total_records and end_index > total_records:
		end_index = total_records

	pagination = {
		'page': page,
		'page_size': page_size,
		'total_pages': total_pages,
		'has_prev': page > 1,
		'has_next': bool(total_records and page < total_pages),
		'prev_url': _build_page_url(page - 1) if page > 1 else '',
		'next_url': _build_page_url(page + 1) if total_records and page < total_pages else '',
		'start_index': start_index,
		'end_index': end_index,
		'total_count': total_records,
	}

	export_pairs = [(k, v) for (k, v) in base_query_pairs if k != 'return_url']
	# Include current page in export URL so export can match the displayed table page
	try:
		current_page = int(request.GET.get('page', 1))
		if current_page > 1:
			export_pairs.append(('page', current_page))
	except Exception:
		pass
	export_base = reverse('move_out_reasons_drillthrough_export') if 'move_out_reasons_drillthrough_export' in globals() else base_drill_url
	export_query = urlencode(export_pairs, doseq=True)
	export_url = f"{export_base}?{export_query}" if export_query else export_base

	context = {
		'page_title': 'Move-Out Reasons Drill-Through',
		'drillthrough_page_title': 'Move-Out Reasons Drill-Through',
		'table_columns': table_columns,
		'table_rows': table_rows,
		'pagination': pagination,
		'metrics': metrics,
		'filters': {
			'community': community,
			'regional_vp': regional_vp,
			'regional_manager': regional_manager,
			'start_date': start_date,
			'end_date': end_date,
		},
		'filter_blocks': [
			{'key': 'community', 'label': 'Community', 'options': communities, 'selected': community},
			{'key': 'regional_manager', 'label': 'Regional Manager', 'options': regional_managers, 'selected': regional_manager},
			{'key': 'regional_vp', 'label': 'Regional VP | Sr. VP', 'options': regional_vps, 'selected': regional_vp},
		],
		'filter_options': {'community': communities, 'regional_vp': regional_vps, 'regional_manager': regional_managers},
		'export_url': export_url,
		'dashboard_return_url': request.GET.get('return_url') or reverse('dashboard'),
		'drill_reset_url': base_drill_url,
		'rls_active': rls_active,
		'allowed_property_numbers': allowed_numbers,
		'allowed_property_names': allowed_names,
		'no_property_access': no_property_access,
		'state_breakdown_json': json.dumps(metrics.get('state_breakdown', {})),
		'category_state_breakdown_json': json.dumps(metrics.get('category_state_breakdown', {})),
	}

	context = _apply_sso_context(context, request)
	return render(request, 'dashboard/move_out_reasons_drillthrough.html', context)


@login_required
def occupancy_drillthrough_export(request):
	"""CSV export for occupancy drill-through."""
	query_info = _prepare_occupancy_drill_query(request)
	if query_info.get('error'):
		message = query_info['error_context'].get('error') if query_info.get('error_context') else 'The dataset is unavailable.'
		return HttpResponse(message or 'The dataset is unavailable.', status=400)

	alias_order = query_info['alias_order']
	select_parts = query_info['select_parts']
	if not alias_order or not select_parts:
		return HttpResponse('No columns are available for export.', status=400)

	filter_clauses = query_info['filter_clauses']
	filter_params = query_info['filter_params']
	display_columns = query_info['display_columns']

	from django.utils import timezone
	# Build SQL and fetch all filtered rows (no pagination)
	# NOTE: the UI summary intentionally counts total units excluding the
	# base "unit_condition IS NOT NULL" clause so the header shows the
	# full dataset size. To make the CSV match the header (and the
	# dashboard expectation), reconstruct the WHERE clause for export by
	# skipping the base unit_condition filter if present.
	export_clauses = []
	export_params = []
	param_idx = 0
	for clause in filter_clauses:
		# Skip the base unit_condition filter which was added by
		# _prepare_occupancy_drill_query to restrict rows for the table view.
		if 'unit_condition' in clause.replace('"', '').lower():
			# consume param placeholders for this clause
			param_count = clause.count('%s')
			param_idx += param_count
			continue
		# keep this clause and its params
		export_clauses.append(clause)
		param_count = clause.count('%s')
		if param_count:
			export_params.extend(filter_params[param_idx:param_idx + param_count])
		param_idx += param_count

	where_sql = ' WHERE ' + ' AND '.join(export_clauses) if export_clauses else ''
	order_alias = 'property_name' if 'property_name' in alias_order else (alias_order[0] if alias_order else None)
	data_sql = f"SELECT {', '.join(select_parts)} FROM {OCCUPANCY_DRILL_VIEW}{where_sql}"
	if order_alias:
		data_sql += f" ORDER BY {order_alias} NULLS LAST"

	rows = []
	try:
		with connection.cursor() as cur:
			cur.execute(data_sql, export_params)
			rows = cur.fetchall()
	except Exception as exc:
		print('Occupancy drill-through export failed:', exc)
		return HttpResponse('Failed to export data.', status=500)

	headers = [col['label'] for col in display_columns]
	timestamp = timezone.now().strftime('%Y%m%d_%H%M%S')
	export_format = request.GET.get('format', 'csv').lower()

	def _build_row(raw):
		row_dict = dict(zip(alias_order, raw))
		return [_format_occupancy_value(alias, row_dict.get(alias)) for alias in alias_order]

	# ── Excel export ──
	if export_format == 'xlsx':
		import openpyxl
		from openpyxl.utils import get_column_letter
		from openpyxl.styles import Font
		from io import BytesIO

		wb = openpyxl.Workbook()
		ws = wb.active
		ws.title = 'Occupancy'

		bold_font = Font(bold=True)
		for col_idx, h in enumerate(headers, 1):
			cell = ws.cell(row=1, column=col_idx, value=h)
			cell.font = bold_font

		text_aliases = {'unit', 'unit_identifier', 'beds_baths', 'floor_plan',
						'lease_term', 'best_term', 'unit_condition', 'type',
						'onesite_id', 'floor_level'}
		text_col_indices = set()
		for i, alias in enumerate(alias_order):
			if alias in text_aliases:
				text_col_indices.add(i + 1)

		for row_idx, raw in enumerate(rows, 2):
			vals = _build_row(raw)
			for col_idx, val in enumerate(vals, 1):
				cell = ws.cell(row=row_idx, column=col_idx)
				if col_idx in text_col_indices:
					cell.number_format = '@'
					cell.value = str(val) if val not in ('', None) else ''
				else:
					cell.value = val

		for col_idx in range(1, len(headers) + 1):
			col_letter = get_column_letter(col_idx)
			max_len = len(headers[col_idx - 1])
			for row_idx in range(2, min(len(rows) + 2, 52)):
				cell_val = ws.cell(row=row_idx, column=col_idx).value
				if cell_val is not None:
					max_len = max(max_len, len(str(cell_val)))
			ws.column_dimensions[col_letter].width = min(max_len + 3, 40)

		ws.freeze_panes = 'A2'

		buf = BytesIO()
		wb.save(buf)
		buf.seek(0)
		response = HttpResponse(
			buf.getvalue(),
			content_type='application/vnd.openxmlformats-officedocument.spreadsheetml.sheet',
		)
		response['Content-Disposition'] = f'attachment; filename="occupancy_drillthrough_{timestamp}.xlsx"'
		return response

	# ── CSV export (default) ──
	filename = f"occupancy_drillthrough_{timestamp}.csv"
	response = HttpResponse(content_type='text/csv')
	response['Content-Disposition'] = f'attachment; filename="{filename}"'

	writer = csv.writer(response)
	writer.writerow(headers)
	for raw in rows:
		writer.writerow(_build_row(raw))

	return response


@login_required
def move_out_reasons_drillthrough_export(request):
	"""CSV export for Move-Out Reasons drill-through."""
	from django.db import connection
	import csv
	from django.utils import timezone

	_apply_sso_context({}, request)
	allowed_property_numbers, allowed_property_names = _get_user_property_access(request)
	if allowed_property_numbers is None and allowed_property_names is None:
		allowed_numbers = []
		allowed_names = []
		rls_active = False
	else:
		allowed_numbers_set = set()
		for num in (allowed_property_numbers or []):
			try:
				if num is None:
					continue
				allowed_numbers_set.add(int(num))
			except (TypeError, ValueError):
				continue
		allowed_numbers = sorted(allowed_numbers_set)
		allowed_names = sorted({str(name).strip() for name in (allowed_property_names or []) if name and str(name).strip()})
		rls_active = True

	rls_condition_parts = []
	rls_params = []
	if allowed_numbers:
		cleaned_expr = "REPLACE(TRIM(community), ' ', '')"
		number_conditions = ' OR '.join([f"{cleaned_expr} ILIKE %s" for _ in allowed_numbers])
		rls_condition_parts.append('(' + number_conditions + ')')
		rls_params.extend([f"{num}-%" for num in allowed_numbers])
	if allowed_names:
		placeholders = ','.join(['%s'] * len(allowed_names))
		rls_condition_parts.append(f"TRIM(property_name)::text IN ({placeholders})")
		rls_params.extend(allowed_names)
	rls_combined_clause = '(' + ' OR '.join(rls_condition_parts) + ')' if rls_condition_parts else ''

	_apply_sso_context({}, request)
	allowed_property_numbers, allowed_property_names = _get_user_property_access(request)
	if allowed_property_numbers is None and allowed_property_names is None:
		allowed_numbers = []
		allowed_names = []
		rls_active = False
	else:
		allowed_numbers_set = set()
		for num in (allowed_property_numbers or []):
			try:
				if num is None:
					continue
				allowed_numbers_set.add(int(num))
			except (TypeError, ValueError):
				continue
		allowed_numbers = sorted(allowed_numbers_set)
		allowed_names = sorted({str(name).strip() for name in (allowed_property_names or []) if name and str(name).strip()})
		rls_active = True

	rls_condition_parts = []
	rls_params = []
	if allowed_numbers:
		cleaned_expr = "REPLACE(TRIM(community), ' ', '')"
		number_conditions = ' OR '.join([f"{cleaned_expr} ILIKE %s" for _ in allowed_numbers])
		rls_condition_parts.append('(' + number_conditions + ')')
		rls_params.extend([f"{num}-%" for num in allowed_numbers])
	if allowed_names:
		placeholders = ','.join(['%s'] * len(allowed_names))
		rls_condition_parts.append(f"TRIM(property_name)::text IN ({placeholders})")
		rls_params.extend(allowed_names)

	# Read filters from request (same as the drill view)
	community = request.GET.get('community', '')
	regional_vp = request.GET.get('regional_vp', '')
	regional_manager = request.GET.get('regional_manager', '')
	start_date = request.GET.get('start_date', '')
	end_date = request.GET.get('end_date', '')

	filter_clauses = []
	params = []
	if community:
		filter_clauses.append('community = %s')
		params.append(community)
	if regional_vp:
		filter_clauses.append('"Regional VP  | Sr. VP" = %s')
		params.append(regional_vp)
	if regional_manager:
		filter_clauses.append('regional_area_manager = %s')
		params.append(regional_manager)
	if start_date:
		filter_clauses.append('"Move-Out Date" >= %s')
		params.append(start_date)
	if end_date:
		filter_clauses.append('"Move-Out Date" <= %s')
		params.append(end_date)

	# Exclude records without a Move-Out Date — this drill-through only shows move-outs
	filter_clauses.append('"Move-Out Date" IS NOT NULL')

	where_sql = (' WHERE ' + ' AND '.join(filter_clauses)) if filter_clauses else ''

	data_sql = f'''
		SELECT property_name, community, "Regional VP  | Sr. VP", regional_area_manager,
			   "Lease ID", unit, "Beds/Baths", "Lease Rent", "Lease Term",
			   "Move-In Date", "Move-Out Date", "Move-Out Category", "Move-Out Reason", "OneSiteID-Property-Unit"
		FROM "web_ai"."move_out_reasons_drill_through"
		{where_sql}
		ORDER BY "Move-Out Date" DESC
	'''

	rows = []
	try:
		with connection.cursor() as cur:
			cur.execute(data_sql, params)
			rows = cur.fetchall()
	except Exception as exc:
		print('Move-out drill-through export failed:', exc)
		return HttpResponse('Failed to export data.', status=500)

	# Header labels (match table_columns in the drill view)
	header = [
		'Property Name', 'Community', 'Regional VP', 'Regional Manager', 'Lease ID', 'Unit',
		'Beds/Baths', 'Lease Rent', 'Lease Term', 'Move-In Date', 'Move-Out Date',
		'Move-Out Category', 'Move-Out Reason', 'OneSiteID',
	]

	# reuse formatting logic from the drill view
	from decimal import Decimal

	def _format_money_field(v):
		if v is None:
			return ''
		try:
			if isinstance(v, Decimal):
				num = float(v)
			elif isinstance(v, (int, float)):
				num = float(v)
			else:
				s = str(v).strip()
				s = s.replace('$', '').replace(',', '').replace('\u00A0', '')
				if s.startswith('(') and s.endswith(')'):
					s = '-' + s[1:-1]
				s = s.strip()
				num = float(s)
		except Exception:
			return str(v)
		return f"${num:,.2f}"

	timestamp = timezone.now().strftime('%Y%m%d_%H%M%S')
	filename = f"move_out_reasons_drillthrough_{timestamp}.csv"
	response = HttpResponse(content_type='text/csv')
	response['Content-Disposition'] = f'attachment; filename="{filename}"'

	writer = csv.writer(response)
	writer.writerow(header)
	for r in rows:
		row = [
			r[0] or '',
			r[1] or '',
			r[2] or '',
			r[3] or '',
			r[4] or '',
			r[5] or '',
			r[6] or '',
			_format_money_field(r[7]),
			(str(r[8]) if r[8] is not None else ''),
			(r[9].strftime('%Y-%m-%d') if hasattr(r[9], 'strftime') else (str(r[9]) if r[9] else '')),
			(r[10].strftime('%Y-%m-%d') if hasattr(r[10], 'strftime') else (str(r[10]) if r[10] else '')),
			r[11] or '',
			r[12] or '',
			r[13] or '',
		]
		writer.writerow(row)

	return response



# ============================================================================
# EXPOSURE DRILL-THROUGH VIEWS
# ============================================================================

EXPOSURE_DRILL_VIEW = 'web_ai.total_unit_occupancy_drill_through'
EXPOSURE_DRILL_PAGE_SIZE = 500

EXPOSURE_FILTER_FIELDS = [
	{'key': 'community', 'label': 'Community', 'keywords': ['community'], 'multi': True},
	{'key': 'regional_manager', 'label': 'Regional Manager', 'keywords': ['regional', 'manager'], 'multi': True},
	{'key': 'regional_vp', 'label': 'Regional VP | Sr. VP', 'keywords': ['regional', 'vp'], 'multi': True},
	{'key': 'investor', 'label': 'Investor', 'keywords': ['investor'], 'multi': True},
	{'key': 'floor_plan', 'label': 'Floor Plan', 'keywords': ['floor', 'plan'], 'multi': True},
]

EXPOSURE_TABLE_FIELDS = [
	{'key': 'property_name', 'label': 'Property Name', 'keywords': ['property', 'name']},
	{'key': 'unit_condition', 'label': 'Unit Condition', 'exact': 'Unit Condition'},
	{'key': 'unit', 'label': 'Unit', 'keywords': ['unit'], 'exact': 'unit'},
	{'key': 'floor_plan', 'label': 'Floor Plan', 'exact': 'Floor Plan'},
	{'key': 'beds_baths', 'label': 'Beds / Baths', 'exact': 'Beds/Baths'},
	{'key': 'floor_level', 'label': 'Floor Level', 'keywords': ['floor', 'level']},
	{'key': 'amenity_value', 'label': 'Amenity Value', 'exact': 'Amenity Value'},
	{'key': 'move_out', 'label': 'Move Out', 'keywords': ['move', 'out', 'date']},
	{'key': 'date_unit_available', 'label': 'Date Unit Available', 'keywords': ['make', 'ready', 'date']},
	{'key': 'days_until_vacant', 'label': 'Days Until Available', 'keywords': ['days', 'until', 'vacant']},
	{'key': 'turn_time', 'label': 'Turn Time', 'keywords': ['turn', 'time']},
	{'key': 'status', 'label': 'Status', 'keywords': ['type'], 'exact': 'type'},
	{'key': 'not_ready_past_dates', 'label': 'Not Ready/ Past Dates', 'keywords': ['not', 'ready', 'past']},
	{'key': 'mr_day_variance', 'label': 'MR Day Variance', 'keywords': ['mr', 'day', 'variance']},
	{'key': 'leased_not_leased', 'label': 'Leased/Not Leased', 'exact': 'Leased/Not Leased'},
	{'key': 'days_on_market', 'label': 'Days On Market', 'keywords': ['days', 'market']},
	{'key': 'market_rent', 'label': 'Market Rent', 'exact': 'Market Rent'},
	{'key': 'lease_rent', 'label': 'Lease Rent', 'keywords': ['lease', 'rent']},
	{'key': 'lease_term', 'label': 'Lease Term', 'exact': 'Lease Term'},
	{'key': '12_month_price', 'label': '12 Month Price', 'keywords': ['monthly', 'effective', 'rent']},
	{'key': 'best_term', 'label': 'Best Term', 'keywords': ['best', 'price', 'term']},
	{'key': 'best_price', 'label': 'Best Price', 'keywords': ['best', 'price', 'monthly']},
	{'key': 'forecasted_trade_out', 'label': 'Forecasted Trade out', 'keywords': ['forecasted', 'trade']},
	{'key': 'move_out_reason', 'label': 'Move out Reason', 'keywords': ['move', 'out', 'reason']},
]

EXPOSURE_CURRENCY_FIELDS = {'amenity_value', 'market_rent', 'lease_rent', '12_month_price', 'best_price', 'forecasted_trade_out'}
EXPOSURE_DATE_FIELDS = {'move_out', 'date_unit_available'}
EXPOSURE_PERCENTAGE_FIELDS = set()


def _get_exposure_drill_columns():
	"""Get all columns from the exposure drill-through materialized view."""
	columns = []
	try:
		with connection.cursor() as cur:
			cur.execute(
				"""
				SELECT column_name
				FROM information_schema.columns
				WHERE table_schema = %s AND table_name = %s
				ORDER BY ordinal_position
				""",
				['web_ai', 'total_unit_occupancy_drill_through']
			)
			columns = [row[0] for row in cur.fetchall()]
	except Exception as exc:
		print('Exposure drill-through column introspection failed:', exc)

	if columns:
		return columns

	try:
		with connection.cursor() as cur:
			cur.execute(
				"""
				SELECT attname
				FROM pg_attribute
				WHERE attrelid = 'web_ai.total_unit_occupancy_drill_through'::regclass
				  AND attnum > 0
				  AND NOT attisdropped
				ORDER BY attnum
				"""
			)
			columns = [row[0] for row in cur.fetchall()]
	except Exception as exc:
		print('Exposure drill-through pg_attribute introspection failed:', exc)
	return columns


def _format_exposure_value(alias, value):
	"""Format exposure drill-through values for display."""
	if value is None:
		return '--'
	if isinstance(value, (datetime, date)):
		return value.strftime('%b %d, %Y')
	if isinstance(value, Decimal):
		value = float(value)
	if alias in EXPOSURE_CURRENCY_FIELDS:
		try:
			return f"${float(value):,.0f}"
		except Exception:
			s = str(value).strip()
			try:
				s2 = s.replace('$', '').replace(',', '').replace('\u00A0', '').strip()
				if s2.startswith('(') and s2.endswith(')'):
					s2 = '-' + s2[1:-1]
				num = float(s2)
				return f"${num:,.0f}"
			except Exception:
				return s
	if alias in EXPOSURE_PERCENTAGE_FIELDS:
		try:
			return f"{float(value):.2f}%"
		except Exception:
			return f"{value}%"
	if alias in EXPOSURE_DATE_FIELDS:
		try:
			parsed = datetime.strptime(str(value), '%Y-%m-%d').date()
			return parsed.strftime('%b %d, %Y')
		except Exception:
			return str(value)
	if alias == 'lease_term':
		try:
			return str(round(float(value)))
		except Exception:
			pass
		return str(value).strip() or '--'
	if alias == 'days_until_vacant':
		try:
			# Timedelta object from the DB driver
			if hasattr(value, 'days'):
				return str(value.days) if value.days > 0 else '--'
			# String like "32 days, 15:21:03.863859"
			m = re.match(r'^(\d+)\s+day', str(value).strip())
			if m:
				return m.group(1)
		except Exception:
			pass
		return str(value).strip() or '--'
	text = str(value).strip()
	return text or '--'


def _fetch_exposure_filter_options(
	columns,
	property_number_col=None,
	property_name_col=None,
	community_col=None,
	allowed_numbers=None,
	allowed_names=None,
):
	"""Fetch distinct filter options for exposure drill-through filters."""
	options = {}

	allowed_numbers = list(allowed_numbers or [])
	allowed_names = [str(name).strip() for name in (allowed_names or []) if name]
	restrict_clauses = []
	restrict_params = []
	if allowed_numbers and property_number_col:
		number_params = [str(num) for num in allowed_numbers]
		placeholders = ','.join(['%s'] * len(number_params))
		restrict_clauses.append(f"TRIM({_quote_ident(property_number_col)}::text) IN ({placeholders})")
		restrict_params.extend(number_params)
	elif allowed_numbers and community_col:
		number_params = [f"{num}-%" for num in allowed_numbers]
		community_ident = _quote_ident(community_col)
		clause = ' OR '.join([f"TRIM({community_ident}::text) ILIKE %s" for _ in number_params])
		restrict_clauses.append('(' + clause + ')')
		restrict_params.extend(number_params)
	if allowed_names and property_name_col:
		name_params = [str(name) for name in allowed_names]
		placeholders = ','.join(['%s'] * len(name_params))
		restrict_clauses.append(f"TRIM({_quote_ident(property_name_col)}::text) IN ({placeholders})")
		restrict_params.extend(name_params)

	rls_active = bool(allowed_numbers or allowed_names)
	if rls_active and not restrict_clauses:
		restrict_clauses = ['1=0']

	restrict_sql = ''
	if restrict_clauses:
		if restrict_clauses == ['1=0']:
			restrict_sql = ' AND 1=0'
		else:
			restrict_sql = ' AND (' + ' OR '.join(restrict_clauses) + ')'

	# For exposure drill-through, align filter options with rows shown in the table.
	unit_condition_col = _find_exact_column(columns, 'unit_condition')
	if not unit_condition_col:
		unit_condition_col = _find_column_by_keywords(columns, ['unit', 'condition'])

	unit_condition_filter = ''
	if unit_condition_col:
		unit_condition_ident = _quote_ident(unit_condition_col)
		unit_condition_filter = f" AND {unit_condition_ident} IS NOT NULL AND TRIM({unit_condition_ident}::text) <> ''"

	for field in EXPOSURE_FILTER_FIELDS:
		col = _find_column_by_keywords(columns, field['keywords'])
		if not col:
			options[field['key']] = []
			continue
		ident = _quote_ident(col)
		sql = (
			f"SELECT DISTINCT {ident} FROM {EXPOSURE_DRILL_VIEW} "
			f"WHERE {ident} IS NOT NULL AND TRIM({ident}::text) <> ''{unit_condition_filter}{restrict_sql} "
			f"ORDER BY {ident} ASC LIMIT 400"
		)
		try:
			with connection.cursor() as cur:
				params = list(restrict_params)
				cur.execute(sql, params)
				vals = [row[0] for row in cur.fetchall()]
		except Exception as exc:
			print(f"Exposure drill filter options failed for {field['key']}:", exc)
			vals = []
		# Exclude Livcor from investor options (business rule: Livcor properties should not be shown)
		if field['key'] == 'investor':
			vals = [v for v in vals if str(v).upper() not in ['BLACKSTONE/LIVCOR', 'LIVCOR']]
		options[field['key']] = [str(v).strip() for v in vals if v]
	return options


def _fetch_exposure_summary(filter_clauses, filter_params, columns, active_filters=None):
	"""Calculate summary metrics for exposure drill-through.
	
	Metrics:
	- Unit Count: Total units in view
	- Units Not Leased: COUNT(DISTINCT unit) WHERE "Leased/Not Leased" = 'Not Leased'
	- Exposure 8 Weeks: AVG(exposure_8_weeks) as percentage
	- Forecasted Occupancy 8 Weeks: 100% - Exposure 8 Weeks
	- Current Occupancy: (Total Units - Units Not Leased) / Total Units * 100
	"""
	from datetime import datetime
	
	summary = {
		'unit_count': 0,
		'exposure_as_of': None,
		'units_not_leased': 0,
		'exposure_8_weeks': None,
		'forecasted_occupancy_8_weeks': None,
		'current_occupancy': None,
		'exposure_units': None,
	}

	# Find relevant columns
	leased_col = _find_exact_column(columns, 'Leased/Not Leased')
	unit_col = _find_exact_column(columns, 'unit')
	exposure_col = _find_column_by_keywords(columns, ['exposure', '8', 'weeks'])
	date_available_col = _find_column_by_keywords(columns, ['date', 'available', 'unit'])
	
	# Calculate TOTAL unit count (all units in view)
	try:
		count_sql = f"SELECT COUNT(*) FROM {EXPOSURE_DRILL_VIEW}"
		# Exclude rows with null/empty property_name from the total unit count
		if filter_clauses:
			count_sql += ' WHERE ' + ' AND '.join(filter_clauses)
			count_sql += " AND property_name IS NOT NULL AND TRIM(property_name::text) <> ''"
		else:
			count_sql += " WHERE property_name IS NOT NULL AND TRIM(property_name::text) <> ''"
		
		with connection.cursor() as cur:
			cur.execute(count_sql, filter_params)
			total_units = cur.fetchone()[0] or 0
			summary['unit_count'] = total_units
	except Exception as exc:
		print('Exposure total unit count query failed:', exc)
		import traceback
		traceback.print_exc()
		summary['unit_count'] = 0

	# Count distinct properties
	try:
		prop_col = _find_column_by_keywords(columns, ['property', 'name'])
		if prop_col:
			prop_ident = _quote_ident(prop_col)
			prop_sql = f"SELECT COUNT(DISTINCT {prop_ident}) FROM {EXPOSURE_DRILL_VIEW}"
			prop_where = f" WHERE {prop_ident} IS NOT NULL AND TRIM({prop_ident}::text) <> ''"
			if filter_clauses:
				prop_where += ' AND ' + ' AND '.join(filter_clauses)
			prop_sql += prop_where
			with connection.cursor() as cur:
				cur.execute(prop_sql, filter_params)
				summary['total_properties'] = cur.fetchone()[0] or 0
	except Exception:
		summary['total_properties'] = 0

	# Prepare for DAX-style exposure calculation (vacant/NTV within 8 weeks)
	exposure_units = None
	exposure_ratio = None
	unit_type_candidates = [
		_find_exact_column(columns, 'unit_type'),
		_find_exact_column(columns, 'type'),
		_find_exact_column(columns, 'Unit Type'),
		_find_exact_column(columns, 'Vacant Status'),
		_find_column_by_keywords(columns, ['vacant', 'status']),
		_find_column_by_keywords(columns, ['unit', 'type'])
	]
	move_out_candidates = [
		_find_exact_column(columns, 'move_out_date'),
		_find_exact_column(columns, 'move_out'),
		_find_column_by_keywords(columns, ['move', 'out'])
	]
	unit_type_col = next((col for col in unit_type_candidates if col), None)
	move_out_col = next((col for col in move_out_candidates if col), None)
	if total_units and unit_type_col and move_out_col:
		metric_columns = {
			'unit_type': unit_type_col,
			'move_out_date': move_out_col,
		}
		exposure_units, exposure_ratio = _compute_exposure_8_weeks(filter_clauses, filter_params, metric_columns, total_units)
		if exposure_units is not None:
			summary['exposure_units'] = exposure_units
	
	# Build metrics query
	sql_parts = []
	
	# Units Not Leased: COUNT(DISTINCT unit) WHERE "Leased/Not Leased" = 'Not Leased'
	# Prefer counting non-null `Unit Condition` values (Power BI: COUNT(fact_availability_history[Unit Condition])
	# filtered by [Leased/Not Leased] = 'Not Leased'. Fall back to counting distinct `unit` if Unit Condition not present.
	unit_condition_col = _find_exact_column(columns, 'Unit Condition') or _find_column_by_keywords(columns, ['unit', 'condition'])
	if leased_col and unit_condition_col:
		leased_ident = _quote_ident(leased_col)
		uc_ident = _quote_ident(unit_condition_col)
		# Count the Unit Condition values (no DISTINCT) where Leased/Not Leased = 'Not Leased'
		sql_parts.append(
			f"COUNT({uc_ident}) FILTER (WHERE {leased_ident}::text = 'Not Leased') AS units_not_leased"
		)
	elif leased_col and unit_col:
		leased_ident = _quote_ident(leased_col)
		unit_ident = _quote_ident(unit_col)
		# Fallback: previous behavior (count distinct unit identifiers)
		sql_parts.append(
			f"COUNT(DISTINCT {unit_ident}) FILTER (WHERE {leased_ident}::text = 'Not Leased') AS units_not_leased"
		)
	
	# Average Exposure 8 Weeks
	if exposure_col:
		exposure_ident = _quote_ident(exposure_col)
		sql_parts.append(f"AVG({exposure_ident}) AS avg_exposure_8_weeks")
	
	# Get latest snapshot date
	if date_available_col:
		date_ident = _quote_ident(date_available_col)
		sql_parts.append(f"MAX({date_ident}) AS latest_date")

	# Query metrics
	if sql_parts:
		sql = f"SELECT {', '.join(sql_parts)} FROM {EXPOSURE_DRILL_VIEW}"
		if filter_clauses:
			sql += ' WHERE ' + ' AND '.join(filter_clauses)

		try:
			with connection.cursor() as cur:
				cur.execute(sql, filter_params)
				row = cur.fetchone()
				col_names = [desc[0] for desc in cur.description]
				data = dict(zip(col_names, row if row else []))
		except Exception as exc:
			print('Exposure drill summary query failed:', exc)
			data = {}
	else:
		data = {}

	units_not_leased = data.get('units_not_leased') or 0
	avg_exposure_8_weeks = data.get('avg_exposure_8_weeks')
	latest_date = data.get('latest_date')
	
	summary['units_not_leased'] = units_not_leased
	
	# Calculate Exposure 8 Weeks percentage using DAX-style ratio if available
	if exposure_ratio is not None:
		try:
			exposure_pct = max(min(exposure_ratio * 100.0, 100.0), 0.0)
			summary['exposure_8_weeks'] = f"{exposure_pct:.2f}%"
			forecasted_ratio = 1.0 - exposure_ratio
			forecasted_pct = max(min(forecasted_ratio * 100.0, 100.0), 0.0)
			summary['forecasted_occupancy_8_weeks'] = f"{forecasted_pct:.2f}%"
		except Exception:
			summary['exposure_8_weeks'] = 'N/A'
			summary['forecasted_occupancy_8_weeks'] = 'N/A'
	else:
		# Fallback to average column if ratio not available
		if avg_exposure_8_weeks is not None:
			try:
				exposure_pct = float(avg_exposure_8_weeks)
				summary['exposure_8_weeks'] = f"{exposure_pct:.2f}%"
				forecasted_pct = 100.0 - exposure_pct
				summary['forecasted_occupancy_8_weeks'] = f"{forecasted_pct:.2f}%"
			except Exception:
				summary['exposure_8_weeks'] = '--'
				summary['forecasted_occupancy_8_weeks'] = '--'
		else:
			if total_units == 0:
				summary['exposure_8_weeks'] = 'N/A'
				summary['forecasted_occupancy_8_weeks'] = 'N/A'
			else:
				summary['exposure_8_weeks'] = '--'
				summary['forecasted_occupancy_8_weeks'] = '--'
	
	# Calculate Current Occupancy
	# Power BI logic: count non-null Status (type column) rows excluding "NTV Leased" and "NTV Not Leased"
	# These are nonoccupiable units. Occupancy = (total_units - nonoccupiable_units) / total_units * 100
	if total_units > 0:
		try:
			# Find the status/type column
			status_col = unit_type_col  # Already resolved earlier as 'type' column
			if status_col:
				status_ident = _quote_ident(status_col)
				# Count rows where status IS NOT NULL and status NOT IN ('NTV Leased', 'NTV Not Leased')
				nonoccupiable_sql = f"""
					SELECT COUNT(*) 
					FROM {EXPOSURE_DRILL_VIEW}
					WHERE {status_ident} IS NOT NULL
					  AND {status_ident}::text NOT IN ('NTV Leased', 'NTV Not Leased')
				"""
				if filter_clauses:
					nonoccupiable_sql += ' AND ' + ' AND '.join(filter_clauses)
				
				with connection.cursor() as cur:
					cur.execute(nonoccupiable_sql, filter_params)
					nonoccupiable_units = cur.fetchone()[0] or 0
				
				# Calculate occupancy
				current_occupancy_pct = ((total_units - nonoccupiable_units) / total_units) * 100.0
				summary['current_occupancy'] = f"{current_occupancy_pct:.2f}%"
			else:
				# Fallback: use previous logic (total_units - units_not_leased)
				occupied_units = total_units - units_not_leased
				current_occupancy_pct = (occupied_units / total_units) * 100.0
				summary['current_occupancy'] = f"{current_occupancy_pct:.2f}%"
		except Exception as exc:
			print('Current Occupancy calculation failed:', exc)
			summary['current_occupancy'] = '--'
	else:
		summary['current_occupancy'] = '--'
	
	# Format exposure as of date
	if latest_date:
		try:
			if isinstance(latest_date, str):
				date_obj = datetime.strptime(latest_date, '%Y-%m-%d').date()
			else:
				date_obj = latest_date
			summary['exposure_as_of'] = date_obj.strftime('%m/%d/%Y')
		except Exception:
			summary['exposure_as_of'] = str(latest_date)
	else:
		# Default to today's date
		summary['exposure_as_of'] = datetime.now().strftime('%m/%d/%Y')

	# ── Year-over-Year comparison ─────────────────────────────────────────────
	yoy = {}
	try:
		today = date.today()

		# Map active_filters keys → ORM field names for the trend tables
		af        = active_filters or {}
		trend_orm = {}
		kpi_orm   = {}
		if af.get('investor'):
			val = af['investor']
			if isinstance(val, list):
				trend_orm['investor__in'] = val
				kpi_orm['investor__in']   = val
			else:
				trend_orm['investor'] = val
				kpi_orm['investor']   = val
		if af.get('regional_manager'):
			val = af['regional_manager']
			if isinstance(val, list):
				trend_orm['regional_area_manager__in'] = val
				kpi_orm['regional_area_manager__in']   = val
			else:
				trend_orm['regional_area_manager'] = val
				kpi_orm['regional_area_manager']   = val
		if af.get('regional_vp'):
			val = af['regional_vp']
			if isinstance(val, list):
				trend_orm['senior_regional__in'] = val
				kpi_orm['senior_regional__in']   = val
			else:
				trend_orm['senior_regional'] = val
				kpi_orm['senior_regional']   = val
		if af.get('community'):
			# Community values are stored as "119-Olympus Waterford" in the
			# drill-through view. Use the leading property number to filter the
			# trend tables — more precise than matching on property_name.
			# community may now be a list (multi-select) or a single string.
			community_list = af['community']
			if isinstance(community_list, str):
				community_list = [community_list]
			prop_nums  = []
			prop_names = []
			for community_raw in community_list:
				m = re.match(r'^(\d+)-', str(community_raw))
				if m:
					prop_nums.append(int(m.group(1)))
				else:
					prop_names.append(re.sub(r'^\d+-', '', str(community_raw)).strip())
			if prop_nums:
				key = 'property_number' if len(prop_nums) == 1 else 'property_number__in'
				val = prop_nums[0] if len(prop_nums) == 1 else prop_nums
				trend_orm[key] = val
				kpi_orm[key]   = val
			elif prop_names:
				key = 'property_name' if len(prop_names) == 1 else 'property_name__in'
				val = prop_names[0] if len(prop_names) == 1 else prop_names
				trend_orm[key] = val
				kpi_orm[key]   = val

		# Reference period: most-recent snapshot in the trend table (filtered).
		# If the community filter yields no rows, fall back to broader filters.
		latest_sd = (
			OlympusLeaseTrendAnalysis.objects
			.filter(**trend_orm)
			.aggregate(latest=Max('snapshotdate'))
		)['latest']
		if not latest_sd and af.get('community'):
			_prop_keys = {'property_number', 'property_name', 'property_number__in', 'property_name__in'}
			trend_orm_fb = {k: v for k, v in trend_orm.items() if k not in _prop_keys}
			kpi_orm_fb   = {k: v for k, v in kpi_orm.items()   if k not in _prop_keys}
			latest_sd = (
				OlympusLeaseTrendAnalysis.objects
				.filter(**trend_orm_fb)
				.aggregate(latest=Max('snapshotdate'))
			)['latest']
			if latest_sd:
				trend_orm = trend_orm_fb
				kpi_orm   = kpi_orm_fb
		if not latest_sd:
			latest_sd = today
		ref_month, ref_year = latest_sd.month, latest_sd.year
		py_year,   py_month = ref_year - 1, ref_month

		def _run_trend_agg(filters, year, month):
			# Pin to the latest snapshot date within the year-month so we match
			# the end-of-month point-in-time value, not an average of daily rows.
			latest_in_month = (
				OlympusLeaseTrendAnalysis.objects
				.filter(**filters, snapshotdate__year=year, snapshotdate__month=month)
				.aggregate(latest=Max('snapshotdate'))
			)['latest']
			if not latest_in_month:
				return {'total_units': None, 'occupied_units': None, 'occ_pct': None}
			qs = OlympusLeaseTrendAnalysis.objects.filter(**filters, snapshotdate=latest_in_month)
			unit_agg = qs.aggregate(
				total_units=Sum('total_units'),
				occupied_units=Sum('occupied_units'),
			)
			# Portfolio occupancy: exclude properties where occupied_units > total_units
			# (corrupt data) from both numerator and denominator, matching Power BI
			# which ignores those rows rather than capping them.
			rows = list(qs.values('total_units', 'occupied_units'))
			clean = [r for r in rows
			         if (r['total_units'] or 0) > 0
			         and (r['occupied_units'] or 0) <= (r['total_units'] or 0)]
			total_occ = sum(r['occupied_units'] or 0 for r in clean)
			total_tot = sum(r['total_units']    for r in clean)
			occ_pct = round(total_occ / total_tot * 100.0, 2) if total_tot > 0 else None
			return {**unit_agg, 'occ_pct': occ_pct}

		curr_agg = _run_trend_agg(trend_orm, ref_year, ref_month)
		py_agg   = _run_trend_agg(trend_orm, py_year,  py_month)

		# Exposure from the monthly KPIs table (has its own `exposure` field)
		py_exp = (
			OlympusLeaseKpisTrendMonthly.objects
			.filter(**kpi_orm, enddateofmonth__year=py_year, enddateofmonth__month=py_month)
			.aggregate(v=Avg('exposure'))
		)['v']

		def _yoy(current, prior):
			"""Relative % change — used for count-based metrics (units)."""
			try:
				c, p = float(current), float(prior)
				if p == 0:
					return None
				pct = round((c - p) / abs(p) * 100, 1)
				return {'pct': abs(pct), 'up': pct >= 0,
				        'curr': f"{c:,.0f}", 'prior': f"{p:,.0f}"}
			except Exception:
				return None

		def _yoy_pp(current, prior):
			"""Percentage-point difference — used for metrics already expressed
			as percentages (occupancy, exposure) so 93.05 vs 95.19 shows -2.14."""
			try:
				c, p = float(current), float(prior)
				diff = round(c - p, 2)
				return {'pct': abs(diff), 'up': diff >= 0,
				        'curr': f"{c:.2f}%", 'prior': f"{p:.2f}%"}
			except Exception:
				return None

		curr_tot = curr_agg['total_units']    or 0
		curr_occ = curr_agg['occupied_units'] or 0
		py_tot   = py_agg['total_units']      or 0
		py_occ   = py_agg['occupied_units']   or 0

		# Current occupancy: use the card's own value (accurate, from live view).
		try:
			curr_occ_pct = round(float(current_occupancy_pct), 2)
		except Exception:
			curr_occ_pct = curr_agg.get('occ_pct')

		# Prior-year occupancy from the trend table (clean properties only).
		py_occ_pct = py_agg.get('occ_pct')

		# Use the card's own units_not_leased value for the current period —
		# the trend table has corrupt occupied_units for the current month.
		try:
			curr_not_leased = int(units_not_leased)
		except Exception:
			curr_not_leased = curr_tot - curr_occ
		py_not_leased = py_tot - py_occ

		yoy = {
			'unit_count':           _yoy(curr_tot, py_tot),
			'units_not_leased':     _yoy(curr_not_leased, py_not_leased),
			'current_occupancy':    _yoy_pp(curr_occ_pct, py_occ_pct),
			'exposure_8_weeks':     _yoy_pp(exposure_ratio * 100, py_exp * 100)
			                        if exposure_ratio is not None and py_exp is not None else None,
			'forecasted_occupancy': _yoy_pp(
			                            100 - exposure_ratio * 100,
			                            100 - py_exp         * 100,
			                        ) if exposure_ratio is not None and py_exp is not None else None,
			'py_label': date(py_year, py_month, 1).strftime('%b %Y'),
		}
	except Exception as exc:
		print('Exposure YoY calculation failed:', exc)
		yoy = {}

	summary['yoy'] = yoy

	return summary


def _fetch_exposure_property_snapshot(filter_clauses, filter_params, columns):
	"""Per-property breakdown of exposure metrics for property snapshot modal."""
	import json as _json

	prop_col = _find_column_by_keywords(columns, ['property', 'name'])
	if not prop_col:
		return '[]'

	prop_ident = _quote_ident(prop_col)

	leased_col = _find_exact_column(columns, 'Leased/Not Leased')
	unit_condition_col = _find_exact_column(columns, 'Unit Condition') or _find_column_by_keywords(columns, ['unit', 'condition'])

	select_parts = [f"{prop_ident} AS property_name", "COUNT(*) AS total_units"]

	# Units not leased
	if leased_col and unit_condition_col:
		leased_ident = _quote_ident(leased_col)
		uc_ident = _quote_ident(unit_condition_col)
		select_parts.append(
			f"COUNT({uc_ident}) FILTER (WHERE {leased_ident}::text = 'Not Leased') AS units_not_leased"
		)
	elif leased_col:
		leased_ident = _quote_ident(leased_col)
		select_parts.append(
			f"COUNT(*) FILTER (WHERE {leased_ident}::text = 'Not Leased') AS units_not_leased"
		)
	else:
		select_parts.append("0 AS units_not_leased")

	# Current occupancy = (total - not_leased) / total — computed in JS

	where_sql = ' WHERE ' + ' AND '.join(filter_clauses) if filter_clauses else ''
	sql = (
		f"SELECT {', '.join(select_parts)} FROM {EXPOSURE_DRILL_VIEW}"
		f"{where_sql} GROUP BY {prop_ident} ORDER BY {prop_ident}"
	)

	rows = []
	try:
		with connection.cursor() as cur:
			cur.execute(sql, filter_params)
			col_names = [desc[0] for desc in cur.description]
			for r in cur.fetchall():
				rows.append(dict(zip(col_names, r)))
	except Exception as exc:
		print('Exposure property snapshot query failed:', exc)

	for row in rows:
		for k, v in row.items():
			if isinstance(v, Decimal):
				row[k] = float(v)

	return _json.dumps(rows)


def _prepare_exposure_drill_query(request):
	"""Prepare exposure drill-through query components."""
	columns = _get_exposure_drill_columns()
	if not columns:
		return {
			'error': True,
			'error_context': {
				'table_columns': [],
				'table_rows': [],
				'metrics': {'unit_count': 0},
				'filter_options': {},
				'filters': {},
				'error': 'The exposure drill-through view is currently unavailable.',
			},
		}

	_apply_sso_context({}, request)
	allowed_property_numbers, allowed_property_names = _get_user_property_access(request)
	if allowed_property_numbers is None and allowed_property_names is None:
		allowed_numbers = []
		allowed_names = []
		rls_active = False
	else:
		allowed_numbers = sorted({int(p) for p in (allowed_property_numbers or []) if p is not None})
		allowed_names = sorted({str(name).strip() for name in (allowed_property_names or []) if name})
		rls_active = True

	select_parts = []
	display_columns = []
	alias_order = []
	alias_to_source = {}
	
	for field in EXPOSURE_TABLE_FIELDS:
		# Try exact match first if specified
		col = None
		if 'exact' in field:
			col = _find_exact_column(columns, field['exact'])
		# Fall back to keyword search
		if not col and 'keywords' in field:
			col = _find_column_by_keywords(columns, field['keywords'])
		if not col:
			continue
		alias = field['key']
		alias_to_source[alias] = col
		alias_order.append(alias)
		display_columns.append({'key': alias, 'label': field['label']})
		# Quote alias if it starts with a number
		quoted_alias = _quote_ident(alias) if alias[0].isdigit() else alias
		select_parts.append(f"{_quote_ident(col)} AS {quoted_alias}")

	property_number_col = (
		_find_exact_column(columns, 'property_number')
		or _find_column_by_keywords(columns, ['property', 'number'])
	)
	property_name_col = (
		_find_exact_column(columns, 'property_name')
		or _find_column_by_keywords(columns, ['property', 'name'])
		or _find_column_by_keywords(columns, ['community'])
	)
	community_col = _find_column_by_keywords(columns, ['community'])
	filter_options = _fetch_exposure_filter_options(
		columns,
		property_number_col=property_number_col,
		property_name_col=property_name_col,
		community_col=community_col,
		allowed_numbers=allowed_numbers,
		allowed_names=allowed_names,
	)

	if not select_parts:
		return {
			'error': True,
			'error_context': {
				'table_columns': [],
				'table_rows': [],
				'metrics': {'unit_count': 0},
				'filter_options': filter_options,
				'filters': {},
				'error': 'No recognizable columns were found for the exposure drill-through dataset.',
			},
		}

	filter_clauses = []
	filter_params = []
	active_filters = {}
	
	# Base filters to apply to ALL queries (including total unit count)
	base_filter_clauses = []
	base_filter_params = []
	
	# 1. Exclude Livcor properties (business rule)
	investor_col = _find_column_by_keywords(columns, ['investor'])
	if investor_col:
		investor_ident = _quote_ident(investor_col)
		base_filter_clauses.append(f"({investor_ident} IS NULL OR ({investor_ident}::text NOT ILIKE %s AND {investor_ident}::text NOT ILIKE %s))")
		base_filter_params.extend(['%BLACKSTONE/LIVCOR%', '%LIVCOR%'])
	
	# Copy base filters to main filter lists
	filter_clauses.extend(base_filter_clauses)
	filter_params.extend(base_filter_params)
	
	# 2. Add unit_condition filter for TABLE DATA ONLY (not for unit count)
	# This filter will be added separately when fetching table rows
	unit_condition_col = _find_exact_column(columns, 'Unit Condition')
	if not unit_condition_col:
		unit_condition_col = _find_column_by_keywords(columns, ['unit', 'condition'])

	property_filter_clauses = []
	property_filter_params = []
	if allowed_numbers and property_number_col:
		number_params = [str(num) for num in allowed_numbers]
		placeholders = ','.join(['%s'] * len(number_params))
		property_filter_clauses.append(f"TRIM({_quote_ident(property_number_col)}::text) IN ({placeholders})")
		property_filter_params.extend(number_params)
	elif allowed_numbers and community_col:
		number_params = [f"{num}-%" for num in allowed_numbers]
		community_ident = _quote_ident(community_col)
		clause = ' OR '.join([f"TRIM({community_ident}::text) ILIKE %s" for _ in number_params])
		property_filter_clauses.append('(' + clause + ')')
		property_filter_params.extend(number_params)
	if allowed_names and property_name_col:
		name_params = [str(name) for name in allowed_names]
		placeholders = ','.join(['%s'] * len(name_params))
		property_filter_clauses.append(f"TRIM({_quote_ident(property_name_col)}::text) IN ({placeholders})")
		property_filter_params.extend(name_params)

	if rls_active:
		if property_filter_clauses:
			filter_clauses.append('(' + ' OR '.join(property_filter_clauses) + ')')
			filter_params.extend(property_filter_params)
		else:
			filter_clauses.append('1=0')
	
	for field in EXPOSURE_FILTER_FIELDS:
		values = _extract_filter_list(request, request.GET, field['key'])
		clean = [v.strip() for v in values if v and v.strip() and v.strip().lower() != 'all'] if values else []
		if field.get('multi'):
			active_filters[field['key']] = [v for v in values if v] if values else []
		else:
			active_filters[field['key']] = values[0] if values else ''
		if not clean:
			continue
		col = _find_column_by_keywords(columns, field['keywords'])
		if not col:
			continue
		clause_parts = []
		for val in clean:
			clause_parts.append(f"{_quote_ident(col)} ILIKE %s")
			filter_params.append(f"%{val}%")
		if clause_parts:
			filter_clauses.append('(' + ' OR '.join(clause_parts) + ')')

	return {
		'error': False,
		'columns': columns,
		'display_columns': display_columns,
		'alias_order': alias_order,
		'alias_to_source': alias_to_source,
		'select_parts': select_parts,
		'filter_clauses': filter_clauses,
		'filter_params': filter_params,
		'active_filters': active_filters,
		'filter_options': filter_options,
		'unit_condition_col': unit_condition_col,  # For table-level filtering
		'rls_active': rls_active,
		'allowed_numbers': allowed_numbers,
		'allowed_names': allowed_names,
	}


def _build_exposure_drill_context(request):
	"""Build complete context for exposure drill-through view."""
	query_info = _prepare_exposure_drill_query(request)
	if query_info.get('error'):
		return query_info['error_context']

	columns = query_info['columns']
	display_columns = query_info['display_columns']
	alias_order = query_info['alias_order']
	select_parts = query_info['select_parts']
	filter_clauses = query_info['filter_clauses']
	filter_params = query_info['filter_params']
	active_filters = query_info['active_filters']
	filter_options = query_info['filter_options']
	unit_condition_col = query_info.get('unit_condition_col')
	rls_active = query_info.get('rls_active', False)
	allowed_numbers_info = query_info.get('allowed_numbers', [])
	allowed_names_info = query_info.get('allowed_names', [])
	no_access = rls_active and not (allowed_numbers_info or allowed_names_info)

	summary = _fetch_exposure_summary(filter_clauses, filter_params, columns, active_filters=active_filters)
	total_units = summary.get('unit_count') or 0
	
	page_size = EXPOSURE_DRILL_PAGE_SIZE
	page_param = request.GET.get('page') if hasattr(request, 'GET') else None
	try:
		requested_page = int(page_param) if page_param else 1
	except Exception:
		requested_page = 1
	if requested_page < 1:
		requested_page = 1
	if total_units:
		total_pages = (total_units + page_size - 1) // page_size
		page = min(requested_page, total_pages)
	else:
		total_pages = 1
		page = 1
	offset = (page - 1) * page_size if total_units else 0

	# For TABLE DATA: add unit_condition NOT NULL filter
	table_filter_clauses = list(filter_clauses)
	table_filter_params = list(filter_params)
	if unit_condition_col:
		unit_condition_ident = _quote_ident(unit_condition_col)
		table_filter_clauses.append(f"{unit_condition_ident} IS NOT NULL AND TRIM({unit_condition_ident}::text) <> ''")

	where_sql = ' WHERE ' + ' AND '.join(table_filter_clauses) if table_filter_clauses else ''
	order_alias = 'property_name' if 'property_name' in alias_order else (alias_order[0] if alias_order else None)
	data_sql = f"SELECT {', '.join(select_parts)} FROM {EXPOSURE_DRILL_VIEW}{where_sql}"
	if order_alias:
		data_sql += f" ORDER BY {order_alias} NULLS LAST"
	data_sql += " LIMIT %s OFFSET %s"
	data_params = table_filter_params + [page_size, offset]

	rows = []
	result = []
	if not no_access:
		try:
			with connection.cursor() as cur:
				cur.execute(data_sql, data_params)
				result = cur.fetchall()
		except Exception as exc:
			print('Exposure drill-through data query failed:', exc)
			result = []
	
	for raw in result:
		row_dict = dict(zip(alias_order, raw))
		ordered_values = [_format_exposure_value(alias, row_dict.get(alias)) for alias in alias_order]
		rows.append(ordered_values)

	start_index = offset + 1 if total_units and rows else 0
	end_index = offset + len(rows)
	if total_units and end_index > total_units:
		end_index = total_units

	base_query_pairs = []
	if hasattr(request.GET, 'lists'):
		for key, values in request.GET.lists():
			if key == 'page':
				continue
			for val in values:
				if val:
					base_query_pairs.append((key, val))
	
	base_drill_url = reverse('exposure_drillthrough')

	def _build_page_url(target_page):
		pairs = list(base_query_pairs)
		if target_page > 1:
			pairs.append(('page', target_page))
		query = urlencode(pairs, doseq=True)
		return f"{base_drill_url}?{query}" if query else base_drill_url

	pagination = {
		'page': page,
		'page_size': page_size,
		'total_pages': total_pages,
		'has_prev': page > 1,
		'has_next': bool(total_units and page < total_pages),
		'prev_url': _build_page_url(page - 1) if page > 1 else '',
		'next_url': _build_page_url(page + 1) if total_units and page < total_pages else '',
		'start_index': start_index,
		'end_index': end_index,
		'total_results': total_units,
		'total_count': total_units,
	}

	export_pairs = [(k, v) for (k, v) in base_query_pairs if k != 'return_url']
	export_base = reverse('exposure_drillthrough_export')
	export_query = urlencode(export_pairs, doseq=True)
	export_url = f"{export_base}?{export_query}" if export_query else export_base

	# Fetch distinct property list for the properties modal
	property_list = []
	try:
		prop_name_col = _find_column_by_keywords(columns, ['property', 'name'])
		if prop_name_col:
			pn_ident = _quote_ident(prop_name_col)
			plist_sql = (
				f"SELECT DISTINCT {pn_ident} FROM {EXPOSURE_DRILL_VIEW}"
				f" WHERE {pn_ident} IS NOT NULL AND TRIM({pn_ident}::text) <> ''"
			)
			if filter_clauses:
				plist_sql += ' AND ' + ' AND '.join(filter_clauses)
			plist_sql += f" ORDER BY {pn_ident}"
			with connection.cursor() as cur:
				cur.execute(plist_sql, filter_params)
				property_list = [r[0] for r in cur.fetchall()]
	except Exception:
		property_list = []

	# Generate chart data (reuses occupancy chart builder — same materialized view)
	if not no_access:
		chart_data = _fetch_occupancy_chart_data(filter_clauses, filter_params, columns)
	else:
		chart_data = '{"availability": {"labels": [], "values": []}, "vacant_status": {"labels": [], "values": []}}'

	# Per-property snapshot for house icon modal
	property_snapshot_json = _fetch_exposure_property_snapshot(filter_clauses, filter_params, columns)

	return {
		'table_columns': display_columns,
		'table_rows': rows,
		'metrics': summary,
		'filter_options': filter_options,
		'filters': active_filters,
		'limit_reached': bool(pagination['has_next'] or (pagination['start_index'] > 1)),
		'row_count': len(rows),
		'pagination': pagination,
		'export_url': export_url,
		'rls_active': rls_active,
		'allowed_property_numbers': allowed_numbers_info,
		'allowed_property_names': allowed_names_info,
		'no_property_access': no_access,
		'property_list': property_list,
		'total_properties': summary.get('total_properties', len(property_list)),
		'chart_data': chart_data,
		'property_snapshot_json': property_snapshot_json,
	}


@login_required
def exposure_drillthrough(request):
	"""Main exposure drill-through view."""
	context = _build_exposure_drill_context(request)
	context = _apply_sso_context(context, request)
	context['filter_fields'] = [{'key': field['key'], 'label': field['label'], 'multi': field.get('multi', False)} for field in EXPOSURE_FILTER_FIELDS]
	context['page_title'] = 'Exposure Drill-Through'
	context['drillthrough_page_title'] = 'Exposure Drill-Through'
	context['row_limit'] = EXPOSURE_DRILL_PAGE_SIZE
	context.setdefault('error', '')
	context.setdefault('export_url', '')
	
	dashboard_return_url = request.GET.get('return_url') or reverse('dashboard')
	context['dashboard_return_url'] = dashboard_return_url
	
	reset_base = reverse('exposure_drillthrough')
	if request.GET.get('return_url'):
		context['drill_reset_url'] = f"{reset_base}?{urlencode({'return_url': request.GET.get('return_url')})}"
	else:
		context['drill_reset_url'] = reset_base
	
	filters = context.get('filters') or {}
	filter_options = context.get('filter_options') or {}
	filter_blocks = []

	for field in context['filter_fields']:
		key = field['key']
		is_multi = field.get('multi', False)
		default_sel = [] if is_multi else ''
		filter_blocks.append({
			'key': key,
			'label': field['label'],
			'options': filter_options.get(key, []),
			'selected': filters.get(key, default_sel),
			'multi': is_multi,
		})
	context['filter_blocks'] = filter_blocks

	return render(request, 'dashboard/exposure_drillthrough.html', context)


@login_required
def exposure_drillthrough_export(request):
	"""CSV export for exposure drill-through."""
	query_info = _prepare_exposure_drill_query(request)
	if query_info.get('error'):
		message = query_info['error_context'].get('error') if query_info.get('error_context') else 'The dataset is unavailable.'
		return HttpResponse(message or 'The dataset is unavailable.', status=400)

	alias_order = query_info['alias_order']
	select_parts = query_info['select_parts']
	if not alias_order or not select_parts:
		return HttpResponse('No columns are available for export.', status=400)

	filter_clauses = query_info['filter_clauses']
	filter_params = query_info['filter_params']
	display_columns = query_info['display_columns']

	where_sql = ' WHERE ' + ' AND '.join(filter_clauses) if filter_clauses else ''
	order_alias = 'property_name' if 'property_name' in alias_order else (alias_order[0] if alias_order else None)
	data_sql = f"SELECT {', '.join(select_parts)} FROM {EXPOSURE_DRILL_VIEW}{where_sql}"
	if order_alias:
		data_sql += f" ORDER BY {order_alias} NULLS LAST"

	rows = []
	try:
		with connection.cursor() as cur:
			cur.execute(data_sql, list(filter_params))
			rows = cur.fetchall()
	except Exception as exc:
		print('Exposure drill-through export failed:', exc)
		return HttpResponse('Failed to export data.', status=500)

	timestamp = timezone.now().strftime('%Y%m%d_%H%M%S')
	filename = f"exposure_drillthrough_{timestamp}.csv"
	response = HttpResponse(content_type='text/csv')
	response['Content-Disposition'] = f'attachment; filename="{filename}"'

	writer = csv.writer(response)
	writer.writerow([col['label'] for col in display_columns])
	for raw in rows:
		row_dict = dict(zip(alias_order, raw))
		writer.writerow([_format_exposure_value(alias, row_dict.get(alias)) for alias in alias_order])

	return response


# ============================================================================
# DELINQUENCY DRILL-THROUGH VIEWS
# ============================================================================

DELINQUENCY_DRILL_VIEW = 'web_ai.delinquency_drill_through'
DELINQUENCY_DRILL_PAGE_SIZE = 200

DELINQUENCY_FILTER_FIELDS = [
	{'key': 'community', 'label': 'Community', 'keywords': ['community'], 'multi': True},
	{'key': 'regional_manager', 'label': 'Regional Manager', 'keywords': ['regional', 'manager'], 'multi': True},
	{'key': 'regional_vp', 'label': 'Regional VP | Sr. VP', 'keywords': ['regional', 'vp'], 'multi': True},
	{'key': 'investor', 'label': 'Investor', 'keywords': ['investor'], 'multi': True},
	# Allow selecting a fiscal month-year (exact column name on the MV)
	{'key': 'fiscal_as_of_month_year', 'label': 'Fiscal As Of Month Year', 'exact': 'Fiscal As Of month Year'},
]

DELINQUENCY_TABLE_FIELDS = [
	{'key': 'property_name', 'label': 'Property Name', 'keywords': ['property', 'name']},
	{'key': 'unit_number_name', 'label': 'Unit Number/Name', 'exact': 'Unit_Number/Name'},
	{'key': 'code_description', 'label': 'Code Description', 'keywords': ['code', 'description']},
	{'key': 'delinquency_status', 'label': 'Delinquency Status', 'keywords': ['delinquency', 'status']},
	{'key': 'total_delinquent', 'label': 'Total Delinquent', 'keywords': ['total', 'delinquent']},
	{'key': 'total_prepaid', 'label': 'Total Prepaid', 'keywords': ['total', 'prepaid']},
	{'key': 'days_0_30', 'label': '0-30 Days', 'exact': '0-30 Days'},
	{'key': 'days_30_60', 'label': '30-60 Days', 'exact': '30-60 Days'},
	{'key': 'days_60_90', 'label': '60-90 Days', 'exact': '60-90 Days'},
	{'key': 'days_90_plus', 'label': '90+ Days', 'exact': '90 plus days'},
	{'key': 'prorate_credits', 'label': 'Prorate Credits', 'keywords': ['prorate', 'credits']},
	{'key': 'deposits_held', 'label': 'Deposits Held', 'keywords': ['deposits', 'held']},
	{'key': 'outstanding_deposit', 'label': 'Outstanding Deposit', 'keywords': ['outstanding', 'deposit']},
	{'key': 'is_employee_lease_status', 'label': 'Is Employee Lease', 'keywords': ['employee', 'lease', 'status']},
	{'key': 'late_nsf_value', 'label': 'Late/NSF', 'keywords': ['late', 'nsf', 'value']},
	{'key': 'is_under_eviction', 'label': 'Is Under Eviction', 'keywords': ['eviction']},
	{'key': 'notice_date', 'label': 'Notice Date', 'keywords': ['notice', 'date']},
	{'key': 'fiscal_as_of_month_year', 'label': 'Fiscal As Of Month Year', 'exact': 'Fiscal As Of month Year'},
	{'key': 'unit_number', 'label': 'Unit Number', 'keywords': ['unit', 'number'], 'hidden': True},
	{'key': 'community', 'label': 'Community', 'keywords': ['community'], 'hidden': True},
	{'key': 'regional_vp', 'label': 'Regional VP | Sr. VP', 'exact': 'Regional VP  | Sr. VP'},
	{'key': 'regional_area_manager', 'label': 'Regional Area Manager', 'keywords': ['regional', 'area', 'manager']},
	{'key': 'investor', 'label': 'Investor', 'keywords': ['investor']},
]

DELINQUENCY_CURRENCY_FIELDS = {
	'total_delinquent', 'total_prepaid', 'days_0_30', 'days_30_60', 'days_60_90', 'days_90_plus',
	'prorate_credits', 'deposits_held', 'outstanding_deposit'
}
DELINQUENCY_DATE_FIELDS = {'notice_date', 'fiscal_as_of', 'delinquent_as_of_date'}


_DELINQUENCY_COLUMNS_CACHE = None

def _get_delinquency_drill_columns():
	"""Get all columns from the delinquency drill-through materialized view (cached)."""
	global _DELINQUENCY_COLUMNS_CACHE
	if _DELINQUENCY_COLUMNS_CACHE is not None:
		return list(_DELINQUENCY_COLUMNS_CACHE)

	columns = []
	try:
		with connection.cursor() as cur:
			cur.execute(
				"""
				SELECT column_name
				FROM information_schema.columns
				WHERE table_schema = %s AND table_name = %s
				ORDER BY ordinal_position
				""",
				['web_ai', 'delinquency_drill_through']
			)
			columns = [row[0] for row in cur.fetchall()]
	except Exception as exc:
		print('Delinquency drill-through column introspection failed:', exc)

	if not columns:
		try:
			with connection.cursor() as cur:
				cur.execute(
					"""
					SELECT attname
					FROM pg_attribute
					WHERE attrelid = 'web_ai.delinquency_drill_through'::regclass
					  AND attnum > 0
					  AND NOT attisdropped
					ORDER BY attnum
					"""
				)
				columns = [row[0] for row in cur.fetchall()]
		except Exception as exc:
			print('Delinquency drill-through pg_attribute introspection failed:', exc)

	if columns:
		_DELINQUENCY_COLUMNS_CACHE = columns
	return columns


def _format_delinquency_value(alias, value):
	"""Format delinquency drill-through values for display."""
	if value is None:
		return '--'
	if isinstance(value, (datetime, date)):
		return value.strftime('%b %d, %Y')
	if isinstance(value, Decimal):
		value = float(value)
	if alias in DELINQUENCY_CURRENCY_FIELDS:
		try:
			return f"${float(value):,.2f}"
		except Exception:
			# Avoid double-dollar when DB already returns formatted string
			s = str(value).strip()
			if '$' in s:
				return s
			try:
				s2 = s.replace(',', '').replace('\u00A0', '')
				if s2.startswith('(') and s2.endswith(')'):
					s2 = '-' + s2[1:-1]
				num = float(s2)
				return f"${num:,.2f}"
			except Exception:
				return s
	if alias in DELINQUENCY_DATE_FIELDS:
		try:
			parsed = datetime.strptime(str(value), '%Y-%m-%d').date()
			return parsed.strftime('%b %d, %Y')
		except Exception:
			return str(value)
	text = str(value).strip()
	return text or '--'


_DELINQUENCY_FILTER_CACHE = {'data': None, 'time': 0, 'key': None}

def _fetch_delinquency_filter_options(
	columns,
	property_number_col=None,
	property_name_col=None,
	community_col=None,
	allowed_numbers=None,
	allowed_names=None,
):
	"""Fetch distinct filter options for delinquency drill-through filters.
	Uses a single combined query instead of one per filter field.
	Results are cached for 5 minutes per unique RLS key."""
	import time as _t
	allowed_numbers = list(allowed_numbers or [])
	allowed_names = [str(name).strip() for name in (allowed_names or []) if name]
	cache_key = (tuple(sorted(allowed_numbers)), tuple(sorted(allowed_names)))
	if (_DELINQUENCY_FILTER_CACHE['data'] is not None
		and _DELINQUENCY_FILTER_CACHE['key'] == cache_key
		and _t.time() - _DELINQUENCY_FILTER_CACHE['time'] < 300):
		return _DELINQUENCY_FILTER_CACHE['data']

	options = {}
	restrict_clauses = []
	restrict_params = []
	if allowed_numbers and property_number_col:
		number_params = [str(num) for num in allowed_numbers]
		placeholders = ','.join(['%s'] * len(number_params))
		restrict_clauses.append(f"TRIM({_quote_ident(property_number_col)}::text) IN ({placeholders})")
		restrict_params.extend(number_params)
	elif allowed_numbers and community_col:
		number_params = [f"{num}-%" for num in allowed_numbers]
		community_ident = _quote_ident(community_col)
		clause = ' OR '.join([f"TRIM({community_ident}::text) ILIKE %s" for _ in number_params])
		restrict_clauses.append('(' + clause + ')')
		restrict_params.extend(number_params)
	if allowed_names and property_name_col:
		name_params = [str(name) for name in allowed_names]
		placeholders = ','.join(['%s'] * len(name_params))
		restrict_clauses.append(f"TRIM({_quote_ident(property_name_col)}::text) IN ({placeholders})")
		restrict_params.extend(name_params)

	rls_active = bool(allowed_numbers or allowed_names)
	if rls_active and not restrict_clauses:
		restrict_clauses = ['1=0']

	restrict_sql = ''
	if restrict_clauses:
		if restrict_clauses == ['1=0']:
			restrict_sql = ' WHERE 1=0'
		else:
			restrict_sql = ' WHERE (' + ' OR '.join(restrict_clauses) + ')'

	# Build a single query with ARRAY_AGG(DISTINCT ...) for all filter fields
	agg_parts = []
	field_keys = []  # track which fields we included
	field_cols = {}  # key -> col name
	for field in DELINQUENCY_FILTER_FIELDS:
		if 'exact' in field:
			col = _find_exact_column(columns, field['exact'])
		else:
			col = _find_column_by_keywords(columns, field.get('keywords', []))
		if not col:
			options[field['key']] = []
			continue
		ident = _quote_ident(col)
		agg_parts.append(
			f"ARRAY_AGG(DISTINCT {ident}::text) FILTER (WHERE {ident} IS NOT NULL AND TRIM({ident}::text) <> '')"
		)
		field_keys.append(field['key'])
		field_cols[field['key']] = col

	if not agg_parts:
		return options

	sql = f"SELECT {', '.join(agg_parts)} FROM {DELINQUENCY_DRILL_VIEW}{restrict_sql}"
	try:
		with connection.cursor() as cur:
			cur.execute(sql, list(restrict_params))
			row = cur.fetchone()
	except Exception as exc:
		print('Delinquency drill combined filter options query failed:', exc)
		for key in field_keys:
			options.setdefault(key, [])
		return options

	for i, key in enumerate(field_keys):
		vals = sorted(row[i]) if row and row[i] else []

		# Exclude Livcor from investor options
		if key == 'investor':
			vals = [v for v in vals if str(v).upper() not in ['BLACKSTONE/LIVCOR', 'LIVCOR']]

		# For fiscal month-year provide a human-friendly label
		if key == 'fiscal_as_of_month_year':
			labelled = []
			for v in vals:
				if not v:
					continue
				raw = str(v).strip()
				label = _humanize_fiscal_label(raw)
				labelled.append({'value': raw, 'label': label})
			try:
				labelled.sort(key=lambda it: (_parse_fiscal_to_date(it.get('value')) or date.min), reverse=True)
			except Exception:
				pass
			options[key] = labelled
		else:
			options[key] = [str(v).strip() for v in vals if v]

	_DELINQUENCY_FILTER_CACHE['data'] = options
	_DELINQUENCY_FILTER_CACHE['time'] = _t.time()
	_DELINQUENCY_FILTER_CACHE['key'] = cache_key
	return options


def _humanize_fiscal_label(raw_val):
	"""Turn various fiscal value formats into a readable 'Mon-YYYY' label.

	Accepts formats like '2025-10-01', '2025-10', '10/01/2025', '102025',
	'Oct-2025', 'October 2025', etc. Falls back to the original string.
	"""
	if not raw_val:
		return ''
	s = str(raw_val).strip()
	# Try several common date formats
	fmts = ['%Y-%m-%d', '%Y-%m', '%m/%d/%Y', '%m-%Y', '%b-%Y', '%B %Y', '%b %Y']
	for fmt in fmts:
		try:
			dt = datetime.strptime(s, fmt)
			return dt.strftime('%b-%Y')
		except Exception:
			continue
	# Handle MMYYYY like '102025' or '1202024'
	if re.match(r'^\d{6}$', s):
		try:
			mm = int(s[:2])
			yy = int(s[2:])
			dt = date(yy, mm, 1)
			return dt.strftime('%b-%Y')
		except Exception:
			pass
	# Fallback: return original trimmed string
	return s


def _parse_fiscal_to_date(raw_val):
	"""Parse fiscal option raw value into a date object representing the month.

	Returns a date (first of month) or None if parsing fails.
	"""
	if not raw_val:
		return None
	s = str(raw_val).strip()
	fmts = ['%Y-%m-%d', '%Y-%m', '%m/%d/%Y', '%m-%Y', '%b-%Y', '%B %Y', '%b %Y']
	for fmt in fmts:
		try:
			dt = datetime.strptime(s, fmt)
			return date(dt.year, dt.month, 1)
		except Exception:
			continue
	if re.match(r'^\d{6}$', s):
		try:
			mm = int(s[:2])
			yy = int(s[2:])
			return date(yy, mm, 1)
		except Exception:
			return None
	return None


def _fetch_delinquency_summary(filter_clauses, filter_params, columns):
	"""Calculate summary metrics for delinquency drill-through.

	Uses a SQL aggregation that strips non-numeric characters before casting
	to numeric to avoid Decimal conversion errors when the source columns
	contain formatted text (commas, dollar signs, etc.).
	"""
	summary = {
		'total_delinquent': 0,
		'total_prepaid': 0,
		'delinquency_as_of': None,
		'days_0_30': 0,
		'days_30_60': 0,
		'days_60_90': 0,
	}

	# Find relevant columns
	total_delinquent_col = _find_column_by_keywords(columns, ['total', 'delinquent'])
	total_prepaid_col = _find_column_by_keywords(columns, ['total', 'prepaid'])
	days_0_30_col = _find_exact_column(columns, '0-30_days')
	days_30_60_col = _find_exact_column(columns, '30-60_days')
	days_60_90_col = _find_exact_column(columns, '60-90_days')
	# Attempt to locate the "as of" date column. The materialized view
	# may use different names like 'delinquent_as_of_date', 'delinquent_as_of',
	# or variants using the words 'delinquency'/'delinquent'. Try several
	# exact and keyword-based matches to increase robustness.
	delinquency_as_of_col = (
		_find_exact_column(columns, 'delinquent_as_of_date')
		or _find_exact_column(columns, 'delinquent_as_of')
		or _find_exact_column(columns, 'delinquency_as_of')
		or _find_column_by_keywords(columns, ['delinquent', 'as', 'of'])
		or _find_column_by_keywords(columns, ['delinquency', 'as', 'of'])
		or _find_column_by_keywords(columns, ['delinquent', 'as'])
	)

	sql_parts = []

	def cleaned_sum_expr(col_name):
		return f"SUM({_safe_numeric_expr(col_name)})"

	if total_delinquent_col:
		sql_parts.append(f"{cleaned_sum_expr(total_delinquent_col)} AS total_delinquent")
	if total_prepaid_col:
		sql_parts.append(f"{cleaned_sum_expr(total_prepaid_col)} AS total_prepaid")
	if days_0_30_col:
		sql_parts.append(f"{cleaned_sum_expr(days_0_30_col)} AS days_0_30")
	if days_30_60_col:
		sql_parts.append(f"{cleaned_sum_expr(days_30_60_col)} AS days_30_60")
	if days_60_90_col:
		sql_parts.append(f"{cleaned_sum_expr(days_60_90_col)} AS days_60_90")
	if delinquency_as_of_col:
		sql_parts.append(f"MAX({_quote_ident(delinquency_as_of_col)}) AS latest_date")

	# Always include COUNT(*) so we can skip the separate pagination count query
	sql_parts.insert(0, "COUNT(*) AS total_record_count")

	if sql_parts:
		local_clauses = list(filter_clauses) if filter_clauses else []
		local_params = list(filter_params) if filter_params else []

		sql = f"SELECT {', '.join(sql_parts)} FROM {DELINQUENCY_DRILL_VIEW}"
		if local_clauses:
			sql += ' WHERE ' + ' AND '.join(local_clauses)

		try:
			with connection.cursor() as cur:
				cur.execute(sql, local_params)
				row = cur.fetchone()
				col_names = [desc[0] for desc in cur.description]
				data = dict(zip(col_names, row if row else []))
		except Exception as exc:
			print('Delinquency drill summary query failed:', exc)
			data = {}
	else:
		data = {}

	# Populate summary from query result
	try:
		summary['total_delinquent'] = data.get('total_delinquent') or 0
		summary['total_prepaid'] = data.get('total_prepaid') or 0
		summary['days_0_30'] = data.get('days_0_30') or 0
		summary['days_30_60'] = data.get('days_30_60') or 0
		summary['days_60_90'] = data.get('days_60_90') or 0
	except Exception:
		# Defensive: ensure numeric defaults
		summary['total_delinquent'] = summary.get('total_delinquent', 0)
		summary['total_prepaid'] = summary.get('total_prepaid', 0)

	# Add unit_count for template compatibility (uses total_count as record count)
	summary['unit_count'] = None
	# Store total_record_count from the combined query to avoid a separate COUNT(*)
	summary['total_record_count'] = int(data.get('total_record_count') or 0)

	latest_date = data.get('latest_date')
	if latest_date:
		try:
			if isinstance(latest_date, str):
				date_obj = datetime.strptime(latest_date, '%Y-%m-%d').date()
			else:
				date_obj = latest_date
			summary['delinquency_as_of'] = date_obj.strftime('%m/%d/%Y')
		except Exception:
			summary['delinquency_as_of'] = str(latest_date)

	return summary


def _apply_default_delinquency_fiscal_filter(columns, filter_options, active_filters, filter_clauses, filter_params):
	"""Ensure a default fiscal month filter is applied when none is selected."""
	fiscal_key = 'fiscal_as_of_month_year'
	try:
		has_fiscal_filter = bool(active_filters.get(fiscal_key))
	except Exception:
		has_fiscal_filter = False
	if has_fiscal_filter:
		return active_filters, filter_clauses, filter_params

	fiscal_opts = filter_options.get(fiscal_key) or []
	candidates = []
	for opt in fiscal_opts:
		raw_value = opt.get('value') if isinstance(opt, dict) else opt
		dt = _parse_fiscal_to_date(raw_value)
		if dt:
			candidates.append((dt, raw_value))
	if not candidates:
		return active_filters, filter_clauses, filter_params

	today = datetime.now().date()
	if today.month == 1:
		target_month = date(today.year - 1, 12, 1)
	else:
		target_month = date(today.year, today.month - 1, 1)

	match = next((raw for (dt, raw) in candidates if dt.year == target_month.year and dt.month == target_month.month), None)
	if not match:
		prior_or_equal = [(dt, raw) for (dt, raw) in candidates if dt <= target_month]
		if prior_or_equal:
			match = max(prior_or_equal, key=lambda t: t[0])[1]
		else:
			match = max(candidates, key=lambda t: t[0])[1]

	if not match:
		return active_filters, filter_clauses, filter_params

	fiscal_column = None
	for field in DELINQUENCY_FILTER_FIELDS:
		if field['key'] != fiscal_key:
			continue
		if 'exact' in field:
			fiscal_column = _find_exact_column(columns, field['exact'])
		else:
			fiscal_column = _find_column_by_keywords(columns, field.get('keywords', []))
		break
	if not fiscal_column:
		return active_filters, filter_clauses, filter_params

	filter_clauses.append(f"{_quote_ident(fiscal_column)} = %s")
	filter_params.append(match)
	active_filters[fiscal_key] = match

	delinquent_date_col = (
		_find_exact_column(columns, 'delinquent_as_of_date')
		or _find_exact_column(columns, 'delinquent_as_of')
	)
	parsed_match = _parse_fiscal_to_date(match)
	if delinquent_date_col and parsed_match:
		filter_clauses.append(f"DATE_TRUNC('month', {_quote_ident(delinquent_date_col)})::date = %s")
		filter_params.append(parsed_match)

	return active_filters, filter_clauses, filter_params


def _prepare_delinquency_drill_query(request):
	"""Prepare delinquency drill-through query components."""
	columns = _get_delinquency_drill_columns()
	if not columns:
		return {
			'error': True,
			'error_context': {
				'table_columns': [],
				'table_rows': [],
				'metrics': {},
				'filter_options': {},
				'filters': {},
				'error': 'The delinquency drill-through view is currently unavailable.',
			},
		}

	_apply_sso_context({}, request)
	allowed_property_numbers, allowed_property_names = _get_user_property_access(request)
	if allowed_property_numbers is None and allowed_property_names is None:
		allowed_numbers = []
		allowed_names = []
		rls_active = False
	else:
		allowed_numbers = sorted({int(p) for p in (allowed_property_numbers or []) if p is not None})
		allowed_names = sorted({str(name).strip() for name in (allowed_property_names or []) if name})
		rls_active = True

	select_parts = []
	display_columns = []
	alias_order = []
	alias_to_source = {}
	hidden_aliases = set()
	
	for field in DELINQUENCY_TABLE_FIELDS:
		col = None
		if 'exact' in field:
			col = _find_exact_column(columns, field['exact'])
		if not col and 'keywords' in field:
			col = _find_column_by_keywords(columns, field['keywords'])
		if not col:
			continue
		alias = field['key']
		alias_to_source[alias] = col
		alias_order.append(alias)
		quoted_alias = _quote_ident(alias) if alias and alias[0].isdigit() else alias
		select_parts.append(f"{_quote_ident(col)} AS {quoted_alias}")
		if field.get('hidden'):
			hidden_aliases.add(alias)
			display_columns.append({'key': alias, 'label': field['label'], 'hidden': True})
		else:
			display_columns.append({'key': alias, 'label': field['label']})

	dedup_columns = list(alias_to_source.values())
	property_number_col = (
		_find_exact_column(columns, 'property_number')
		or _find_column_by_keywords(columns, ['property', 'number'])
	)
	property_name_col = (
		_find_exact_column(columns, 'property_name')
		or _find_column_by_keywords(columns, ['property', 'name'])
		or _find_column_by_keywords(columns, ['community'])
	)
	community_col = _find_column_by_keywords(columns, ['community'])
	filter_options = _fetch_delinquency_filter_options(
		columns,
		property_number_col=property_number_col,
		property_name_col=property_name_col,
		community_col=community_col,
		allowed_numbers=allowed_numbers,
		allowed_names=allowed_names,
	)

	if not select_parts:
		return {
			'error': True,
			'error_context': {
				'table_columns': [],
				'table_rows': [],
				'metrics': {},
				'filter_options': filter_options,
				'filters': {},
				'error': 'No recognizable columns were found for the delinquency drill-through dataset.',
			},
		}

	filter_clauses = []
	filter_params = []
	active_filters = {}

	property_filter_clauses = []
	property_filter_params = []
	if allowed_numbers and property_number_col:
		number_params = [str(num) for num in allowed_numbers]
		placeholders = ','.join(['%s'] * len(number_params))
		property_filter_clauses.append(f"TRIM({_quote_ident(property_number_col)}::text) IN ({placeholders})")
		property_filter_params.extend(number_params)
	elif allowed_numbers and community_col:
		number_params = [f"{num}-%" for num in allowed_numbers]
		community_ident = _quote_ident(community_col)
		clause = ' OR '.join([f"TRIM({community_ident}::text) ILIKE %s" for _ in number_params])
		property_filter_clauses.append('(' + clause + ')')
		property_filter_params.extend(number_params)
	if allowed_names and property_name_col:
		name_params = [str(name) for name in allowed_names]
		placeholders = ','.join(['%s'] * len(name_params))
		property_filter_clauses.append(f"TRIM({_quote_ident(property_name_col)}::text) IN ({placeholders})")
		property_filter_params.extend(name_params)

	if rls_active:
		if property_filter_clauses:
			filter_clauses.append('(' + ' OR '.join(property_filter_clauses) + ')')
			filter_params.extend(property_filter_params)
		else:
			filter_clauses.append('1=0')
	
	# Exclude Livcor properties unless user explicitly selected Livcor as investor filter
	investor_col = _find_column_by_keywords(columns, ['investor'])

	for field in DELINQUENCY_FILTER_FIELDS:
		values = _extract_filter_list(request, request.GET, field['key'])
		clean = [v.strip() for v in values if v and v.strip() and v.strip().lower() != 'all'] if values else []
		if field.get('multi'):
			active_filters[field['key']] = [v for v in values if v] if values else []
		else:
			active_filters[field['key']] = values[0] if values else ''
		if not clean:
			continue
		# Support exact column names when provided (useful for fiscal month-year)
		if 'exact' in field:
			col = _find_exact_column(columns, field['exact'])
		else:
			col = _find_column_by_keywords(columns, field.get('keywords', []))
		if not col:
			continue
		clause_parts = []
		for val in clean:
			# For exact fiscal month-year match use equality, otherwise use ILIKE
			if field.get('exact'):
				clause_parts.append(f"{_quote_ident(col)} = %s")
				filter_params.append(val)
			else:
				clause_parts.append(f"{_quote_ident(col)} ILIKE %s")
				filter_params.append(f"%{val}%")
		if clause_parts:
			filter_clauses.append('(' + ' OR '.join(clause_parts) + ')')
			# If user filtered by fiscal month-year, also constrain the
			# scorecard-derived delinquent_as_of_date to the same month to
			# avoid the materialized view's cross-month join multiplying rows.
			if field.get('exact') and field['key'] == 'fiscal_as_of_month_year':
				ds_col = (
					_find_exact_column(columns, 'delinquent_as_of_date')
					or _find_exact_column(columns, 'delinquent_as_of')
				)
				if ds_col:
					ds_clause_parts = []
					for val in clean:
						parsed = _parse_fiscal_to_date(val)
						if parsed:
							ds_clause_parts.append(f"DATE_TRUNC('month', {_quote_ident(ds_col)})::date = %s")
							filter_params.append(parsed)
					if ds_clause_parts:
						filter_clauses.append('(' + ' OR '.join(ds_clause_parts) + ')')

	# Handle specific snapshot date filter (from "Delinquent As Of" card date picker)
	snapshot_date_str = request.GET.get('snapshot_date', '').strip() if hasattr(request, 'GET') else ''
	if snapshot_date_str:
		ds_col = (
			_find_exact_column(columns, 'delinquent_as_of_date')
			or _find_exact_column(columns, 'delinquent_as_of')
		)
		if ds_col:
			try:
				snapshot_date_parsed = datetime.strptime(snapshot_date_str, '%Y-%m-%d').date()
				filter_clauses.append(f"{_quote_ident(ds_col)}::date = %s")
				filter_params.append(snapshot_date_parsed)
				active_filters['snapshot_date'] = snapshot_date_str
			except ValueError:
				pass

	# Exclude Livcor unless user explicitly selected it
	if investor_col:
		inv_selected = active_filters.get('investor', [])
		inv_selected_upper = [str(v).upper() for v in inv_selected] if inv_selected else []
		livcor_selected = any(x in inv_selected_upper for x in ['BLACKSTONE/LIVCOR', 'LIVCOR'])
		if not livcor_selected:
			inv_ident = _quote_ident(investor_col)
			filter_clauses.append(f"({inv_ident} IS NULL OR ({inv_ident}::text NOT ILIKE %s AND {inv_ident}::text NOT ILIKE %s))")
			filter_params.extend(['%BLACKSTONE/LIVCOR%', '%LIVCOR%'])

	return {
		'error': False,
		'columns': columns,
		'display_columns': display_columns,
		'alias_order': alias_order,
		'alias_to_source': alias_to_source,
		'dedup_columns': dedup_columns,
		'select_parts': select_parts,
		'filter_clauses': filter_clauses,
		'filter_params': filter_params,
		'active_filters': active_filters,
		'filter_options': filter_options,
		'rls_active': rls_active,
		'allowed_numbers': allowed_numbers,
		'allowed_names': allowed_names,
		'hidden_aliases': list(hidden_aliases),
	}


def _fetch_delinquency_leaderboard(filter_clauses, filter_params, columns):
	"""Build leaderboard data for delinquency by property, state, and regional manager.

	Returns a JSON string with keys: by_property, by_state, by_manager.
	Each value is a list of dicts: [{name, total, count}, ...] ranked descending.
	"""
	import json
	from collections import defaultdict

	result = {
		'by_property': [],
		'by_state': [],
		'by_manager': [],
	}

	prop_col = _find_column_by_keywords(columns, ['property', 'name'])
	total_col = _find_column_by_keywords(columns, ['total', 'delinquent'])
	manager_col = _find_column_by_keywords(columns, ['regional', 'manager'])
	unit_col = (
		_find_exact_column(columns, 'Unit_Number/Name')
		or _find_column_by_keywords(columns, ['unit', 'number', 'name'])
		or _find_column_by_keywords(columns, ['unit', 'number'])
	)

	if not prop_col or not total_col:
		return json.dumps(result)

	where_sql = ''
	if filter_clauses:
		where_sql = ' WHERE ' + ' AND '.join(filter_clauses)

	total_expr = f"(NULLIF(REGEXP_REPLACE({_quote_ident(total_col)}::text, '[^0-9.\\-]', '', 'g'), ''))::numeric"
	unit_count_expr = f"COUNT(DISTINCT {_quote_ident(unit_col)})" if unit_col else "COUNT(*)"

	# ── By Property (top 10) ──
	try:
		prop_sql = (
			f"SELECT {_quote_ident(prop_col)}::text AS prop, "
			f"SUM({total_expr}) AS total, "
			f"{unit_count_expr} AS cnt "
			f"FROM {DELINQUENCY_DRILL_VIEW}{where_sql} "
			f"GROUP BY {_quote_ident(prop_col)}::text "
			f"HAVING SUM({total_expr}) > 0 "
			f"ORDER BY total DESC"
		)
		with connection.cursor() as cur:
			cur.execute(prop_sql, filter_params)
			for row in cur.fetchall():
				name, total, count = row
				if name and name.strip():
					result['by_property'].append({
						'name': name.strip(),
						'total': round(float(total or 0), 2),
						'count': int(count or 0),
					})
	except Exception as exc:
		print(f'Delinquency leaderboard by property failed: {exc}')

	# ── By Regional Manager ──
	if manager_col:
		try:
			mgr_sql = (
				f"SELECT {_quote_ident(manager_col)}::text AS mgr, "
				f"SUM({total_expr}) AS total, "
				f"{unit_count_expr} AS cnt "
				f"FROM {DELINQUENCY_DRILL_VIEW}{where_sql} "
				f"AND {_quote_ident(manager_col)} IS NOT NULL "
				f"AND TRIM({_quote_ident(manager_col)}::text) <> '' "
				f"GROUP BY {_quote_ident(manager_col)}::text "
				f"HAVING SUM({total_expr}) > 0 "
				f"ORDER BY total DESC"
			)
			# Need to handle the case where where_sql is empty (no AND prefix)
			if not filter_clauses:
				mgr_sql = (
					f"SELECT {_quote_ident(manager_col)}::text AS mgr, "
					f"SUM({total_expr}) AS total, "
					f"{unit_count_expr} AS cnt "
					f"FROM {DELINQUENCY_DRILL_VIEW} "
					f"WHERE {_quote_ident(manager_col)} IS NOT NULL "
					f"AND TRIM({_quote_ident(manager_col)}::text) <> '' "
					f"GROUP BY {_quote_ident(manager_col)}::text "
					f"HAVING SUM({total_expr}) > 0 "
					f"ORDER BY total DESC"
				)
			with connection.cursor() as cur:
				cur.execute(mgr_sql, filter_params)
				for row in cur.fetchall():
					name, total, count = row
					if name and name.strip():
						result['by_manager'].append({
							'name': name.strip(),
							'total': round(float(total or 0), 2),
							'count': int(count or 0),
						})
		except Exception as exc:
			print(f'Delinquency leaderboard by manager failed: {exc}')

	# ── By State (derived from property → state map) ──
	try:
		# Get ALL property totals (not limited) to aggregate by state
		state_sql = (
			f"SELECT {_quote_ident(prop_col)}::text AS prop, "
			f"SUM({total_expr}) AS total, "
			f"{unit_count_expr} AS cnt "
			f"FROM {DELINQUENCY_DRILL_VIEW}{where_sql} "
			f"GROUP BY {_quote_ident(prop_col)}::text "
			f"HAVING SUM({total_expr}) > 0"
		)
		state_totals = defaultdict(lambda: {'total': 0.0, 'count': 0})
		with connection.cursor() as cur:
			cur.execute(state_sql, filter_params)
			for row in cur.fetchall():
				prop_name, total, count = row
				if not prop_name or not prop_name.strip():
					continue
				state = _PROPERTY_STATE_MAP.get(prop_name.strip(), 'Unknown')
				state_totals[state]['total'] += float(total or 0)
				state_totals[state]['count'] += int(count or 0)

		sorted_states = sorted(state_totals.items(), key=lambda x: x[1]['total'], reverse=True)
		for state_name, data in sorted_states:
			result['by_state'].append({
				'name': state_name,
				'total': round(data['total'], 2),
				'count': data['count'],
			})
	except Exception as exc:
		print(f'Delinquency leaderboard by state failed: {exc}')

	return json.dumps(result)


def _fetch_prepaid_leaderboard(filter_clauses, filter_params, columns):
	"""Build leaderboard data for prepaid balances by property, state, and regional manager.

	Returns a JSON string with keys: by_property, by_state, by_manager.
	Each value is a list of dicts: [{name, total, count}, ...] ranked descending.
	"""
	import json
	from collections import defaultdict

	result = {
		'by_property': [],
		'by_state': [],
		'by_manager': [],
	}

	prop_col = _find_column_by_keywords(columns, ['property', 'name'])
	total_col = _find_column_by_keywords(columns, ['total', 'prepaid'])
	manager_col = _find_column_by_keywords(columns, ['regional', 'manager'])
	unit_col = (
		_find_exact_column(columns, 'Unit_Number/Name')
		or _find_column_by_keywords(columns, ['unit', 'number', 'name'])
		or _find_column_by_keywords(columns, ['unit', 'number'])
	)

	if not prop_col or not total_col:
		return json.dumps(result)

	where_sql = ''
	if filter_clauses:
		where_sql = ' WHERE ' + ' AND '.join(filter_clauses)

	total_expr = f"(NULLIF(REGEXP_REPLACE({_quote_ident(total_col)}::text, '[^0-9.\\-]', '', 'g'), ''))::numeric"
	unit_count_expr = f"COUNT(DISTINCT {_quote_ident(unit_col)})" if unit_col else "COUNT(*)"

	# ── By Property ──
	try:
		prop_sql = (
			f"SELECT {_quote_ident(prop_col)}::text AS prop, "
			f"SUM({total_expr}) AS total, "
			f"{unit_count_expr} AS cnt "
			f"FROM {DELINQUENCY_DRILL_VIEW}{where_sql} "
			f"GROUP BY {_quote_ident(prop_col)}::text "
			f"HAVING SUM({total_expr}) > 0 "
			f"ORDER BY total DESC"
		)
		with connection.cursor() as cur:
			cur.execute(prop_sql, filter_params)
			for row in cur.fetchall():
				name, total, count = row
				if name and name.strip():
					result['by_property'].append({
						'name': name.strip(),
						'total': round(float(total or 0), 2),
						'count': int(count or 0),
					})
	except Exception as exc:
		print(f'Prepaid leaderboard by property failed: {exc}')

	# ── By Regional Manager ──
	if manager_col:
		try:
			mgr_sql = (
				f"SELECT {_quote_ident(manager_col)}::text AS mgr, "
				f"SUM({total_expr}) AS total, "
				f"{unit_count_expr} AS cnt "
				f"FROM {DELINQUENCY_DRILL_VIEW}{where_sql} "
				f"AND {_quote_ident(manager_col)} IS NOT NULL "
				f"AND TRIM({_quote_ident(manager_col)}::text) <> '' "
				f"GROUP BY {_quote_ident(manager_col)}::text "
				f"HAVING SUM({total_expr}) > 0 "
				f"ORDER BY total DESC"
			)
			if not filter_clauses:
				mgr_sql = (
					f"SELECT {_quote_ident(manager_col)}::text AS mgr, "
					f"SUM({total_expr}) AS total, "
					f"{unit_count_expr} AS cnt "
					f"FROM {DELINQUENCY_DRILL_VIEW} "
					f"WHERE {_quote_ident(manager_col)} IS NOT NULL "
					f"AND TRIM({_quote_ident(manager_col)}::text) <> '' "
					f"GROUP BY {_quote_ident(manager_col)}::text "
					f"HAVING SUM({total_expr}) > 0 "
					f"ORDER BY total DESC"
				)
			with connection.cursor() as cur:
				cur.execute(mgr_sql, filter_params)
				for row in cur.fetchall():
					name, total, count = row
					if name and name.strip():
						result['by_manager'].append({
							'name': name.strip(),
							'total': round(float(total or 0), 2),
							'count': int(count or 0),
						})
		except Exception as exc:
			print(f'Prepaid leaderboard by manager failed: {exc}')

	# ── By State (derived from property → state map) ──
	try:
		state_sql = (
			f"SELECT {_quote_ident(prop_col)}::text AS prop, "
			f"SUM({total_expr}) AS total, "
			f"{unit_count_expr} AS cnt "
			f"FROM {DELINQUENCY_DRILL_VIEW}{where_sql} "
			f"GROUP BY {_quote_ident(prop_col)}::text "
			f"HAVING SUM({total_expr}) > 0"
		)
		state_totals = defaultdict(lambda: {'total': 0.0, 'count': 0})
		with connection.cursor() as cur:
			cur.execute(state_sql, filter_params)
			for row in cur.fetchall():
				prop_name, total, count = row
				if not prop_name or not prop_name.strip():
					continue
				state = _PROPERTY_STATE_MAP.get(prop_name.strip(), 'Unknown')
				state_totals[state]['total'] += float(total or 0)
				state_totals[state]['count'] += int(count or 0)

		sorted_states = sorted(state_totals.items(), key=lambda x: x[1]['total'], reverse=True)
		for state_name, data in sorted_states:
			result['by_state'].append({
				'name': state_name,
				'total': round(data['total'], 2),
				'count': data['count'],
			})
	except Exception as exc:
		print(f'Prepaid leaderboard by state failed: {exc}')

	return json.dumps(result)


def _safe_numeric_expr(col_name):
	"""Build a SQL expression that safely casts a column to numeric.
	Handles pure numeric columns, text with $, commas, and accounting-style
	negatives like (676.50) → -676.50."""
	ident = _quote_ident(col_name)
	# Strip $, strip commas, convert ( to -, strip )
	stripped = f"REPLACE(REPLACE(REPLACE(REPLACE({ident}::text, '$', ''), ',', ''), '(', '-'), ')', '')"
	return f"COALESCE(NULLIF(TRIM({stripped}), '')::numeric, 0)"


def _fetch_delinquency_trend(columns, filter_clauses, filter_params):
	"""Build trend chart data (monthly totals). Thread-safe."""
	from django.db import connection as _conn
	trend = {'labels': [], 'values': []}
	try:
		date_col = (
			_find_exact_column(columns, 'delinquent_as_of_date')
			or _find_exact_column(columns, 'delinquent_as_of')
			or _find_exact_column(columns, 'fiscal_as_of_month_year')
			or _find_column_by_keywords(columns, ['delinquent', 'as', 'of'])
			or _find_column_by_keywords(columns, ['fiscal', 'as', 'of'])
		)
		total_col = _find_column_by_keywords(columns, ['total', 'delinquent'])
		if not (date_col and total_col):
			return trend
		amt_as_of_col = _find_exact_column(columns, 'total_delinquent_as_of_date')
		trend_clauses = []
		trend_params = []
		param_idx = 0
		for clause in filter_clauses:
			placeholder_count = clause.count('%s')
			params_slice = filter_params[param_idx:param_idx + placeholder_count]
			param_idx += placeholder_count
			clause_lower = clause.lower()
			if 'fiscal as of month year' in clause_lower or 'date_trunc(' in clause_lower:
				continue
			trend_clauses.append(clause)
			trend_params.extend(params_slice)
		current_today = datetime.now().date()
		current_month_start = date(current_today.year, current_today.month, 1)
		trend_clauses.append(f"DATE_TRUNC('month', {_quote_ident(date_col)})::date < %s")
		trend_params.append(current_month_start)
		trend_where = f" WHERE {_quote_ident(date_col)} IS NOT NULL"
		if trend_clauses:
			trend_where += ' AND ' + ' AND '.join(trend_clauses)
		_trend_amt_col = amt_as_of_col or total_col
		_trend_amt_expr = _safe_numeric_expr(_trend_amt_col)
		trend_sql = (
			"SELECT month_start, SUM(total_sum) AS total_sum FROM ("
			f" SELECT DISTINCT ON (property_name, DATE_TRUNC('month', {_quote_ident(date_col)})::date) "
			f" property_name, DATE_TRUNC('month', {_quote_ident(date_col)})::date AS month_start, "
			f" {_trend_amt_expr} AS total_sum "
			f" FROM {DELINQUENCY_DRILL_VIEW}{trend_where} "
			f" ORDER BY property_name, month_start DESC) s "
			f"GROUP BY month_start ORDER BY month_start DESC LIMIT 6")
		with _conn.cursor() as cur:
			cur.execute(trend_sql, trend_params)
			trend_rows = list(cur.fetchall())[::-1]
			for r in trend_rows:
				m = r[0]
				val = r[1] or 0
				trend['labels'].append(m.strftime('%b-%Y') if hasattr(m, 'strftime') else str(m))
				trend['values'].append(float(val))
	except Exception as exc:
		print('Delinquency trend query failed:', exc)
	return trend


def _build_delinquency_drill_context(request):
	"""Build complete context for delinquency drill-through view."""
	from concurrent.futures import ThreadPoolExecutor
	import time as _t
	_timings = {}
	_t0 = _t.time()
	query_info = _prepare_delinquency_drill_query(request)
	_timings['prepare_query'] = _t.time() - _t0
	if query_info.get('error'):
		return query_info['error_context']

	columns = query_info['columns']
	display_columns = query_info['display_columns']
	alias_order = query_info['alias_order']
	select_parts = query_info['select_parts']
	filter_clauses = query_info['filter_clauses']
	filter_params = query_info['filter_params']
	active_filters = query_info['active_filters']
	filter_options = query_info['filter_options']
	rls_active = query_info.get('rls_active', False)
	allowed_numbers_info = query_info.get('allowed_numbers', [])
	allowed_names_info = query_info.get('allowed_names', [])
	no_access = rls_active and not (allowed_numbers_info or allowed_names_info)

	active_filters, filter_clauses, filter_params = _apply_default_delinquency_fiscal_filter(
		columns,
		filter_options,
		active_filters,
		filter_clauses,
		filter_params,
	)

	# --- Step 1: Run summary (needed for count, aged chart, YoY) ---
	_t_summary = _t.time()
	summary = _fetch_delinquency_summary(filter_clauses, filter_params, columns)

	# YoY comparison — prepare params now, execute in parallel below
	_fiscal_val = active_filters.get('fiscal_as_of_month_year', '')
	_yoy_ready = False
	_py_label = ''
	_py_clauses = []
	_py_params = []
	if _fiscal_val:
		try:
			_curr_date = _parse_fiscal_to_date(_fiscal_val)
			if _curr_date:
				_py_date = date(_curr_date.year - 1, _curr_date.month, 1)
				_py_label = _py_date.strftime('%b %Y')

				_fv = str(_fiscal_val).strip()
				if re.match(r'^\d{6}$', _fv):
					_py_fiscal_str = _fv[:2] + str(_py_date.year)
				elif re.match(r'^\d{4}-\d{2}', _fv):
					_py_fiscal_str = re.sub(r'^\d{4}', str(_py_date.year), _fv)
				else:
					_py_fiscal_str = re.sub(r'\d{4}', str(_py_date.year), _fv)

				_fiscal_col = None
				for _ff in DELINQUENCY_FILTER_FIELDS:
					if _ff['key'] == 'fiscal_as_of_month_year':
						if 'exact' in _ff:
							_fiscal_col = _find_exact_column(columns, _ff['exact'])
						else:
							_fiscal_col = _find_column_by_keywords(columns, _ff.get('keywords', []))
						break
				_delinq_date_col = (
					_find_exact_column(columns, 'delinquent_as_of_date')
					or _find_exact_column(columns, 'delinquent_as_of')
				)
				_fiscal_ident = _quote_ident(_fiscal_col) if _fiscal_col else None
				_date_ident = _quote_ident(_delinq_date_col) if _delinq_date_col else None
				_src_idx = 0
				for clause in filter_clauses:
					_n_ph = clause.count('%s')
					_clause_params = filter_params[_src_idx:_src_idx + _n_ph]
					if _fiscal_ident and _fiscal_ident in clause and '=' in clause and 'DATE_TRUNC' not in clause:
						_py_clauses.append(clause)
						_py_params.append(_py_fiscal_str)
					elif _date_ident and _date_ident in clause and 'DATE_TRUNC' in clause:
						_py_clauses.append(clause)
						_py_params.append(_py_date)
					else:
						_py_clauses.append(clause)
						_py_params.extend(_clause_params)
					_src_idx += _n_ph
				_yoy_ready = True
		except Exception as _del_yoy_ex:
			import traceback
			print('Delinquency YoY param preparation failed:', _del_yoy_ex)
			traceback.print_exc()
	_timings['summary_yoy_prep'] = _t.time() - _t_summary

	# Use COUNT(*) from summary for pagination (no separate count query)
	total_records = summary.get('total_record_count', 0)
	page_size = DELINQUENCY_DRILL_PAGE_SIZE
	page_param = request.GET.get('page') if hasattr(request, 'GET') else None
	try:
		requested_page = int(page_param) if page_param else 1
	except Exception:
		requested_page = 1
	if requested_page < 1:
		requested_page = 1
	if total_records:
		total_pages = (total_records + page_size - 1) // page_size
		page = min(requested_page, total_pages)
	else:
		total_pages = 1
		page = 1
	offset = (page - 1) * page_size if total_records else 0

	# --- Step 2: Run data query, trend chart, portfolio stats IN PARALLEL ---
	_t_parallel = _t.time()

	# Thread-safe wrapper: each thread gets its own DB connection
	def _run_in_thread(fn):
		from django.db import connections
		try:
			return fn()
		finally:
			connections.close_all()

	def _task_data_query():
		where_sql = ' WHERE ' + ' AND '.join(filter_clauses) if filter_clauses else ''
		order_alias = 'property_name' if 'property_name' in alias_order else (alias_order[0] if alias_order else None)
		data_sql = f"SELECT {', '.join(select_parts)} FROM {DELINQUENCY_DRILL_VIEW}{where_sql}"
		if order_alias:
			data_sql += f" ORDER BY {order_alias} NULLS LAST"
		data_sql += " LIMIT %s OFFSET %s"
		data_params = list(filter_params) + [page_size, offset]
		result = []
		if not no_access:
			try:
				with connection.cursor() as cur:
					cur.execute(data_sql, data_params)
					result = cur.fetchall()
			except Exception as exc:
				print('Delinquency drill-through data query failed:', exc)
		return result

	def _task_chart_data():
		try:
			_date_col = (
				_find_exact_column(columns, 'delinquent_as_of_date')
				or _find_exact_column(columns, 'delinquent_as_of')
				or _find_exact_column(columns, 'fiscal_as_of_month_year')
				or _find_column_by_keywords(columns, ['delinquent', 'as', 'of'])
				or _find_column_by_keywords(columns, ['fiscal', 'as', 'of'])
			)
			_total_col = _find_column_by_keywords(columns, ['total', 'delinquent'])
			_trend = {'labels': [], 'values': []}
			if _date_col and _total_col:
				_amt_as_of_col = _find_exact_column(columns, 'total_delinquent_as_of_date')
				_trend_clauses = []
				_trend_params = []
				_param_idx = 0
				for clause in filter_clauses:
					_ph_count = clause.count('%s')
					_params_slice = filter_params[_param_idx:_param_idx + _ph_count]
					_param_idx += _ph_count
					if 'fiscal as of month year' in clause.lower() or 'date_trunc(' in clause.lower():
						continue
					_trend_clauses.append(clause)
					_trend_params.extend(_params_slice)
				_today = datetime.now().date()
				_month_start = date(_today.year, _today.month, 1)
				_trend_clauses.append(f"DATE_TRUNC('month', {_quote_ident(_date_col)})::date < %s")
				_trend_params.append(_month_start)
				_trend_where = f" WHERE {_quote_ident(_date_col)} IS NOT NULL"
				if _trend_clauses:
					_trend_where += ' AND ' + ' AND '.join(_trend_clauses)
				_pick_col = _amt_as_of_col or _total_col
				_trend_sql = (
					"SELECT month_start, SUM(total_sum) AS total_sum FROM ("
					f" SELECT DISTINCT ON (property_name, DATE_TRUNC('month', {_quote_ident(_date_col)})::date)"
					f" property_name, DATE_TRUNC('month', {_quote_ident(_date_col)})::date AS month_start,"
					f" (NULLIF(REGEXP_REPLACE({_quote_ident(_pick_col)}::text, '[^0-9.\\-]', '', 'g'), ''))::numeric AS total_sum"
					f" FROM {DELINQUENCY_DRILL_VIEW}{_trend_where}"
					f" ORDER BY property_name, month_start DESC) s"
					" GROUP BY month_start ORDER BY month_start DESC LIMIT 6"
				)
				try:
					with connection.cursor() as cur:
						cur.execute(_trend_sql, _trend_params)
						for r in reversed(cur.fetchall()):
							m = r[0]
							_trend['labels'].append(m.strftime('%b-%Y') if hasattr(m, 'strftime') else str(m))
							_trend['values'].append(float(r[1] or 0))
				except Exception as exc:
					print('Delinquency trend query failed:', exc)
			_days_0_30_col = _find_exact_column(columns, '0-30 Days')
			_days_30_60_col = _find_exact_column(columns, '30-60 Days')
			_days_60_90_col = _find_exact_column(columns, '60-90 Days')
			_amt_as_of_col2 = _find_exact_column(columns, 'total_delinquent_as_of_date')
			_aged = {'labels': [], 'values': [], 'total': 0, 'month': ''}
			if _date_col and _amt_as_of_col2 and _days_0_30_col and _days_30_60_col and _days_60_90_col:
				_where_clause = ''
				if filter_clauses:
					_where_clause = ' AND ' + ' AND '.join(filter_clauses)
				_tc = _find_exact_column(columns, 'total_delinquent') or _find_exact_column(columns, 'total_delinquent_as_of_date')
				_total_expr = f"(NULLIF(REGEXP_REPLACE({_quote_ident(_tc)}::text, '[^0-9.\\-]', '', 'g'), ''))::numeric" if _tc else '0'
				_aged_sql = (
					"SELECT"
					f" MAX(DATE_TRUNC('month', {_quote_ident(_date_col)})::date) AS month_start,"
					f" SUM({_total_expr}) AS total_delinquent,"
					f" SUM((NULLIF(REGEXP_REPLACE({_quote_ident(_days_0_30_col)}::text, '[^0-9.\\-]', '', 'g'), ''))::numeric) AS days_0_30,"
					f" SUM((NULLIF(REGEXP_REPLACE({_quote_ident(_days_30_60_col)}::text, '[^0-9.\\-]', '', 'g'), ''))::numeric) AS days_30_60,"
					f" SUM((NULLIF(REGEXP_REPLACE({_quote_ident(_days_60_90_col)}::text, '[^0-9.\\-]', '', 'g'), ''))::numeric) AS days_60_90"
					f" FROM {DELINQUENCY_DRILL_VIEW}"
					f" WHERE {_quote_ident(_date_col)} IS NOT NULL{_where_clause}"
				)
				try:
					with connection.cursor() as cur:
						cur.execute(_aged_sql, list(filter_params))
						_aged_row = cur.fetchone()
						if _aged_row:
							_ms, _td, _d0, _d30, _d60 = _aged_row
							_aged['month'] = (
								_ms.strftime('%b-%Y') if hasattr(_ms, 'strftime') else str(_ms)
							) if _ms else (
								active_filters.get('fiscal_as_of_month_year') or summary.get('delinquency_as_of') or 'Latest'
							)
							_aged['total'] = float(_td or 0)
							_aged['labels'] = ['Total Delinquent', '0-30 Days', '30-60 Days', '60-90 Days']
							_aged['values'] = [float(_td or 0), float(_d0 or 0), float(_d30 or 0), float(_d60 or 0)]
				except Exception as exc:
					print('Delinquency aged receivables query failed:', exc)
			else:
				_aged = {
					'labels': ['Total Delinquent', '0-30 Days', '30-60 Days', '60-90 Days'],
					'values': [
						float(summary.get('total_delinquent') or 0),
						float(summary.get('days_0_30') or 0),
						float(summary.get('days_30_60') or 0),
						float(summary.get('days_60_90') or 0),
					],
					'total': float(summary.get('total_delinquent') or 0),
					'month': active_filters.get('fiscal_as_of_month_year') or summary.get('delinquency_as_of') or '',
				}
			return json.dumps({
				'trend': _trend,
				'aged': _aged,
				'label': active_filters.get('fiscal_as_of_month_year') or summary.get('delinquency_as_of') or '',
			})
		except Exception:
			return json.dumps({'trend': {'labels': [], 'values': []}, 'aged': {'labels': [], 'values': [], 'total': 0}, 'label': ''})

	def _task_leaderboard():
		try:
			return _fetch_delinquency_leaderboard(filter_clauses, filter_params, columns)
		except Exception:
			return json.dumps({'by_property': [], 'by_state': [], 'by_manager': []})

	def _task_prepaid_leaderboard():
		try:
			return _fetch_prepaid_leaderboard(filter_clauses, filter_params, columns)
		except Exception:
			return json.dumps({'by_property': [], 'by_state': [], 'by_manager': []})

	def _task_unit_count():
		try:
			_uc_sql = (
				"SELECT COUNT(*) FROM web_ai.total_unit_occupancy_drill_through"
				" WHERE property_name IS NOT NULL AND TRIM(property_name::text) <> ''"
			)
			_uc_params = []
			if rls_active and allowed_names_info:
				_uc_sql += f" AND property_name IN ({','.join(['%s'] * len(allowed_names_info))})"
				_uc_params.extend(allowed_names_info)
			elif rls_active and not allowed_names_info:
				return 0
			with connection.cursor() as cur:
				cur.execute(_uc_sql, _uc_params)
				return cur.fetchone()[0] or 0
		except Exception as _uc_ex:
			print('Delinquency unit count failed:', _uc_ex)
			return 0

	def _task_property_list():
		try:
			_pn_col = _find_column_by_keywords(columns, ['property', 'name'])
			if not _pn_col:
				return []
			_pn_ident = _quote_ident(_pn_col)
			_pl_sql = (
				f"SELECT DISTINCT {_pn_ident} FROM {DELINQUENCY_DRILL_VIEW}"
				f" WHERE {_pn_ident} IS NOT NULL AND TRIM({_pn_ident}::text) <> ''"
			)
			if filter_clauses:
				_pl_sql += ' AND ' + ' AND '.join(filter_clauses)
			_pl_sql += f" ORDER BY {_pn_ident}"
			with connection.cursor() as cur:
				cur.execute(_pl_sql, filter_params)
				return [r[0] for r in cur.fetchall()]
		except Exception:
			return []

	def _task_snapshot_dates():
		try:
			_ds_col = (
				_find_exact_column(columns, 'delinquent_as_of_date')
				or _find_exact_column(columns, 'delinquent_as_of')
			)
			if not _ds_col:
				return '[]'
			_sd_clauses = [c for c in filter_clauses if f'{_quote_ident(_ds_col)}::date = %s' not in c]
			_sd_params_skip = len(filter_clauses) - len(_sd_clauses)
			_sd_params = list(filter_params)
			if active_filters.get('snapshot_date') and _sd_params_skip > 0:
				_snap_val = datetime.strptime(active_filters['snapshot_date'], '%Y-%m-%d').date()
				for _ri in range(len(_sd_params) - 1, -1, -1):
					if _sd_params[_ri] == _snap_val:
						_sd_params.pop(_ri)
						break
			_sd_where = ' WHERE ' + ' AND '.join(_sd_clauses) if _sd_clauses else ''
			_sd_sql = f"SELECT DISTINCT {_quote_ident(_ds_col)}::date AS d FROM {DELINQUENCY_DRILL_VIEW}{_sd_where} ORDER BY d DESC"
			with connection.cursor() as cur:
				cur.execute(_sd_sql, _sd_params)
				_sd_rows = cur.fetchall()
			return json.dumps([r[0].strftime('%Y-%m-%d') for r in _sd_rows if r[0]])
		except Exception as _sd_ex:
			print('Snapshot dates query failed:', _sd_ex)
			return '[]'

	def _task_portfolio_stats():
		del_num_properties = 0
		del_unit_count = 0
		try:
			_del_olta = OlympusLeaseTrendAnalysis.objects.exclude(Q(investor__icontains='livcor'))
			if rls_active:
				if not (allowed_numbers_info or allowed_names_info):
					_del_olta = OlympusLeaseTrendAnalysis.objects.none()
				else:
					_del_rls_q = Q()
					if allowed_numbers_info:
						_del_rls_q |= Q(property_number__in=allowed_numbers_info)
					if allowed_names_info:
						_del_rls_q |= Q(property_name__in=allowed_names_info)
					_del_olta = _del_olta.filter(_del_rls_q)
			_del_snap = _del_olta.aggregate(latest=Max('snapshotdate'))['latest']
			if _del_snap:
				_del_agg = (
					_del_olta.filter(snapshotdate=_del_snap)
					.aggregate(prop_count=Count('property_number', distinct=True), total_u=Sum('total_units'))
				)
				del_num_properties = _del_agg.get('prop_count') or 0
				del_unit_count = int(_del_agg.get('total_u') or 0)
		except Exception as _del_pe:
			print('Delinquency portfolio stats failed:', _del_pe)
		return {'num_properties': del_num_properties, 'unit_count': del_unit_count}

	def _task_yoy():
		if not _yoy_ready:
			return {'yoy': {}, 'health': {}}
		try:
			_py_sum = _fetch_delinquency_summary(_py_clauses, _py_params, columns)
			print(f'Delinquency YoY result: prior_delinquent={_py_sum["total_delinquent"]}, prior_prepaid={_py_sum["total_prepaid"]}')
			return {'yoy_sum': _py_sum}
		except Exception as _yoy_ex:
			import traceback
			print('Delinquency YoY query failed:', _yoy_ex)
			traceback.print_exc()
			return {'yoy': {}, 'health': {}}

	with ThreadPoolExecutor(max_workers=9) as pool:
		fut_data = pool.submit(_run_in_thread, _task_data_query)
		fut_portfolio = pool.submit(_run_in_thread, _task_portfolio_stats)
		fut_yoy = pool.submit(_run_in_thread, _task_yoy)
		fut_chart = pool.submit(_run_in_thread, _task_chart_data)
		fut_leaderboard = pool.submit(_run_in_thread, _task_leaderboard)
		fut_prepaid_lb = pool.submit(_run_in_thread, _task_prepaid_leaderboard)
		fut_unit_count = pool.submit(_run_in_thread, _task_unit_count)
		fut_property_list = pool.submit(_run_in_thread, _task_property_list)
		fut_snapshot_dates = pool.submit(_run_in_thread, _task_snapshot_dates)

	result = fut_data.result()
	portfolio = fut_portfolio.result()
	_timings['parallel_all'] = _t.time() - _t_parallel

	# Process YoY results from parallel execution
	summary['yoy'] = {}
	summary['health'] = {}
	_yoy_result = fut_yoy.result()
	if 'yoy_sum' in _yoy_result:
		_py_sum = _yoy_result['yoy_sum']
		def _del_yoy(cur, prev):
			try:
				cur, prev = float(cur), float(prev)
				if prev == 0:
					return None
				pct = round(abs((cur - prev) / prev * 100), 1)
				c_str = f"${cur:,.2f}"
				p_str = f"${prev:,.2f}"
				return {'up': cur >= prev, 'pct': pct, 'curr': c_str, 'prior': p_str}
			except Exception:
				return None
		_td_yoy = _del_yoy(summary['total_delinquent'], _py_sum['total_delinquent'])
		_tp_yoy = _del_yoy(summary['total_prepaid'], _py_sum['total_prepaid'])
		summary['yoy'] = {
			'total_delinquent': _td_yoy,
			'total_prepaid': _tp_yoy,
			'py_label': _py_label,
		}
		if _td_yoy:
			summary['health']['total_delinquent'] = (
				'healthy' if not _td_yoy['up'] else ('watch' if _td_yoy['pct'] < 5 else 'alert')
			)
		if _tp_yoy:
			summary['health']['total_prepaid'] = (
				'healthy' if _tp_yoy['up'] else ('watch' if _tp_yoy['pct'] < 5 else 'alert')
			)

	chart_data = fut_chart.result()

	# Unpack portfolio stats
	del_num_properties = portfolio['num_properties']
	del_unit_count = portfolio['unit_count']
	summary['unit_count'] = del_unit_count

	rows = []
	available_aliases = set(alias_order)
	group_numeric_candidates = [
		'total_delinquent',
		'total_prepaid',
		'days_0_30',
		'days_30_60',
		'days_60_90',
		'days_90_plus',
	]
	detail_numeric_candidates = group_numeric_candidates + [
		'late_nsf_value',
		'prorate_credits',
		'deposits_held',
		'outstanding_deposit',
	]
	group_numeric_fields = [alias for alias in group_numeric_candidates if alias in available_aliases]
	detail_numeric_fields = [alias for alias in detail_numeric_candidates if alias in available_aliases]

	def _coerce_amount(value):
		if value is None:
			return 0.0
		if isinstance(value, Decimal):
			return float(value)
		if isinstance(value, (int, float)):
			return float(value)
		try:
			text = str(value).strip()
		except Exception:
			return 0.0
		if not text:
			return 0.0
		text = text.replace('$', '').replace(',', '').replace('\u00A0', '')
		if text.startswith('(') and text.endswith(')'):
			text = '-' + text[1:-1]
		try:
			return float(text)
		except Exception:
			return 0.0

	def _clean_text(value):
		return str(value).strip() if value is not None else ''

	group_map = OrderedDict()

	for raw in result:
		row_dict = dict(zip(alias_order, raw))
		formatted_cache = {}

		def get_formatted(alias_name):
			if alias_name not in formatted_cache:
				formatted_cache[alias_name] = _format_delinquency_value(alias_name, row_dict.get(alias_name))
			return formatted_cache[alias_name]

		rows.append([get_formatted(alias) for alias in alias_order])

		resident_display = None
		for candidate in ('unit_number_name', 'resident_name', 'resident', 'unit_number'):
			if candidate in available_aliases:
				candidate_value = get_formatted(candidate)
				if candidate_value and candidate_value != '--':
					resident_display = candidate_value
					break
		if not resident_display:
			resident_display = get_formatted('property_name') if 'property_name' in available_aliases else '--'

		resident_raw = None
		for candidate in ('unit_number_name', 'resident_name', 'resident', 'unit_number'):
			if candidate in available_aliases and row_dict.get(candidate):
				resident_raw = _clean_text(row_dict.get(candidate))
				break
		if not resident_raw:
			resident_raw = _clean_text(resident_display)

		property_display = get_formatted('property_name') if 'property_name' in available_aliases else '--'
		property_raw = _clean_text(row_dict.get('property_name')) if 'property_name' in available_aliases else _clean_text(property_display)

		group_key = f"{(resident_raw or '--').lower()}||{(property_raw or '').lower()}"
		if group_key not in group_map:
			group_map[group_key] = {
				'id': f"group_{len(group_map) + 1}",
				'resident': resident_display or '--',
				'property': property_display or '--',
				'rows': [],
				'status_set': set(),
				'notice_values': [],
				'totals': {alias: 0.0 for alias in group_numeric_fields},
			}
		group_ref = group_map[group_key]

		detail_entry = {}
		for alias in detail_numeric_fields:
			amount_value = _coerce_amount(row_dict.get(alias))
			detail_entry[alias] = round(amount_value, 2)
			if alias in group_numeric_fields:
				group_ref['totals'][alias] += amount_value

		for alias in ('code_description', 'delinquency_status', 'notice_date'):
			if alias in available_aliases:
				detail_entry[alias] = get_formatted(alias)
		for alias in ('unit_number', 'community'):
			if alias in available_aliases:
				detail_entry[alias] = get_formatted(alias)

		group_ref['rows'].append(detail_entry)

		status_val = detail_entry.get('delinquency_status')
		if status_val and status_val != '--':
			group_ref['status_set'].add(status_val)

		if 'notice_date' in available_aliases:
			notice_raw = row_dict.get('notice_date')
			if notice_raw:
				normalized_notice = None
				if isinstance(notice_raw, datetime):
					normalized_notice = notice_raw.date()
				elif isinstance(notice_raw, date):
					normalized_notice = notice_raw
				elif isinstance(notice_raw, str):
					for fmt in ('%Y-%m-%d', '%m/%d/%Y', '%b %d, %Y'):
						try:
							normalized_notice = datetime.strptime(notice_raw, fmt).date()
							break
						except Exception:
							continue
				if normalized_notice:
					group_ref['notice_values'].append(normalized_notice)

	groups = []
	for info in group_map.values():
		statuses = sorted([s for s in info['status_set'] if s])
		status_label = statuses[0] if len(statuses) == 1 else ('Multiple' if statuses else '--')
		group_data = {
			'id': info['id'],
			'resident': info['resident'] or '--',
			'property': info['property'] or '--',
			'status': status_label,
			'detail_rows': info['rows'],
			'entry_count': len(info['rows']),
		}
		for alias, total_value in info['totals'].items():
			group_data[alias] = round(total_value, 2)

		latest_notice_str = ''
		if info['notice_values']:
			try:
				latest_notice = max(info['notice_values'])
				latest_notice_str = latest_notice.strftime('%b %d, %Y')
			except Exception:
				latest_notice_str = str(max(info['notice_values']))
		group_data['latest_notice'] = latest_notice_str

		search_parts = [group_data['resident'], group_data['property'], ' '.join(statuses), latest_notice_str]
		for detail in info['rows']:
			for key in ('code_description', 'delinquency_status', 'notice_date', 'unit_number', 'community'):
				val = detail.get(key)
				if val and val != '--':
					search_parts.append(str(val))
		group_data['search_text'] = ' '.join(search_parts).lower()

		groups.append(group_data)

	group_count = len(groups)
	entry_count = sum(g['entry_count'] for g in groups)

	group_column_defs = [
		{'key': 'resident', 'label': 'Resident', 'sortable': True},
		{'key': 'property', 'label': 'Property', 'sortable': True},
		{'key': 'status', 'label': 'Delinquency Status', 'sortable': True},
	]
	for alias, label in [
		('total_delinquent', 'Total Delinquent'),
		('total_prepaid', 'Total Prepaid'),
		('days_0_30', '0-30 Days'),
		('days_30_60', '30-60 Days'),
		('days_60_90', '60-90 Days'),
		('days_90_plus', '90+ Days'),
	]:
		if alias in group_numeric_fields:
			group_column_defs.append({'key': alias, 'label': label, 'sortable': True, 'numeric': True})

	detail_column_defs = []
	for alias, label in [
		('code_description', 'Code Description'),
		('delinquency_status', 'Delinquency Status'),
	]:
		if alias in available_aliases:
			detail_column_defs.append({'key': alias, 'label': label})
	for alias, label in [
		('total_delinquent', 'Total Delinquent'),
		('total_prepaid', 'Total Prepaid'),
		('days_0_30', '0-30 Days'),
		('days_30_60', '30-60 Days'),
		('days_60_90', '60-90 Days'),
		('days_90_plus', '90+ Days'),
		('late_nsf_value', 'Late/NSF'),
		('prorate_credits', 'Prorate Credits'),
		('deposits_held', 'Deposits Held'),
		('outstanding_deposit', 'Outstanding Deposit'),
	]:
		if alias in detail_numeric_fields:
			detail_column_defs.append({'key': alias, 'label': label})
	for alias, label in [
		('notice_date', 'Notice Date'),
	]:
		if alias in available_aliases:
			detail_column_defs.append({'key': alias, 'label': label})

	start_index = offset + 1 if total_records and rows else 0
	end_index = offset + len(rows)
	if total_records and end_index > total_records:
		end_index = total_records

	base_query_pairs = []
	if hasattr(request.GET, 'lists'):
		for key, values in request.GET.lists():
			if key == 'page':
				continue
			for val in values:
				if val:
					base_query_pairs.append((key, val))
	
	dashboard_return_url = request.GET.get('return_url') or reverse('dashboard')
	if base_query_pairs:
		base_query_pairs.append(('return_url', dashboard_return_url))
	
	def build_page_url(pg):
		pairs = list(base_query_pairs)
		pairs.append(('page', pg))
		return f"{reverse('delinquency_drillthrough')}?{urlencode(pairs, doseq=True)}"
	
	prev_url = build_page_url(page - 1) if page > 1 else None
	next_url = build_page_url(page + 1) if page < total_pages else None

	export_pairs = list(base_query_pairs)
	export_base = reverse('delinquency_drillthrough_export')
	if export_pairs:
		export_url = f"{export_base}?{urlencode(export_pairs, doseq=True)}"
	else:
		export_url = export_base

	reset_base = reverse('delinquency_drillthrough')
	if request.GET.get('return_url'):
		drill_reset_url = f"{reset_base}?{urlencode({'return_url': request.GET.get('return_url')})}"
	else:
		drill_reset_url = reset_base

	filter_fields = [{'key': field['key'], 'label': field['label'], 'multi': field.get('multi', False)} for field in DELINQUENCY_FILTER_FIELDS]
	filter_blocks = []
	for field in filter_fields:
		key = field['key']
		is_multi = field.get('multi', False)
		filter_blocks.append({
			'key': key,
			'label': field['label'],
			'options': filter_options.get(key, []),
			'selected': active_filters.get(key, [] if is_multi else ''),
			'multi': is_multi,
		})

	chart_data = fut_chart.result()

	leaderboard_data = fut_leaderboard.result()
	prepaid_leaderboard_data = fut_prepaid_lb.result()

	# --- Subtitle: period display from fiscal filter ---
	_del_fiscal = active_filters.get('fiscal_as_of_month_year', '')
	del_period_display = ''
	if _del_fiscal:
		try:
			# Fiscal values are MMYYYY format (e.g. "012026") — parse to "Jan-2026"
			_del_mm = int(_del_fiscal[:2])
			_del_yyyy = _del_fiscal[2:]
			del_period_display = f"{date(int(_del_yyyy), _del_mm, 1).strftime('%b')}-{_del_yyyy}"
		except Exception:
			del_period_display = _del_fiscal

	# --- Subtitle: unit count from total_unit_occupancy_drill_through (matches dashboard) ---
	del_unit_count = fut_unit_count.result()
	summary['unit_count'] = del_unit_count
	_timings['total'] = _t.time() - _t0
	print(f"\n=== DELINQUENCY DRILLTHROUGH TIMINGS ===")
	for k, v in _timings.items():
		print(f"  {k}: {v:.2f}s")
	print("========================================\n")

	# --- Property list for modal ---
	property_list = fut_property_list.result()
	total_properties = len(property_list)

	# Fetch available daily snapshot dates for the selected fiscal month
	_snapshot_dates_json = fut_snapshot_dates.result()

	return {
		'table_columns': display_columns,
		'table_rows': rows,
		'metrics': summary,
		'filters': active_filters,
		'filter_options': filter_options,
		'filter_blocks': filter_blocks,
		'pagination': {
			'page': page,
			'total_pages': total_pages,
			'total_count': total_records,
			'start_index': start_index,
			'end_index': end_index,
			'has_prev': page > 1,
			'has_next': page < total_pages,
			'prev_url': prev_url,
			'next_url': next_url,
		},
		'dashboard_return_url': dashboard_return_url,
		'drill_reset_url': drill_reset_url,
		'export_url': export_url,
		'delinquency_group_columns': group_column_defs,
		'delinquency_detail_columns': detail_column_defs,
		'delinquency_groups_json': json.dumps(groups, default=str),
		'delinquency_group_columns_json': json.dumps(group_column_defs),
		'delinquency_detail_columns_json': json.dumps(detail_column_defs),
		'delinquency_group_count': group_count,
		'delinquency_entry_count': entry_count,
		'chart_data': chart_data,
		'leaderboard_data': leaderboard_data,
		'prepaid_leaderboard_data': prepaid_leaderboard_data,
		'rls_active': rls_active,
		'allowed_property_numbers': allowed_numbers_info,
		'allowed_property_names': allowed_names_info,
		'no_property_access': no_access,
		'period_display': del_period_display,
		'num_properties': del_num_properties,
		'property_list': property_list,
		'total_properties': total_properties,
		'snapshot_dates_json': _snapshot_dates_json,
		'selected_snapshot_date': active_filters.get('snapshot_date', ''),
	}


@login_required
def delinquency_drillthrough(request):
	"""Main delinquency drill-through view."""
	context = _build_delinquency_drill_context(request)
	context = _apply_sso_context(context, request)
	context['filter_fields'] = [{'key': field['key'], 'label': field['label'], 'multi': field.get('multi', False)} for field in DELINQUENCY_FILTER_FIELDS]
	context['page_title'] = 'Delinquency Drill-Through'
	context['drillthrough_page_title'] = 'Delinquency Drill-Through'
	context['row_limit'] = DELINQUENCY_DRILL_PAGE_SIZE
	context.setdefault('error', '')
	context.setdefault('export_url', '')
	
	return render(request, 'dashboard/delinquency_drillthrough.html', context)


@login_required
def delinquency_drillthrough_export(request):
	"""CSV export for delinquency drill-through."""
	query_info = _prepare_delinquency_drill_query(request)
	if query_info.get('error'):
		message = query_info['error_context'].get('error') if query_info.get('error_context') else 'The dataset is unavailable.'
		return HttpResponse(message or 'The dataset is unavailable.', status=400)

	alias_order = query_info['alias_order']
	select_parts = query_info['select_parts']
	if not alias_order or not select_parts:
		return HttpResponse('No columns are available for export.', status=400)

	filter_clauses = query_info['filter_clauses']
	filter_params = query_info['filter_params']
	display_columns = query_info['display_columns']
	columns = query_info['columns']
	filter_options = query_info.get('filter_options', {})
	active_filters = query_info.get('active_filters', {})
	active_filters, filter_clauses, filter_params = _apply_default_delinquency_fiscal_filter(
		columns,
		filter_options,
		active_filters,
		filter_clauses,
		filter_params,
	)

	where_sql = ' WHERE ' + ' AND '.join(filter_clauses) if filter_clauses else ''
	order_alias = 'property_name' if 'property_name' in alias_order else (alias_order[0] if alias_order else None)
	data_sql = f"SELECT {', '.join(select_parts)} FROM {DELINQUENCY_DRILL_VIEW}{where_sql}"
	if order_alias:
		data_sql += f" ORDER BY {order_alias} NULLS LAST"

	rows = []
	try:
		with connection.cursor() as cur:
			cur.execute(data_sql, list(filter_params))
			rows = cur.fetchall()
	except Exception as exc:
		print('Delinquency drill-through export failed:', exc)
		return HttpResponse('Failed to export data.', status=500)

	fmt = request.GET.get('format', 'csv').lower()
	timestamp = timezone.now().strftime('%Y%m%d_%H%M%S')

	if fmt == 'xlsx':
		import openpyxl
		from openpyxl.styles import Font, PatternFill, Alignment as XLAlign
		wb = openpyxl.Workbook()
		ws = wb.active
		ws.title = 'Delinquency'
		ws.append([col['label'] for col in display_columns])
		hdr_fill = PatternFill(start_color='0D766E', end_color='0D766E', fill_type='solid')
		hdr_font = Font(bold=True, color='FFFFFF')
		for cell in ws[1]:
			cell.fill = hdr_fill
			cell.font = hdr_font
			cell.alignment = XLAlign(horizontal='center')
		for raw in rows:
			row_dict = dict(zip(alias_order, raw))
			ws.append([_format_delinquency_value(alias, row_dict.get(alias)) for alias in alias_order])
		for col in ws.columns:
			max_len = max((len(str(cell.value or '')) for cell in col), default=10)
			ws.column_dimensions[col[0].column_letter].width = min(max_len + 2, 40)
		filename = f"delinquency_drillthrough_{timestamp}.xlsx"
		response = HttpResponse(
			content_type='application/vnd.openxmlformats-officedocument.spreadsheetml.sheet'
		)
		response['Content-Disposition'] = f'attachment; filename="{filename}"'
		wb.save(response)
		return response

	filename = f"delinquency_drillthrough_{timestamp}.csv"
	response = HttpResponse(content_type='text/csv')
	response['Content-Disposition'] = f'attachment; filename="{filename}"'

	writer = csv.writer(response)
	writer.writerow([col['label'] for col in display_columns])
	for raw in rows:
		row_dict = dict(zip(alias_order, raw))
		writer.writerow([_format_delinquency_value(alias, row_dict.get(alias)) for alias in alias_order])

	return response


# ============================================================================
# SERVICE REQUEST DRILL-THROUGH VIEWS
# ============================================================================

SERVICE_REQUEST_DRILL_VIEW = 'web_ai.service_request_drill_through'
SERVICE_REQUEST_DRILL_PAGE_SIZE = 500

SERVICE_REQUEST_FILTER_FIELDS = [
	{'key': 'property_name', 'label': 'Property', 'keywords': ['property', 'name'], 'multi': True},
	{'key': 'regional_manager', 'label': 'Regional Manager', 'keywords': ['regional', 'area', 'manager'], 'multi': True},
	{'key': 'regional_vp', 'label': 'Regional VP | Sr. VP', 'keywords': ['regional', 'vp'], 'multi': True},
	{'key': 'investor', 'label': 'Investor', 'keywords': ['investor'], 'multi': True},
]

SERVICE_REQUEST_TABLE_FIELDS = [
	{'key': 'property_name', 'label': 'Property Name', 'keywords': ['property', 'name']},
	{'key': 'request_number', 'label': 'Request Number', 'keywords': ['request', 'number']},
	{'key': 'unit_number', 'label': 'Unit Number', 'keywords': ['unit', 'number']},
	{'key': 'created_date', 'label': 'Created Date', 'keywords': ['created', 'date']},
	{'key': 'completed_date_time', 'label': 'Completed Date', 'keywords': ['completed', 'date']},
	{'key': 'days_open', 'label': 'Days Open', 'keywords': ['days', 'open']},
	{'key': 'requestor', 'label': 'Requestor', 'keywords': ['requestor']},
	{'key': 'category', 'label': 'Category', 'keywords': ['category']},
	{'key': 'item', 'label': 'Item', 'keywords': ['item']},
	{'key': 'issue', 'label': 'Issue', 'keywords': ['issue']},
	{'key': 'assigned_to', 'label': 'Assigned To', 'keywords': ['assigned', 'to']},
	{'key': 'status', 'label': 'Status', 'keywords': ['status']},
	{'key': 'regional_area_manager', 'label': 'Regional Area Manager', 'keywords': ['regional', 'area', 'manager']},
	{'key': 'regional_vp', 'label': 'Regional VP | Sr. VP', 'exact': 'Regional VP  | Sr. VP'},
	{'key': 'investor', 'label': 'Investor', 'keywords': ['investor']},
]

SERVICE_REQUEST_DATE_FIELDS = {'created_date', 'completed_date_time'}


def _get_service_request_drill_columns():
	"""Get all columns from the service request drill-through materialized view."""
	columns = []
	try:
		with connection.cursor() as cur:
			cur.execute(
				"""
				SELECT column_name
				FROM information_schema.columns
				WHERE table_schema = %s AND table_name = %s
				ORDER BY ordinal_position
				""",
				['web_ai', 'service_request_drill_through']
			)
			columns = [row[0] for row in cur.fetchall()]
	except Exception as exc:
		print('Service request drill-through column introspection failed:', exc)

	if columns:
		return columns

	try:
		with connection.cursor() as cur:
			cur.execute(
				"""
				SELECT attname
				FROM pg_attribute
				WHERE attrelid = 'web_ai.service_request_drill_through'::regclass
				  AND attnum > 0
				  AND NOT attisdropped
				ORDER BY attnum
				"""
			)
			columns = [row[0] for row in cur.fetchall()]
	except Exception as exc:
		print('Service request drill-through pg_attribute introspection failed:', exc)
	return columns


def _format_service_request_value(alias, value):
	"""Format service request drill-through values for display."""
	if value is None:
		return '--'
	if isinstance(value, (datetime, date)):
		return value.strftime('%b %d, %Y')
	if alias in SERVICE_REQUEST_DATE_FIELDS:
		try:
			parsed = datetime.strptime(str(value), '%Y-%m-%d').date()
			return parsed.strftime('%b %d, %Y')
		except Exception:
			return str(value)
	text = str(value).strip()
	return text or '--'


def _fetch_service_request_filter_options(
	columns,
	*,
	property_number_col=None,
	property_name_col=None,
	community_col=None,
	allowed_numbers=None,
	allowed_names=None,
):
	"""Fetch distinct filter options for service request drill-through filters."""
	options = {}

	allowed_numbers = list(allowed_numbers or [])
	allowed_names = [str(name).strip() for name in (allowed_names or []) if name]

	restrict_clauses = []
	restrict_params = []
	if allowed_numbers and property_number_col:
		number_params = [str(num) for num in allowed_numbers]
		placeholders = ','.join(['%s'] * len(number_params))
		restrict_clauses.append(f"TRIM({_quote_ident(property_number_col)}::text) IN ({placeholders})")
		restrict_params.extend(number_params)
	elif allowed_numbers and community_col:
		number_params = [f"{num}-%" for num in allowed_numbers]
		community_ident = _quote_ident(community_col)
		clause = ' OR '.join([f"TRIM({community_ident}::text) ILIKE %s" for _ in number_params])
		restrict_clauses.append('(' + clause + ')')
		restrict_params.extend(number_params)
	if allowed_names and property_name_col:
		name_params = [str(name) for name in allowed_names]
		placeholders = ','.join(['%s'] * len(name_params))
		restrict_clauses.append(f"TRIM({_quote_ident(property_name_col)}::text) IN ({placeholders})")
		restrict_params.extend(name_params)

	rls_active = bool(allowed_numbers or allowed_names)
	if rls_active and not restrict_clauses:
		restrict_clauses = ['1=0']

	restrict_sql = ''
	if restrict_clauses:
		if restrict_clauses == ['1=0']:
			restrict_sql = ' AND 1=0'
		else:
			restrict_sql = ' AND (' + ' OR '.join(restrict_clauses) + ')'

	for field in SERVICE_REQUEST_FILTER_FIELDS:
		if 'exact' in field:
			col = _find_exact_column(columns, field['exact'])
		else:
			col = _find_column_by_keywords(columns, field.get('keywords', []))
		if not col:
			options[field['key']] = []
			continue
		ident = _quote_ident(col)
		# For community options, exclude LivCor-owned properties
		livcor_sql = ''
		if field['key'] == 'community':
			investor_col = _find_column_by_keywords(columns, ['investor'])
			if investor_col:
				inv_ident = _quote_ident(investor_col)
				livcor_sql = (
					f" AND ({inv_ident} IS NULL OR "
					f"({inv_ident}::text NOT ILIKE '%BLACKSTONE/LIVCOR%' "
					f"AND {inv_ident}::text NOT ILIKE '%LIVCOR%'))"
				)
		sql = (
			f"SELECT DISTINCT {ident} FROM {SERVICE_REQUEST_DRILL_VIEW} "
			f"WHERE {ident} IS NOT NULL AND TRIM({ident}::text) <> ''{restrict_sql}{livcor_sql} "
			f"ORDER BY {ident} ASC LIMIT 400"
		)
		try:
			with connection.cursor() as cur:
				params = list(restrict_params)
				if params:
					cur.execute(sql, params)
				else:
					cur.execute(sql)
				vals = [row[0] for row in cur.fetchall()]
		except Exception as exc:
			print(f"Service request drill filter options failed for {field['key']}:", exc)
			vals = []
		if field['key'] == 'investor':
			vals = [v for v in vals if str(v).upper() not in ['BLACKSTONE/LIVCOR', 'LIVCOR']]
		options[field['key']] = [str(v).strip() for v in vals if v]
	return options


def _fetch_service_request_summary(filter_clauses, filter_params, columns, dedup_source_sql=None):
	"""Calculate summary metrics for service request drill-through."""
	summary = {
		'total_requests': 0,
		'completed_percentage': 0,
		'avg_time_spent': 0,
		'completed_mobile_percentage': 0,
	}

	# Create local copies of filter clauses and params for use throughout function
	local_clauses = list(filter_clauses) if filter_clauses else []
	local_params = list(filter_params) if filter_params else []

	if dedup_source_sql:
		source_sql = dedup_source_sql
	else:
		source_sql = f"SELECT DISTINCT * FROM {SERVICE_REQUEST_DRILL_VIEW}"
		if local_clauses:
			source_sql += ' WHERE ' + ' AND '.join(local_clauses)

	# Find relevant columns
	status_col = _find_column_by_keywords(columns, ['status'])
	completed_date_col = _find_column_by_keywords(columns, ['completed', 'date'])
	avg_time_spent_col = _find_column_by_keywords(columns, ['avg', 'time', 'spent'])

	sql_parts = []
	sql_parts.append("COUNT(*) AS total_requests")
	
	# Calculate completion percentage
	if completed_date_col:
		sql_parts.append(f"SUM(CASE WHEN {_quote_ident(completed_date_col)} IS NOT NULL THEN 1 ELSE 0 END) AS completed_count")
	elif status_col:
		sql_parts.append(f"SUM(CASE WHEN {_quote_ident(status_col)}::text ILIKE '%complete%' THEN 1 ELSE 0 END) AS completed_count")
	
	# Average time spent (from avg_time_spent column or days_open)
	if avg_time_spent_col:
		sql_parts.append(f"AVG(CASE WHEN {_quote_ident(avg_time_spent_col)} IS NOT NULL THEN {_quote_ident(avg_time_spent_col)} ELSE NULL END) AS avg_time")
	else:
		days_open_col = _find_column_by_keywords(columns, ['days', 'open'])
		if days_open_col:
			sql_parts.append(f"AVG(CASE WHEN {_quote_ident(days_open_col)} IS NOT NULL THEN {_quote_ident(days_open_col)} ELSE NULL END) AS avg_time")

	if sql_parts:

		sql = f"SELECT {', '.join(sql_parts)} FROM ({source_sql}) sr"

		try:
			with connection.cursor() as cur:
				cur.execute(sql, local_params)
				row = cur.fetchone()
				col_names = [desc[0] for desc in cur.description]
				data = dict(zip(col_names, row if row else []))
		except Exception as exc:
			print('Service request drill summary query failed:', exc)
			data = {}
	else:
		data = {}

	total = data.get('total_requests') or 0
	completed = data.get('completed_count') or 0
	
	summary['total_requests'] = total
	summary['completed_percentage'] = round((completed / total * 100) if total else 0, 0)
	summary['avg_time_spent'] = round(data.get('avg_time') or 0, 2)
	
	# Calculate mobile percentage using completing_system CONTAINSSTRING logic
	# DAX formula: CONTAINSSTRING(lower(completing_system), "facilities plus")
	completing_system_col = _find_column_by_keywords(columns, ['completing', 'system'])
	unique_key_col = _find_column_by_keywords(columns, ['unique', 'key'])
	
	if completing_system_col and unique_key_col:
		# Note: %% is used to escape % in psycopg2/Django SQL (% is parameter placeholder)
		mobile_sql = f"""
			SELECT 
				COUNT(DISTINCT {_quote_ident(unique_key_col)}) as total_unique,
				COUNT(DISTINCT CASE 
					WHEN LOWER({_quote_ident(completing_system_col)}::text) LIKE '%%facilities plus%%' 
					THEN {_quote_ident(unique_key_col)} 
				END) as mobile_unique
			FROM ({source_sql}) sr
		"""
		
		try:
			with connection.cursor() as cur:
				cur.execute(mobile_sql, local_params)
				mobile_row = cur.fetchone()
				total_unique = mobile_row[0] or 0
				mobile_unique = mobile_row[1] or 0
				summary['completed_mobile_percentage'] = round((mobile_unique / total_unique * 100) if total_unique else 0, 0)
		except Exception as exc:
			print('Service request mobile percentage calculation failed:', exc)
			summary['completed_mobile_percentage'] = 0
	else:
		summary['completed_mobile_percentage'] = 0

	return summary


def _fetch_service_request_chart_data(columns, filter_clauses, filter_params, dedup_source_sql=None):
		"""Assemble chart payload for service request drill-through charts."""
		chart_payload = {
			'category_breakdown': {
				'labels': [],
				'values': []
			},
			'move_in_within_five_days': {
				'labels': [],
				'values': []
			}
		}
		category_col = _find_column_by_keywords(columns, ['category'])
		created_col = _find_column_by_keywords(columns, ['created', 'date']) or _find_column_by_keywords(columns, ['created'])
		move_in_col = (
			_find_column_by_keywords(columns, ['move', 'in', 'date'])
			or _find_exact_column(columns, 'Move In Date')
			or _find_exact_column(columns, 'Move-In Date')
			or _find_exact_column(columns, 'Move-in Date')
			or _find_exact_column(columns, 'move_in_date')
			or _find_exact_column(columns, 'Move In Date Time')
			or _find_exact_column(columns, 'move_in_date_time')
			or _find_column_by_keywords(columns, ['move', 'in'])
		)

		if dedup_source_sql:
			base_sql = dedup_source_sql
		else:
			base_sql = f"SELECT DISTINCT * FROM {SERVICE_REQUEST_DRILL_VIEW}"
			if filter_clauses:
				base_sql += ' WHERE ' + ' AND '.join(filter_clauses)

		has_data = False

		if category_col:
			cat_ident = _quote_ident(category_col)
			category_sql = (
				"SELECT "
				f"{cat_ident} AS category_label, COUNT(*)::bigint AS total_count "
				f"FROM ({base_sql}) sr "
				f"WHERE {cat_ident} IS NOT NULL AND TRIM({cat_ident}::text) <> '' "
				f"GROUP BY {cat_ident} "
				"ORDER BY total_count DESC LIMIT 12"
			)
			try:
				with connection.cursor() as cur:
					cur.execute(category_sql, filter_params)
					rows = cur.fetchall()
					for label, total in rows:
						chart_payload['category_breakdown']['labels'].append(str(label))
						chart_payload['category_breakdown']['values'].append(float(total or 0))
					if rows:
						has_data = True
			except Exception as exc:
				print('Service request category chart query failed:', exc)

		if category_col and created_col and move_in_col:
			cat_ident = _quote_ident(category_col)
			created_ident = _quote_ident(created_col)
			move_in_ident = _quote_ident(move_in_col)
			move_sql = (
				"SELECT "
				f"{cat_ident} AS category_label, COUNT(*)::bigint AS total_count "
				f"FROM ({base_sql}) sr "
				f"WHERE {cat_ident} IS NOT NULL AND TRIM({cat_ident}::text) <> '' "
				f"AND {created_ident} IS NOT NULL AND {move_in_ident} IS NOT NULL "
				f"AND ABS(({created_ident}::date - {move_in_ident}::date)) <= 5 "
				f"GROUP BY {cat_ident} "
				"ORDER BY total_count DESC LIMIT 12"
			)
			try:
				with connection.cursor() as cur:
					cur.execute(move_sql, filter_params)
					rows = cur.fetchall()
					for label, total in rows:
						chart_payload['move_in_within_five_days']['labels'].append(str(label))
						chart_payload['move_in_within_five_days']['values'].append(float(total or 0))
					if rows:
						has_data = True
			except Exception as exc:
				print('Service request move-in chart query failed:', exc)

		return json.dumps(chart_payload), has_data


def _prepare_service_request_drill_query(request):
	"""Prepare service request drill-through query components."""
	columns = _get_service_request_drill_columns()
	if not columns:
		return {
			'error': True,
			'error_context': {
				'table_columns': [],
				'table_rows': [],
				'metrics': {},
				'filter_options': {},
				'filters': {},
				'criteria': 'created',
				'error': 'The service request drill-through view is currently unavailable.',
			},
		}

	_apply_sso_context({}, request)
	allowed_property_numbers, allowed_property_names = _get_user_property_access(request)
	if allowed_property_numbers is None and allowed_property_names is None:
		allowed_numbers = []
		allowed_names = []
		rls_active = False
	else:
		allowed_numbers_set = set()
		for num in (allowed_property_numbers or []):
			try:
				if num is None:
					continue
				allowed_numbers_set.add(int(num))
			except (TypeError, ValueError):
				continue
		allowed_numbers = sorted(allowed_numbers_set)
		allowed_names = sorted({str(name).strip() for name in (allowed_property_names or []) if name and str(name).strip()})
		rls_active = True

	select_parts = []
	display_columns = []
	alias_order = []
	alias_to_source = {}
	
	for field in SERVICE_REQUEST_TABLE_FIELDS:
		col = None
		if 'exact' in field:
			col = _find_exact_column(columns, field['exact'])
		if not col and 'keywords' in field:
			col = _find_column_by_keywords(columns, field['keywords'])
		if not col:
			continue
		alias = field['key']
		alias_to_source[alias] = col
		alias_order.append(alias)
		display_columns.append({'key': alias, 'label': field['label']})
		quoted_alias = _quote_ident(alias) if alias and alias[0].isdigit() else alias
		select_parts.append(f"{_quote_ident(col)} AS {quoted_alias}")

	property_number_col = (
		_find_exact_column(columns, 'property_number')
		or _find_column_by_keywords(columns, ['property', 'number'])
	)
	property_name_col = (
		_find_exact_column(columns, 'property_name')
		or _find_column_by_keywords(columns, ['property', 'name'])
	)
	community_col = _find_column_by_keywords(columns, ['community'])

	filter_options = _fetch_service_request_filter_options(
		columns,
		property_number_col=property_number_col,
		property_name_col=property_name_col,
		community_col=community_col,
		allowed_numbers=allowed_numbers,
		allowed_names=allowed_names,
	)

	if not select_parts:
		return {
			'error': True,
			'error_context': {
				'table_columns': [],
				'table_rows': [],
				'metrics': {},
				'filter_options': filter_options,
				'filters': {},
				'error': 'No recognizable columns were found for the service request drill-through dataset.',
			},
		}

	dedup_columns = []
	dedup_seen = set()
	for src in alias_to_source.values():
		if src and src not in dedup_seen:
			dedup_columns.append(src)
			dedup_seen.add(src)

	request_number_col = _find_column_by_keywords(columns, ['request', 'number'])
	unique_key_col = _find_column_by_keywords(columns, ['unique', 'key'])
	category_col = _find_column_by_keywords(columns, ['category'])
	item_col = _find_column_by_keywords(columns, ['item'])
	created_col = _find_column_by_keywords(columns, ['created', 'date']) or _find_column_by_keywords(columns, ['created'])
	completed_col = _find_column_by_keywords(columns, ['completed', 'date']) or _find_column_by_keywords(columns, ['completed'])
	move_in_col = (_find_column_by_keywords(columns, ['move', 'in', 'date'])
		or _find_exact_column(columns, 'Move In Date')
		or _find_exact_column(columns, 'Move-In Date')
		or _find_exact_column(columns, 'Move-in Date')
		or _find_exact_column(columns, 'move_in_date')
		or _find_exact_column(columns, 'Move In Date Time')
		or _find_exact_column(columns, 'move_in_date_time')
		or _find_column_by_keywords(columns, ['move', 'in']))
	avg_time_spent_col = _find_column_by_keywords(columns, ['avg', 'time', 'spent'])
	completing_system_col = _find_column_by_keywords(columns, ['completing', 'system'])
	investor_col = _find_column_by_keywords(columns, ['investor'])

	for extra in [
		property_number_col,
		property_name_col,
		community_col,
		request_number_col,
		unique_key_col,
		category_col,
		item_col,
		created_col,
		completed_col,
		move_in_col,
		avg_time_spent_col,
		completing_system_col,
		investor_col,
	]:
		if extra and extra not in dedup_seen:
			dedup_columns.append(extra)
			dedup_seen.add(extra)

	filter_clauses = []
	filter_params = []
	active_filters = {}

	property_filter_clauses = []
	property_filter_params = []
	if allowed_numbers and property_number_col:
		number_params = [str(num) for num in allowed_numbers]
		placeholders = ','.join(['%s'] * len(number_params))
		property_filter_clauses.append(f"TRIM({_quote_ident(property_number_col)}::text) IN ({placeholders})")
		property_filter_params.extend(number_params)
	elif allowed_numbers and community_col:
		number_params = [f"{num}-%" for num in allowed_numbers]
		community_ident = _quote_ident(community_col)
		clause = ' OR '.join([f"TRIM({community_ident}::text) ILIKE %s" for _ in number_params])
		property_filter_clauses.append('(' + clause + ')')
		property_filter_params.extend(number_params)
	if allowed_names and property_name_col:
		name_params = [str(name) for name in allowed_names]
		placeholders = ','.join(['%s'] * len(name_params))
		property_filter_clauses.append(f"TRIM({_quote_ident(property_name_col)}::text) IN ({placeholders})")
		property_filter_params.extend(name_params)

	if rls_active:
		if property_filter_clauses:
			filter_clauses.append('(' + ' OR '.join(property_filter_clauses) + ')')
			filter_params.extend(property_filter_params)
		else:
			filter_clauses.append('1=0')
	
	# Exclude Livcor properties
	if investor_col:
		investor_ident = _quote_ident(investor_col)
		filter_clauses.append(f"({investor_ident} IS NULL OR ({investor_ident}::text NOT ILIKE %s AND {investor_ident}::text NOT ILIKE %s))")
		filter_params.extend(['%BLACKSTONE/LIVCOR%', '%LIVCOR%'])

	# Exclude Canceled service requests from all totals
	status_col = _find_column_by_keywords(columns, ['status'])
	if status_col:
		status_ident = _quote_ident(status_col)
		filter_clauses.append(f"({status_ident} IS NULL OR {status_ident}::text NOT ILIKE %s)")
		filter_params.append('Canceled')
	
	# Handle criteria filter (created vs completed)
	criteria = request.GET.get('criteria', 'created').strip().lower()
	if criteria not in ['created', 'completed']:
		criteria = 'created'
	active_filters['criteria'] = criteria

	# Handle date range filters
	start_date = request.GET.get('start_date', '').strip()
	end_date = request.GET.get('end_date', '').strip()
	
	if criteria == 'created':
		date_col = _find_column_by_keywords(columns, ['created', 'date'])
	else:
		date_col = _find_column_by_keywords(columns, ['completed', 'date'])
	
	if date_col:
		# If no dates provided, default to current month's data up to latest available date
		if not start_date and not end_date:
			from datetime import date as _date
			today = _date.today()
			first_of_month = _date(today.year, today.month, 1)
			# Query the latest available date for this column within current month
			max_sql = f"SELECT MAX({_quote_ident(date_col)}) FROM {SERVICE_REQUEST_DRILL_VIEW} WHERE {_quote_ident(date_col)} >= %s"
			try:
				with connection.cursor() as cur:
					cur.execute(max_sql, [first_of_month])
					max_row = cur.fetchone()
					max_val = max_row[0] if max_row else None
			except Exception:
				max_val = None
			# Determine end_date: use max_val if present and not in the future, otherwise use today
			if max_val:
				# max_val may be date or datetime
				try:
					max_date_only = max_val.date()
				except Exception:
					max_date_only = max_val
				if max_date_only and max_date_only <= today:
					end_date_eff = max_date_only
				else:
					end_date_eff = today
			else:
				end_date_eff = today
			# Format as ISO date strings
			start_date = first_of_month.isoformat()
			end_date = end_date_eff.isoformat()
			filter_clauses.append(f"{_quote_ident(date_col)} >= %s")
			filter_params.append(start_date)
			active_filters['start_date'] = start_date
			filter_clauses.append(f"{_quote_ident(date_col)} <= %s")
			filter_params.append(end_date)
			active_filters['end_date'] = end_date
		else:
			if start_date:
				filter_clauses.append(f"{_quote_ident(date_col)} >= %s")
				filter_params.append(start_date)
				active_filters['start_date'] = start_date
			if end_date:
				filter_clauses.append(f"{_quote_ident(date_col)} <= %s")
				filter_params.append(end_date)
				active_filters['end_date'] = end_date
	
	for field in SERVICE_REQUEST_FILTER_FIELDS:
		values = _extract_filter_list(request, request.GET, field['key'])
		clean = [v.strip() for v in values if v and v.strip() and v.strip().lower() != 'all'] if values else []
		if field.get('multi'):
			active_filters[field['key']] = clean
		else:
			active_filters[field['key']] = values[0] if values else ''
		if not clean:
			continue
		if 'exact' in field:
			col = _find_exact_column(columns, field['exact'])
		else:
			col = _find_column_by_keywords(columns, field.get('keywords', []))
		if not col:
			continue
		clause_parts = []
		for val in clean:
			clause_parts.append(f"{_quote_ident(col)} ILIKE %s")
			filter_params.append(f"%{val}%")
		if clause_parts:
			filter_clauses.append('(' + ' OR '.join(clause_parts) + ')')
	
	# Handle drill_category filter for table filtering
	drill_category = request.GET.get('drill_category', '').strip()
	if drill_category:
		category_col = _find_column_by_keywords(columns, ['category'])
		if category_col:
			filter_clauses.append(f"{_quote_ident(category_col)} ILIKE %s")
			filter_params.append(f"%{drill_category}%")
			active_filters['drill_category'] = drill_category

	# Exclude Livcor unless user explicitly selected it
	if investor_col:
		inv_selected = active_filters.get('investor', [])
		inv_selected_upper = [str(v).upper() for v in inv_selected] if inv_selected else []
		livcor_selected = any(x in inv_selected_upper for x in ['BLACKSTONE/LIVCOR', 'LIVCOR'])
		if not livcor_selected:
			inv_ident = _quote_ident(investor_col)
			filter_clauses.append(f"({inv_ident} IS NULL OR ({inv_ident}::text NOT ILIKE %s AND {inv_ident}::text NOT ILIKE %s))")
			filter_params.extend(['%BLACKSTONE/LIVCOR%', '%LIVCOR%'])

	return {
		'error': False,
		'columns': columns,
		'display_columns': display_columns,
		'alias_order': alias_order,
		'alias_to_source': alias_to_source,
		'dedup_columns': dedup_columns,
		'select_parts': select_parts,
		'filter_clauses': filter_clauses,
		'filter_params': filter_params,
		'active_filters': active_filters,
		'filter_options': filter_options,
		'rls_active': rls_active,
		'allowed_numbers': allowed_numbers,
		'allowed_names': allowed_names,
	}


def _build_service_request_drill_context(request):
	"""Build complete context for service request drill-through view."""
	query_info = _prepare_service_request_drill_query(request)
	if query_info.get('error'):
		return query_info['error_context']

	columns = query_info['columns']
	display_columns = query_info['display_columns']
	alias_order = query_info['alias_order']
	select_parts = query_info['select_parts']
	filter_clauses = query_info['filter_clauses']
	filter_params = query_info['filter_params']
	active_filters = query_info['active_filters']
	filter_options = query_info['filter_options']
	dedup_columns = query_info.get('dedup_columns', [])
	rls_active = query_info.get('rls_active', False)
	allowed_numbers_info = query_info.get('allowed_numbers', [])
	allowed_names_info = query_info.get('allowed_names', [])
	no_access = rls_active and not (allowed_numbers_info or allowed_names_info)
	distinct_column_idents = [_quote_ident(col) for col in dedup_columns if col]
	if distinct_column_idents:
		dedup_source_sql = (
			f"SELECT DISTINCT {', '.join(distinct_column_idents)} FROM {SERVICE_REQUEST_DRILL_VIEW}"
		)
	else:
		dedup_source_sql = f"SELECT DISTINCT * FROM {SERVICE_REQUEST_DRILL_VIEW}"
	if filter_clauses:
		dedup_source_sql += ' WHERE ' + ' AND '.join(filter_clauses)

	summary = _fetch_service_request_summary(filter_clauses, filter_params, columns, dedup_source_sql)
	chart_data, chart_has_data = _fetch_service_request_chart_data(columns, filter_clauses, filter_params, dedup_source_sql)
	
	# Count total matching records for pagination
	count_sql = f"SELECT COUNT(*) FROM ({dedup_source_sql}) distinct_rows"
	
	try:
		with connection.cursor() as cur:
			cur.execute(count_sql, filter_params)
			total_records = cur.fetchone()[0] or 0
	except Exception as exc:
		print('Service request drill-through count query failed:', exc)
		total_records = 0
	
	page_size = SERVICE_REQUEST_DRILL_PAGE_SIZE
	page_param = request.GET.get('page') if hasattr(request, 'GET') else None
	try:
		requested_page = int(page_param) if page_param else 1
	except Exception:
		requested_page = 1
	if requested_page < 1:
		requested_page = 1
	if total_records:
		total_pages = (total_records + page_size - 1) // page_size
		page = min(requested_page, total_pages)
	else:
		total_pages = 1
		page = 1
	offset = (page - 1) * page_size if total_records else 0

	order_alias = 'created_date' if 'created_date' in alias_order else (alias_order[0] if alias_order else None)
	data_sql = f"SELECT {', '.join(select_parts)} FROM ({dedup_source_sql}) distinct_rows"
	if order_alias:
		data_sql += f" ORDER BY {order_alias} DESC NULLS LAST"
	data_sql += " LIMIT %s OFFSET %s"
	data_params = list(filter_params) + [page_size, offset]

	rows = []
	try:
		with connection.cursor() as cur:
			cur.execute(data_sql, data_params)
			result = cur.fetchall()
	except Exception as exc:
		print('Service request drill-through data query failed:', exc)
		result = []
	
	for raw in result:
		row_dict = dict(zip(alias_order, raw))
		ordered_values = [_format_service_request_value(alias, row_dict.get(alias)) for alias in alias_order]
		rows.append(ordered_values)

	start_index = offset + 1 if total_records and rows else 0
	end_index = offset + len(rows)
	if total_records and end_index > total_records:
		end_index = total_records

	base_query_pairs = []
	if hasattr(request.GET, 'lists'):
		for key, values in request.GET.lists():
			if key == 'page':
				continue
			for val in values:
				if val:
					base_query_pairs.append((key, val))
	
	dashboard_return_url = request.GET.get('return_url') or reverse('dashboard')
	if base_query_pairs:
		base_query_pairs.append(('return_url', dashboard_return_url))
	
	def build_page_url(pg):
		pairs = list(base_query_pairs)
		pairs.append(('page', pg))
		return f"{reverse('service_request_drillthrough')}?{urlencode(pairs, doseq=True)}"
	
	prev_url = build_page_url(page - 1) if page > 1 else None
	next_url = build_page_url(page + 1) if page < total_pages else None

	export_pairs = list(base_query_pairs)
	export_base = reverse('service_request_drillthrough_export')
	if export_pairs:
		export_url = f"{export_base}?{urlencode(export_pairs, doseq=True)}"
	else:
		export_url = export_base

	reset_base = reverse('service_request_drillthrough')
	if request.GET.get('return_url'):
		drill_reset_url = f"{reset_base}?{urlencode({'return_url': request.GET.get('return_url')})}"
	else:
		drill_reset_url = reset_base

	filter_blocks = []
	for field in SERVICE_REQUEST_FILTER_FIELDS:
		key = field['key']
		is_multi = field.get('multi', False)
		filter_blocks.append({
			'key': key,
			'label': field['label'],
			'multi': is_multi,
			'options': filter_options.get(key, []),
			'selected': active_filters.get(key, [] if is_multi else ''),
		})

	# No need to build HTML string - criteria and date filters are now in template
	# Just ensure filter values are in the context

	# --- Subtitle: period display label ---
	from datetime import datetime as _dt_cls
	_sr_start = active_filters.get('start_date', '')
	_sr_end = active_filters.get('end_date', '')
	sr_period_display = ''
	sr_start_display = ''
	sr_end_display = ''
	if _sr_start:
		try:
			_sd = _dt_cls.strptime(_sr_start, '%Y-%m-%d')
			sr_start_display = _sd.strftime('%b %d, %Y')
		except Exception:
			sr_start_display = _sr_start
	if _sr_end:
		try:
			_ed = _dt_cls.strptime(_sr_end, '%Y-%m-%d')
			sr_end_display = _ed.strftime('%b %d, %Y')
		except Exception:
			sr_end_display = _sr_end
	if sr_start_display and sr_end_display:
		sr_period_display = f"{sr_start_display} \u2013 {sr_end_display}"
	elif sr_start_display:
		sr_period_display = sr_start_display

	# --- Subtitle: portfolio property count and total units from total_unit_occupancy_drill_through ---
	# Use the same data source as the Property Dashboard so counts match (73 properties, 17,670 units).
	sr_num_properties = 0
	sr_unit_count = 0
	sr_property_list = []
	try:
		_occ_view = 'web_ai.total_unit_occupancy_drill_through'
		_plist_sql = (
			"SELECT DISTINCT property_name FROM " + _occ_view
			+ " WHERE property_name IS NOT NULL AND TRIM(property_name::text) <> ''"
		)
		_plist_params = []
		if rls_active:
			if allowed_names_info:
				_plist_sql += f" AND property_name IN ({','.join(['%s'] * len(allowed_names_info))})"
				_plist_params.extend(allowed_names_info)
			elif not allowed_names_info:
				_plist_sql += ' AND 1=0'
		_plist_sql += ' ORDER BY property_name'
		with connection.cursor() as cur:
			cur.execute(_plist_sql, _plist_params)
			sr_property_list = [r[0] for r in cur.fetchall()]
		sr_num_properties = len(sr_property_list)
		# Unit count = total rows in the same view (each row = 1 unit)
		_ucount_sql = (
			"SELECT COUNT(*) FROM " + _occ_view
			+ " WHERE property_name IS NOT NULL AND TRIM(property_name::text) <> ''"
		)
		if rls_active and allowed_names_info:
			_ucount_sql += f" AND property_name IN ({','.join(['%s'] * len(allowed_names_info))})"
		elif rls_active and not allowed_names_info:
			_ucount_sql += ' AND 1=0'
		with connection.cursor() as cur:
			cur.execute(_ucount_sql, _plist_params)
			sr_unit_count = cur.fetchone()[0] or 0
	except Exception as _pe:
		print('SR portfolio stats failed:', _pe)
	summary['unit_count'] = sr_unit_count

	# --- YoY comparison: compute prior-year metrics using the same SQL with shifted dates ---
	from datetime import datetime as _yoy_dt
	_yoy_start = active_filters.get('start_date', '')
	_yoy_end   = active_filters.get('end_date',   '')
	summary['yoy'] = {}
	if _yoy_start and _yoy_end:
		try:
			_sd = _yoy_dt.strptime(_yoy_start, '%Y-%m-%d')
			_ed = _yoy_dt.strptime(_yoy_end,   '%Y-%m-%d')
			_py_start  = _sd.replace(year=_sd.year - 1).strftime('%Y-%m-%d')
			_py_end    = _ed.replace(year=_ed.year - 1).strftime('%Y-%m-%d')
			_py_label  = _sd.replace(year=_sd.year - 1).strftime('%b %Y')
			# Swap current date values in filter_params for prior-year equivalents
			_py_params = []
			_rs = _re = False
			for _p in filter_params:
				if str(_p) == _yoy_start and not _rs:
					_py_params.append(_py_start); _rs = True
				elif str(_p) == _yoy_end and not _re:
					_py_params.append(_py_end);   _re = True
				else:
					_py_params.append(_p)
			# Same SQL structure, prior-year params
			_py_sum = _fetch_service_request_summary(
				filter_clauses, _py_params, columns, dedup_source_sql
			)
			def _yoy(cur, prev, fmt='num'):
				try:
					cur, prev = float(cur), float(prev)
					if prev == 0:
						return None
					pct = round(abs((cur - prev) / prev * 100), 1)
					if fmt == 'pct':
						c_str = f"{cur:.0f}%"
						p_str = f"{prev:.0f}%"
					elif fmt == 'dec':
						c_str = f"{cur:.2f}"
						p_str = f"{prev:.2f}"
					else:
						c_str = f"{cur:,.0f}"
						p_str = f"{prev:,.0f}"
					return {'up': cur >= prev, 'pct': pct, 'curr': c_str, 'prior': p_str}
				except Exception:
					return None
			summary['yoy'] = {
				'total_requests':             _yoy(summary['total_requests'],             _py_sum['total_requests']),
				'completed_percentage':       _yoy(summary['completed_percentage'],       _py_sum['completed_percentage'], 'pct'),
				'avg_time_spent':             _yoy(summary['avg_time_spent'],             _py_sum['avg_time_spent'], 'dec'),
				'completed_mobile_percentage': _yoy(summary['completed_mobile_percentage'], _py_sum['completed_mobile_percentage'], 'pct'),
				'py_label': _py_label,
			}
		except Exception as _yoy_ex:
			print('SR YoY computation failed:', _yoy_ex)

	# --- Health status (computed in Python; Django templates can't do numeric comparisons) ---
	_c_pct = float(summary.get('completed_percentage') or 0)
	_avg_t = float(summary.get('avg_time_spent') or 0)
	_m_pct = float(summary.get('completed_mobile_percentage') or 0)
	summary['health'] = {
		'completed': 'healthy' if _c_pct >= 80 else ('watch' if _c_pct >= 60 else 'alert'),
		'avg_time':  'healthy' if _avg_t <= 3  else ('watch' if _avg_t <= 7  else 'alert'),
		'mobile':    'healthy' if _m_pct >= 50 else ('watch' if _m_pct >= 25 else 'alert'),
	}

	# --- Property list for modal (use portfolio source to match dashboard) ---
	property_list = sr_property_list
	total_properties = sr_num_properties

	# --- Per-property snapshot for house-icon modal ---
	import json as _sr_json
	property_snapshot = []
	try:
		prop_col = _find_column_by_keywords(columns, ['property', 'name'])
		completed_col = _find_column_by_keywords(columns, ['completed', 'date'])
		time_col = _find_column_by_keywords(columns, ['avg', 'time', 'spent']) or _find_column_by_keywords(columns, ['days', 'open'])
		comp_sys_col = _find_column_by_keywords(columns, ['completing', 'system'])
		uniq_col = _find_column_by_keywords(columns, ['unique', 'key'])
		if prop_col:
			_snap_sql = f"""
				SELECT
					{_quote_ident(prop_col)} AS property_name,
					COUNT(*) AS total_requests,
					SUM(CASE WHEN {_quote_ident(completed_col)} IS NOT NULL THEN 1 ELSE 0 END) AS completed_count,
					{'AVG(' + _quote_ident(time_col) + ')' if time_col else '0'} AS avg_time
				FROM ({dedup_source_sql}) sr_snap
				WHERE {_quote_ident(prop_col)} IS NOT NULL
				GROUP BY {_quote_ident(prop_col)}
				ORDER BY {_quote_ident(prop_col)}
			"""
			with connection.cursor() as cur:
				cur.execute(_snap_sql, filter_params)
				_snap_rows = cur.fetchall()
			# Build mobile % per property in a second query if columns exist
			_mobile_map = {}
			if comp_sys_col and uniq_col and prop_col:
				_mob_sql = f"""
					SELECT
						{_quote_ident(prop_col)} AS property_name,
						COUNT(DISTINCT {_quote_ident(uniq_col)}) AS total_unique,
						COUNT(DISTINCT CASE WHEN LOWER({_quote_ident(comp_sys_col)}::text) LIKE '%%facilities plus%%' THEN {_quote_ident(uniq_col)} END) AS mobile_unique
					FROM ({dedup_source_sql}) sr_mob
					WHERE {_quote_ident(prop_col)} IS NOT NULL
					GROUP BY {_quote_ident(prop_col)}
				"""
				with connection.cursor() as cur:
					cur.execute(_mob_sql, filter_params)
					for _mr in cur.fetchall():
						_t = _mr[1] or 0
						_m = _mr[2] or 0
						_mobile_map[_mr[0]] = round((_m / _t * 100) if _t else 0, 1)
			for _r in _snap_rows:
				_pname = _r[0]
				_tot = _r[1] or 0
				_comp = _r[2] or 0
				_avg = float(_r[3] or 0)
				property_snapshot.append({
					'name': _pname,
					'total_requests': _tot,
					'completed_pct': round((_comp / _tot * 100) if _tot else 0, 1),
					'avg_time': round(_avg, 2),
					'mobile_pct': _mobile_map.get(_pname, 0),
				})
	except Exception as _snap_ex:
		print('SR property snapshot failed:', _snap_ex)
	property_snapshot_json = _sr_json.dumps(property_snapshot)

	return {
		'table_columns': display_columns,
		'table_rows': rows,
		'metrics': summary,
		'filters': {
			**active_filters,
			'criteria': active_filters.get('criteria', 'created'),
			'start_date': active_filters.get('start_date', ''),
			'end_date': active_filters.get('end_date', ''),
		},
		'filter_options': filter_options,
		'filter_blocks': filter_blocks,
		'chart_data': chart_data,
		'chart_has_data': chart_has_data,
		'columns': columns,
		'pagination': {
			'page': page,
			'total_pages': total_pages,
			'total_count': total_records,
			'start_index': start_index,
			'end_index': end_index,
			'has_prev': page > 1,
			'has_next': page < total_pages,
			'prev_url': prev_url,
			'next_url': next_url,
		},
		'dashboard_return_url': dashboard_return_url,
		'drill_reset_url': drill_reset_url,
		'export_url': export_url,
		'rls_active': rls_active,
		'allowed_property_numbers': allowed_numbers_info,
		'allowed_property_names': allowed_names_info,
		'no_property_access': no_access,
		'period_display': sr_period_display,
		'num_properties': sr_num_properties,
		'property_list': property_list,
		'total_properties': total_properties,
		'property_snapshot_json': property_snapshot_json,
	}


@login_required
def service_request_drillthrough(request):
	"""Main service request drill-through view."""
	context = _build_service_request_drill_context(request)
	context = _apply_sso_context(context, request)
	context['filter_fields'] = [{'key': field['key'], 'label': field['label'], 'multi': field.get('multi', False)} for field in SERVICE_REQUEST_FILTER_FIELDS]
	context['page_title'] = 'Service Request Drill-Through'
	context['drillthrough_page_title'] = 'Service Request Drill-Through'
	context['row_limit'] = SERVICE_REQUEST_DRILL_PAGE_SIZE
	context.setdefault('error', '')
	context.setdefault('export_url', '')
	
	return render(request, 'dashboard/service_request_drillthrough.html', context)


@login_required
def service_request_drill_data(request):
	"""Return drill-down chart data for a specific category (JSON endpoint)."""
	drill_category = request.GET.get('drill_category', '').strip()
	if not drill_category:
		return JsonResponse({'error': 'No category specified'}, status=400)
	
	# Get base query info with all filters
	query_info = _prepare_service_request_drill_query(request)
	if query_info.get('error'):
		return JsonResponse({'error': 'Failed to prepare query'}, status=500)
	
	columns = query_info['columns']
	filter_clauses = list(query_info['filter_clauses'])
	filter_params = list(query_info['filter_params'])
	dedup_columns = query_info.get('dedup_columns', [])
	
	# Add category filter for drill-down
	category_col = _find_column_by_keywords(columns, ['category'])
	if category_col:
		filter_clauses.append(f"{_quote_ident(category_col)} ILIKE %s")
		filter_params.append(f"%{drill_category}%")
	
	# Build deduped base query with category filter
	distinct_column_idents = [_quote_ident(col) for col in dedup_columns if col]
	if distinct_column_idents:
		dedup_source_sql = f"SELECT DISTINCT {', '.join(distinct_column_idents)} FROM {SERVICE_REQUEST_DRILL_VIEW}"
	else:
		dedup_source_sql = f"SELECT DISTINCT * FROM {SERVICE_REQUEST_DRILL_VIEW}"
	if filter_clauses:
		dedup_source_sql += ' WHERE ' + ' AND '.join(filter_clauses)
	
	# Fetch drill-down chart data (item-level breakdown)
	chart_data = _fetch_service_request_drill_chart_data(columns, filter_clauses, filter_params, dedup_source_sql)
	
	return JsonResponse(chart_data)


def _fetch_service_request_drill_chart_data(columns, filter_clauses, filter_params, dedup_source_sql=None):
	"""Fetch item-level breakdown for drilled category."""
	chart_payload = {
		'category_breakdown': {'labels': [], 'values': []},
		'move_in_within_five_days': {'labels': [], 'values': []}
	}
	
	item_col = _find_column_by_keywords(columns, ['item'])
	created_col = _find_column_by_keywords(columns, ['created', 'date']) or _find_column_by_keywords(columns, ['created'])
	move_in_col = (
		_find_column_by_keywords(columns, ['move', 'in', 'date'])
		or _find_exact_column(columns, 'Move In Date')
		or _find_exact_column(columns, 'Move-In Date')
		or _find_exact_column(columns, 'Move-in Date')
		or _find_exact_column(columns, 'move_in_date')
		or _find_exact_column(columns, 'Move In Date Time')
		or _find_exact_column(columns, 'move_in_date_time')
		or _find_column_by_keywords(columns, ['move', 'in'])
	)
	
	if dedup_source_sql:
		base_sql = dedup_source_sql
	else:
		base_sql = f"SELECT DISTINCT * FROM {SERVICE_REQUEST_DRILL_VIEW}"
		if filter_clauses:
			base_sql += ' WHERE ' + ' AND '.join(filter_clauses)
	
	# Item breakdown for category chart
	if item_col:
		item_ident = _quote_ident(item_col)
		item_sql = (
			f"SELECT {item_ident} AS item_label, COUNT(*)::bigint AS total_count "
			f"FROM ({base_sql}) sr "
			f"WHERE {item_ident} IS NOT NULL AND TRIM({item_ident}::text) <> '' "
			f"GROUP BY {item_ident} "
			"ORDER BY total_count DESC LIMIT 12"
		)
		try:
			with connection.cursor() as cur:
				cur.execute(item_sql, filter_params)
				rows = cur.fetchall()
				for label, total in rows:
					chart_payload['category_breakdown']['labels'].append(str(label))
					chart_payload['category_breakdown']['values'].append(float(total or 0))
		except Exception as exc:
			print('Service request item drill chart query failed:', exc)
	
	# Move-in chart with item breakdown
	if item_col and created_col and move_in_col:
		item_ident = _quote_ident(item_col)
		created_ident = _quote_ident(created_col)
		move_in_ident = _quote_ident(move_in_col)
		move_sql = (
			f"SELECT {item_ident} AS item_label, COUNT(*)::bigint AS total_count "
			f"FROM ({base_sql}) sr "
			f"WHERE {item_ident} IS NOT NULL AND TRIM({item_ident}::text) <> '' "
			f"AND {created_ident} IS NOT NULL AND {move_in_ident} IS NOT NULL "
			f"AND ABS(({created_ident}::date - {move_in_ident}::date)) <= 5 "
			f"GROUP BY {item_ident} "
			"ORDER BY total_count DESC LIMIT 12"
		)
		try:
			with connection.cursor() as cur:
				cur.execute(move_sql, filter_params)
				rows = cur.fetchall()
				for label, total in rows:
					chart_payload['move_in_within_five_days']['labels'].append(str(label))
					chart_payload['move_in_within_five_days']['values'].append(float(total or 0))
		except Exception as exc:
			print('Service request move-in drill chart query failed:', exc)
	
	return chart_payload


@login_required
def service_request_drillthrough_export(request):
	"""CSV export for service request drill-through."""
	query_info = _prepare_service_request_drill_query(request)
	if query_info.get('error'):
		message = query_info['error_context'].get('error') if query_info.get('error_context') else 'The dataset is unavailable.'
		return HttpResponse(message or 'The dataset is unavailable.', status=400)

	alias_order = query_info['alias_order']
	select_parts = query_info['select_parts']
	if not alias_order or not select_parts:
		return HttpResponse('No columns are available for export.', status=400)

	filter_clauses = query_info['filter_clauses']
	filter_params = query_info['filter_params']
	display_columns = query_info['display_columns']
	dedup_columns = query_info.get('dedup_columns', [])
	distinct_column_idents = [_quote_ident(col) for col in dedup_columns if col]
	if distinct_column_idents:
		dedup_source_sql = (
			f"SELECT DISTINCT {', '.join(distinct_column_idents)} FROM {SERVICE_REQUEST_DRILL_VIEW}"
		)
	else:
		dedup_source_sql = f"SELECT DISTINCT * FROM {SERVICE_REQUEST_DRILL_VIEW}"
	if filter_clauses:
		dedup_source_sql += ' WHERE ' + ' AND '.join(filter_clauses)

	order_alias = 'created_date' if 'created_date' in alias_order else (alias_order[0] if alias_order else None)
	data_sql = f"SELECT {', '.join(select_parts)} FROM ({dedup_source_sql}) distinct_rows"
	if order_alias:
		data_sql += f" ORDER BY {order_alias} DESC NULLS LAST"

	rows = []
	try:
		with connection.cursor() as cur:
			cur.execute(data_sql, list(filter_params))
			rows = cur.fetchall()
	except Exception as exc:
		print('Service request drill-through export failed:', exc)
		return HttpResponse('Failed to export data.', status=500)

	timestamp = timezone.now().strftime('%Y%m%d_%H%M%S')
	filename = f"service_request_drillthrough_{timestamp}.csv"
	response = HttpResponse(content_type='text/csv')
	response['Content-Disposition'] = f'attachment; filename="{filename}"'

	# Columns that should be forced to text in Excel (prevent numeric conversion)
	text_force_aliases = {'request_number', 'unit_number'}

	writer = csv.writer(response)
	writer.writerow([col['label'] for col in display_columns])
	for raw in rows:
		row_dict = dict(zip(alias_order, raw))
		csv_row = []
		for alias in alias_order:
			val = _format_service_request_value(alias, row_dict.get(alias))
			if alias in text_force_aliases and val and val != '--':
				val = f'="{val}"'
			csv_row.append(val)
		writer.writerow(csv_row)

	return response


# ============================================================================
# AVERAGE TURN TIME DRILL-THROUGH VIEWS
# ============================================================================

AVG_TURN_TIME_DRILL_VIEW = 'web_ai.avg_turn_time_drill_through'
AVG_TURN_TIME_DRILL_PAGE_SIZE = 500

AVG_TURN_TIME_FILTER_FIELDS = [
	{'key': 'community', 'label': 'Community', 'keywords': ['community'], 'multi': True},
	{'key': 'regional_vp', 'label': 'Regional VP | Sr. VP', 'keywords': ['regional', 'vp'], 'multi': True},
	{'key': 'regional_manager', 'label': 'Regional Manager', 'keywords': ['regional', 'area', 'manager'], 'multi': True},
	{'key': 'investor', 'label': 'Investor', 'keywords': ['investor'], 'multi': True},
]

AVG_TURN_TIME_TABLE_FIELDS = [
	{'key': 'property_name', 'label': 'Property Name', 'keywords': ['property', 'name']},
	{'key': 'unit', 'label': 'Unit', 'exact': 'unit', 'keywords': ['unit']},
	{'key': 'floor_plan', 'label': 'Floor Plan', 'exact': 'Floor Plan'},
	{'key': 'previous_lease_move_out', 'label': 'Previous Move Out', 'exact': 'Previous Lease Move Out'},
	{'key': 'make_ready_date', 'label': 'Make Ready Date', 'exact': 'Make Ready Date'},
	{'key': 'turn_time_measure_second', 'label': 'Turn Time (Days)', 'keywords': ['turn', 'time', 'measure']},
	{'key': 'vacant_days', 'label': 'Vacant Days', 'keywords': ['vacant', 'days']},
	{'key': 'capx_expense', 'label': 'CapEx Expense', 'keywords': ['capx', 'expense']},
	{'key': 'rehab_expense', 'label': 'Rehab Expense', 'keywords': ['rehab', 'expense']},
	{'key': 'standard_expense', 'label': 'Standard Expense', 'keywords': ['standard', 'expense']},
	{'key': 'regional_vp', 'label': 'Regional VP | Sr. VP', 'exact': 'Regional VP  | Sr. VP'},
	{'key': 'regional_area_manager', 'label': 'Regional Manager', 'keywords': ['regional', 'area', 'manager']},
	{'key': 'investor', 'label': 'Investor', 'keywords': ['investor']},
]


def _get_avg_turn_time_drill_columns():
	"""Get all columns from the avg turn time drill-through materialized view."""
	columns = []
	try:
		with connection.cursor() as cur:
			cur.execute(
				"""
				SELECT column_name
				FROM information_schema.columns
				WHERE table_schema = %s AND table_name = %s
				ORDER BY ordinal_position
				""",
				['web_ai', 'avg_turn_time_drill_through']
			)
			columns = [row[0] for row in cur.fetchall()]
	except Exception as exc:
		print('Avg turn time drill-through column introspection failed:', exc)

	if columns:
		return columns

	try:
		with connection.cursor() as cur:
			cur.execute(
				"""
				SELECT attname
				FROM pg_attribute
				WHERE attrelid = 'web_ai.avg_turn_time_drill_through'::regclass
				  AND attnum > 0
				  AND NOT attisdropped
				ORDER BY attnum
				"""
			)
			columns = [row[0] for row in cur.fetchall()]
	except Exception as exc:
		print('Avg turn time drill-through pg_attribute introspection failed:', exc)

	return columns


def _fetch_avg_turn_time_filter_options(
	columns,
	property_number_col=None,
	property_name_col=None,
	community_col=None,
	allowed_numbers=None,
	allowed_names=None,
):
	"""Fetch distinct values for filterable avg turn time columns."""
	filter_options = {}

	allowed_numbers = list(allowed_numbers or [])
	allowed_names = [str(name).strip() for name in (allowed_names or []) if name]
	restrict_clauses = []
	restrict_params = []
	if allowed_numbers and property_number_col:
		number_params = [str(num) for num in allowed_numbers]
		placeholders = ','.join(['%s'] * len(number_params))
		restrict_clauses.append(f"TRIM({_quote_ident(property_number_col)}::text) IN ({placeholders})")
		restrict_params.extend(number_params)
	elif allowed_numbers and community_col:
		number_params = [f"{num}-%" for num in allowed_numbers]
		community_ident = _quote_ident(community_col)
		clause = ' OR '.join([f"TRIM({community_ident}::text) ILIKE %s" for _ in number_params])
		restrict_clauses.append('(' + clause + ')')
		restrict_params.extend(number_params)
	if allowed_names and property_name_col:
		name_params = [str(name) for name in allowed_names]
		placeholders = ','.join(['%s'] * len(name_params))
		restrict_clauses.append(f"TRIM({_quote_ident(property_name_col)}::text) IN ({placeholders})")
		restrict_params.extend(name_params)

	rls_active = bool(allowed_numbers or allowed_names)
	if rls_active and not restrict_clauses:
		restrict_clauses = ['1=0']

	restrict_sql = ''
	if restrict_clauses:
		if restrict_clauses == ['1=0']:
			restrict_sql = ' AND 1=0'
		else:
			restrict_sql = ' AND (' + ' OR '.join(restrict_clauses) + ')'

	for field in AVG_TURN_TIME_FILTER_FIELDS:
		col = None
		if 'exact' in field:
			col = _find_exact_column(columns, field['exact'])
		if not col and 'keywords' in field:
			col = _find_column_by_keywords(columns, field['keywords'])
		if not col:
			filter_options[field['key']] = []
			continue

		ident = _quote_ident(col)
		try:
			with connection.cursor() as cur:
				params = list(restrict_params)
				cur.execute(
					f"SELECT DISTINCT {ident} FROM {AVG_TURN_TIME_DRILL_VIEW} "
					f"WHERE {ident} IS NOT NULL AND TRIM({ident}::text) <> ''{restrict_sql} "
					f"ORDER BY {ident} ASC LIMIT 500",
					params,
				)
				vals = [row[0] for row in cur.fetchall() if row and row[0]]
		except Exception as exc:
			print(f'Avg turn time drill-through filter options for {field["key"]} failed:', exc)
			vals = []
		filter_options[field['key']] = [str(v).strip() for v in vals if v]

	return filter_options


def _format_avg_turn_time_value(alias, val):
	"""Format a value for avg turn time table display."""
	if val is None:
		return ''
	# Format expenses as currency (rounded to whole dollars)
	if 'expense' in alias.lower():
		try:
			return f'${float(val):,.0f}'
		except:
			return str(val)
	# Format dates as "Feb 26, 2026"
	if 'date' in alias.lower() or 'move' in alias.lower():
		if hasattr(val, 'strftime'):
			return val.strftime('%b %d, %Y')
		try:
			from datetime import datetime as _dt
			parsed = _dt.strptime(str(val), '%Y-%m-%d').date()
			return parsed.strftime('%b %d, %Y')
		except Exception:
			return str(val)
	# Round numeric turn time / vacant days to whole numbers
	if alias.lower() in ('turn_time_measure_second', 'vacant_days'):
		try:
			return str(int(round(float(val))))
		except Exception:
			return str(val)
	return str(val)


def _fetch_avg_turn_time_summary(filter_clauses, filter_params, columns, dedup_source_sql=None):
	"""Calculate summary metrics for avg turn time drill-through."""
	summary = {
		'apartment_homes': 0,
		'total_turns': 0,
		'avg_turn_days': 0,
		'percent_under_7_days': 0,
		'total_expenses': 0,
		'avg_turn_cost': 0,
	}

	# Initialize parameters at function scope
	local_clauses = list(filter_clauses) if filter_clauses else []
	local_params = list(filter_params) if filter_params else []

	# Apartment homes count should be calculated across the entire materialized view
	# Build apartment_homes count using all active filters EXCEPT the date
	# range filter. We detect the Previous Lease Move Out column and exclude any
	# clauses that reference it so date-range filtering does not affect this
	# metric while other filter panel selections still apply.
	apartment_homes = 0
	try:
		# identify the previous lease move out column (used for date filters)
		move_out_col = _find_exact_column(columns, 'Previous Lease Move Out')
		q_move_out = _quote_ident(move_out_col) if move_out_col else None

		non_date_clauses = []
		non_date_params = []
		# iterate clauses and params in order; allocate params to their clause
		params_iter = iter(local_params)
		for clause in local_clauses:
			ph = clause.count('%s')
			chunk = []
			for _ in range(ph):
				try:
					chunk.append(next(params_iter))
				except StopIteration:
					break
			# skip clauses that reference the previous move-out date column
			if q_move_out and q_move_out in clause:
				continue
			non_date_clauses.append(clause)
			non_date_params.extend(chunk)

		# Prefer counting distinct OneSite identifier (OneSiteID-Property-Unit)
		# to match expected apartment/home counts. Fall back to `unit` if
		# OneSite id is unavailable.
		one_site_col = _find_exact_column(columns, 'OneSiteID-Property-Unit')
		unit_col_exact = _find_exact_column(columns, 'unit')
		unit_col_kw = _find_column_by_keywords(columns, ['unit'])
		unit_col = unit_col_exact or unit_col_kw
		investor_col = _find_column_by_keywords(columns, ['investor'])
		if one_site_col:
			apt_sql = f'SELECT COUNT(DISTINCT {_quote_ident(one_site_col)}) FROM {AVG_TURN_TIME_DRILL_VIEW}'
		elif unit_col:
			apt_sql = f'SELECT COUNT(DISTINCT {_quote_ident(unit_col)}) FROM {AVG_TURN_TIME_DRILL_VIEW}'
		else:
			apt_sql = f'SELECT COUNT(DISTINCT "OneSiteID-Property-Unit") FROM {AVG_TURN_TIME_DRILL_VIEW}'
		# Only apply non-date filters (e.g., investor). Do not enforce
		# property/unit NOT NULL filters so the count matches the DB query
		# that excludes only the investor (Livcor) rows.
		all_clauses = list(non_date_clauses) if non_date_clauses else []
		# Ensure investor rows matching 'livcor' are excluded (keep only investor filter)
		if investor_col:
			# use a normalized check to exclude any investor containing 'livcor'
			all_clauses.append(f"LOWER(TRIM({_quote_ident(investor_col)}::text)) NOT LIKE %s")
			non_date_params.append('%livcor%')

		if all_clauses:
			apt_sql += ' WHERE ' + ' AND '.join(all_clauses)
		with connection.cursor() as cur:
			cur.execute(apt_sql, non_date_params)
			row = cur.fetchone()
			apartment_homes = row[0] if row and row[0] is not None else 0
	except Exception as exc:
		print('Apartment homes count (non-date filters) failed:', exc)
		apartment_homes = 0

	# Build summary SQL
	turn_time_col = _find_column_by_keywords(columns, ['turn', 'time', 'measure'])
	capx_col = _find_column_by_keywords(columns, ['capx', 'expense'])
	rehab_col = _find_column_by_keywords(columns, ['rehab', 'expense'])
	standard_col = _find_column_by_keywords(columns, ['standard', 'expense'])
	property_col = _find_column_by_keywords(columns, ['property', 'name'])

	# Build list of columns required for deduplication to ensure totals use unique rows
	dedup_columns = []
	dedup_seen = set()
	for col in [turn_time_col, capx_col, rehab_col, standard_col, property_col]:
		if col and col not in dedup_seen:
			dedup_columns.append(col)
			dedup_seen.add(col)
	one_site_col = _find_exact_column(columns, 'OneSiteID-Property-Unit')
	if one_site_col and one_site_col not in dedup_seen:
		dedup_columns.append(one_site_col)
		dedup_seen.add(one_site_col)
	move_out_col = _find_exact_column(columns, 'Previous Lease Move Out')
	if move_out_col and move_out_col not in dedup_seen:
		dedup_columns.append(move_out_col)
		dedup_seen.add(move_out_col)

	sql_parts = [
		'COUNT(*) as total_turns',
		f'COUNT(DISTINCT {_quote_ident(property_col)}) as apartment_homes' if property_col else 'COUNT(DISTINCT 1) as apartment_homes'
	]

	if turn_time_col:
		sql_parts.append(f'AVG({_quote_ident(turn_time_col)}) as avg_turn')
		sql_parts.append(f'SUM(CASE WHEN {_quote_ident(turn_time_col)} < 7 THEN 1 ELSE 0 END) as under_7_days')

	if capx_col and rehab_col and standard_col:
		sql_parts.append(
			f'SUM(COALESCE({_quote_ident(capx_col)}, 0) + '
			f'COALESCE({_quote_ident(rehab_col)}, 0) + '
			f'COALESCE({_quote_ident(standard_col)}, 0)) as total_exp'
		)
		sql_parts.append(
			f'AVG(COALESCE({_quote_ident(capx_col)}, 0) + '
			f'COALESCE({_quote_ident(rehab_col)}, 0) + '
			f'COALESCE({_quote_ident(standard_col)}, 0)) as avg_cost'
		)

	if not sql_parts:
		return summary

	# Build source SQL with distinct rows to avoid duplicate inflation
	if dedup_source_sql:
		source_sql = dedup_source_sql
	else:
		if dedup_columns:
			column_sql = ', '.join(_quote_ident(col) for col in dedup_columns)
		else:
			column_sql = '*'
		source_sql = f"SELECT DISTINCT {column_sql} FROM {AVG_TURN_TIME_DRILL_VIEW}"
		if local_clauses:
			source_sql += ' WHERE ' + ' AND '.join(local_clauses)

	sql = f"SELECT {', '.join(sql_parts)} FROM ({source_sql}) dedup"

	try:
		with connection.cursor() as cur:
			cur.execute(sql, local_params)
			data = dict(zip([desc[0] for desc in cur.description], cur.fetchone() or []))
	except Exception as exc:
		print('Avg turn time drill-through summary calculation failed:', exc)
		return summary

	total_turns = data.get('total_turns') or 0
	under_7_days = data.get('under_7_days') or 0
	
	# Use the unfiltered apartment_homes if the direct COUNT succeeded; otherwise
	# fall back to the filtered count returned by the summary query.
	if apartment_homes and apartment_homes > 0:
		summary['apartment_homes'] = apartment_homes
	else:
		summary['apartment_homes'] = data.get('apartment_homes') or 0
	summary['total_turns'] = total_turns
	summary['avg_turn_days'] = round(data.get('avg_turn') or 0, 2)
	summary['percent_under_7_days'] = round((under_7_days / total_turns * 100) if total_turns > 0 else 0, 2)
	summary['total_expenses'] = round(data.get('total_exp') or 0, 2)
	summary['avg_turn_cost'] = round(data.get('avg_cost') or 0, 2)

	return summary


def _fetch_avg_turn_time_chart_data(columns, filter_clauses, filter_params, dedup_source_sql=None):
	"""Build chart payload for avg turn time drill-through charts."""
	chart_payload = {
		'turn_costs': {
			'labels': [],
			'datasets': []
		},
		'completion': {
			'labels': [],
			'percentages': [],
			'total_turns': []
		}
	}
	labels = []
	total_turns_series = []
	standard_series = []
	capx_series = []
	rehab_series = []
	percent_series = []

	move_out_col = _find_exact_column(columns, 'Previous Lease Move Out')
	standard_col = _find_column_by_keywords(columns, ['standard', 'expense'])
	capx_col = _find_column_by_keywords(columns, ['capx', 'expense'])
	rehab_col = _find_column_by_keywords(columns, ['rehab', 'expense'])
	turn_time_col = _find_column_by_keywords(columns, ['turn', 'time', 'measure'])

	if not (move_out_col and standard_col and capx_col and rehab_col and turn_time_col):
		return json.dumps(chart_payload), False

	date_ident = _quote_ident(move_out_col)
	base_sql = dedup_source_sql
	if not base_sql:
		base_sql = f"SELECT * FROM {AVG_TURN_TIME_DRILL_VIEW}"
		if filter_clauses:
			base_sql += ' WHERE ' + ' AND '.join(filter_clauses)

	month_expr = f"DATE_TRUNC('month', {date_ident})::date"
	standard_expr = _clean_numeric_expr(standard_col)
	capx_expr = _clean_numeric_expr(capx_col)
	rehab_expr = _clean_numeric_expr(rehab_col)
	turn_expr = _clean_numeric_expr(turn_time_col)

	subquery = (
		"SELECT "
		f"{month_expr} AS month_bucket, "
		f"{standard_expr} AS standard_val, "
		f"{capx_expr} AS capx_val, "
		f"{rehab_expr} AS rehab_val, "
		f"{turn_expr} AS turn_days "
		f"FROM ({base_sql}) filtered "
		f"WHERE {date_ident} IS NOT NULL"
	)

	chart_sql = (
		"SELECT month_bucket, "
		"COUNT(*) AS total_turns, "
		"SUM(COALESCE(standard_val, 0)) AS standard_expense, "
		"SUM(COALESCE(capx_val, 0)) AS capx_expense, "
		"SUM(COALESCE(rehab_val, 0)) AS rehab_expense, "
		"SUM(CASE WHEN turn_days < 7 THEN 1 ELSE 0 END) AS under_7_days "
		f"FROM ({subquery}) s "
		"GROUP BY month_bucket "
		"ORDER BY month_bucket DESC "
		"LIMIT 12"
	)

	try:
		with connection.cursor() as cur:
			cur.execute(chart_sql, filter_params)
			rows = list(cur.fetchall())
	except Exception as exc:
		print('Avg turn time chart query failed:', exc)
		rows = []

	rows = rows[::-1]
	for row in rows:
		month_bucket, total_turns, standard_expense, capx_expense, rehab_expense, under_7_days = row
		label = month_bucket.strftime('%b-%Y') if hasattr(month_bucket, 'strftime') else str(month_bucket)
		labels.append(label)
		total_turns_series.append(int(total_turns or 0))
		standard_series.append(float(standard_expense or 0))
		capx_series.append(float(capx_expense or 0))
		rehab_series.append(float(rehab_expense or 0))
		total_turns_val = float(total_turns or 0)
		under_7_val = float(under_7_days or 0)
		percent = (under_7_val / total_turns_val * 100) if total_turns_val else 0
		percent_series.append(round(percent, 2))

	chart_payload['turn_costs']['labels'] = labels
	chart_payload['completion']['labels'] = labels
	chart_payload['completion']['percentages'] = percent_series
	chart_payload['completion']['total_turns'] = total_turns_series

	if labels:
		chart_payload['turn_costs']['datasets'] = [
			{'label': 'Total Turns', 'data': total_turns_series, 'series_type': 'count'},
			{'label': 'Standard Expense', 'data': standard_series, 'series_type': 'currency'},
			{'label': 'CapEx Expense', 'data': capx_series, 'series_type': 'currency'},
			{'label': 'Rehab Expense', 'data': rehab_series, 'series_type': 'currency'},
		]

	return json.dumps(chart_payload), bool(labels)


def _prepare_avg_turn_time_drill_query(request):
	"""Prepare avg turn time drill-through query components."""
	columns = _get_avg_turn_time_drill_columns()
	if not columns:
		return {
			'error': True,
			'error_context': {
				'table_columns': [],
				'table_rows': [],
				'metrics': {},
				'filter_options': {},
				'filters': {},
				'error': 'The avg turn time drill-through view is currently unavailable.',
			},
		}

	_apply_sso_context({}, request)
	allowed_property_numbers, allowed_property_names = _get_user_property_access(request)
	if allowed_property_numbers is None and allowed_property_names is None:
		allowed_numbers = []
		allowed_names = []
		rls_active = False
	else:
		allowed_numbers = sorted({int(p) for p in (allowed_property_numbers or []) if p is not None})
		allowed_names = sorted({str(name).strip() for name in (allowed_property_names or []) if name})
		rls_active = True

	property_number_col = (
		_find_exact_column(columns, 'property_number')
		or _find_column_by_keywords(columns, ['property', 'number'])
	)
	property_name_col = (
		_find_exact_column(columns, 'property_name')
		or _find_column_by_keywords(columns, ['property', 'name'])
		or _find_column_by_keywords(columns, ['community'])
	)
	community_col = _find_column_by_keywords(columns, ['community'])
	investor_col = _find_column_by_keywords(columns, ['investor'])

	select_parts = []
	display_columns = []
	alias_order = []
	alias_to_source = {}

	for field in AVG_TURN_TIME_TABLE_FIELDS:
		col = None
		if 'exact' in field:
			col = _find_exact_column(columns, field['exact'])
		if not col and 'keywords' in field:
			col = _find_column_by_keywords(columns, field['keywords'])
		if not col:
			continue
		alias = field['key']
		alias_to_source[alias] = col
		alias_order.append(alias)
		display_columns.append({'key': alias, 'label': field['label']})
		quoted_alias = _quote_ident(alias) if alias and alias[0].isdigit() else alias
		select_parts.append(f"{_quote_ident(col)} AS {quoted_alias}")

	filter_options = _fetch_avg_turn_time_filter_options(
		columns,
		property_number_col=property_number_col,
		property_name_col=property_name_col,
		community_col=community_col,
		allowed_numbers=allowed_numbers,
		allowed_names=allowed_names,
	)

	if not select_parts:
		return {
			'error': True,
			'error_context': {
				'table_columns': [],
				'table_rows': [],
				'metrics': {},
				'filter_options': filter_options,
				'filters': {},
				'error': 'No recognizable columns were found for the avg turn time drill-through dataset.',
			},
		}

	# Determine columns used for deduplication to avoid duplicate rows in downstream queries
	move_out_col = _find_exact_column(columns, 'Previous Lease Move Out')
	turn_time_col = _find_column_by_keywords(columns, ['turn', 'time', 'measure'])
	capx_col = _find_column_by_keywords(columns, ['capx', 'expense'])
	rehab_col = _find_column_by_keywords(columns, ['rehab', 'expense'])
	standard_col = _find_column_by_keywords(columns, ['standard', 'expense'])
	one_site_col = _find_exact_column(columns, 'OneSiteID-Property-Unit')

	dedup_columns = []
	dedup_seen = set()
	for alias in alias_order:
		src = alias_to_source.get(alias)
		if src and src not in dedup_seen:
			dedup_columns.append(src)
			dedup_seen.add(src)

	for extra in [move_out_col, turn_time_col, capx_col, rehab_col, standard_col, one_site_col]:
		if extra and extra not in dedup_seen:
			dedup_columns.append(extra)
			dedup_seen.add(extra)

	filter_clauses = []
	filter_params = []
	active_filters = {}

	property_filter_clauses = []
	property_filter_params = []
	if allowed_numbers and property_number_col:
		number_params = [str(num) for num in allowed_numbers]
		placeholders = ','.join(['%s'] * len(number_params))
		property_filter_clauses.append(f"TRIM({_quote_ident(property_number_col)}::text) IN ({placeholders})")
		property_filter_params.extend(number_params)
	elif allowed_numbers and community_col:
		number_params = [f"{num}-%" for num in allowed_numbers]
		community_ident = _quote_ident(community_col)
		clause = ' OR '.join([f"TRIM({community_ident}::text) ILIKE %s" for _ in number_params])
		property_filter_clauses.append('(' + clause + ')')
		property_filter_params.extend(number_params)
	if allowed_names and property_name_col:
		name_params = [str(name) for name in allowed_names]
		placeholders = ','.join(['%s'] * len(name_params))
		property_filter_clauses.append(f"TRIM({_quote_ident(property_name_col)}::text) IN ({placeholders})")
		property_filter_params.extend(name_params)

	if rls_active:
		if property_filter_clauses:
			filter_clauses.append('(' + ' OR '.join(property_filter_clauses) + ')')
			filter_params.extend(property_filter_params)
		else:
			filter_clauses.append('1=0')

	# Handle date range filters (Previous Lease Move Out)
	start_date = request.GET.get('start_date', '').strip()
	end_date = request.GET.get('end_date', '').strip()

	if move_out_col:
		column_ident = _quote_ident(move_out_col)
		# If no dates provided, default to current month's data up to latest available date
		if not start_date and not end_date:
			from datetime import date as _date
			today = _date.today()
			first_of_month = _date(today.year, today.month, 1)
			# Query the latest available date for this column within current month
			max_sql = f"SELECT MAX({column_ident}) FROM {AVG_TURN_TIME_DRILL_VIEW} WHERE {column_ident} >= %s"
			try:
				with connection.cursor() as cur:
					cur.execute(max_sql, [first_of_month])
					max_row = cur.fetchone()
					max_val = max_row[0] if max_row else None
			except Exception:
				max_val = None
			# Determine end_date: use max_val if present and not in the future, otherwise use today
			if max_val:
				try:
					max_date_only = max_val.date() if hasattr(max_val, 'date') else max_val
				except Exception:
					max_date_only = max_val
				if max_date_only and max_date_only <= today:
					end_date_eff = max_date_only
				else:
					end_date_eff = today
			else:
				end_date_eff = today
			# Format as ISO date strings
			start_date = first_of_month.isoformat()
			end_date = end_date_eff.isoformat()
			filter_clauses.append(f"{column_ident} >= %s")
			filter_params.append(start_date)
			active_filters['start_date'] = start_date
			filter_clauses.append(f"{column_ident} <= %s")
			filter_params.append(end_date)
			active_filters['end_date'] = end_date
		else:
			if start_date:
				filter_clauses.append(f"{column_ident} >= %s")
				filter_params.append(start_date)
				active_filters['start_date'] = start_date
			if end_date:
				filter_clauses.append(f"{column_ident} <= %s")
				filter_params.append(end_date)
				active_filters['end_date'] = end_date

	for field in AVG_TURN_TIME_FILTER_FIELDS:
		values = _extract_filter_list(request, request.GET, field['key'])
		clean = [v.strip() for v in values if v and v.strip() and v.strip().lower() != 'all'] if values else []
		if field.get('multi'):
			active_filters[field['key']] = [v for v in values if v] if values else []
		else:
			active_filters[field['key']] = values[0] if values else ''
		if not clean:
			continue
		if 'exact' in field:
			col = _find_exact_column(columns, field['exact'])
		else:
			col = _find_column_by_keywords(columns, field.get('keywords', []))
		if not col:
			continue
		clause_parts = []
		for val in clean:
			clause_parts.append(f"{_quote_ident(col)} ILIKE %s")
			filter_params.append(f"%{val}%")
		if clause_parts:
			filter_clauses.append('(' + ' OR '.join(clause_parts) + ')')

	# Apply Livcor exclusion only when the user has not explicitly filtered by investor.
	# If the investor filter is set (e.g., 'Livcor'), do not exclude it.
	if investor_col:
		inv_raw = active_filters.get('investor', '')
		inv_selected = inv_raw[0] if isinstance(inv_raw, list) and inv_raw else (inv_raw or '')
		if not inv_selected or (isinstance(inv_selected, str) and inv_selected.strip().lower() in ['', 'all']):
			investor_ident = _quote_ident(investor_col)
			filter_clauses.append(f"({investor_ident} IS NULL OR ({investor_ident}::text NOT ILIKE %s AND {investor_ident}::text NOT ILIKE %s))")
			filter_params.extend(['%BLACKSTONE/LIVCOR%', '%LIVCOR%'])

	# Exclude Livcor unless user explicitly selected it
	if investor_col:
		inv_selected = active_filters.get('investor', [])
		inv_selected_upper = [str(v).upper() for v in inv_selected] if inv_selected else []
		livcor_selected = any(x in inv_selected_upper for x in ['BLACKSTONE/LIVCOR', 'LIVCOR'])
		if not livcor_selected:
			inv_ident = _quote_ident(investor_col)
			filter_clauses.append(f"({inv_ident} IS NULL OR ({inv_ident}::text NOT ILIKE %s AND {inv_ident}::text NOT ILIKE %s))")
			filter_params.extend(['%BLACKSTONE/LIVCOR%', '%LIVCOR%'])

	return {
		'error': False,
		'columns': columns,
		'display_columns': display_columns,
		'alias_order': alias_order,
		'alias_to_source': alias_to_source,
		'dedup_columns': dedup_columns,
		'select_parts': select_parts,
		'filter_clauses': filter_clauses,
		'filter_params': filter_params,
		'active_filters': active_filters,
		'filter_options': filter_options,
		'rls_active': rls_active,
		'allowed_numbers': allowed_numbers,
		'allowed_names': allowed_names,
	}


def _build_avg_turn_time_drill_context(request):
	"""Build complete context for avg turn time drill-through view."""
	query_info = _prepare_avg_turn_time_drill_query(request)
	if query_info.get('error'):
		return query_info['error_context']

	columns = query_info['columns']
	display_columns = query_info['display_columns']
	alias_order = query_info['alias_order']
	select_parts = query_info['select_parts']
	filter_clauses = query_info['filter_clauses']
	filter_params = query_info['filter_params']
	active_filters = query_info['active_filters']
	filter_options = query_info['filter_options']
	dedup_columns = query_info.get('dedup_columns', [])
	rls_active = query_info.get('rls_active', False)
	allowed_numbers_info = query_info.get('allowed_numbers', [])
	allowed_names_info = query_info.get('allowed_names', [])
	no_access = rls_active and not (allowed_numbers_info or allowed_names_info)

	distinct_column_idents = [_quote_ident(col) for col in dedup_columns if col]
	if distinct_column_idents:
		dedup_source_sql = (
			f"SELECT DISTINCT {', '.join(distinct_column_idents)} FROM {AVG_TURN_TIME_DRILL_VIEW}"
		)
	else:
		dedup_source_sql = f"SELECT DISTINCT * FROM {AVG_TURN_TIME_DRILL_VIEW}"
	if filter_clauses:
		dedup_source_sql += ' WHERE ' + ' AND '.join(filter_clauses)

	if no_access:
		summary = {
			'apartment_homes': 0,
			'total_turns': 0,
			'avg_turn_days': 0,
			'percent_under_7_days': 0,
			'total_expenses': 0,
			'avg_turn_cost': 0,
		}
		empty_chart_payload = {
			'turn_costs': {'labels': [], 'datasets': []},
			'completion': {'labels': [], 'percentages': [], 'total_turns': []},
		}
		chart_data = json.dumps(empty_chart_payload)
		chart_has_data = False
	else:
		summary = _fetch_avg_turn_time_summary(filter_clauses, filter_params, columns, dedup_source_sql)

		# Build 6-month chart window: keep all non-date filters, expand date range
		_chart_start = active_filters.get('start_date', '')
		_chart_end = active_filters.get('end_date', '')
		if _chart_start and _chart_end:
			try:
				from dateutil.relativedelta import relativedelta as _rd
				_ce = datetime.strptime(_chart_end, '%Y-%m-%d')
				_cs6 = (_ce - _rd(months=5)).replace(day=1)
				_chart_start_6m = _cs6.strftime('%Y-%m-%d')
			except Exception:
				from datetime import timedelta as _td
				_ce = datetime.strptime(_chart_end, '%Y-%m-%d')
				_chart_start_6m = (_ce - _td(days=180)).strftime('%Y-%m-%d')
			# Replace start_date param with 6-month-ago start for charts
			chart_filter_params = []
			_replaced = False
			for _p in filter_params:
				if str(_p) == _chart_start and not _replaced:
					chart_filter_params.append(_chart_start_6m)
					_replaced = True
				else:
					chart_filter_params.append(_p)
			# Rebuild dedup SQL with same clauses but chart params
			chart_dedup_source_sql = dedup_source_sql  # clauses are identical, params differ
			chart_data, chart_has_data = _fetch_avg_turn_time_chart_data(
				columns, filter_clauses, chart_filter_params, chart_dedup_source_sql
			)
		else:
			chart_data, chart_has_data = _fetch_avg_turn_time_chart_data(columns, filter_clauses, filter_params, dedup_source_sql)

	# ── Year-over-Year comparison ──────────────────────────────────────────
	_yoy_start = active_filters.get('start_date', '')
	_yoy_end   = active_filters.get('end_date',   '')
	summary['yoy'] = {}
	if _yoy_start and _yoy_end and not no_access:
		try:
			_sd = datetime.strptime(_yoy_start, '%Y-%m-%d')
			_ed = datetime.strptime(_yoy_end,   '%Y-%m-%d')
			_py_start = _sd.replace(year=_sd.year - 1).strftime('%Y-%m-%d')
			_py_end   = _ed.replace(year=_ed.year - 1).strftime('%Y-%m-%d')
			_py_label = (
				f"{_sd.replace(year=_sd.year - 1).strftime('%b %d, %Y')} "
				f"\u2013 {_ed.replace(year=_ed.year - 1).strftime('%b %d, %Y')}"
			)
			# Swap current date values in filter_params for prior-year equivalents
			_py_params = []
			_rs = _re = False
			for _p in filter_params:
				if str(_p) == _yoy_start and not _rs:
					_py_params.append(_py_start); _rs = True
				elif str(_p) == _yoy_end and not _re:
					_py_params.append(_py_end);   _re = True
				else:
					_py_params.append(_p)
			_py_sum = _fetch_avg_turn_time_summary(
				filter_clauses, _py_params, columns, dedup_source_sql
			)

			def _att_yoy(cur, prev, fmt='num'):
				try:
					c, p = float(cur), float(prev)
					if p == 0:
						return None
					pct = round(abs((c - p) / p * 100), 1)
					if fmt == 'dollar':
						c_str = f"${c:,.0f}"
						p_str = f"${p:,.0f}"
					elif fmt == 'pct':
						c_str = f"{c:.2f}%"
						p_str = f"{p:.2f}%"
					elif fmt == 'dec':
						c_str = f"{c:.2f}"
						p_str = f"{p:.2f}"
					else:
						c_str = f"{c:,.0f}"
						p_str = f"{p:,.0f}"
					return {'up': c >= p, 'pct': pct, 'curr': c_str, 'prior': p_str}
				except Exception:
					return None

			summary['yoy'] = {
				'total_turns':          _att_yoy(summary['total_turns'],          _py_sum['total_turns']),
				'avg_turn_days':        _att_yoy(summary['avg_turn_days'],        _py_sum['avg_turn_days'], 'dec'),
				'percent_under_7_days': _att_yoy(summary['percent_under_7_days'], _py_sum['percent_under_7_days'], 'pct'),
				'total_expenses':       _att_yoy(summary['total_expenses'],       _py_sum['total_expenses'], 'dollar'),
				'avg_turn_cost':        _att_yoy(summary['avg_turn_cost'],        _py_sum['avg_turn_cost'], 'dollar'),
				'py_label': _py_label,
			}
		except Exception as _att_yoy_ex:
			print('Avg Turn Time YoY computation failed:', _att_yoy_ex)
			import traceback
			traceback.print_exc()
			summary['yoy'] = {}

	# Count total matching records for pagination
	count_sql = f"SELECT COUNT(*) FROM ({dedup_source_sql}) distinct_rows"

	if no_access:
		total_records = 0
	else:
		try:
			with connection.cursor() as cur:
				cur.execute(count_sql, filter_params)
				total_records = cur.fetchone()[0] or 0
		except Exception as exc:
			print('Avg turn time drill-through count query failed:', exc)
			total_records = 0

	page_size = AVG_TURN_TIME_DRILL_PAGE_SIZE
	page_param = request.GET.get('page') if hasattr(request, 'GET') else None
	try:
		requested_page = int(page_param) if page_param else 1
	except Exception:
		requested_page = 1
	if requested_page < 1:
		requested_page = 1
	if total_records:
		total_pages = (total_records + page_size - 1) // page_size
		page = min(requested_page, total_pages)
	else:
		total_pages = 1
		page = 1
	offset = (page - 1) * page_size if total_records else 0

	order_alias = 'previous_lease_move_out' if 'previous_lease_move_out' in alias_order else ('make_ready_date' if 'make_ready_date' in alias_order else (alias_order[0] if alias_order else None))
	data_sql = f"SELECT {', '.join(select_parts)} FROM ({dedup_source_sql}) distinct_rows"
	if order_alias:
		data_sql += f" ORDER BY {order_alias} DESC NULLS LAST"
	data_sql += " LIMIT %s OFFSET %s"
	data_params = list(filter_params) + [page_size, offset]

	rows = []
	result = []
	if not no_access:
		try:
			with connection.cursor() as cur:
				cur.execute(data_sql, data_params)
				result = cur.fetchall()
		except Exception as exc:
			print('Avg turn time drill-through data query failed:', exc)
			result = []

	for raw in result:
		row_dict = dict(zip(alias_order, raw))
		ordered_values = [_format_avg_turn_time_value(alias, row_dict.get(alias)) for alias in alias_order]
		rows.append(ordered_values)

	start_index = offset + 1 if total_records and rows else 0
	end_index = offset + len(rows)
	if total_records and end_index > total_records:
		end_index = total_records

	base_query_pairs = []
	if hasattr(request.GET, 'lists'):
		for key, values in request.GET.lists():
			if key == 'page':
				continue
			for val in values:
				if val:
					base_query_pairs.append((key, val))
	
	dashboard_return_url = request.GET.get('return_url') or reverse('dashboard')
	if base_query_pairs:
		base_query_pairs.append(('return_url', dashboard_return_url))
	
	def build_page_url(pg):
		pairs = list(base_query_pairs)
		pairs.append(('page', pg))
		return f"{reverse('avg_turn_time_drillthrough')}?{urlencode(pairs, doseq=True)}"
	
	prev_url = build_page_url(page - 1) if page > 1 else None
	next_url = build_page_url(page + 1) if page < total_pages else None

	export_pairs = list(base_query_pairs)
	export_base = reverse('avg_turn_time_drillthrough_export')
	if export_pairs:
		export_url = f"{export_base}?{urlencode(export_pairs, doseq=True)}"
	else:
		export_url = export_base

	reset_base = reverse('avg_turn_time_drillthrough')
	if request.GET.get('return_url'):
		drill_reset_url = f"{reset_base}?{urlencode({'return_url': request.GET.get('return_url')})}"
	else:
		drill_reset_url = reset_base

	filter_blocks = []
	for field in AVG_TURN_TIME_FILTER_FIELDS:
		key = field['key']
		is_multi = field.get('multi', False)
		filter_blocks.append({
			'key': key,
			'label': field['label'],
			'options': filter_options.get(key, []),
			'selected': active_filters.get(key, [] if is_multi else ''),
			'multi': is_multi,
		})

	# --- Property list & unit count from dashboard source (total_unit_occupancy_drill_through) ---
	# This view only has property_name (no property_number), so RLS uses property_name only.
	property_list = []
	total_properties = 0
	portfolio_unit_count = 0
	try:
		_occ_view = 'web_ai.total_unit_occupancy_drill_through'
		_plist_sql = (
			"SELECT DISTINCT property_name FROM " + _occ_view
			+ " WHERE property_name IS NOT NULL AND TRIM(property_name::text) <> ''"
		)
		_plist_params = []
		if rls_active and allowed_names_info:
			_plist_sql += f" AND property_name IN ({','.join(['%s'] * len(allowed_names_info))})"
			_plist_params.extend(allowed_names_info)
		elif rls_active and not allowed_names_info:
			_plist_sql += ' AND 1=0'
		_plist_sql += ' ORDER BY property_name'
		with connection.cursor() as cur:
			cur.execute(_plist_sql, _plist_params)
			property_list = [r[0] for r in cur.fetchall()]
		total_properties = len(property_list)
		# Unit count = total rows in the same view (each row = 1 unit)
		_ucount_sql = (
			"SELECT COUNT(*) FROM " + _occ_view
			+ " WHERE property_name IS NOT NULL AND TRIM(property_name::text) <> ''"
		)
		if rls_active and allowed_names_info:
			_ucount_sql += f" AND property_name IN ({','.join(['%s'] * len(allowed_names_info))})"
		elif rls_active and not allowed_names_info:
			_ucount_sql += ' AND 1=0'
		with connection.cursor() as cur:
			cur.execute(_ucount_sql, _plist_params)
			portfolio_unit_count = cur.fetchone()[0] or 0
	except Exception as _att_exc:
		print('Avg turn time property list/unit count failed:', _att_exc)
		property_list = []
		total_properties = 0
		portfolio_unit_count = 0

	# Format dates for subtitle display
	_att_sd = active_filters.get('start_date', '')
	_att_ed = active_filters.get('end_date', '')
	try:
		_att_sd_display = datetime.strptime(_att_sd, '%Y-%m-%d').strftime('%b %d, %Y') if _att_sd else ''
	except Exception:
		_att_sd_display = _att_sd
	try:
		_att_ed_display = datetime.strptime(_att_ed, '%Y-%m-%d').strftime('%b %d, %Y') if _att_ed else ''
	except Exception:
		_att_ed_display = _att_ed

	# --- Per-property snapshot for house-icon modal ---
	import json as _att_json
	att_property_snapshot = []
	if not no_access:
		try:
			prop_col = _find_column_by_keywords(columns, ['property', 'name'])
			turn_time_col = _find_column_by_keywords(columns, ['turn', 'time', 'measure'])
			capx_col = _find_column_by_keywords(columns, ['capx', 'expense'])
			rehab_col = _find_column_by_keywords(columns, ['rehab', 'expense'])
			standard_col = _find_column_by_keywords(columns, ['standard', 'expense'])
			if prop_col:
				_snap_parts = [
					f"{_quote_ident(prop_col)} AS property_name",
					"COUNT(*) AS total_turns",
				]
				if turn_time_col:
					_snap_parts.append(f"AVG({_quote_ident(turn_time_col)}) AS avg_turn")
					_snap_parts.append(f"SUM(CASE WHEN {_quote_ident(turn_time_col)} < 7 THEN 1 ELSE 0 END) AS under_7")
				else:
					_snap_parts.append("0 AS avg_turn")
					_snap_parts.append("0 AS under_7")
				if capx_col and rehab_col and standard_col:
					_snap_parts.append(
						f"SUM(COALESCE({_quote_ident(capx_col)}, 0) + COALESCE({_quote_ident(rehab_col)}, 0) + COALESCE({_quote_ident(standard_col)}, 0)) AS total_exp"
					)
					_snap_parts.append(
						f"AVG(COALESCE({_quote_ident(capx_col)}, 0) + COALESCE({_quote_ident(rehab_col)}, 0) + COALESCE({_quote_ident(standard_col)}, 0)) AS avg_cost"
					)
				else:
					_snap_parts.append("0 AS total_exp")
					_snap_parts.append("0 AS avg_cost")
				_snap_sql = (
					f"SELECT {', '.join(_snap_parts)} "
					f"FROM ({dedup_source_sql}) att_snap "
					f"WHERE {_quote_ident(prop_col)} IS NOT NULL "
					f"GROUP BY {_quote_ident(prop_col)} "
					f"ORDER BY {_quote_ident(prop_col)}"
				)
				with connection.cursor() as cur:
					cur.execute(_snap_sql, filter_params)
					for _r in cur.fetchall():
						_tot = _r[1] or 0
						_avg = float(_r[2] or 0)
						_u7 = _r[3] or 0
						_texp = float(_r[4] or 0)
						_acost = float(_r[5] or 0)
						att_property_snapshot.append({
							'name': _r[0],
							'total_turns': _tot,
							'avg_turn_days': round(_avg, 2),
							'pct_under_7': round((_u7 / _tot * 100) if _tot > 0 else 0, 2),
							'total_expenses': round(_texp, 0),
							'avg_turn_cost': round(_acost, 0),
						})
		except Exception as _snap_ex:
			print('Avg turn time property snapshot failed:', _snap_ex)
	property_snapshot_json = _att_json.dumps(att_property_snapshot)

	return {
		'table_columns': display_columns,
		'table_rows': rows,
		'metrics': summary,
		'filters': {
			**active_filters,
			'start_date': active_filters.get('start_date', ''),
			'end_date': active_filters.get('end_date', ''),
			'start_date_display': _att_sd_display,
			'end_date_display': _att_ed_display,
		},
		'filter_options': filter_options,
		'filter_blocks': filter_blocks,
		'chart_data': chart_data,
		'chart_has_data': chart_has_data,
		'columns': columns,
		'pagination': {
			'page': page,
			'total_pages': total_pages,
			'total_count': total_records,
			'start_index': start_index,
			'end_index': end_index,
			'page_size': page_size,
			'has_prev': page > 1,
			'has_next': page < total_pages,
			'prev_url': prev_url,
			'next_url': next_url,
		},
		'dashboard_return_url': dashboard_return_url,
		'drill_reset_url': drill_reset_url,
		'export_url': export_url,
		'property_list': property_list,
		'total_properties': total_properties,
		'portfolio_unit_count': portfolio_unit_count,
		'property_snapshot_json': property_snapshot_json,
	}


@login_required
def avg_turn_time_drillthrough_view(request):
	"""View for avg turn time drill-through page."""
	context = _build_avg_turn_time_drill_context(request)
	context = _apply_sso_context(context, request)
	context['drillthrough_page_title'] = 'Average Turn Time Drill-Through'
	return render(request, 'dashboard/avg_turn_time_drillthrough.html', context)


@login_required
def avg_turn_time_drillthrough_csv(request):
	"""Export avg turn time drill-through data as CSV."""
	query_info = _prepare_avg_turn_time_drill_query(request)
	if query_info.get('error'):
		return HttpResponse('Data unavailable', status=500)

	display_columns = query_info['display_columns']
	alias_order = query_info['alias_order']
	select_parts = query_info['select_parts']
	filter_clauses = query_info['filter_clauses']
	filter_params = query_info['filter_params']
	dedup_columns = query_info.get('dedup_columns', [])

	order_alias = 'make_ready_date' if 'make_ready_date' in alias_order else (alias_order[0] if alias_order else None)
	distinct_column_idents = [_quote_ident(col) for col in dedup_columns if col]
	if distinct_column_idents:
		dedup_source_sql = (
			f"SELECT DISTINCT {', '.join(distinct_column_idents)} FROM {AVG_TURN_TIME_DRILL_VIEW}"
		)
	else:
		dedup_source_sql = f"SELECT DISTINCT * FROM {AVG_TURN_TIME_DRILL_VIEW}"
	if filter_clauses:
		dedup_source_sql += ' WHERE ' + ' AND '.join(filter_clauses)

	data_sql = f"SELECT {', '.join(select_parts)} FROM ({dedup_source_sql}) distinct_rows"
	if order_alias:
		data_sql += f" ORDER BY {order_alias} DESC NULLS LAST"
	data_sql += " LIMIT 10000"

	rows = []
	try:
		with connection.cursor() as cur:
			cur.execute(data_sql, filter_params)
			result = cur.fetchall()
	except Exception as exc:
		print('Avg turn time drill-through CSV export failed:', exc)
		return HttpResponse('Export failed', status=500)

	for raw in result:
		row_dict = dict(zip(alias_order, raw))
		ordered_values = [_format_avg_turn_time_value(alias, row_dict.get(alias)) for alias in alias_order]
		rows.append(ordered_values)

	response = HttpResponse(content_type='text/csv')
	response['Content-Disposition'] = 'attachment; filename="avg_turn_time_data.csv"'

	writer = csv.writer(response)
	writer.writerow([col['label'] for col in display_columns])
	for row in rows:
		writer.writerow(row)

	return response


# ============================================================================
# Vacancy Cost Drill-Through Views
# ============================================================================

VACANCY_COST_FILTER_FIELDS = [
	{'key': 'community', 'label': 'Community', 'keywords': ['community'], 'multi': True},
	{'key': 'regional_vp', 'label': 'Regional VP | Sr. VP', 'keywords': ['regional', 'vp'], 'multi': True},
	{'key': 'regional_manager', 'label': 'Regional Manager', 'keywords': ['regional', 'area', 'manager'], 'multi': True},
	{'key': 'investor', 'label': 'Investor', 'keywords': ['investor'], 'multi': True},
]


def _vacancy_status_badge(status):
	"""Return an HTML badge for invoice status display in data tables."""
	from django.utils.safestring import mark_safe
	colors = {
		'Approved': '#059669',
		'Pending': '#D97706',
		'Mixed': '#6366F1',
		'No Invoices': '#94A3B8',
		'Other': '#64748B',
	}
	color = colors.get(status, '#64748B')
	html = (
		f'<span style="display:inline-block;padding:2px 10px;border-radius:12px;'
		f'font-size:11px;font-weight:600;color:#fff;background:{color};">'
		f'{status}</span>'
	)
	return mark_safe(html)


def _build_vacancy_cost_drill_context(request):
	"""Build context for vacancy cost drill-through — currently vacant units."""
	import json

	columns = _get_avg_turn_time_drill_columns()
	if not columns:
		return {
			'metrics': {}, 'unit_data': [], 'filters': {},
			'filter_blocks': [], 'chart_data': '{}', 'chart_has_data': False,
			'error': 'The avg turn time drill-through view is currently unavailable.',
			'community_count': 0, 'total_units_in_scope': 0,
			'table_columns': [], 'table_rows': [],
		}

	_apply_sso_context({}, request)
	allowed_property_numbers, allowed_property_names = _get_user_property_access(request)
	if allowed_property_numbers is None and allowed_property_names is None:
		allowed_numbers = []
		allowed_names = []
		rls_active = False
	else:
		allowed_numbers = sorted({int(p) for p in (allowed_property_numbers or []) if p is not None})
		allowed_names = sorted({str(name).strip() for name in (allowed_property_names or []) if name})
		rls_active = True

	# Find key columns
	property_number_col = (
		_find_exact_column(columns, 'property_number')
		or _find_column_by_keywords(columns, ['property', 'number'])
	)
	property_name_col = (
		_find_exact_column(columns, 'property_name')
		or _find_column_by_keywords(columns, ['property', 'name'])
		or _find_column_by_keywords(columns, ['community'])
	)
	community_col = _find_column_by_keywords(columns, ['community'])
	investor_col = _find_column_by_keywords(columns, ['investor'])
	vacant_days_col = _find_column_by_keywords(columns, ['vacant', 'days'])
	capx_col = _find_column_by_keywords(columns, ['capx', 'expense'])
	rehab_col = _find_column_by_keywords(columns, ['rehab', 'expense'])
	standard_col = _find_column_by_keywords(columns, ['standard', 'expense'])
	one_site_col = _find_exact_column(columns, 'OneSiteID-Property-Unit')
	move_out_col = _find_exact_column(columns, 'Previous Lease Move Out')
	move_in_col = _find_exact_column(columns, 'move_in_date')
	invoice_status_col = _find_exact_column(columns, 'invoice_status')
	sum_line_item_col = _find_exact_column(columns, 'sum_of_line_item_total')
	floor_plan_col = _find_exact_column(columns, 'Floor Plan')
	unit_col = _find_exact_column(columns, 'unit')

	# Get filter options
	filter_options = _fetch_avg_turn_time_filter_options(
		columns,
		property_number_col=property_number_col,
		property_name_col=property_name_col,
		community_col=community_col,
		allowed_numbers=allowed_numbers,
		allowed_names=allowed_names,
	)

	# Build filter clauses
	filter_clauses = []
	filter_params = []
	active_filters = {}

	# Core vacancy filter: only truly vacated units (moved out already, no new move-in)
	if move_in_col:
		filter_clauses.append(f"{_quote_ident(move_in_col)} IS NULL")
	if move_out_col:
		filter_clauses.append(f"{_quote_ident(move_out_col)} <= CURRENT_DATE")

	# RLS
	property_filter_clauses = []
	property_filter_params = []
	if allowed_numbers and property_number_col:
		number_params = [str(num) for num in allowed_numbers]
		placeholders = ','.join(['%s'] * len(number_params))
		property_filter_clauses.append(f"TRIM({_quote_ident(property_number_col)}::text) IN ({placeholders})")
		property_filter_params.extend(number_params)
	elif allowed_numbers and community_col:
		number_params = [f"{num}-%" for num in allowed_numbers]
		community_ident = _quote_ident(community_col)
		clause = ' OR '.join([f"TRIM({community_ident}::text) ILIKE %s" for _ in number_params])
		property_filter_clauses.append('(' + clause + ')')
		property_filter_params.extend(number_params)
	if allowed_names and property_name_col:
		name_params = [str(name) for name in allowed_names]
		placeholders = ','.join(['%s'] * len(name_params))
		property_filter_clauses.append(f"TRIM({_quote_ident(property_name_col)}::text) IN ({placeholders})")
		property_filter_params.extend(name_params)

	if rls_active:
		if property_filter_clauses:
			filter_clauses.append('(' + ' OR '.join(property_filter_clauses) + ')')
			filter_params.extend(property_filter_params)
		else:
			filter_clauses.append('1=0')

	# No date range for current vacancy view (date filters reserved for Trend/Forecast)

	# Multi-select filters
	for field in VACANCY_COST_FILTER_FIELDS:
		values = _extract_filter_list(request, request.GET, field['key'])
		clean = [v.strip() for v in values if v and v.strip() and v.strip().lower() != 'all'] if values else []
		if field.get('multi'):
			active_filters[field['key']] = [v for v in values if v] if values else []
		else:
			active_filters[field['key']] = values[0] if values else ''
		if not clean:
			continue
		col = None
		if 'exact' in field:
			col = _find_exact_column(columns, field['exact'])
		else:
			col = _find_column_by_keywords(columns, field.get('keywords', []))
		if not col:
			continue
		clause_parts = []
		for val in clean:
			clause_parts.append(f"{_quote_ident(col)} ILIKE %s")
			filter_params.append(f"%{val}%")
		if clause_parts:
			filter_clauses.append('(' + ' OR '.join(clause_parts) + ')')

	# Livcor exclusion
	if investor_col:
		inv_raw = active_filters.get('investor', '')
		inv_selected = inv_raw[0] if isinstance(inv_raw, list) and inv_raw else (inv_raw or '')
		if not inv_selected or (isinstance(inv_selected, str) and inv_selected.strip().lower() in ['', 'all']):
			investor_ident = _quote_ident(investor_col)
			filter_clauses.append(f"({investor_ident} IS NULL OR ({investor_ident}::text NOT ILIKE %s AND {investor_ident}::text NOT ILIKE %s))")
			filter_params.extend(['%BLACKSTONE/LIVCOR%', '%LIVCOR%'])

	# ── Column identifiers ──
	pn_ident = _quote_ident(property_name_col) if property_name_col else "'Unknown'"
	os_ident = _quote_ident(one_site_col) if one_site_col else "''"
	vd_ident = _quote_ident(vacant_days_col) if vacant_days_col else '0'
	cx_ident = _quote_ident(capx_col) if capx_col else '0'
	rh_ident = _quote_ident(rehab_col) if rehab_col else '0'
	st_ident = _quote_ident(standard_col) if standard_col else '0'
	ut_ident = _quote_ident(unit_col) if unit_col else "''"
	fp_ident = _quote_ident(floor_plan_col) if floor_plan_col else "''"
	mo_ident = _quote_ident(move_out_col) if move_out_col else 'NULL'
	is_ident = _quote_ident(invoice_status_col) if invoice_status_col else 'NULL'
	sl_ident = _quote_ident(sum_line_item_col) if sum_line_item_col else '0'
	cost_type_col = _find_exact_column(columns, 'cost_type')
	gl_desc_col = _find_exact_column(columns, 'gl_description')
	ct_ident = _quote_ident(cost_type_col) if cost_type_col else "''"
	gl_ident = _quote_ident(gl_desc_col) if gl_desc_col else "''"

	where_sql = ' AND '.join(filter_clauses) if filter_clauses else '1=1'

	# ── Query 1: Unit-level data (one row per unit) ──
	unit_sql = f"""
		SELECT DISTINCT ON ({os_ident})
			{pn_ident} AS property_name,
			{ut_ident} AS unit,
			{fp_ident} AS floor_plan,
			{mo_ident} AS move_out_date,
			COALESCE({vd_ident}, 0) AS vacant_days,
			COALESCE({cx_ident}, 0) AS capx_expense,
			COALESCE({rh_ident}, 0) AS rehab_expense,
			COALESCE({st_ident}, 0) AS standard_expense,
			COALESCE({cx_ident}, 0) + COALESCE({rh_ident}, 0) + COALESCE({st_ident}, 0) AS turn_cost,
			{os_ident} AS onesite_id
		FROM {AVG_TURN_TIME_DRILL_VIEW}
		WHERE {where_sql}
		ORDER BY {os_ident}, {pn_ident}
	"""

	# ── Query 2: Invoice status aggregation per unit ──
	status_sql = f"""
		SELECT {os_ident} AS onesite_id,
			CASE
				WHEN COUNT(*) FILTER (WHERE {is_ident} IS NOT NULL) = 0
					THEN 'No Invoices'
				WHEN COUNT(*) FILTER (WHERE {is_ident} ILIKE '%%Pending%%') > 0
					 AND COUNT(*) FILTER (WHERE {is_ident} = 'Approved') > 0
					THEN 'Mixed'
				WHEN COUNT(*) FILTER (WHERE {is_ident} ILIKE '%%Pending%%') > 0
					THEN 'Pending'
				WHEN COUNT(*) FILTER (WHERE {is_ident} = 'Approved') =
					 COUNT(*) FILTER (WHERE {is_ident} IS NOT NULL)
					THEN 'Approved'
				ELSE 'Other'
			END AS unit_status,
			COALESCE(SUM(CASE WHEN {is_ident} = 'Approved'
				THEN {sl_ident} ELSE 0 END), 0) AS approved_cost,
			COALESCE(SUM(CASE WHEN {is_ident} ILIKE '%%Pending%%'
				THEN {sl_ident} ELSE 0 END), 0) AS pending_cost
		FROM {AVG_TURN_TIME_DRILL_VIEW}
		WHERE {where_sql}
		GROUP BY {os_ident}
	"""

	# ── Query 3: Line items per unit (for cost tooltips) ──
	# Count how many units share each line item (same gl + amount + date + property)
	# and divide the amount to get the per-unit share.
	inv_date_col = _find_exact_column(columns, 'invoice_date')
	id_ident = _quote_ident(inv_date_col) if inv_date_col else 'NULL'
	lineitem_sql = f"""
		SELECT onesite_id, cost_type, gl_description,
			   line_total / GREATEST(unit_share_count, 1) AS per_unit_amount,
			   unit_share_count
		FROM (
			SELECT {os_ident} AS onesite_id,
				COALESCE({ct_ident}, '') AS cost_type,
				COALESCE({gl_ident}, '') AS gl_description,
				COALESCE({sl_ident}, 0) AS line_total,
				COUNT(*) OVER (
					PARTITION BY {pn_ident}, {gl_ident}, {sl_ident}, {id_ident}
				) AS unit_share_count
			FROM {AVG_TURN_TIME_DRILL_VIEW}
			WHERE {where_sql}
			  AND {sl_ident} IS NOT NULL AND {sl_ident} != 0
		) sub
		ORDER BY onesite_id, cost_type, gl_description
	"""

	unit_rows = []
	status_map = {}
	lineitem_map = {}  # {onesite_id: {'CapEx': [items], 'Standard': [items], ...}}
	try:
		with connection.cursor() as cur:
			cur.execute(unit_sql, filter_params)
			unit_rows = cur.fetchall()
	except Exception as exc:
		print('Vacancy cost unit query failed:', exc)

	try:
		with connection.cursor() as cur:
			cur.execute(status_sql, filter_params)
			for srow in cur.fetchall():
				status_map[str(srow[0]).strip()] = {
					'unit_status': srow[1],
					'approved_cost': float(srow[2] or 0),
					'pending_cost': float(srow[3] or 0),
				}
	except Exception as exc:
		print('Vacancy cost status query failed:', exc)

	try:
		with connection.cursor() as cur:
			cur.execute(lineitem_sql, filter_params)
			for li_row in cur.fetchall():
				oid = str(li_row[0]).strip()
				ctype = str(li_row[1]).strip()
				gl = str(li_row[2]).strip()
				per_unit = float(li_row[3] or 0)
				share_count = int(li_row[4] or 1)
				if oid not in lineitem_map:
					lineitem_map[oid] = {}
				if ctype not in lineitem_map[oid]:
					lineitem_map[oid][ctype] = []
				item = {'gl': gl, 'amount': round(per_unit, 2)}
				if share_count > 1:
					item['shared'] = share_count
				lineitem_map[oid][ctype].append(item)
	except Exception as exc:
		print('Vacancy cost lineitem query failed:', exc)

	# Merge unit data with status
	unit_data = []
	for row in unit_rows:
		onesite_id = str(row[9]).strip()
		status_info = status_map.get(onesite_id, {
			'unit_status': 'No Invoices', 'approved_cost': 0, 'pending_cost': 0,
		})
		move_out_val = row[3]
		if move_out_val:
			try:
				move_out_display = move_out_val.strftime('%b %d, %Y') if hasattr(move_out_val, 'strftime') else str(move_out_val)
			except Exception:
				move_out_display = str(move_out_val)
		else:
			move_out_display = '-'

		unit_data.append({
			'community': str(row[0] or '').strip(),
			'unit': str(row[1] or '').strip(),
			'floor_plan': str(row[2] or '').strip(),
			'move_out_date': move_out_val,
			'move_out_display': move_out_display,
			'vacant_days': int(row[4] or 0),
			'capx_expense': round(float(row[5] or 0), 2),
			'rehab_expense': round(float(row[6] or 0), 2),
			'standard_expense': round(float(row[7] or 0), 2),
			'turn_cost': round(float(row[8] or 0), 2),
			'unit_status': status_info['unit_status'],
			'approved_cost': round(status_info['approved_cost'], 2),
			'pending_cost': round(status_info['pending_cost'], 2),
			'onesite_id': onesite_id,
		})

	# Summary metrics
	total_vacant_units = len(unit_data)
	total_turn_cost = sum(u['turn_cost'] for u in unit_data)
	avg_turn_cost = round(total_turn_cost / total_vacant_units, 2) if total_vacant_units else 0
	total_pending = sum(u['pending_cost'] for u in unit_data)
	total_approved = sum(u['approved_cost'] for u in unit_data)

	summary = {
		'total_vacant_units': total_vacant_units,
		'total_turn_cost': round(total_turn_cost, 2),
		'avg_turn_cost': avg_turn_cost,
		'total_pending': round(total_pending, 2),
		'total_approved': round(total_approved, 2),
	}

	# Chart data
	community_chart = {}
	for u in unit_data:
		comm = u['community']
		if comm not in community_chart:
			community_chart[comm] = {'approved': 0, 'pending': 0}
		community_chart[comm]['approved'] += u['approved_cost']
		community_chart[comm]['pending'] += u['pending_cost']

	top_communities = sorted(
		community_chart.items(),
		key=lambda x: x[1]['approved'] + x[1]['pending'],
		reverse=True,
	)[:20]

	total_capx = sum(u['capx_expense'] for u in unit_data)
	total_rehab = sum(u['rehab_expense'] for u in unit_data)
	total_standard = sum(u['standard_expense'] for u in unit_data)

	chart_payload = {
		'community_bar': {
			'labels': [c[0] for c in top_communities],
			'approved': [round(c[1]['approved'], 2) for c in top_communities],
			'pending': [round(c[1]['pending'], 2) for c in top_communities],
		},
		'cost_breakdown': {
			'labels': ['CapEx', 'Rehab', 'Standard'],
			'values': [round(total_capx, 2), round(total_rehab, 2), round(total_standard, 2)],
		},
	}

	chart_bar_height = max(300, len(top_communities) * 32)

	# Filter blocks for template
	filter_blocks = []
	for field in VACANCY_COST_FILTER_FIELDS:
		key = field['key']
		filter_blocks.append({
			'key': key,
			'label': field['label'],
			'multi': field.get('multi', False),
			'options': filter_options.get(key, []),
			'selected': active_filters.get(key, ''),
		})

	dashboard_return_url = request.GET.get('return_url') or reverse('dashboard')
	reset_base = reverse('vacancy_cost_drillthrough')
	if request.GET.get('return_url'):
		from urllib.parse import urlencode
		drill_reset_url = f"{reset_base}?{urlencode({'return_url': request.GET.get('return_url')})}"
	else:
		drill_reset_url = reset_base

	export_base = reverse('vacancy_cost_drillthrough_export')
	qs = request.GET.urlencode()
	export_url = f"{export_base}?{qs}" if qs else export_base

	# Build table for _drillthrough_data_table.html partial
	table_columns = [
		{'label': 'Community'},
		{'label': 'Unit'},
		{'label': 'Floor Plan'},
		{'label': 'Move Out Date'},
		{'label': 'Vacant Days'},
		{'label': 'CapEx'},
		{'label': 'Rehab'},
		{'label': 'Standard'},
		{'label': 'Total Turn Cost'},
		{'label': 'Status'},
	]
	def _cost_cell_html(amount, items):
		"""Wrap a cost amount in a tooltip span showing line item breakdown.
		Each item has 'gl', 'amount' (per-unit share), and optional 'shared' count."""
		from html import escape as h
		display = f"${amount:,.0f}"
		if not items:
			return display
		rows_html = ''
		for it in items:
			gl_label = h(it['gl'])
			if it.get('shared', 1) > 1:
				gl_label += f' <span style="opacity:.6;font-size:10px;">(1/{it["shared"]})</span>'
			rows_html += (
				f'<tr><td style="padding:2px 10px 2px 0;white-space:nowrap;">{gl_label}</td>'
				f'<td style="padding:2px 0;text-align:right;white-space:nowrap;">${it["amount"]:,.2f}</td></tr>'
			)
		total = sum(it['amount'] for it in items)
		rows_html += (
			f'<tr style="border-top:1px solid rgba(255,255,255,.25);">'
			f'<td style="padding:4px 10px 0 0;font-weight:700;">Total</td>'
			f'<td style="padding:4px 0 0;text-align:right;font-weight:700;">${total:,.2f}</td></tr>'
		)
		tip = f'<table style="border-collapse:collapse;font-size:11.5px;">{rows_html}</table>'
		# Encode for safe attribute embedding
		safe_tip = tip.replace('&', '&amp;').replace('"', '&quot;')
		return mark_safe(
			f'<span class="cost-tip" data-cost-tip="{safe_tip}"'
			f' style="cursor:help;text-decoration:underline;text-decoration-style:dotted;">'
			f'{display}</span>'
		)

	sorted_units = sorted(unit_data, key=lambda x: x['turn_cost'], reverse=True)
	table_rows = []
	for u in sorted_units:
		oid = u['onesite_id']
		li = lineitem_map.get(oid, {})
		capx_items = li.get('CapEx', [])
		rehab_items = li.get('Rehab', [])
		std_items = li.get('Standard', [])
		# Total Turn Cost tooltip: all line items combined
		all_items = capx_items + rehab_items + std_items
		table_rows.append([
			u['community'],
			u['unit'],
			u['floor_plan'],
			u['move_out_display'],
			u['vacant_days'],
			_cost_cell_html(u['capx_expense'], capx_items),
			_cost_cell_html(u['rehab_expense'], rehab_items),
			_cost_cell_html(u['standard_expense'], std_items),
			_cost_cell_html(u['turn_cost'], all_items),
			_vacancy_status_badge(u['unit_status']),
		])

	communities_list = sorted(set(u['community'] for u in unit_data))

	return {
		'metrics': summary,
		'unit_data': unit_data,
		'filters': active_filters,
		'filter_options': filter_options,
		'filter_blocks': filter_blocks,
		'filter_fields': [{'key': f['key'], 'label': f['label'], 'multi': f.get('multi', False)} for f in VACANCY_COST_FILTER_FIELDS],
		'chart_data': json.dumps(chart_payload),
		'chart_has_data': bool(unit_data),
		'chart_bar_height': chart_bar_height,
		'dashboard_return_url': dashboard_return_url,
		'drill_reset_url': drill_reset_url,
		'export_url': export_url,
		'community_count': len(communities_list),
		'total_units_in_scope': total_vacant_units,
		'property_list': communities_list,
		'unit_list': [{'community': u['community'], 'unit': u['unit'], 'vacant_days': u['vacant_days'], 'turn_cost': u['turn_cost']} for u in unit_data],
		'table_columns': table_columns,
		'table_rows': table_rows,
		'count_label': 'vacant units',
		'empty_label': 'vacant units',
		'rls_active': rls_active,
	}


@login_required
def vacancy_cost_drillthrough_view(request):
	"""View for vacancy cost drill-through page."""
	context = _build_vacancy_cost_drill_context(request)
	context = _apply_sso_context(context, request)
	context['drillthrough_page_title'] = 'Vacancy Cost Analysis'
	return render(request, 'dashboard/vacancy_cost_drillthrough.html', context)


@login_required
def vacancy_cost_drillthrough_csv(request):
	"""Export vacant unit data as CSV or Excel."""
	from datetime import datetime as _dt
	context = _build_vacancy_cost_drill_context(request)
	unit_data = context.get('unit_data', [])
	export_format = request.GET.get('format', 'csv').lower()
	timestamp = _dt.now().strftime('%Y%m%d_%H%M%S')

	headers = [
		'Community', 'Unit', 'Floor Plan', 'Move Out Date',
		'Vacant Days', 'CapEx', 'Rehab', 'Standard',
		'Total Turn Cost', 'Approved Cost', 'Pending Cost', 'Status',
	]
	rows = []
	for u in sorted(unit_data, key=lambda x: x['turn_cost'], reverse=True):
		rows.append([
			u['community'], u['unit'], u['floor_plan'], u['move_out_display'],
			u['vacant_days'], u['capx_expense'], u['rehab_expense'],
			u['standard_expense'], u['turn_cost'],
			u['approved_cost'], u['pending_cost'], u['unit_status'],
		])

	if export_format == 'xlsx':
		try:
			import openpyxl
			from openpyxl.utils import get_column_letter
			from openpyxl.styles import Font
			from io import BytesIO

			wb = openpyxl.Workbook()
			ws = wb.active
			ws.title = 'Vacant Units'
			bold_font = Font(bold=True)
			for col_idx, h in enumerate(headers, 1):
				cell = ws.cell(row=1, column=col_idx, value=h)
				cell.font = bold_font
			for row_idx, row in enumerate(rows, 2):
				for col_idx, val in enumerate(row, 1):
					ws.cell(row=row_idx, column=col_idx, value=val)
			for col_idx in range(1, len(headers) + 1):
				col_letter = get_column_letter(col_idx)
				max_len = len(headers[col_idx - 1])
				for row_idx in range(2, min(len(rows) + 2, 52)):
					cell_val = ws.cell(row=row_idx, column=col_idx).value
					if cell_val is not None:
						max_len = max(max_len, len(str(cell_val)))
				ws.column_dimensions[col_letter].width = min(max_len + 3, 40)
			ws.freeze_panes = 'A2'

			buf = BytesIO()
			wb.save(buf)
			buf.seek(0)
			response = HttpResponse(
				buf.getvalue(),
				content_type='application/vnd.openxmlformats-officedocument.spreadsheetml.sheet',
			)
			response['Content-Disposition'] = f'attachment; filename="vacant_units_{timestamp}.xlsx"'
			return response
		except ImportError:
			pass  # Fall through to CSV

	response = HttpResponse(content_type='text/csv')
	response['Content-Disposition'] = f'attachment; filename="vacant_units_{timestamp}.csv"'
	writer = csv.writer(response)
	writer.writerow(headers)
	for row in rows:
		writer.writerow(row)
	return response


# ============================================================================
# Trade Out Drill-Through Views
# ============================================================================

def _format_trade_out_value(index, value):
	"""Format trade-out drill-through values for display.
	
	Args:
		index: Column index (0-11)
		value: Raw value from database
		
	Returns:
		Formatted string for display
	"""
	from datetime import datetime, date
	from decimal import Decimal
	
	# Column indices: 0=property_name, 1=unit, 2=floor_plan,
	# 3=current_lease_start_date, 4=trade_out_dollar, 5=current_lease_effective_rent,
	# 6=previous_lease_effective_rent, 7=current_lease_term, 8=previous_lease_term,
	# 9=investor
	
	if value is None:
		return '-'
	
	# Date field (index 3)
	if index == 3:
		if isinstance(value, (datetime, date)):
			return value.strftime('%b %d, %Y')
		try:
			parsed = datetime.strptime(str(value), '%Y-%m-%d').date()
			return parsed.strftime('%b %d, %Y')
		except Exception:
			return str(value)

	# Currency fields (indices 4, 5, 6)
	if index in [4, 5, 6]:
		try:
			if isinstance(value, Decimal):
				value = float(value)
			# Handle PostgreSQL money-type strings like "$1,525.00"
			if isinstance(value, str):
				value = value.replace('$', '').replace(',', '').strip()
			num_val = float(value)
			return f'${num_val:,.0f}'
		except Exception:
			return str(value)
	
	# Text fields - just return as string
	text = str(value).strip()
	return text if text else '-'


@login_required
def trade_out_drillthrough_view(request):
	"""View for trade-out drill-through page showing renewal vs new lease trade-out analysis."""
	from django.db import connection
	from decimal import Decimal
	from datetime import date
	from dateutil.relativedelta import relativedelta

	_apply_sso_context({}, request)
	allowed_property_numbers, allowed_property_names = _get_user_property_access(request)
	if allowed_property_numbers is None and allowed_property_names is None:
		allowed_numbers = []
		allowed_names = []
		rls_active = False
	else:
		allowed_numbers_set = set()
		for num in (allowed_property_numbers or []):
			try:
				if num is None:
					continue
				allowed_numbers_set.add(int(num))
			except (TypeError, ValueError):
				continue
		allowed_numbers = sorted(allowed_numbers_set)
		allowed_names = sorted({str(name).strip() for name in (allowed_property_names or []) if name and str(name).strip()})
		rls_active = True

	no_property_access = rls_active and not (allowed_numbers or allowed_names)
	rls_condition_parts = []
	rls_params = []
	if allowed_numbers:
		cleaned_expr = "REPLACE(TRIM(community), ' ', '')"
		number_conditions = ' OR '.join([f"{cleaned_expr} ILIKE %s" for _ in allowed_numbers])
		rls_condition_parts.append('(' + number_conditions + ')')
		rls_params.extend([f"{num}-%" for num in allowed_numbers])
	if allowed_names:
		placeholders = ','.join(['%s'] * len(allowed_names))
		rls_condition_parts.append(f"TRIM(property_name)::text IN ({placeholders})")
		rls_params.extend(allowed_names)
	rls_combined_clause = '(' + ' OR '.join(rls_condition_parts) + ')' if rls_condition_parts else ''
	
	# Get filter parameters (multi-select for category filters)
	community_list = _extract_filter_list(request, request.GET, 'community')
	community_list = [v for v in community_list if v and v.strip().lower() != 'all']
	regional_vp_list = _extract_filter_list(request, request.GET, 'regional_vp')
	regional_vp_list = [v for v in regional_vp_list if v and v.strip().lower() != 'all']
	regional_manager_list = _extract_filter_list(request, request.GET, 'regional_manager')
	regional_manager_list = [v for v in regional_manager_list if v and v.strip().lower() != 'all']
	investor_list = _extract_filter_list(request, request.GET, 'investor')
	investor_list = [v for v in investor_list if v and v.strip().lower() != 'all']
	start_date = request.GET.get('start_date', '')
	end_date = request.GET.get('end_date', '')
	criteria = request.GET.get('criteria', 'start')  # 'start' or 'signed'

	# Default to previous month if no dates provided
	if not start_date and not end_date:
		today = date.today()
		# Calculate first and last day of previous month
		first_of_current_month = date(today.year, today.month, 1)
		last_of_previous_month = first_of_current_month - relativedelta(days=1)
		first_of_previous_month = date(last_of_previous_month.year, last_of_previous_month.month, 1)
		start_date = first_of_previous_month.isoformat()
		end_date = last_of_previous_month.isoformat()

	# Build WHERE clause
	where_clauses = []
	params = []

	if community_list:
		clause_parts = ['community ILIKE %s' for _ in community_list]
		where_clauses.append('(' + ' OR '.join(clause_parts) + ')')
		params.extend([f'%{v}%' for v in community_list])
	if regional_vp_list:
		clause_parts = ['"Regional VP  | Sr. VP" ILIKE %s' for _ in regional_vp_list]
		where_clauses.append('(' + ' OR '.join(clause_parts) + ')')
		params.extend([f'%{v}%' for v in regional_vp_list])
	if regional_manager_list:
		clause_parts = ['regional_area_manager ILIKE %s' for _ in regional_manager_list]
		where_clauses.append('(' + ' OR '.join(clause_parts) + ')')
		params.extend([f'%{v}%' for v in regional_manager_list])
	if investor_list:
		clause_parts = ['investor ILIKE %s' for _ in investor_list]
		where_clauses.append('(' + ' OR '.join(clause_parts) + ')')
		params.extend([f'%{v}%' for v in investor_list])
	
	# Apply date filter based on criteria
	# 'start' = Current Lease Start Date, 'signed' = Current_lease_App_Signed Date
	date_field = '"Current Lease Start Date"' if criteria == 'start' else '"Current_lease_App_Signed Date"'
	if start_date:
		where_clauses.append(f'{date_field} >= %s')
		params.append(start_date)
	if end_date:
		where_clauses.append(f'{date_field} <= %s')
		params.append(end_date)

	if rls_active:
		if rls_combined_clause:
			where_clauses.append(rls_combined_clause)
			params.extend(rls_params)
		else:
			where_clauses.append('1=0')
	
	where_sql = ' WHERE ' + ' AND '.join(where_clauses) if where_clauses else ''

	trade_out_chart = {'labels': [], 'values': [], 'iso_dates': []}

	# Calculate metrics using raw SQL
	with connection.cursor() as cursor:
		# Renewal metrics
		renewal_where = where_sql
		renewal_params = params.copy()
		if where_sql:
			renewal_where += ' AND "Renewal/New Lease" = %s'
		else:
			renewal_where = ' WHERE "Renewal/New Lease" = %s'
		renewal_params.append('Renewal')
		
		# Get renewal metrics (Trade Out % column is corrupted in the materialized view, skip it)
		cursor.execute(f'SELECT COUNT(*) FROM web_ai.trade_out_drill_through {renewal_where}', renewal_params)
		renewal_count = cursor.fetchone()[0] or 0

		cursor.execute(f'SELECT AVG("Trade Out $") FROM web_ai.trade_out_drill_through {renewal_where}', renewal_params)
		renewal_trade_out_avg_dollar = Decimal(str(cursor.fetchone()[0] or 0))

		# Compute Avg Trade Out % for Renewals using the DAX logic:
		# (SUM(CurrentLeaseEffRent for renewals with previous>0) - SUM(PreviousLeaseEffRent for same)) /
		# NULLIF(SUM(PreviousLeaseEffRent for same), 0)
		try:
			# Add condition for previous rent > 0 (cast money to numeric for comparison)
			renewal_sum_where = renewal_where + ' AND ("Previous Lease Effective Rent")::numeric > 0'
			cursor.execute(f'SELECT SUM(("Current Lease Effective Rent")::numeric), SUM(("Previous Lease Effective Rent")::numeric) FROM web_ai.trade_out_drill_through {renewal_sum_where}', renewal_params)
			_sums = cursor.fetchone()
			sum_cur = Decimal(str(_sums[0] or 0))
			sum_prev = Decimal(str(_sums[1] or 0))
			if sum_prev and sum_prev != 0:
				frac = (sum_cur - sum_prev) / sum_prev
				# round to 4 decimal places like DAX then store as fraction (not percent)
				from decimal import ROUND_HALF_UP
				renewal_trade_out_avg_percent = frac.quantize(Decimal('0.0001'), rounding=ROUND_HALF_UP)
			else:
				renewal_trade_out_avg_percent = Decimal('0')
		except Exception:
			# fallback to 0 on any error
			renewal_trade_out_avg_percent = Decimal('0')

		# Renewal trade-out WITHOUT concessions (Gross Rent = Eff Rent + Concession/Term)
		try:
			cursor.execute(
				f'''SELECT AVG(
						("Current Lease Effective Rent")::numeric
						+ COALESCE(REPLACE(REPLACE("Current lease Concession"::text, '$', ''), ',', '')::numeric, 0)
						  / NULLIF("Current Lease Term", 0)
						- ("Previous Lease Effective Rent")::numeric
					),
					SUM(
						("Current Lease Effective Rent")::numeric
						+ COALESCE(REPLACE(REPLACE("Current lease Concession"::text, '$', ''), ',', '')::numeric, 0)
						  / NULLIF("Current Lease Term", 0)
					),
					SUM(("Previous Lease Effective Rent")::numeric)
				FROM web_ai.trade_out_drill_through
				{renewal_where} AND ("Previous Lease Effective Rent")::numeric > 0''',
				renewal_params
			)
			_rwc = cursor.fetchone()
			renewal_woc_avg_dollar = Decimal(str(_rwc[0] or 0))
			_rwc_sum_gross = Decimal(str(_rwc[1] or 0))
			_rwc_sum_prev = Decimal(str(_rwc[2] or 0))
			renewal_woc_avg_percent = ((_rwc_sum_gross - _rwc_sum_prev) / _rwc_sum_prev * 100) if _rwc_sum_prev else Decimal('0')
		except Exception:
			renewal_woc_avg_dollar = Decimal('0')
			renewal_woc_avg_percent = Decimal('0')

		# Total Concession $ for Renewals (exclude corrupt rows with term > 24 months)
		try:
			cursor.execute(
				f'''SELECT SUM(COALESCE(REPLACE(REPLACE("Current lease Concession"::text, '$', ''), ',', '')::numeric, 0))
				FROM web_ai.trade_out_drill_through
				{renewal_where} AND COALESCE("Current Lease Term", 0) <= 24''',
				renewal_params
			)
			renewal_total_concession = Decimal(str(cursor.fetchone()[0] or 0))
		except Exception:
			renewal_total_concession = Decimal('0')

		# New lease metrics
		new_lease_where = where_sql
		new_lease_params = params.copy()
		if where_sql:
			new_lease_where += ' AND "Renewal/New Lease" = %s'
		else:
			new_lease_where = ' WHERE "Renewal/New Lease" = %s'
		new_lease_params.append('New')
		
		# Get new lease metrics (Trade Out % column is corrupted in the materialized view, skip it)
		cursor.execute(f'SELECT COUNT(*) FROM web_ai.trade_out_drill_through {new_lease_where}', new_lease_params)
		new_lease_count = cursor.fetchone()[0] or 0
		
		# Compute Avg Trade Out $ for New leases using DAX logic:
		# avg(CASE WHEN Current_Lease_Rate_Type = 'New' AND Previous_Lease_Eff_Rent > 0 THEN trade_out_dollar END)
		try:
			cursor.execute(f'SELECT AVG((trade_out_dollar)::numeric) FROM web_ai.trade_out_drill_through {new_lease_where} AND ("Previous Lease Effective Rent")::numeric > 0', new_lease_params)
			new_lease_trade_out_avg_dollar = Decimal(str(cursor.fetchone()[0] or 0))
		except Exception:
			# fallback to previous simple average if something fails
			cursor.execute(f'SELECT AVG(("Trade Out $")::numeric) FROM web_ai.trade_out_drill_through {new_lease_where}', new_lease_params)
			new_lease_trade_out_avg_dollar = Decimal(str(cursor.fetchone()[0] or 0))
		
		# Compute Avg Trade Out % for New leases using the DAX logic (same as Renewals but for 'New')
		try:
			# Add condition for previous rent > 0 and cast money to numeric
			new_sum_where = new_lease_where + ' AND ("Previous Lease Effective Rent")::numeric > 0'
			cursor.execute(f'SELECT SUM(("Current Lease Effective Rent")::numeric), SUM(("Previous Lease Effective Rent")::numeric) FROM web_ai.trade_out_drill_through {new_sum_where}', new_lease_params)
			_nsum = cursor.fetchone()
			nsum_cur = Decimal(str(_nsum[0] or 0))
			nsum_prev = Decimal(str(_nsum[1] or 0))
			if nsum_prev and nsum_prev != 0:
				nfrac = (nsum_cur - nsum_prev) / nsum_prev
				from decimal import ROUND_HALF_UP
				new_lease_trade_out_avg_percent = nfrac.quantize(Decimal('0.0001'), rounding=ROUND_HALF_UP)
			else:
				new_lease_trade_out_avg_percent = Decimal('0')
		except Exception:
			new_lease_trade_out_avg_percent = Decimal('0')

		# New lease trade-out WITHOUT concessions (Gross Rent = Eff Rent + Concession/Term)
		try:
			cursor.execute(
				f'''SELECT AVG(
						("Current Lease Effective Rent")::numeric
						+ COALESCE(REPLACE(REPLACE("Current lease Concession"::text, '$', ''), ',', '')::numeric, 0)
						  / NULLIF("Current Lease Term", 0)
						- ("Previous Lease Effective Rent")::numeric
					),
					SUM(
						("Current Lease Effective Rent")::numeric
						+ COALESCE(REPLACE(REPLACE("Current lease Concession"::text, '$', ''), ',', '')::numeric, 0)
						  / NULLIF("Current Lease Term", 0)
					),
					SUM(("Previous Lease Effective Rent")::numeric)
				FROM web_ai.trade_out_drill_through
				{new_lease_where} AND ("Previous Lease Effective Rent")::numeric > 0''',
				new_lease_params
			)
			_nwc = cursor.fetchone()
			new_woc_avg_dollar = Decimal(str(_nwc[0] or 0))
			_nwc_sum_gross = Decimal(str(_nwc[1] or 0))
			_nwc_sum_prev = Decimal(str(_nwc[2] or 0))
			new_woc_avg_percent = ((_nwc_sum_gross - _nwc_sum_prev) / _nwc_sum_prev * 100) if _nwc_sum_prev else Decimal('0')
		except Exception:
			new_woc_avg_dollar = Decimal('0')
			new_woc_avg_percent = Decimal('0')

		# Total Concession $ for New Leases (exclude corrupt rows with term > 24 months)
		try:
			cursor.execute(
				f'''SELECT SUM(COALESCE(REPLACE(REPLACE("Current lease Concession"::text, '$', ''), ',', '')::numeric, 0))
				FROM web_ai.trade_out_drill_through
				{new_lease_where} AND COALESCE("Current Lease Term", 0) <= 24''',
				new_lease_params
			)
			new_total_concession = Decimal(str(cursor.fetchone()[0] or 0))
		except Exception:
			new_total_concession = Decimal('0')

		# Calculate renewal percentage
		total_leases = renewal_count + new_lease_count
		renewal_percentage = (renewal_count / total_leases * 100) if total_leases > 0 else 0

		# ── Prior-Year (YoY) metrics ────────────────────────────────────────
		yoy_metrics = {}
		try:
			_py_s = (datetime.strptime(start_date, '%Y-%m-%d') - relativedelta(years=1)).strftime('%Y-%m-%d')
			_py_e = (datetime.strptime(end_date,   '%Y-%m-%d') - relativedelta(years=1)).strftime('%Y-%m-%d')
			# Build prior-year WHERE (same non-date filters, prior-year dates)
			_py_wc, _py_p = [], []
			if community_list:
				_cl = ['community ILIKE %s' for _ in community_list]
				_py_wc.append('(' + ' OR '.join(_cl) + ')')
				_py_p.extend([f'%{v}%' for v in community_list])
			if regional_vp_list:
				_cl = ['"Regional VP  | Sr. VP" ILIKE %s' for _ in regional_vp_list]
				_py_wc.append('(' + ' OR '.join(_cl) + ')')
				_py_p.extend([f'%{v}%' for v in regional_vp_list])
			if regional_manager_list:
				_cl = ['regional_area_manager ILIKE %s' for _ in regional_manager_list]
				_py_wc.append('(' + ' OR '.join(_cl) + ')')
				_py_p.extend([f'%{v}%' for v in regional_manager_list])
			if investor_list:
				_cl = ['investor ILIKE %s' for _ in investor_list]
				_py_wc.append('(' + ' OR '.join(_cl) + ')')
				_py_p.extend([f'%{v}%' for v in investor_list])
			_py_wc += [f'{date_field} >= %s', f'{date_field} <= %s']
			_py_p  += [_py_s, _py_e]
			if rls_active:
				if rls_combined_clause:
					_py_wc.append(rls_combined_clause); _py_p.extend(rls_params)
				else:
					_py_wc.append('1=0')
			_py_w = ' WHERE ' + ' AND '.join(_py_wc)
			# Renewal prior year
			_prw = _py_w + ' AND "Renewal/New Lease" = %s'
			_prp = _py_p + ['Renewal']
			cursor.execute(f'SELECT COUNT(*), AVG("Trade Out $") FROM web_ai.trade_out_drill_through {_prw}', _prp)
			_rr = cursor.fetchone()
			_pr_cnt, _pr_avg_d = int(_rr[0] or 0), Decimal(str(_rr[1] or 0))
			cursor.execute(
				f'SELECT SUM(("Current Lease Effective Rent")::numeric), SUM(("Previous Lease Effective Rent")::numeric) '
				f'FROM web_ai.trade_out_drill_through {_prw} AND ("Previous Lease Effective Rent")::numeric > 0', _prp)
			_rs = cursor.fetchone()
			_pr_pct = ((Decimal(str(_rs[0] or 0)) - Decimal(str(_rs[1] or 0))) / Decimal(str(_rs[1])) * 100) if _rs[1] else Decimal('0')
			# Renewal prior year WITHOUT concessions
			cursor.execute(
				f'''SELECT AVG(
						("Current Lease Effective Rent")::numeric
						+ COALESCE(REPLACE(REPLACE("Current lease Concession"::text, '$', ''), ',', '')::numeric, 0)
						  / NULLIF("Current Lease Term", 0)
						- ("Previous Lease Effective Rent")::numeric
					),
					SUM(
						("Current Lease Effective Rent")::numeric
						+ COALESCE(REPLACE(REPLACE("Current lease Concession"::text, '$', ''), ',', '')::numeric, 0)
						  / NULLIF("Current Lease Term", 0)
					),
					SUM(("Previous Lease Effective Rent")::numeric)
				FROM web_ai.trade_out_drill_through
				{_prw} AND ("Previous Lease Effective Rent")::numeric > 0''', _prp)
			_rwc_py = cursor.fetchone()
			_pr_woc_avg_d = Decimal(str(_rwc_py[0] or 0))
			_pr_woc_sum_gross = Decimal(str(_rwc_py[1] or 0))
			_pr_woc_sum_prev = Decimal(str(_rwc_py[2] or 0))
			_pr_woc_pct = ((_pr_woc_sum_gross - _pr_woc_sum_prev) / _pr_woc_sum_prev * 100) if _pr_woc_sum_prev else Decimal('0')
			# Renewal prior year total concession
			cursor.execute(
				f'''SELECT SUM(COALESCE(REPLACE(REPLACE("Current lease Concession"::text, '$', ''), ',', '')::numeric, 0))
				FROM web_ai.trade_out_drill_through {_prw} AND COALESCE("Current Lease Term", 0) <= 24''', _prp)
			_pr_total_conc = Decimal(str(cursor.fetchone()[0] or 0))
			# New lease prior year
			_pnw = _py_w + ' AND "Renewal/New Lease" = %s'
			_pnp = _py_p + ['New']
			cursor.execute(f'SELECT COUNT(*) FROM web_ai.trade_out_drill_through {_pnw}', _pnp)
			_pn_cnt = int(cursor.fetchone()[0] or 0)
			cursor.execute(
				f'SELECT AVG(("Trade Out $")::numeric), SUM(("Current Lease Effective Rent")::numeric), SUM(("Previous Lease Effective Rent")::numeric) '
				f'FROM web_ai.trade_out_drill_through {_pnw} AND ("Previous Lease Effective Rent")::numeric > 0', _pnp)
			_nrs = cursor.fetchone()
			_pn_avg_d = Decimal(str(_nrs[0] or 0))
			_pn_pct = ((Decimal(str(_nrs[1] or 0)) - Decimal(str(_nrs[2] or 0))) / Decimal(str(_nrs[2])) * 100) if _nrs[2] else Decimal('0')
			# New lease prior year WITHOUT concessions
			cursor.execute(
				f'''SELECT AVG(
						("Current Lease Effective Rent")::numeric
						+ COALESCE(REPLACE(REPLACE("Current lease Concession"::text, '$', ''), ',', '')::numeric, 0)
						  / NULLIF("Current Lease Term", 0)
						- ("Previous Lease Effective Rent")::numeric
					),
					SUM(
						("Current Lease Effective Rent")::numeric
						+ COALESCE(REPLACE(REPLACE("Current lease Concession"::text, '$', ''), ',', '')::numeric, 0)
						  / NULLIF("Current Lease Term", 0)
					),
					SUM(("Previous Lease Effective Rent")::numeric)
				FROM web_ai.trade_out_drill_through
				{_pnw} AND ("Previous Lease Effective Rent")::numeric > 0''', _pnp)
			_nwc_py = cursor.fetchone()
			_pn_woc_avg_d = Decimal(str(_nwc_py[0] or 0))
			_pn_woc_sum_gross = Decimal(str(_nwc_py[1] or 0))
			_pn_woc_sum_prev = Decimal(str(_nwc_py[2] or 0))
			_pn_woc_pct = ((_pn_woc_sum_gross - _pn_woc_sum_prev) / _pn_woc_sum_prev * 100) if _pn_woc_sum_prev else Decimal('0')
			# New lease prior year total concession
			cursor.execute(
				f'''SELECT SUM(COALESCE(REPLACE(REPLACE("Current lease Concession"::text, '$', ''), ',', '')::numeric, 0))
				FROM web_ai.trade_out_drill_through {_pnw} AND COALESCE("Current Lease Term", 0) <= 24''', _pnp)
			_pn_total_conc = Decimal(str(cursor.fetchone()[0] or 0))
			_py_total     = _pr_cnt + _pn_cnt
			_pr_renew_pct = (_pr_cnt / _py_total * 100) if _py_total else 0

			def _b(c, p, fmt='num'):
				try:
					c, p = float(c), float(p)
					if p == 0: return None
					pct = round((c - p) / abs(p) * 100, 1)
					# Format current/prior values for tooltip
					if fmt == 'dollar':
						c_str = f"${c:,.0f}"
						p_str = f"${p:,.0f}"
					elif fmt == 'pct':
						c_str = f"{c:.2f}%"
						p_str = f"{p:.2f}%"
					else:
						c_str = f"{c:,.0f}"
						p_str = f"{p:,.0f}"
					return {'pct': abs(pct), 'up': pct >= 0, 'curr': c_str, 'prior': p_str}
				except Exception:
					return None

			yoy_metrics = {
				'renewals':           _b(renewal_count,                               _pr_cnt),
				'renewal_percentage': _b(renewal_percentage,                          _pr_renew_pct, 'pct'),
				'renewal_avg_dollar': _b(renewal_trade_out_avg_dollar,                _pr_avg_d, 'dollar'),
				'renewal_avg_pct':    _b(float(renewal_trade_out_avg_percent) * 100,  float(_pr_pct), 'pct'),
				'new_leases':         _b(new_lease_count,                             _pn_cnt),
				'new_avg_dollar':     _b(new_lease_trade_out_avg_dollar,              _pn_avg_d, 'dollar'),
				'new_avg_pct':        _b(float(new_lease_trade_out_avg_percent) * 100, float(_pn_pct), 'pct'),
				'renewal_woc_dollar': _b(renewal_woc_avg_dollar, _pr_woc_avg_d, 'dollar'),
				'renewal_woc_pct':    _b(float(renewal_woc_avg_percent), float(_pr_woc_pct), 'pct'),
				'new_woc_dollar':     _b(new_woc_avg_dollar, _pn_woc_avg_d, 'dollar'),
				'new_woc_pct':        _b(float(new_woc_avg_percent), float(_pn_woc_pct), 'pct'),
				'new_total_conc':     _b(new_total_concession, _pn_total_conc, 'dollar'),
				'renewal_total_conc': _b(renewal_total_concession, _pr_total_conc, 'dollar'),
				'py_label': f"{datetime.strptime(_py_s,'%Y-%m-%d').strftime('%b %d, %Y')} \u2013 {datetime.strptime(_py_e,'%Y-%m-%d').strftime('%b %d, %Y')}",
			}
		except Exception:
			yoy_metrics = {}

		# Get distinct values for dropdowns
		community_conditions = ['community IS NOT NULL']
		community_params = []
		if rls_active:
			if rls_combined_clause:
				community_conditions.append(rls_combined_clause)
				community_params.extend(rls_params)
			else:
				community_conditions.append('1=0')
		community_sql = 'SELECT DISTINCT community FROM web_ai.trade_out_drill_through'
		if community_conditions:
			community_sql += ' WHERE ' + ' AND '.join(community_conditions)
		community_sql += ' ORDER BY community'
		cursor.execute(community_sql, community_params)
		communities = [row[0] for row in cursor.fetchall()]
		
		vp_conditions = ['"Regional VP  | Sr. VP" IS NOT NULL']
		vp_params = []
		if rls_active:
			if rls_combined_clause:
				vp_conditions.append(rls_combined_clause)
				vp_params.extend(rls_params)
			else:
				vp_conditions.append('1=0')
		vp_sql = 'SELECT DISTINCT "Regional VP  | Sr. VP" FROM web_ai.trade_out_drill_through'
		if vp_conditions:
			vp_sql += ' WHERE ' + ' AND '.join(vp_conditions)
		vp_sql += ' ORDER BY "Regional VP  | Sr. VP"'
		cursor.execute(vp_sql, vp_params)
		regional_vps = [row[0] for row in cursor.fetchall()]
		
		manager_conditions = ['regional_area_manager IS NOT NULL']
		manager_params = []
		if rls_active:
			if rls_combined_clause:
				manager_conditions.append(rls_combined_clause)
				manager_params.extend(rls_params)
			else:
				manager_conditions.append('1=0')
		manager_sql = 'SELECT DISTINCT regional_area_manager FROM web_ai.trade_out_drill_through'
		if manager_conditions:
			manager_sql += ' WHERE ' + ' AND '.join(manager_conditions)
		manager_sql += ' ORDER BY regional_area_manager'
		cursor.execute(manager_sql, manager_params)
		regional_managers = [row[0] for row in cursor.fetchall()]
		
		investor_conditions = ['investor IS NOT NULL']
		investor_params = []
		if rls_active:
			if rls_combined_clause:
				investor_conditions.append(rls_combined_clause)
				investor_params.extend(rls_params)
			else:
				investor_conditions.append('1=0')
		investor_sql = 'SELECT DISTINCT investor FROM web_ai.trade_out_drill_through'
		if investor_conditions:
			investor_sql += ' WHERE ' + ' AND '.join(investor_conditions)
		investor_sql += ' ORDER BY investor'
		cursor.execute(investor_sql, investor_params)
		investors = [row[0] for row in cursor.fetchall()]

		# Property list for modal
		property_list = []
		total_properties = 0
		try:
			prop_clauses = ["property_name IS NOT NULL", "TRIM(property_name::text) <> ''"]
			prop_clauses.extend(where_clauses)
			prop_sql = "SELECT DISTINCT property_name FROM web_ai.trade_out_drill_through WHERE " + ' AND '.join(prop_clauses) + " ORDER BY property_name"
			cursor.execute(prop_sql, params)
			property_list = [r[0] for r in cursor.fetchall()]
			total_properties = len(property_list)
		except Exception:
			property_list = []
			total_properties = 0

		# ── Leasing Conversion (net applications / total visits) ──────────
		# Source: OlympusLeaseTrendAnalysis (trend table) for the same
		# property set and date range.  applications and visit are EVENT
		# metrics — sum across ALL snapshot rows in the window (not just
		# the latest per property).
		leasing_conversion_pct = 0
		leasing_total_apps = 0
		leasing_total_visits = 0
		_pnums = []
		try:
			# Get distinct property numbers from the filtered trade-out data
			_pn_sql = f"SELECT DISTINCT REGEXP_REPLACE(TRIM(community), '[^0-9].*', '') AS pnum FROM web_ai.trade_out_drill_through{where_sql}"
			cursor.execute(_pn_sql, params)
			_pnums = [int(r[0]) for r in cursor.fetchall() if r[0] and r[0].strip().isdigit()]
			if _pnums and start_date and end_date:
				_ph = ','.join(['%s'] * len(_pnums))
				_lc_sql = (
					"SELECT SUM(COALESCE(applications, 0)) AS total_apps, "
					"       SUM(COALESCE(visit, 0)) AS total_visits "
					"FROM olympus_lease_trend_analysis "
					f"WHERE property_number IN ({_ph}) "
					"  AND snapshot_date >= %s AND snapshot_date <= %s"
				)
				cursor.execute(_lc_sql, _pnums + [start_date, end_date])
				_lcr = cursor.fetchone()
				leasing_total_apps = int(_lcr[0] or 0) if _lcr else 0
				leasing_total_visits = int(_lcr[1] or 0) if _lcr else 0
				if leasing_total_visits > 0:
					leasing_conversion_pct = round(leasing_total_apps / leasing_total_visits * 100, 2)
		except Exception as exc:
			print(f'Leasing conversion query failed: {exc}')

		# ── Leasing Conversion YoY ─────────────────────────────────────────
		try:
			if _pnums and start_date and end_date and yoy_metrics:
				_py_s_dt = datetime.strptime(start_date, '%Y-%m-%d') - relativedelta(years=1)
				_py_e_dt = datetime.strptime(end_date, '%Y-%m-%d') - relativedelta(years=1)
				_lc_py_sql = (
					"SELECT SUM(COALESCE(applications, 0)) AS total_apps, "
					"       SUM(COALESCE(visit, 0)) AS total_visits "
					"FROM olympus_lease_trend_analysis "
					f"WHERE property_number IN ({_ph}) "
					"  AND snapshot_date >= %s AND snapshot_date <= %s"
				)
				cursor.execute(_lc_py_sql, _pnums + [_py_s_dt.strftime('%Y-%m-%d'), _py_e_dt.strftime('%Y-%m-%d')])
				_py_lcr = cursor.fetchone()
				_py_apps = int(_py_lcr[0] or 0) if _py_lcr else 0
				_py_visits = int(_py_lcr[1] or 0) if _py_lcr else 0
				_py_lc_pct = round(_py_apps / _py_visits * 100, 2) if _py_visits > 0 else 0
				yoy_metrics['leasing_conversion'] = _b(leasing_conversion_pct, _py_lc_pct, 'pct')
		except Exception:
			pass

		# Get total count for pagination
		count_sql = f'SELECT COUNT(*) FROM web_ai.trade_out_drill_through{where_sql}'
		cursor.execute(count_sql, params)
		total_records = cursor.fetchone()[0]
		
		# Get paginated data
		page_size = 100
		page = int(request.GET.get('page', 1))
		offset = (page - 1) * page_size
		total_pages = (total_records + page_size - 1) // page_size
		
		data_sql = f'''
			SELECT
				property_name, unit, "Floor Plan",
				"Current Lease Start Date", "Trade Out $",
				"Current Lease Effective Rent", "Previous Lease Effective Rent",
				"Current Lease Term", "Previous Lease Term", investor
			FROM web_ai.trade_out_drill_through
			{where_sql}
			ORDER BY "Current Lease Start Date" DESC
			LIMIT %s OFFSET %s
		'''
		cursor.execute(data_sql, params + [page_size, offset])

		raw_rows = cursor.fetchall()

		# Build trade-out trend data grouped by selected date field
		chart_where_sql = where_sql
		chart_params = list(params)
		if chart_where_sql:
			chart_where_sql += f' AND {date_field} IS NOT NULL'
		else:
			chart_where_sql = f' WHERE {date_field} IS NOT NULL'
		chart_sql = f'''
			SELECT DATE_TRUNC('day', {date_field})::date AS chart_date,
				AVG(("Trade Out $")::numeric) AS avg_trade_out
			FROM web_ai.trade_out_drill_through
			{chart_where_sql}
			GROUP BY chart_date
			ORDER BY chart_date
		'''
		cursor.execute(chart_sql, chart_params)
		for chart_date, avg_trade_out in cursor.fetchall():
			if not chart_date:
				continue
			trade_out_chart['iso_dates'].append(chart_date.isoformat())
			trade_out_chart['labels'].append(chart_date.strftime('%b %d'))
			trade_out_chart['values'].append(float(avg_trade_out or 0))

		# Format each row for display
		table_rows = []
		for raw_row in raw_rows:
			formatted_row = [_format_trade_out_value(idx, val) for idx, val in enumerate(raw_row)]
			table_rows.append(formatted_row)
	
	# Define table columns for display
	table_columns = [
		{'label': 'Property Name'},
		{'label': 'Unit'},
		{'label': 'Floor Plan'},
		{'label': 'Current Lease Start Date'},
		{'label': 'Trade Out $'},
		{'label': 'Current Lease Effective Rent'},
		{'label': 'Previous Lease Effective Rent'},
		{'label': 'Current Lease Term'},
		{'label': 'Previous Lease Term'},
		{'label': 'Investor'},
	]
	
	# Build pagination URLs
	base_query_pairs = []
	for key in ['community', 'regional_vp', 'regional_manager', 'investor', 'criteria', 'start_date', 'end_date', 'return_url']:
		values = request.GET.getlist(key)
		for v in values:
			if v:
				base_query_pairs.append((key, v))
	
	base_drill_url = reverse('trade_out_drillthrough')
	
	def _build_page_url(target_page):
		pairs = list(base_query_pairs)
		if target_page > 1:
			pairs.append(('page', target_page))
		query = urlencode(pairs, doseq=True)
		return f"{base_drill_url}?{query}" if query else base_drill_url
	
	start_index = offset + 1 if total_records and table_rows else 0
	end_index = offset + len(table_rows)
	if total_records and end_index > total_records:
		end_index = total_records
	
	pagination = {
		'page': page,
		'page_size': page_size,
		'total_pages': total_pages,
		'has_prev': page > 1,
		'has_next': bool(total_records and page < total_pages),
		'prev_url': _build_page_url(page - 1) if page > 1 else '',
		'next_url': _build_page_url(page + 1) if total_records and page < total_pages else '',
		'start_index': start_index,
		'end_index': end_index,
		'total_count': total_records,
	}

	trade_out_axis_label = 'Current Lease Signed Date' if criteria == 'signed' else 'Current Lease Start Date'

	# Build export URL
	export_pairs = [(k, v) for (k, v) in base_query_pairs if k != 'return_url']
	export_base = reverse('trade_out_drillthrough_export')
	export_query = urlencode(export_pairs, doseq=True)
	export_url = f"{export_base}?{export_query}" if export_query else export_base

	# Per-property snapshot for house icon modal
	property_snapshot_json = '[]'
	try:
		snap_sql = """
			SELECT
				property_name,
				COUNT(*) FILTER (WHERE "Renewal/New Lease" = 'Renewal') AS renewals,
				COUNT(*) FILTER (WHERE "Renewal/New Lease" = 'New') AS new_leases,
				COUNT(*) AS total_leases,
				AVG("Trade Out $") FILTER (WHERE "Renewal/New Lease" = 'Renewal') AS renewal_avg_dollar,
				AVG("Trade Out $") FILTER (WHERE "Renewal/New Lease" = 'New') AS new_avg_dollar,
				AVG(
					("Current Lease Effective Rent")::numeric
					+ COALESCE(REPLACE(REPLACE("Current lease Concession"::text, '$', ''), ',', '')::numeric, 0)
					  / NULLIF("Current Lease Term", 0)
					- ("Previous Lease Effective Rent")::numeric
				) FILTER (WHERE "Renewal/New Lease" = 'New' AND ("Previous Lease Effective Rent")::numeric > 0)
				AS new_woc_avg_dollar,
				AVG(
					("Current Lease Effective Rent")::numeric
					+ COALESCE(REPLACE(REPLACE("Current lease Concession"::text, '$', ''), ',', '')::numeric, 0)
					  / NULLIF("Current Lease Term", 0)
					- ("Previous Lease Effective Rent")::numeric
				) FILTER (WHERE "Renewal/New Lease" = 'Renewal' AND ("Previous Lease Effective Rent")::numeric > 0)
				AS renewal_woc_avg_dollar,
				SUM(COALESCE(REPLACE(REPLACE("Current lease Concession"::text, '$', ''), ',', '')::numeric, 0))
				FILTER (WHERE "Renewal/New Lease" = 'New' AND COALESCE("Current Lease Term", 0) <= 24)
				AS new_total_conc,
				SUM(COALESCE(REPLACE(REPLACE("Current lease Concession"::text, '$', ''), ',', '')::numeric, 0))
				FILTER (WHERE "Renewal/New Lease" = 'Renewal' AND COALESCE("Current Lease Term", 0) <= 24)
				AS renewal_total_conc
			FROM web_ai.trade_out_drill_through
		"""
		snap_sql += where_sql + " GROUP BY property_name ORDER BY property_name"
		with connection.cursor() as cur:
			cur.execute(snap_sql, params)
			col_names = [desc[0] for desc in cur.description]
			snap_rows = []
			for r in cur.fetchall():
				row = dict(zip(col_names, r))
				for k, v in row.items():
					if isinstance(v, Decimal):
						row[k] = round(float(v), 2)
				snap_rows.append(row)
		# Enrich snapshot with leasing conversion from trend table
		if _pnums and start_date and end_date:
			try:
				_ph2 = ','.join(['%s'] * len(_pnums))
				_lc_snap_sql = (
					"SELECT property_number, property_name, "
					"  SUM(COALESCE(applications, 0)) AS apps, "
					"  SUM(COALESCE(visit, 0)) AS visits "
					"FROM olympus_lease_trend_analysis "
					f"WHERE property_number IN ({_ph2}) "
					"  AND snapshot_date >= %s AND snapshot_date <= %s "
					"GROUP BY property_number, property_name"
				)
				with connection.cursor() as cur:
					cur.execute(_lc_snap_sql, _pnums + [start_date, end_date])
					_lc_map = {}
					for _lr in cur.fetchall():
						_lc_pname = (_lr[1] or '').strip()
						_lc_apps = int(_lr[2] or 0)
						_lc_vis = int(_lr[3] or 0)
						_lc_map[_lc_pname] = {
							'apps': _lc_apps,
							'visits': _lc_vis,
							'leasing_conversion': round(_lc_apps / _lc_vis * 100, 2) if _lc_vis > 0 else 0,
						}
				for row in snap_rows:
					pname = (row.get('property_name') or '').strip()
					lc_data = _lc_map.get(pname, {})
					row['leasing_apps'] = lc_data.get('apps', 0)
					row['leasing_visits'] = lc_data.get('visits', 0)
					row['leasing_conversion'] = lc_data.get('leasing_conversion', 0)
			except Exception as _lc_exc:
				print(f'Trade out leasing conversion snapshot enrichment failed: {_lc_exc}')
		# Enrich snapshot with WOC % per property
		try:
			_woc_sql = f'''
				SELECT property_name, "Renewal/New Lease",
					SUM(("Current Lease Effective Rent")::numeric
						+ COALESCE(REPLACE(REPLACE("Current lease Concession"::text, '$', ''), ',', '')::numeric, 0)
						  / NULLIF("Current Lease Term", 0)) AS sum_gross,
					SUM(("Previous Lease Effective Rent")::numeric) AS sum_prev
				FROM web_ai.trade_out_drill_through
				{where_sql} {"AND" if where_sql else "WHERE"} ("Previous Lease Effective Rent")::numeric > 0
				GROUP BY property_name, "Renewal/New Lease"
			'''
			with connection.cursor() as cur:
				cur.execute(_woc_sql, params)
				_woc_map = {}
				for _wr in cur.fetchall():
					_wpn = (_wr[0] or '').strip()
					_wtype = (_wr[1] or '').strip()
					_wg = float(_wr[2] or 0)
					_wp = float(_wr[3] or 0)
					_wpct = round((_wg - _wp) / _wp * 100, 2) if _wp > 0 else 0
					if _wpn not in _woc_map:
						_woc_map[_wpn] = {}
					_woc_map[_wpn][_wtype] = _wpct
			for row in snap_rows:
				pname = (row.get('property_name') or '').strip()
				_wd = _woc_map.get(pname, {})
				row['new_woc_pct'] = _wd.get('New', 0)
				row['renewal_woc_pct'] = _wd.get('Renewal', 0)
		except Exception as _woc_exc:
			print(f'Trade out WOC pct snapshot enrichment failed: {_woc_exc}')
		property_snapshot_json = json.dumps(snap_rows)
	except Exception as exc:
		print(f'Trade out property snapshot query failed: {exc}')

	context = {
		'page_title': 'Trade Out Drill-Through',
		'drillthrough_page_title': 'Trade Out Drill-Through',
		'metrics': {
			'renewals': renewal_count,
			'renewal_percentage': renewal_percentage,
			'renewal_trade_out_avg_dollar': renewal_trade_out_avg_dollar,
			'renewal_trade_out_avg_percent': renewal_trade_out_avg_percent * 100,  # Convert to percentage
			'new_leases': new_lease_count,
			'new_lease_trade_out_avg_dollar': new_lease_trade_out_avg_dollar,
			'new_lease_trade_out_avg_percent': new_lease_trade_out_avg_percent * 100,  # Convert to percentage
			'renewal_woc_avg_dollar': renewal_woc_avg_dollar,
			'renewal_woc_avg_percent': renewal_woc_avg_percent,
			'new_woc_avg_dollar': new_woc_avg_dollar,
			'new_woc_avg_percent': new_woc_avg_percent,
			'new_total_concession': f"{int(new_total_concession):,}",
			'renewal_total_concession': f"{int(renewal_total_concession):,}",
			'leasing_conversion': leasing_conversion_pct,
			'leasing_total_apps': leasing_total_apps,
			'leasing_total_visits': leasing_total_visits,
			'yoy': yoy_metrics,
		},
		'trade_out_chart': json.dumps(trade_out_chart),
		'trade_out_chart_has_data': bool(trade_out_chart['labels']) and not no_property_access,
		'trade_out_axis_label': trade_out_axis_label,
		'trade_out_chart_series_label': 'Trade Out $',
		'filters': {
			'community': community_list,
			'regional_vp': regional_vp_list,
			'regional_manager': regional_manager_list,
			'investor': investor_list,
			'start_date': start_date,
			'end_date': end_date,
			'criteria': criteria,
			'start_date_display': datetime.strptime(start_date, '%Y-%m-%d').strftime('%b %d, %Y') if start_date else '',
			'end_date_display': datetime.strptime(end_date, '%Y-%m-%d').strftime('%b %d, %Y') if end_date else '',
		},
		'communities': communities,
		'regional_vps': regional_vps,
		'regional_managers': regional_managers,
		'investors': investors,
		'table_rows': table_rows,
		'table_columns': table_columns,
		'pagination': pagination,
		'export_url': export_url,
		'dashboard_return_url': request.GET.get('return_url', reverse('dashboard')),
		'drill_reset_url': request.path,
		'filter_blocks': [
			{
				'key': 'community',
				'label': 'Community',
				'options': communities,
				'selected': community_list,
				'multi': True,
			},
			{
				'key': 'regional_manager',
				'label': 'Regional Manager',
				'options': regional_managers,
				'selected': regional_manager_list,
				'multi': True,
			},
			{
				'key': 'regional_vp',
				'label': 'Regional VP | Sr. VP',
				'options': regional_vps,
				'selected': regional_vp_list,
				'multi': True,
			},
			{
				'key': 'investor',
				'label': 'Investor',
				'options': investors,
				'selected': investor_list,
				'multi': True,
			},
		],
		'rls_active': rls_active,
		'allowed_property_numbers': allowed_numbers,
		'allowed_property_names': allowed_names,
		'no_property_access': no_property_access,
		'property_list': property_list,
		'total_properties': total_properties,
		'property_snapshot_json': property_snapshot_json,
	}

	context = _apply_sso_context(context, request)
	return render(request, 'dashboard/trade_out_drillthrough.html', context)


@login_required
def trade_out_drillthrough_export(request):
	"""CSV export for trade-out drill-through."""
	from django.db import connection
	import csv
	from django.utils import timezone

	_apply_sso_context({}, request)
	allowed_property_numbers, allowed_property_names = _get_user_property_access(request)
	if allowed_property_numbers is None and allowed_property_names is None:
		allowed_numbers = []
		allowed_names = []
		rls_active = False
	else:
		allowed_numbers_set = set()
		for num in (allowed_property_numbers or []):
			try:
				if num is None:
					continue
				allowed_numbers_set.add(int(num))
			except (TypeError, ValueError):
				continue
		allowed_numbers = sorted(allowed_numbers_set)
		allowed_names = sorted({str(name).strip() for name in (allowed_property_names or []) if name and str(name).strip()})
		rls_active = True

	rls_condition_parts = []
	rls_params = []
	if allowed_numbers:
		cleaned_expr = "REPLACE(TRIM(community), ' ', '')"
		number_conditions = ' OR '.join([f"{cleaned_expr} ILIKE %s" for _ in allowed_numbers])
		rls_condition_parts.append('(' + number_conditions + ')')
		rls_params.extend([f"{num}-%" for num in allowed_numbers])
	if allowed_names:
		placeholders = ','.join(['%s'] * len(allowed_names))
		rls_condition_parts.append(f"TRIM(property_name)::text IN ({placeholders})")
		rls_params.extend(allowed_names)
	rls_combined_clause = '(' + ' OR '.join(rls_condition_parts) + ')' if rls_condition_parts else ''

	# Get filter parameters (multi-select for category filters)
	community_list = _extract_filter_list(request, request.GET, 'community')
	community_list = [v for v in community_list if v and v.strip().lower() != 'all']
	regional_vp_list = _extract_filter_list(request, request.GET, 'regional_vp')
	regional_vp_list = [v for v in regional_vp_list if v and v.strip().lower() != 'all']
	regional_manager_list = _extract_filter_list(request, request.GET, 'regional_manager')
	regional_manager_list = [v for v in regional_manager_list if v and v.strip().lower() != 'all']
	investor_list = _extract_filter_list(request, request.GET, 'investor')
	investor_list = [v for v in investor_list if v and v.strip().lower() != 'all']
	start_date = request.GET.get('start_date', '')
	end_date = request.GET.get('end_date', '')

	# Use same criteria semantics as the drill view ('start' or 'signed')
	# default to 'start' so the date field maps to Current Lease Start Date
	criteria = request.GET.get('criteria', 'start')
	# Default to previous month if no dates provided (match drill view behaviour)
	if not start_date and not end_date:
		from datetime import date
		from dateutil.relativedelta import relativedelta
		today = date.today()
		first_of_current_month = date(today.year, today.month, 1)
		last_of_previous_month = first_of_current_month - relativedelta(days=1)
		first_of_previous_month = date(last_of_previous_month.year, last_of_previous_month.month, 1)
		start_date = first_of_previous_month.isoformat()
		end_date = last_of_previous_month.isoformat()

	# Build WHERE clause
	where_clauses = []
	params = []

	if community_list:
		clause_parts = ['community ILIKE %s' for _ in community_list]
		where_clauses.append('(' + ' OR '.join(clause_parts) + ')')
		params.extend([f'%{v}%' for v in community_list])
	if regional_vp_list:
		clause_parts = ['"Regional VP  | Sr. VP" ILIKE %s' for _ in regional_vp_list]
		where_clauses.append('(' + ' OR '.join(clause_parts) + ')')
		params.extend([f'%{v}%' for v in regional_vp_list])
	if regional_manager_list:
		clause_parts = ['regional_area_manager ILIKE %s' for _ in regional_manager_list]
		where_clauses.append('(' + ' OR '.join(clause_parts) + ')')
		params.extend([f'%{v}%' for v in regional_manager_list])
	if investor_list:
		clause_parts = ['investor ILIKE %s' for _ in investor_list]
		where_clauses.append('(' + ' OR '.join(clause_parts) + ')')
		params.extend([f'%{v}%' for v in investor_list])

	# Map criteria values to the same date field names used by the view
	# 'start' -> Current Lease Start Date, 'signed' -> Current_lease_App_Signed Date
	date_field = '"Current Lease Start Date"' if criteria == 'start' else '"Current_lease_App_Signed Date"'
	if start_date:
		where_clauses.append(f'{date_field} >= %s')
		params.append(start_date)
	if end_date:
		where_clauses.append(f'{date_field} <= %s')
		params.append(end_date)

	if rls_active:
		if rls_combined_clause:
			where_clauses.append(rls_combined_clause)
			params.extend(rls_params)
		else:
			where_clauses.append('1=0')
	
	where_sql = ' WHERE ' + ' AND '.join(where_clauses) if where_clauses else ''
	
	# Get data using raw SQL (excluding Trade Out % due to database corruption)
	with connection.cursor() as cursor:
		data_sql = f'''
			SELECT 
				property_name, unit, "Floor Plan", "Renewal/New Lease",
				"Current Lease Start Date", "Current Lease End Date",
				"Trade Out $",
				"Current Lease Effective Rent", "Previous Lease Effective Rent",
				"Current Lease Term", "Previous Lease Term",
				"Current Lease Type", community, "Regional VP  | Sr. VP",
				regional_area_manager, investor
			FROM web_ai.trade_out_drill_through
			{where_sql}
			ORDER BY "Current Lease Start Date" DESC
			LIMIT 10000
		'''
		cursor.execute(data_sql, params)
		records = cursor.fetchall()
	
	# Create CSV response
	timestamp = timezone.now().strftime('%Y%m%d_%H%M%S')
	filename = f"trade_out_drillthrough_{timestamp}.csv"
	response = HttpResponse(content_type='text/csv')
	response['Content-Disposition'] = f'attachment; filename="{filename}"'
	
	writer = csv.writer(response)
	writer.writerow([
		'Property Name', 'Unit', 'Floor Plan', 'Renewal/New Lease',
		'Current Lease Start Date', 'Current Lease End Date',
		'Trade Out $',
		'Current Lease Effective Rent', 'Previous Lease Effective Rent',
		'Current Lease Term', 'Previous Lease Term',
		'Current Lease Type', 'Community', 'Regional VP',
		'Regional Manager', 'Investor'
	])
	
	for record in records:
		writer.writerow(record)
	
	return response


def _calculate_avg_turn_time_from_drill_through(request, params, selected_months, allowed_property_names=None):
	"""
	Calculate avg_turn_time KPI from unit-level drill-through data instead of
	property-level aggregates. This fixes data quality issues in olympus_lease_kpis_trend_monthly
	where average_turn_time values are incorrect.
	
	Args:
		request: HttpRequest object
		params: Query parameters dict
		selected_months: List of selected month start dates
	
	Returns:
		float: Rounded average turn time in days, or None if no data
	"""
	from django.db import connection
	from datetime import datetime
	
	# Extract filters
	inv_list = request.GET.getlist('investor') if request.GET.getlist('investor') else ([params.get('investor')] if params.get('investor') else [])
	regional_list = request.GET.getlist('regional_manager') if request.GET.getlist('regional_manager') else ([params.get('regional_manager')] if params.get('regional_manager') else [])
	community_list = request.GET.getlist('community') if request.GET.getlist('community') else ([params.get('community')] if params.get('community') else [])
	restricted_names = None
	if allowed_property_names is not None:
		allowed_set = {name for name in allowed_property_names if name}
		if community_list:
			community_list = [c for c in community_list if c in allowed_set]
		if not community_list:
			restricted_names = sorted(allowed_set)
	
	# Build WHERE clauses
	where_clauses = []
	sql_params = []
	
	# Date filter - use "Previous Lease Move Out" column which represents when the unit became vacant
	if selected_months:
		# Build date ranges for all selected months
		month_ranges = []
		for month_start in selected_months:
			if isinstance(month_start, str):
				month_start = datetime.strptime(month_start, '%Y-%m-%d').date()
			
			# Calculate last day of month
			if month_start.month == 12:
				next_month = month_start.replace(year=month_start.year + 1, month=1, day=1)
			else:
				next_month = month_start.replace(month=month_start.month + 1, day=1)
			
			month_ranges.append((month_start, next_month))
		
		# Create OR condition for all month ranges
		if len(month_ranges) == 1:
			where_clauses.append('"Previous Lease Move Out" >= %s AND "Previous Lease Move Out" < %s')
			sql_params.extend([month_ranges[0][0], month_ranges[0][1]])
		else:
			month_conditions = []
			for start, end in month_ranges:
				month_conditions.append('("Previous Lease Move Out" >= %s AND "Previous Lease Move Out" < %s)')
				sql_params.extend([start, end])
			where_clauses.append(f'({" OR ".join(month_conditions)})')
	
	# Apply filters
	if inv_list and inv_list[0]:
		placeholders = ','.join(['%s'] * len(inv_list))
		where_clauses.append(f'investor IN ({placeholders})')
		sql_params.extend(inv_list)
	
	if regional_list and regional_list[0]:
		placeholders = ','.join(['%s'] * len(regional_list))
		where_clauses.append(f'regional_area_manager IN ({placeholders})')
		sql_params.extend(regional_list)
	
	if community_list and community_list[0]:
		placeholders = ','.join(['%s'] * len(community_list))
		where_clauses.append(f'property_name IN ({placeholders})')
		sql_params.extend(community_list)
	elif restricted_names is not None:
		if restricted_names:
			placeholders = ','.join(['%s'] * len(restricted_names))
			where_clauses.append(f'property_name IN ({placeholders})')
			sql_params.extend(restricted_names)
		else:
			where_clauses.append('1=0')
	
	where_sql = ' WHERE ' + ' AND '.join(where_clauses) if where_clauses else ''
	
	# Query drill-through table for average turn time
	with connection.cursor() as cursor:
		sql = f'''
			SELECT 
				AVG(turn_time_measure_second) as avg_turn_time,
				COUNT(*) as unit_count
			FROM web_ai.avg_turn_time_drill_through
			{where_sql}
			AND turn_time_measure_second IS NOT NULL
		'''
		cursor.execute(sql, sql_params)
		row = cursor.fetchone()
		
		if row and row[0] is not None:
			avg_turn = float(row[0])
			unit_count = row[1]
			# Log for debugging
			print(f"[AVG_TURN_TIME] Calculated from drill-through: {avg_turn:.2f} days ({unit_count} units)")
			return round(avg_turn, 1)
	
	return None


@login_required
def dashboard(request):
	user = request.user
	print(f"Dashboard accessed by user: {getattr(user, 'username', None)}")
	_apply_sso_context({}, request, refresh_graph=True)
	sso_profile = request.sso_profile
	sso_groups = request.sso_groups
	sso_claims = request.sso_claims
	logger.info(
		"SSO profile resolved | user=%s | upn=%s | email=%s | groups=%s",
		getattr(user, 'username', None),
		sso_profile.get('upn'),
		sso_profile.get('email'),
		sso_groups,
	)
	print(f"SSO profile for user {getattr(user, 'username', None)}: {sso_profile}")
	logger.debug("SSO raw claims for user %s: %s", getattr(user, 'username', None), sso_claims)

	allowed_property_numbers, allowed_property_names = _get_user_property_access(request)

	# If the user didn't supply any period-related parameters, default to the
	# PREVIOUS month (server-side) to ensure complete data is shown.
	# Current month data may be incomplete since it's still being collected.
	period_params = ['period_mode', 'period_year', 'period_quarter', 'period_month', 'period']
	has_period_param = any([p in request.GET and request.GET.get(p) for p in period_params])
	if not has_period_param:
		# Inspect available periods via the DashboardPageService so the server picks
		# the PREVIOUS month relative to current date.
		svc_probe = DashboardPageService(
			{},
			allowed_property_numbers=allowed_property_numbers,
			allowed_property_names=allowed_property_names,
		)
		svc_periods = svc_probe.get_context().get('periods') or {}
		# periods structure: { '2025': { 'months': [...], 'quarters': {...} }, ... }
		if svc_periods:
			# Calculate previous month (not latest month)
			try:
				today = datetime.now()
				current_month = today.month
				current_year = today.year
				
				# Calculate previous month
				if current_month == 1:
					prev_month = 12
					prev_year = current_year - 1
				else:
					prev_month = current_month - 1
					prev_year = current_year
				
				prev_month_name = datetime.strptime(f"{prev_month:02d}", "%m").strftime("%b")
				prev_year_str = str(prev_year)
				
				# Check if previous month exists in our data
				if prev_year_str in svc_periods:
					year_data = svc_periods[prev_year_str]
					if prev_month_name in year_data.get('months', []):
						# Previous month found in data
						params = {'period_mode': 'month', 'period_month': f"{prev_month_name}-{prev_year_str}"}
					else:
						# Previous month not in data, fall back to latest available
						latest_year = next(iter(sorted(svc_periods.keys(), reverse=True)))
						quarters = svc_periods.get(latest_year, {}).get('quarters', {})
						if quarters:
							latest_quarter = next(iter(sorted(quarters.keys(), reverse=True)))
							months = quarters.get(latest_quarter, [])
							if months:
								latest_month = sorted(months, key=lambda m: datetime.strptime(m, '%b'))[-1]
								params = {'period_mode': 'month', 'period_month': f"{latest_month}-{latest_year}"}
							else:
								params = {'period_mode': 'year', 'period_year': 'all'}
						else:
							# no quarters -> try months top-level (compat)
							months_top = svc_periods.get(latest_year, {}).get('months') or []
							if months_top:
								latest_month = sorted(months_top, key=lambda m: datetime.strptime(m, '%b'))[-1]
								params = {'period_mode': 'month', 'period_month': f"{latest_month}-{latest_year}"}
							else:
								params = {'period_mode': 'year', 'period_year': 'all'}
				else:
					# Previous year not in data, fall back to latest available
					latest_year = next(iter(sorted(svc_periods.keys(), reverse=True)))
					quarters = svc_periods.get(latest_year, {}).get('quarters', {})
					if quarters:
						latest_quarter = next(iter(sorted(quarters.keys(), reverse=True)))
						months = quarters.get(latest_quarter, [])
						if months:
							latest_month = sorted(months, key=lambda m: datetime.strptime(m, '%b'))[-1]
							params = {'period_mode': 'month', 'period_month': f"{latest_month}-{latest_year}"}
						else:
							params = {'period_mode': 'year', 'period_year': 'all'}
					else:
						# no quarters -> try months top-level (compat)
						months_top = svc_periods.get(latest_year, {}).get('months') or []
						if months_top:
							latest_month = sorted(months_top, key=lambda m: datetime.strptime(m, '%b'))[-1]
							params = {'period_mode': 'month', 'period_month': f"{latest_month}-{latest_year}"}
						else:
							params = {'period_mode': 'year', 'period_year': 'all'}
			except Exception:
				params = {'period_mode': 'year', 'period_year': 'all'}
		else:
			# no period data available at all; preserve previous default
			params = {'period_mode': 'year', 'period_year': 'all'}
	else:
		# pass through user-supplied GET parameters
		params = request.GET

	svc = DashboardPageService(
		params,
		allowed_property_numbers=allowed_property_numbers,
		allowed_property_names=allowed_property_names,
	)
	svc_ctx = svc.get_context()

	finance_kpi_raw = fetch_finance_scorecard_metrics(
		request,
		params,
		svc_ctx,
		allowed_property_numbers=allowed_property_numbers,
		allowed_property_names=allowed_property_names,
	)
	finance_kpi_display = (
		format_finance_kpi_values(finance_kpi_raw, request=request, params=params, svc_ctx=svc_ctx)
		if finance_kpi_raw
		else format_finance_kpi_values({}, request=request, params=params, svc_ctx=svc_ctx)
	)

	# Override In-Place Rent/SqFt with portfolio avg from Property Portfolio table
	try:
		_props = svc_ctx.get('properties_list') or []
		_sqft_vals = [
			float(p.get('avg_amount_per_sqft') or 0)
			for p in _props
			if p.get('avg_amount_per_sqft') and float(p.get('avg_amount_per_sqft') or 0) > 0
		]
		if _sqft_vals:
			_avg_sqft = sum(_sqft_vals) / len(_sqft_vals)
			finance_kpi_display['in_place_rent_per_sqft'] = f"${_avg_sqft:,.2f}"
	except Exception as exc:
		print(f'In-Place Rent/SqFt override from portfolio table failed: {exc}')

	# \u2500\u2500 Financial KPI card enrichment (dollar amounts for sub-lines) \u2500\u2500
	try:
		from dashboard.models import IncomeStatementActual as _FKPI_ISA
		from django.db.models import Avg as _FKPI_Avg, Max as _FKPI_Max, Sum as _FKPI_Sum
		_fkpi_comm_vals = _extract_filter_list(request, params, 'community')
		_fkpi_props = None
		if allowed_property_names is not None:
			_fkpi_props = list(allowed_property_names)
		if _fkpi_comm_vals:
			if _fkpi_props is not None:
				_fkpi_props = [p for p in _fkpi_props if p in _fkpi_comm_vals] or list(_fkpi_comm_vals)
			else:
				_fkpi_props = list(_fkpi_comm_vals)
		def _fkpi_fmt(v):
			if abs(v) >= 1_000_000:
				return f'${v/1_000_000:.1f}M'
			elif abs(v) >= 1_000:
				return f'${v/1_000:.0f}K'
			return f'${v:.0f}'
		_isa_qs = _FKPI_ISA.objects.filter(is_mtd=False)
		if _fkpi_props is not None:
			if _fkpi_props:
				_isa_qs = _isa_qs.filter(property_name__in=_fkpi_props)
			else:
				_isa_qs = _isa_qs.none()
		_isa_lr = _isa_qs.order_by('-year', '-month').values('year', 'month').first()
		if _isa_lr:
			_isa_y, _isa_m = _isa_lr['year'], _isa_lr['month']
			_cy_qs = _isa_qs.filter(year=_isa_y, month=_isa_m)
			_rev = float((_cy_qs.filter(account_name='Total Operating Revenue').aggregate(t=_FKPI_Sum('amount'))['t']) or 0)
			_noi = float((_cy_qs.filter(account_name='Net Operating Income').aggregate(t=_FKPI_Sum('amount'))['t']) or 0)
			_exp = float((_cy_qs.filter(account_name='Total Operating Expenses').aggregate(t=_FKPI_Sum('amount'))['t']) or 0)
			if _rev > 0:
				finance_kpi_display['fin_revenue'] = _fkpi_fmt(_rev)
			if _noi:
				finance_kpi_display['fin_noi'] = _fkpi_fmt(_noi)
			if _exp:
				finance_kpi_display['fin_expense'] = _fkpi_fmt(abs(_exp))
			_py_qs = _isa_qs.filter(year=_isa_y - 1, month=_isa_m)
			_py_rev = float((_py_qs.filter(account_name='Total Operating Revenue').aggregate(t=_FKPI_Sum('amount'))['t']) or 0)
			_py_exp = float((_py_qs.filter(account_name='Total Operating Expenses').aggregate(t=_FKPI_Sum('amount'))['t']) or 0)
			if _py_rev > 0:
				finance_kpi_display['fin_py_revenue'] = _fkpi_fmt(_py_rev)
			if _py_exp:
				finance_kpi_display['fin_py_expense'] = _fkpi_fmt(abs(_py_exp))
		_er_qs = OlympusLeaseTrendAnalysis.objects.exclude(investor__icontains='livcor')
		if _fkpi_props is not None:
			if _fkpi_props:
				_er_qs = _er_qs.filter(property_name__in=_fkpi_props)
			else:
				_er_qs = _er_qs.none()
		_er_latest = _er_qs.aggregate(latest=_FKPI_Max('snapshotdate'))['latest']
		if _er_latest:
			_er_curr_avg = _er_qs.filter(snapshotdate=_er_latest).aggregate(avg=_FKPI_Avg('effective_rent'))['avg']
			if _er_curr_avg:
				finance_kpi_display['executed_rent_curr'] = f'${float(_er_curr_avg):,.0f}'
			_er_prior_target = _er_latest.replace(year=_er_latest.year - 1)
			_er_prior_date = _er_qs.filter(snapshotdate__lte=_er_prior_target).aggregate(latest=_FKPI_Max('snapshotdate'))['latest']
			if _er_prior_date and _er_curr_avg:
				_er_prior_avg = _er_qs.filter(snapshotdate=_er_prior_date).aggregate(avg=_FKPI_Avg('effective_rent'))['avg']
				if _er_prior_avg:
					finance_kpi_display['executed_rent_prior'] = f'${float(_er_prior_avg):,.0f}'
					_er_delta = float(_er_curr_avg) - float(_er_prior_avg)
					finance_kpi_display['executed_rent_delta'] = (f'+${_er_delta:,.0f}' if _er_delta >= 0 else f'-${abs(_er_delta):,.0f}')
	except Exception as _fkpi_exc:
		print(f'[FIN_KPI_ENRICH] failed: {_fkpi_exc}')

	# Build unfiltered dropdown data using the lightweight get_filter_options() call.
	# This avoids running the full KPI/chart/occupancy pipeline a second time just
	# to populate the investor/manager/community dropdowns.
	unfiltered_params = dict(params) if isinstance(params, dict) else dict(params.items())
	for fk in ('investor', 'regional_manager', 'community'):
		unfiltered_params.pop(fk, None)
	svc_unfiltered = DashboardPageService(
		unfiltered_params,
		allowed_property_numbers=allowed_property_numbers,
		allowed_property_names=allowed_property_names,
	)
	svc_unfiltered_ctx = svc_unfiltered.get_filter_options()

	# build inv_reg_to_communities mapping from service-provided maps (use unfiltered maps)
	investor_properties = svc_unfiltered_ctx.get('investor_properties', {})
	property_managers = svc_unfiltered_ctx.get('property_managers', {})
	inv_reg_to_communities = {}
	for inv, props in investor_properties.items():
		for prop in props:
			mgrs = property_managers.get(prop, [])
			for mgr in mgrs:
				key = f"{inv}|||{mgr}"
				inv_reg_to_communities.setdefault(key, []).append(prop)
	# sort lists
	inv_reg_to_communities = {k: sorted(v) for k, v in inv_reg_to_communities.items()}

	# Build renewals chart from monthly KPIs table (if available). This yields
	# labels + two datasets: Expirations and Renewals. We keep a safe fallback
	# in case the monthly table is missing or the query fails (so local dev
	# without the production table won't crash the dashboard).
	# Consolidated monthly KPI aggregation: build one grouped query (year or year+month)
	try:
		from django.db.models import Sum, Avg, Count
		monthly_qs = OlympusLeaseKpisTrendMonthly.objects.all()
		if allowed_property_numbers is not None:
			if allowed_property_numbers:
				monthly_qs = monthly_qs.filter(property_number__in=allowed_property_numbers)
			else:
				monthly_qs = monthly_qs.none()
		elif allowed_property_names is not None:
			if allowed_property_names:
				monthly_qs = monthly_qs.filter(property_name__in=allowed_property_names)
			else:
				monthly_qs = monthly_qs.none()
		# Apply basic filters matching the UI (now supporting multi-select arrays)
		inv_list = request.GET.getlist('investor') if request.GET.getlist('investor') else ([params.get('investor')] if params.get('investor') else [])
		regional_list = request.GET.getlist('regional_manager') if request.GET.getlist('regional_manager') else ([params.get('regional_manager')] if params.get('regional_manager') else [])
		community_list = request.GET.getlist('community') if request.GET.getlist('community') else ([params.get('community')] if params.get('community') else [])
		
		# Filter with arrays (__in lookup)
		if inv_list and inv_list[0]:  # ensure not empty string
			monthly_qs = monthly_qs.filter(investor__in=inv_list)
		if regional_list and regional_list[0]:
			monthly_qs = monthly_qs.filter(regional_area_manager__in=regional_list)
		if community_list and community_list[0]:
			monthly_qs = monthly_qs.filter(property_name__in=community_list)

		# Business rule: exclude BLACKSTONE/LIVCOR for periods after June 2025
		# unless the user explicitly filtered by investor.
		try:
			def _period_after_jun_2025_local(mode, year, months_list, quarter):
				import re, calendar
				try:
					if mode == 'month' and months_list:
						# months_list may be a list like ['Oct'] or a single selected period string
						mval = months_list if isinstance(months_list, str) else (months_list[0] if months_list else '')
						mm = re.match(r'([A-Za-z]{3})[- ](\d{4})', mval)
						if mm:
							mon_abbr, yr = mm.groups()
							mon_num = list(calendar.month_abbr).index(mon_abbr)
							yr = int(yr)
							return (yr > 2025) or (yr == 2025 and mon_num > 6)
					if mode == 'quarter' and quarter:
						mm = re.search(r'Q(\d)', quarter, re.I)
						yy = re.search(r'(\d{4})', quarter)
						if mm and yy:
							qnum = int(mm.group(1))
							yr = int(yy.group(1))
							return (yr > 2025) or (yr == 2025 and qnum >= 3)
					if mode == 'year' and year and str(year).isdigit():
						return int(year) > 2025
				except Exception:
					return False
				return False

			sel_mode = svc_ctx.get('period_mode') or (params.get('period_mode') if hasattr(params, 'get') else None)
			sel_period = svc_ctx.get('selected_period') or svc_ctx.get('period_month') or svc_ctx.get('period_quarter') or svc_ctx.get('period_year')
			year, months = parse_period(sel_period) if sel_period else (None, None)
			# Check if Livcor/BLACKSTONE selected
			inv_list_up = [x.upper() for x in inv_list] if inv_list else []
			livcor_selected = any(x in inv_list_up for x in ['BLACKSTONE/LIVCOR', 'LIVCOR'])
			if _period_after_jun_2025_local(sel_mode, year, sel_period, svc_ctx.get('period_quarter')) and not livcor_selected:
				monthly_qs = monthly_qs.exclude(investor__iexact='BLACKSTONE/LIVCOR').exclude(investor__iexact='Livcor')
		except Exception:
			pass

		# Period selection and bucket decision
		# Prefer the service-provided `selected_period`. If that is missing (the
		# PageService may set `period_month`/`period_quarter` instead), fall back
		# to those fields so the monthly aggregation is narrowed correctly.
		sel_period = svc_ctx.get('selected_period')
		if not sel_period:
			# try explicit month/quarter/year values from the service context
			sel_period = svc_ctx.get('period_month') or svc_ctx.get('period_quarter') or svc_ctx.get('period_year')
		sel_mode = svc_ctx.get('period_mode') or (params.get('period_mode') if hasattr(params, 'get') else None)
		
		# Support multi-month: get array of selected months when in month mode
		selected_months = []
		if sel_mode == 'month':
			if hasattr(params, 'getlist'):
				selected_months = params.getlist('period_month')
			if not selected_months and sel_period:
				selected_months = [sel_period]
		
		# Support multi-quarter: get array of selected quarters when in quarter mode
		selected_quarters = []
		if sel_mode == 'quarter':
			# Use request.GET directly to ensure we get all query parameters
			if hasattr(request.GET, 'getlist'):
				selected_quarters = request.GET.getlist('period_quarter')
			elif hasattr(params, 'getlist'):
				selected_quarters = params.getlist('period_quarter')
			if not selected_quarters and sel_period:
				selected_quarters = [sel_period]
		
		# Support multi-year: get array of selected years when in year mode
		selected_years = []
		if sel_mode == 'year':
			# Use request.GET directly to ensure we get all query parameters
			if hasattr(request.GET, 'getlist'):
				selected_years = request.GET.getlist('period_year')
			elif hasattr(params, 'getlist'):
				selected_years = params.getlist('period_year')
			if not selected_years and sel_period:
				selected_years = [sel_period]
		
		year, months = parse_period(sel_period) if sel_period else (None, None)
		import calendar as _calendar
		# Show yearly grouping only when period_year is 'all' or multiple years are selected
		# For a single specific year, show monthly breakdown
		show_by_year = (sel_mode == 'year' and (not selected_years or len(selected_years) > 1 or (selected_years and selected_years[0] == 'all')))

		# Save base queryset for the renewals chart before period date filter is applied.
		# The renewals chart always shows trailing 12 months regardless of the selected period.
		renewals_chart_qs = monthly_qs

		# Narrow the queryset when a specific year/months are requested
		if not show_by_year:
			if sel_mode == 'month' and selected_months:
				# Multi-month support: filter by all selected months using OR
				from django.db.models import Q
				q_filter = Q()
				for pm in selected_months:
					mm = re.match(r'([A-Za-z]{3})[- ](\d{4})', pm)
					if mm:
						month_name, yr = mm.groups()
						try:
							month_num = list(_calendar.month_abbr).index(month_name)
							q_filter |= Q(enddateofmonth__month=month_num, enddateofmonth__year=int(yr))
						except Exception:
							pass
				if q_filter:
					monthly_qs = monthly_qs.filter(q_filter)
			elif sel_mode == 'quarter' and selected_quarters:
				# Multi-quarter support: filter by all selected quarters using OR
				from django.db.models import Q
				q_filter = Q()
				for pq in selected_quarters:
					parts = re.split('[-_]', pq)
					qpart = parts[0].upper()
					yr = parts[-1]
					qnum = int(re.sub('[^0-9]', '', qpart))
					start_month = (qnum - 1) * 3 + 1
					months_in_quarter = [start_month, start_month + 1, start_month + 2]
					for month_num in months_in_quarter:
						q_filter |= Q(enddateofmonth__month=month_num, enddateofmonth__year=int(yr))
				if q_filter:
					monthly_qs = monthly_qs.filter(q_filter)
			elif sel_mode == 'year' and selected_years and len(selected_years) == 1:
				# Single year selected: filter to that year and show monthly breakdown
				yr = selected_years[0]
				if yr and yr != 'all':
					try:
						monthly_qs = monthly_qs.filter(enddateofmonth__year=int(yr))
					except Exception:
						pass
			elif year and months:
				month_nums = []
				for m in months:
					try:
						month_nums.append(list(_calendar.month_abbr).index(m))
					except Exception:
						pass
				if month_nums:
					monthly_qs = monthly_qs.filter(enddateofmonth__month__in=month_nums, enddateofmonth__year=int(year))
				else:
					monthly_qs = monthly_qs.filter(enddateofmonth__year=int(year))
			elif year and year != 'all':
				try:
					monthly_qs = monthly_qs.filter(enddateofmonth__year=int(year))
				except Exception:
					pass
		else:
			# show_by_year is True: filter by multiple years or 'all'
			if sel_mode == 'year' and selected_years:
				# Multi-year support: filter by all selected years using OR
				from django.db.models import Q
				q_filter = Q()
				for yr in selected_years:
					if yr and yr != 'all':
						try:
							q_filter |= Q(enddateofmonth__year=int(yr))
						except Exception:
							pass
				if q_filter:
					monthly_qs = monthly_qs.filter(q_filter)

		# Build grouped aggregation that returns all needed fields per bucket
		from django.db.models import Case, When, Value, DecimalField as _DF
		# Exclude delinquency outliers (negative or >100%) — same filter used on overview page
		_del_valid = Q(delinquency__gte=0, delinquency__lte=1)
		_del_sum = Sum(Case(When(_del_valid, then='delinquency'), default=None, output_field=_DF()))
		_del_cnt = Count(Case(When(_del_valid, then='property_number'), default=None))

		if show_by_year:
			grouped = (monthly_qs
					 .annotate(year=ExtractYear('enddateofmonth'))
					 .values('year')
					 .annotate(cnt=Count('property_number'),
					           expirations_sum=Sum('expirations'),
					           renewed_sum=Sum('renewed'),
					           controllable_sum=Sum('controllable_expense'),
					           non_controllable_sum=Sum('non_controllable_expense'),
					           service_requests_sum=Sum('service_request'),
					           exposure_sum=Sum('exposure'),
					           delinquency_sum=_del_sum,
					           delinquency_cnt=_del_cnt,
					           renewal_conv_avg=Avg('renewel_conversion'),
					           avg_turn=Avg('average_turn_time'))
					 .order_by('year'))
			# When multiple years selected or viewing from modal, show all
			rows = list(grouped)
		else:
			grouped = (monthly_qs
				 .annotate(year=ExtractYear('enddateofmonth'), month=ExtractMonth('enddateofmonth'))
				 .values('year', 'month')
				 .annotate(cnt=Count('property_number'),
				           expirations_sum=Sum('expirations'),
				           renewed_sum=Sum('renewed'),
				           controllable_sum=Sum('controllable_expense'),
				           non_controllable_sum=Sum('non_controllable_expense'),
				           service_requests_sum=Sum('service_request'),
				           exposure_sum=Sum('exposure'),
				           delinquency_sum=_del_sum,
				           delinquency_cnt=_del_cnt,
				           renewal_conv_avg=Avg('renewel_conversion'),
				           avg_turn=Avg('average_turn_time'))
				 .order_by('year', 'month'))
			# When multiple periods selected or viewing from modal, show all
			rows = list(grouped)

		# Build charts and KPI aggregates from rows
		labels = []
		expirations = []
		renewals = []
		elabels = []
		controllable = []
		non_controllable = []
		# KPI accumulator
		total_service_requests = 0
		# For pooled averages (avg_turn_time, renewal_conv, exposure, delinquency) compute numerator/denominator
		turn_num = 0.0
		turn_den = 0
		exp_num = 0.0
		exp_den = 0
		del_num = 0.0
		del_den = 0
		
		from datetime import datetime as _dt
		for r in rows:
			if show_by_year:
				y = int(r.get('year') or 0)
				labels.append(str(y) if y else '')
			else:
				y = int(r.get('year') or 0)
				m = int(r.get('month') or 0)
				if y and m:
					try:
						labels.append(_dt(y, m, 1).strftime('%b-%y'))
					except Exception:
						labels.append(f"{m}-{y}")
				else:
					labels.append('')

			expirations.append(int(r.get('expirations_sum') or 0))
			renewals.append(int(r.get('renewed_sum') or 0))

			# expense labels mirror renewals labels
			elabels.append(labels[-1])
			controllable.append(round((r.get('controllable_sum') or 0) / 1000.0, 2))
			non_controllable.append(round((r.get('non_controllable_sum') or 0) / 1000.0, 2))

			# KPIs accumulation
			total_service_requests += int(r.get('service_requests_sum') or 0)
			
			cnt = int(r.get('cnt') or 0)
			
			# Average exposure (convert to percentage by dividing by 100)
			exp = r.get('exposure_sum')
			if exp is not None and cnt:
				exp_num += float(exp)
				exp_den += cnt
			
			# Average delinquency (outliers already excluded by conditional Sum)
			del_val = r.get('delinquency_sum')
			del_cnt = int(r.get('delinquency_cnt') or 0)
			if del_val is not None and del_cnt:
				del_num += float(del_val)
				del_den += del_cnt
			
			avg_turn = r.get('avg_turn')
			if avg_turn is not None and cnt:
				turn_num += float(avg_turn) * cnt
				turn_den += cnt

		# Build chart payloads
		chart_renewals = {
			'labels': labels,
			'datasets': [
				{'label': 'Expiration', 'type': 'bar', 'data': expirations, 'backgroundColor': '#7BBEC3', 'borderColor': '#7BBEC3', 'yAxisID': 'y'},
				{'label': 'Renewed', 'type': 'bar', 'data': renewals, 'backgroundColor': '#A8E6D5', 'borderColor': '#A8E6D5', 'yAxisID': 'y'},
			]
		}

		# Override chart_renewals with a trailing-12-month view (independent of period filter).
		# This matches the BI widget which always shows the last 12 months.
		try:
			# Determine the reference end date from the selected period
			_ref_date = None
			if sel_period:
				_rm = re.match(r'([A-Za-z]{3})[- ](\d{4})', sel_period)
				if _rm:
					_mon_abbr, _yr = _rm.groups()
					_mon_num = list(_calendar.month_abbr).index(_mon_abbr)
					_ref_date = date(int(_yr), _mon_num, 1)
			if _ref_date is None:
				_ref_date = date.today().replace(day=1)
			# Set _ref_date to last day of the month so the selected month is included
			# (enddateofmonth stores end-of-month dates like 2026-01-31)
			from calendar import monthrange as _mr
			_ref_date = date(_ref_date.year, _ref_date.month, _mr(_ref_date.year, _ref_date.month)[1])
			# Compute 11 months before _ref_date (gives 12-month window inclusive)
			_sy = _ref_date.year + (_ref_date.month - 1 - 11) // 12
			_sm = (_ref_date.month - 1 - 11) % 12 + 1
			_start_date = date(_sy, _sm, 1)

			_r_grouped = (renewals_chart_qs
				.filter(enddateofmonth__gte=_start_date, enddateofmonth__lte=_ref_date)
				.annotate(r_year=ExtractYear('enddateofmonth'), r_month=ExtractMonth('enddateofmonth'))
				.values('r_year', 'r_month')
				.annotate(
					expirations_sum=Sum('expirations'),
					renewed_sum=Sum('renewed'),
				)
				.order_by('r_year', 'r_month'))
			_r_rows = list(_r_grouped)

			# Separately fetch rent renewal pct via raw SQL (column name has %
			# which breaks psycopg ORM parameterisation)
			_pct_map = {}
			try:
				_pct_where = ['enddateofmonth >= %s', 'enddateofmonth <= %s']
				_pct_params = [_start_date, _ref_date]
				# Replicate whatever filters are on renewals_chart_qs
				if allowed_property_numbers is not None and allowed_property_numbers:
					_pct_where.append('property_number IN (' + ','.join(['%s'] * len(allowed_property_numbers)) + ')')
					_pct_params.extend(allowed_property_numbers)
				elif allowed_property_names is not None and allowed_property_names:
					_pct_where.append('property_name IN (' + ','.join(['%s'] * len(allowed_property_names)) + ')')
					_pct_params.extend(allowed_property_names)
				if inv_list and inv_list[0]:
					_pct_where.append('investor IN (' + ','.join(['%s'] * len(inv_list)) + ')')
					_pct_params.extend(inv_list)
				if regional_list and regional_list[0]:
					_pct_where.append('regional_area_manager IN (' + ','.join(['%s'] * len(regional_list)) + ')')
					_pct_params.extend(regional_list)
				if community_list and community_list[0]:
					_pct_where.append('property_name IN (' + ','.join(['%s'] * len(community_list)) + ')')
					_pct_params.extend(community_list)
				# Replicate LivCor exclusion if monthly_qs had it applied
				_inv_up = [x.upper() for x in inv_list] if inv_list else []
				_livcor_sel = any(x in _inv_up for x in ['BLACKSTONE/LIVCOR', 'LIVCOR'])
				if not _livcor_sel and not (inv_list and inv_list[0]):
					_pct_where.append("UPPER(investor) NOT IN ('BLACKSTONE/LIVCOR', 'LIVCOR')")
				_pct_sql = (
					'SELECT EXTRACT(YEAR FROM enddateofmonth)::int AS r_year,'
					' EXTRACT(MONTH FROM enddateofmonth)::int AS r_month,'
					' AVG("rent_renewal_increase_%%") AS rent_pct'
					' FROM web_ai.olympus_lease_kpis_trend_monthly'
					' WHERE ' + ' AND '.join(_pct_where) +
					' GROUP BY r_year, r_month ORDER BY r_year, r_month'
				)
				with connection.cursor() as _pct_cur:
					_pct_cur.execute(_pct_sql, _pct_params)
					for _pr in _pct_cur.fetchall():
						_pct_map[(_pr[0], _pr[1])] = round(float(_pr[2] or 0) * 100, 2)
			except Exception:
				import traceback; traceback.print_exc()

			if _r_rows:
				_r_labels, _r_exp, _r_ren, _r_pct, _r_conv = [], [], [], [], []
				for _rr in _r_rows:
					_ry = int(_rr.get('r_year') or 0)
					_rm2 = int(_rr.get('r_month') or 0)
					if _ry and _rm2:
						try:
							_r_labels.append(_dt(_ry, _rm2, 1).strftime('%b-%y'))
						except Exception:
							_r_labels.append(f"{_rm2}-{_ry}")
					_exp_val = int(_rr.get('expirations_sum') or 0)
					_ren_val = int(_rr.get('renewed_sum') or 0)
					_r_exp.append(_exp_val)
					_r_ren.append(_ren_val)
					_r_pct.append(_pct_map.get((_ry, _rm2), 0))
					_r_conv.append(round(_ren_val / _exp_val * 100, 1) if _exp_val > 0 else 0)
				chart_renewals = {
					'labels': _r_labels,
					'datasets': [
						{'label': 'Expiration', 'type': 'bar', 'data': _r_exp, 'backgroundColor': '#7BBEC3', 'borderColor': '#7BBEC3', 'yAxisID': 'y'},
						{'label': 'Renewed', 'type': 'bar', 'data': _r_ren, 'backgroundColor': '#A8E6D5', 'borderColor': '#A8E6D5', 'yAxisID': 'y'},
						{'label': 'Rent Renewal Increase %', 'type': 'line', 'data': _r_pct, 'borderColor': '#2E86C1', 'backgroundColor': 'rgba(46,134,193,0.1)', 'borderWidth': 2, 'yAxisID': 'y1', 'fill': False, 'tension': 0.35, 'pointRadius': 4, 'pointBackgroundColor': '#2E86C1', 'pointBorderColor': '#fff', 'pointBorderWidth': 1.5},
						{'label': 'Renewal Conversion %', 'type': 'line', 'data': _r_conv, 'borderColor': '#C69A58', 'backgroundColor': 'rgba(198,154,88,0.1)', 'borderWidth': 2, 'yAxisID': 'y1', 'fill': False, 'tension': 0.35, 'pointRadius': 4, 'pointBackgroundColor': '#C69A58', 'pointBorderColor': '#fff', 'pointBorderWidth': 1.5},
					]
				}
		except Exception:
			pass

		chart_expense = {
			'labels': elabels,
			'datasets': [
				{'label': 'Controllable', 'data': controllable, 'backgroundColor': '#0E555A'},
				{'label': 'Non-Controllable', 'data': non_controllable, 'backgroundColor': '#C69A58'}
			]
		}

		# Compute KPI overrides
		kpi_overrides = {}
		kpi_overrides['service_requests'] = int(total_service_requests)
		# Override exposure with live unit-count calculation (matches drill-through page).
		# _prepare_exposure_drill_query uses the same request filters and the same
		# TOTAL_UNIT_DRILL_VIEW, so the result is identical to what the drill-through shows.
		try:
			_exp_info = _prepare_exposure_drill_query(request)
			if not _exp_info.get('error'):
				_exp_cols    = _exp_info['columns']
				_exp_clauses = _exp_info['filter_clauses']
				_exp_params  = _exp_info['filter_params']
				# Count total units from the view with the same filters
				_where = ' WHERE ' + ' AND '.join(_exp_clauses) if _exp_clauses else ''
				with connection.cursor() as _cur:
					_cur.execute(f"SELECT COUNT(*) FROM {EXPOSURE_DRILL_VIEW}{_where}", _exp_params)
					_tot = (_cur.fetchone() or [0])[0] or 0
				if _tot:
					_unit_type_col  = next((c for c in _exp_cols if c.lower() in ('unit type', 'vacant status', 'type')), None)
					_move_out_col   = next((c for c in _exp_cols if 'move' in c.lower() and 'out' in c.lower()), None)
					if not _unit_type_col:
						_unit_type_col = _find_column_by_keywords(_exp_cols, ['unit', 'type']) or _find_column_by_keywords(_exp_cols, ['vacant', 'status'])
					if not _move_out_col:
						_move_out_col = _find_column_by_keywords(_exp_cols, ['move', 'out'])
					if _unit_type_col and _move_out_col:
						_mc = {'unit_type': _unit_type_col, 'move_out_date': _move_out_col}
						_, _ratio = _compute_exposure_8_weeks(_exp_clauses, _exp_params, _mc, _tot)
						if _ratio is not None:
							kpi_overrides['exposure'] = round(_ratio * 100, 2)
							kpi_overrides['exposure_unit_count'] = round(_ratio * _tot)
		except Exception as _exc:
			print('Dashboard exposure live calc failed:', _exc)
			if exp_den:
				kpi_overrides['exposure'] = round((exp_num / exp_den) * 100, 3)
		# Check whether the selected period has complete data (income > 0).
		# Months with no income data are incomplete (e.g. current month) and
		# delinquency values are unreliable — fall back to the last complete month.
		_period_has_income = False
		if rows:
			_income_check_qs = monthly_qs.filter(
				total_rental_income__isnull=False, total_rental_income__gt=0
			)
			_period_has_income = _income_check_qs.exists()

		if del_den and _period_has_income:
			_del_pct = round((del_num / del_den) * 100, 3)
			if _del_pct < 0 or _del_pct > 100:
				_del_pct = None
			if _del_pct is not None:
				kpi_overrides['delinquency'] = _del_pct

		if 'delinquency' not in kpi_overrides:
			# Fallback: query the most recent month that has income data
			try:
				_fb_qs = OlympusLeaseKpisTrendMonthly.objects.filter(
					total_rental_income__isnull=False,
					total_rental_income__gt=0,
					delinquency__gte=0,
					delinquency__lte=1,
				).exclude(investor__iexact='BLACKSTONE/LIVCOR').exclude(investor__iexact='Livcor')
				if allowed_property_numbers is not None:
					_fb_qs = _fb_qs.filter(property_number__in=(allowed_property_numbers or []))
				elif allowed_property_names is not None:
					_fb_qs = _fb_qs.filter(property_name__in=(allowed_property_names or []))
				if community_list and community_list[0]:
					_fb_qs = _fb_qs.filter(property_name__in=community_list)
				if inv_list and inv_list[0]:
					_fb_qs = _fb_qs.filter(investor__in=inv_list)
				if regional_list and regional_list[0]:
					_fb_qs = _fb_qs.filter(regional_area_manager__in=regional_list)
				_fb_month = _fb_qs.aggregate(_m=Max('enddateofmonth'))['_m']
				if _fb_month:
					_fb_agg = _fb_qs.filter(enddateofmonth=_fb_month).aggregate(
						_dsum=Sum('delinquency'), _dcnt=Count('property_number')
					)
					_fb_sum = _fb_agg.get('_dsum')
					_fb_cnt = _fb_agg.get('_dcnt') or 0
					if _fb_sum is not None and _fb_cnt:
						kpi_overrides['delinquency'] = round(float(_fb_sum) / _fb_cnt * 100, 3)
						kpi_overrides['delinquency_fallback_month'] = _fb_month.strftime('%b %Y')
			except Exception as _fb_exc:
				print(f'Delinquency fallback failed: {_fb_exc}')

		# ── Delinquency YoY (prior year comparison) ──
		if del_den and 'delinquency' in kpi_overrides:
			try:
				from django.db.models import Q as _DelQ
				_del_py_q = _DelQ()
				if sel_mode == 'month' and selected_months:
					for pm in selected_months:
						_mm = re.match(r'([A-Za-z]{3})[- ](\d{4})', pm)
						if _mm:
							try:
								_mon = list(_calendar.month_abbr).index(_mm.group(1))
								_del_py_q |= _DelQ(enddateofmonth__month=_mon, enddateofmonth__year=int(_mm.group(2)) - 1)
							except Exception:
								pass
				elif sel_mode == 'quarter' and selected_quarters:
					for pq in selected_quarters:
						_parts = re.split('[-_]', pq)
						try:
							_qn = int(re.sub('[^0-9]', '', _parts[0].upper()))
							_yr = int(_parts[-1])
							for _m in range((_qn - 1) * 3 + 1, (_qn - 1) * 3 + 4):
								_del_py_q |= _DelQ(enddateofmonth__month=_m, enddateofmonth__year=_yr - 1)
						except Exception:
							pass
				elif sel_mode == 'year' and selected_years:
					for _yr in selected_years:
						if _yr and _yr != 'all' and str(_yr).isdigit():
							_del_py_q |= _DelQ(enddateofmonth__year=int(_yr) - 1)
				if _del_py_q:
					_del_py_agg = renewals_chart_qs.filter(_del_py_q).filter(
						delinquency__gte=0, delinquency__lte=1
					).aggregate(
						_dsum=Sum('delinquency'), _dcnt=Count('property_number')
					)
					_py_dsum = _del_py_agg.get('_dsum')
					_py_dcnt = _del_py_agg.get('_dcnt') or 0
					if _py_dsum is not None and _py_dcnt > 0:
						_py_del = round(float(_py_dsum) / _py_dcnt * 100, 3)
						_cy_del = kpi_overrides['delinquency']
						_del_diff = round(_cy_del - _py_del, 1)
						kpi_overrides['delinquency_yoy_pct'] = abs(_del_diff)
						kpi_overrides['delinquency_yoy_up'] = _del_diff >= 0
						kpi_overrides['delinquency_yoy_show'] = True
						print(f'[DELINQ_YOY] py={_py_del}%, cy={_cy_del}%, diff={_del_diff}pp')
			except Exception as _del_yoy_exc:
				print(f'[DELINQ_YOY] failed: {_del_yoy_exc}')

		# Calculate avg_turn_time from OlympusLeaseKpisTrendMonthly aggregated data
		if turn_den:
			kpi_overrides['avg_turn_time'] = round(turn_num / turn_den, 1)
		
		# ── Renewal conversion from fact_lease_expiration_renewal ──
		# Formula: Renewed / Total Expirations * 100
		# Filters by lease_end_date for the selected period, falls back to
		# Uses unified fact_lease CASE logic (same as Renewal Tracking page) so
		# all 119 properties are covered, not just the 76 in fact_lease_expiration_renewal.
		try:
			import calendar as _rc_cal
			from django.db import connection as _conn
			# Resolve active filters to property_numbers using the same KPI queryset
			_filter_qs = OlympusLeaseKpisTrendMonthly.objects.exclude(
				investor__iexact='BLACKSTONE/LIVCOR'
			).exclude(investor__iexact='Livcor')
			if allowed_property_numbers is not None:
				_filter_qs = _filter_qs.filter(property_number__in=(allowed_property_numbers or []))
			elif allowed_property_names is not None:
				_filter_qs = _filter_qs.filter(property_name__in=(allowed_property_names or []))
			if community_list and community_list[0]:
				_filter_qs = _filter_qs.filter(property_name__in=community_list)
			if inv_list and inv_list[0]:
				_filter_qs = _filter_qs.filter(investor__in=inv_list)
			if regional_list and regional_list[0]:
				_filter_qs = _filter_qs.filter(regional_area_manager__in=regional_list)
			_prop_nums = list(_filter_qs.values_list('property_number', flat=True).distinct())

			rc_where = []
			rc_params = []
			if _prop_nums:
				placeholders = ','.join(['%s'] * len(_prop_nums))
				rc_where.append(f"SPLIT_PART(fl.site_id_property_unit_number, '-', 2)::int IN ({placeholders})")
				rc_params.extend(_prop_nums)

			# Build date filter from selected period
			_rc_date_clauses = []
			if sel_mode == 'month' and selected_months:
				for pm in selected_months:
					mm = re.match(r'([A-Za-z]{3})[- ](\d{4})', pm)
					if mm:
						mon_abbr, yr = mm.groups()
						try:
							mon_num = list(_rc_cal.month_abbr).index(mon_abbr)
							_rc_date_clauses.append("(EXTRACT(MONTH FROM fl.lease_end_date) = %s AND EXTRACT(YEAR FROM fl.lease_end_date) = %s)")
							rc_params.extend([mon_num, int(yr)])
						except Exception:
							pass
			elif sel_mode == 'quarter' and selected_quarters:
				for pq in selected_quarters:
					parts = re.split('[-_]', pq)
					qpart = parts[0].upper()
					yr = parts[-1]
					try:
						qnum = int(re.sub('[^0-9]', '', qpart))
						start_month = (qnum - 1) * 3 + 1
						for m in range(start_month, start_month + 3):
							_rc_date_clauses.append("(EXTRACT(MONTH FROM fl.lease_end_date) = %s AND EXTRACT(YEAR FROM fl.lease_end_date) = %s)")
							rc_params.extend([m, int(yr)])
					except Exception:
						pass
			elif sel_mode == 'year' and selected_years:
				for py in selected_years:
					if py and py != 'all' and str(py).isdigit():
						_rc_date_clauses.append("EXTRACT(YEAR FROM fl.lease_end_date) = %s")
						rc_params.append(int(py))

			rc_where.append("fl.occupancy_status IN ('Current resident', 'Former resident')")
			if _rc_date_clauses:
				rc_where.append(f"({' OR '.join(_rc_date_clauses)})")
			else:
				# Default: trailing 12 months of lease expirations
				rc_where.append("fl.lease_end_date >= (CURRENT_DATE - INTERVAL '12 months')")
				rc_where.append("fl.lease_end_date <= CURRENT_DATE")

			rc_sql = f"""
				WITH base AS (
					SELECT DISTINCT ON (fl.site_id_property_unit_number)
						fl.site_id_property_unit_number,
						ler.decision AS ler_decision,
						fl.renewal_start_date
					FROM analytics.fact_lease fl
					LEFT JOIN analytics.fact_lease_expiration_renewal ler
						ON ler.site_id_property_unit_number = fl.site_id_property_unit_number
						AND ler.import_type = 'Current'
						AND ler.lease_end_date = fl.lease_end_date
					WHERE {' AND '.join(rc_where)}
					ORDER BY fl.site_id_property_unit_number, fl.lease_end_date DESC
				)
				SELECT COUNT(*) AS total,
				       COUNT(*) FILTER (WHERE ler_decision = 'Renewed' OR (ler_decision IS NULL AND renewal_start_date IS NOT NULL)) AS renewed
				FROM base
			"""
			with _conn.cursor() as _cur:
				_cur.execute(rc_sql, rc_params)
				rc_row = _cur.fetchone()
			if rc_row and rc_row[0] and rc_row[0] > 0:
				kpi_overrides['renewal_conversion'] = round(rc_row[1] / rc_row[0] * 100, 1)
				kpi_overrides['renewal_renewed_count'] = rc_row[1]
				kpi_overrides['renewal_expirations_count'] = rc_row[0]
				print(f'[RENEWAL_CONV] mode={sel_mode}, renewed={rc_row[1]}, total={rc_row[0]}, rate={kpi_overrides["renewal_conversion"]}%')

				# ── Prior-year renewal conversion for YoY comparison ──
				rc_py_where = ["fl.occupancy_status IN ('Current resident', 'Former resident')"]
				rc_py_params = []
				if _prop_nums:
					ph = ','.join(['%s'] * len(_prop_nums))
					rc_py_where.append(f"SPLIT_PART(fl.site_id_property_unit_number, '-', 2)::int IN ({ph})")
					rc_py_params.extend(_prop_nums)

				_rc_py_date_clauses = []
				if sel_mode == 'month' and selected_months:
					for pm in selected_months:
						mm = re.match(r'([A-Za-z]{3})[- ](\d{4})', pm)
						if mm:
							mon_abbr, yr = mm.groups()
							try:
								mon_num = list(_rc_cal.month_abbr).index(mon_abbr)
								_rc_py_date_clauses.append("(EXTRACT(MONTH FROM fl.lease_end_date) = %s AND EXTRACT(YEAR FROM fl.lease_end_date) = %s)")
								rc_py_params.extend([mon_num, int(yr) - 1])
							except Exception:
								pass
				elif sel_mode == 'quarter' and selected_quarters:
					for pq in selected_quarters:
						parts = re.split('[-_]', pq)
						qpart = parts[0].upper()
						yr = parts[-1]
						try:
							qnum = int(re.sub('[^0-9]', '', qpart))
							start_month = (qnum - 1) * 3 + 1
							for m in range(start_month, start_month + 3):
								_rc_py_date_clauses.append("(EXTRACT(MONTH FROM fl.lease_end_date) = %s AND EXTRACT(YEAR FROM fl.lease_end_date) = %s)")
								rc_py_params.extend([m, int(yr) - 1])
						except Exception:
							pass
				elif sel_mode == 'year' and selected_years:
					for py in selected_years:
						if py and py != 'all' and str(py).isdigit():
							_rc_py_date_clauses.append("EXTRACT(YEAR FROM fl.lease_end_date) = %s")
							rc_py_params.append(int(py) - 1)
				else:
					# Default: trailing 12 months offset by 1 year (prior-year comparison)
					_rc_py_date_clauses.append("fl.lease_end_date >= (CURRENT_DATE - INTERVAL '24 months') AND fl.lease_end_date <= (CURRENT_DATE - INTERVAL '12 months')")

				if _rc_py_date_clauses:
					rc_py_where.append(f"({' OR '.join(_rc_py_date_clauses)})")
					rc_py_sql = f"""
						WITH base AS (
							SELECT DISTINCT ON (fl.site_id_property_unit_number)
								fl.site_id_property_unit_number,
								ler.decision AS ler_decision,
								fl.renewal_start_date
							FROM analytics.fact_lease fl
							LEFT JOIN analytics.fact_lease_expiration_renewal ler
								ON ler.site_id_property_unit_number = fl.site_id_property_unit_number
								AND ler.import_type = 'Current'
								AND ler.lease_end_date = fl.lease_end_date
							WHERE {' AND '.join(rc_py_where)}
							ORDER BY fl.site_id_property_unit_number, fl.lease_end_date DESC
						)
						SELECT COUNT(*) AS total,
						       COUNT(*) FILTER (WHERE ler_decision = 'Renewed' OR (ler_decision IS NULL AND renewal_start_date IS NOT NULL)) AS renewed
						FROM base
					"""
					with _conn.cursor() as _cur_py:
						_cur_py.execute(rc_py_sql, rc_py_params)
						rc_py_row = _cur_py.fetchone()
					if rc_py_row and rc_py_row[0] and rc_py_row[0] > 0:
						py_rate = round(rc_py_row[1] / rc_py_row[0] * 100, 1)
						cy_rate = kpi_overrides['renewal_conversion']
						yoy_diff = round(cy_rate - py_rate, 1)
						kpi_overrides['renewal_yoy_pct'] = abs(yoy_diff)
						kpi_overrides['renewal_yoy_up'] = yoy_diff >= 0
						kpi_overrides['renewal_yoy_show'] = True
						print(f'[RENEWAL_CONV_YOY] py_rate={py_rate}%, cy_rate={cy_rate}%, diff={yoy_diff}%')

		except Exception as _rc_exc:
			import traceback; traceback.print_exc()
			print(f'[RENEWAL_CONV] calculation failed: {_rc_exc}')

		# \u2500\u2500 KPI card enrichment sub-line queries \u2500\u2500
		try:
			from django.db import connection as _enr_conn
			_enr_qs2 = OlympusLeaseKpisTrendMonthly.objects.exclude(investor__iexact='BLACKSTONE/LIVCOR').exclude(investor__iexact='Livcor')
			if allowed_property_numbers is not None:
				_enr_qs2 = _enr_qs2.filter(property_number__in=(allowed_property_numbers or []))
			elif allowed_property_names is not None:
				_enr_qs2 = _enr_qs2.filter(property_name__in=(allowed_property_names or []))
			if community_list and community_list[0]:
				_enr_qs2 = _enr_qs2.filter(property_name__in=community_list)
			if inv_list and inv_list[0]:
				_enr_qs2 = _enr_qs2.filter(investor__in=inv_list)
			if regional_list and regional_list[0]:
				_enr_qs2 = _enr_qs2.filter(regional_area_manager__in=regional_list)
			_enr_names = list(_enr_qs2.values_list('property_name', flat=True).distinct())
			if _enr_names:
				_enr_ph = ','.join(['%s'] * len(_enr_names))
				_enr_wh = f' AND "property_name" IN ({_enr_ph})'
				_enr_p = list(_enr_names)
			elif allowed_property_names is not None or allowed_property_numbers is not None:
				_enr_wh, _enr_p = ' AND 1=0', []
			else:
				_enr_wh, _enr_p = '', []
			# 1. Delinquency total dollars (latest fiscal period only)
			with _enr_conn.cursor() as _c:
				_c.execute(
					'SELECT SUM("total_delinquent"), COUNT(DISTINCT unit_number) FROM web_ai.delinquency_drill_through'
					' WHERE "Fiscal As Of month Year" = (SELECT MAX("Fiscal As Of month Year") FROM web_ai.delinquency_drill_through)' + _enr_wh,
					_enr_p)
				_dr = _c.fetchone() or (None, None)
			if _dr[0] is not None:
				_amt = float(_dr[0])
				kpi_overrides['delinquency_total_dollars'] = f'${_amt/1_000_000:.1f}M' if _amt >= 1_000_000 else f'${_amt/1_000:.1f}K'
				kpi_overrides['delinquency_unit_count'] = int(_dr[1] or 0)
			# 2. Service requests avg days open
			with _enr_conn.cursor() as _c:
				_c.execute(
					'SELECT AVG(days_open), COUNT(*) FROM web_ai.service_request_drill_through'
					" WHERE status NOT IN ('Complete', 'Canceled') AND days_open > 0" + _enr_wh,
					_enr_p)
				_sr = _c.fetchone() or (None, None)
			if _sr[0] is not None:
				kpi_overrides['service_avg_days'] = round(float(_sr[0]), 1)
			# 3. Trade out metrics
			with _enr_conn.cursor() as _c:
				_c.execute(
					'SELECT AVG("Trade Out $"), COUNT(*), COUNT(*) FILTER (WHERE "Trade Out $" > 0)'
					' FROM web_ai.trade_out_drill_through WHERE "Trade Out $" IS NOT NULL' + _enr_wh,
					_enr_p)
				_tor = _c.fetchone() or (None, None, None)
			if _tor[0] is not None:
				kpi_overrides['avg_trade_out'] = round(float(_tor[0]), 0)
				kpi_overrides['trade_out_count'] = int(_tor[1] or 0)
				kpi_overrides['trade_out_positive'] = int(_tor[2] or 0)
			# 4. Avg turn time units in progress
			with _enr_conn.cursor() as _c:
				if _enr_wh:
					_c.execute('SELECT COUNT(DISTINCT "unit") FROM web_ai.avg_turn_time_drill_through WHERE' + _enr_wh[5:], _enr_p)
				else:
					_c.execute('SELECT COUNT(DISTINCT "unit") FROM web_ai.avg_turn_time_drill_through', [])
				_ttr = _c.fetchone() or (0,)
			kpi_overrides['turn_unit_count'] = int(_ttr[0] or 0)
		except Exception as _enr_exc:
			print(f'[KPI_ENRICH] enrichment queries failed: {_enr_exc}')
			import traceback; traceback.print_exc()

		# Build delinquency trend chart
		# For more accurate data, collect delinquency per period
		delinquency_data = []
		for r in rows:
			del_sum = r.get('delinquency_sum')
			cnt = int(r.get('cnt') or 1)
			if del_sum is not None and cnt > 0:
				# Average delinquency for this period
				# DB stores as decimal (0.122), convert to percentage (12.2%)
				avg_delinquency = (float(del_sum) / cnt) * 100
				delinquency_data.append(round(avg_delinquency, 3))
			else:
				delinquency_data.append(0.0)
		
		chart_delinquency = {
			'labels': labels,
			'data': delinquency_data
		}

		# Build exposure trend chart
		exposure_data = []
		for r in rows:
			exp_sum = r.get('exposure_sum')
			cnt = int(r.get('cnt') or 1)
			if exp_sum is not None and cnt > 0:
				# Average exposure for this period
				# DB stores as decimal (0.132), convert to percentage (13.2%)
				avg_exposure = (float(exp_sum) / cnt) * 100
				exposure_data.append(round(avg_exposure, 3))
			else:
				exposure_data.append(0.0)
		
		chart_exposure = {
			'labels': labels,
			'data': exposure_data
		}

		# Build avg turn time trend chart
		avg_turn_time_data = []
		for r in rows:
			turn_sum = r.get('avg_turn')
			cnt = int(r.get('cnt') or 1)
			if turn_sum is not None and cnt > 0:
				# Average turn time for this period
				avg_turn = float(turn_sum) * cnt / cnt  # weighted average
				avg_turn_time_data.append(round(avg_turn, 1))
			else:
				avg_turn_time_data.append(0.0)
		
		chart_avg_turn_time = {
			'labels': labels,
			'data': avg_turn_time_data
		}

		# Build service requests trend chart
		service_requests_data = []
		for r in rows:
			sr_sum = r.get('service_requests_sum')  # Fixed: was 'service_request_sum'
			if sr_sum is not None:
				service_requests_data.append(int(sr_sum))
			else:
				service_requests_data.append(0)
		
		chart_service_requests = {
			'labels': labels,
			'data': service_requests_data
		}

		# Build renewal conversion trend chart from fact_lease_expiration_renewal
		# Groups by lease_end_date month, trailing 14 months
		chart_renewal_conversion = {'labels': [], 'data': []}
		try:
			from django.db import connection as _conn2
			rc_chart_where = ["r.lease_end_date >= (CURRENT_DATE - INTERVAL '14 months')"]
			rc_chart_params = []
			# Reuse _prop_nums resolved above from dashboard filters
			if _prop_nums:
				placeholders = ','.join(['%s'] * len(_prop_nums))
				rc_chart_where.append(f"SPLIT_PART(r.site_id_property_unit_number, '-', 2)::int IN ({placeholders})")
				rc_chart_params.extend(_prop_nums)
			rc_chart_sql = f"""
				SELECT TO_CHAR(r.lease_end_date, 'Mon-YY') AS lbl,
				       COUNT(*) AS total,
				       COUNT(*) FILTER (WHERE r.decision = 'Renewed') AS renewed
				FROM analytics.fact_lease_expiration_renewal r
				WHERE {' AND '.join(rc_chart_where)}
				GROUP BY DATE_TRUNC('month', r.lease_end_date), TO_CHAR(r.lease_end_date, 'Mon-YY')
				ORDER BY DATE_TRUNC('month', r.lease_end_date)
			"""
			with _conn2.cursor() as _cur2:
				_cur2.execute(rc_chart_sql, rc_chart_params)
				rc_chart_rows = _cur2.fetchall()
			rc_labels = []
			rc_data = []
			for lbl, total, renewed in rc_chart_rows:
				rc_labels.append(lbl)
				rc_data.append(round(renewed / total * 100, 1) if total else 0.0)
			chart_renewal_conversion = {'labels': rc_labels, 'data': rc_data}
		except Exception as _rc_chart_exc:
			print(f'[RENEWAL_CONV_CHART] failed: {_rc_chart_exc}')
		# NOTE: KPI overrides and chart payloads will be applied to the template context
		# after the primary context dict is built further below. We store them in
		# local variables here (chart_renewals, chart_expense, chart_delinquency, chart_exposure,
		# chart_avg_turn_time, chart_service_requests, chart_renewal_conversion, kpi_overrides).

	except Exception as e:
		import traceback
		traceback.print_exc()
		chart_renewals = {'labels': [], 'datasets': []}
		chart_expense = {'labels': [], 'datasets': []}
		chart_delinquency = {'labels': [], 'data': []}
		chart_exposure = {'labels': [], 'data': []}
		chart_avg_turn_time = {'labels': [], 'data': []}
		chart_service_requests = {'labels': [], 'data': []}
		chart_renewal_conversion = {'labels': [], 'data': []}
		kpi_overrides = {}

	# Build Move-Out Reasons chart from monthly moveout reasons table.
	# initialize with default to ensure context serialization can't fail
	chart_moveout = {'labels': [], 'datasets': []}
	try:
		from django.db.models import Sum
		from dashboard.models import OlympusLeaseMoveoutReasonsTrendMonthly
		mo_qs = OlympusLeaseMoveoutReasonsTrendMonthly.objects.all()
		# Respect row-level security when building move-out aggregates.
		if allowed_property_numbers is not None:
			if allowed_property_numbers:
				mo_qs = mo_qs.filter(property_number__in=allowed_property_numbers)
			else:
				mo_qs = mo_qs.none()
		elif allowed_property_names is not None:
			if allowed_property_names:
				mo_qs = mo_qs.filter(property_name__in=allowed_property_names)
			else:
				mo_qs = mo_qs.none()
		# apply same basic filters
		inv = params.get('investor') if hasattr(params, 'get') else params.get('investor', '')
		regional = params.get('regional_manager') if hasattr(params, 'get') else params.get('regional_manager', '')
		community = params.get('community') if hasattr(params, 'get') else params.get('community', '')
		if inv:
			mo_qs = mo_qs.filter(investor=inv)
		if regional:
			mo_qs = mo_qs.filter(regional_area_manager=regional)
		if community:
			mo_qs = mo_qs.filter(property_name=community)

		# period / bucket decision
		# Prefer service-provided selection; fall back to explicit month/quarter/year
		sel_period = svc_ctx.get('selected_period')
		if not sel_period:
			sel_period = svc_ctx.get('period_month') or svc_ctx.get('period_quarter') or svc_ctx.get('period_year')
		sel_mode = svc_ctx.get('period_mode') or (params.get('period_mode') if hasattr(params, 'get') else None)
		
		# Support multi-month for move-out reasons chart
		selected_months_mo = []
		if sel_mode == 'month':
			if hasattr(params, 'getlist'):
				selected_months_mo = params.getlist('period_month')
			if not selected_months_mo and sel_period:
				selected_months_mo = [sel_period]
		
		# Support multi-quarter for move-out reasons chart
		selected_quarters_mo = []
		if sel_mode == 'quarter':
			# Use request.GET directly to ensure we get all query parameters
			if hasattr(request.GET, 'getlist'):
				selected_quarters_mo = request.GET.getlist('period_quarter')
			elif hasattr(params, 'getlist'):
				selected_quarters_mo = params.getlist('period_quarter')
			if not selected_quarters_mo and sel_period:
				selected_quarters_mo = [sel_period]
		
		# Support multi-year for move-out reasons chart
		selected_years_mo = []
		if sel_mode == 'year':
			# Use request.GET directly to ensure we get all query parameters
			if hasattr(request.GET, 'getlist'):
				selected_years_mo = request.GET.getlist('period_year')
			elif hasattr(params, 'getlist'):
				selected_years_mo = params.getlist('period_year')
			if not selected_years_mo and sel_period:
				selected_years_mo = [sel_period]
		
		year, months = parse_period(sel_period) if sel_period else (None, None)
		import calendar as _calendar
		# Show yearly grouping only when period_year is 'all' or multiple years are selected
		# For a single specific year, show monthly breakdown
		show_by_year = (sel_mode == 'year' and (not selected_years_mo or len(selected_years_mo) > 1 or (selected_years_mo and selected_years_mo[0] == 'all')))

		# narrow when specific year/month selected
		if not show_by_year:
			if sel_mode == 'month' and selected_months_mo:
				# Multi-month support for move-out chart
				from django.db.models import Q
				q_filter = Q()
				for pm in selected_months_mo:
					mm = re.match(r'([A-Za-z]{3})[- ](\d{4})', pm)
					if mm:
						month_name, yr = mm.groups()
						try:
							month_num = list(_calendar.month_abbr).index(month_name)
							q_filter |= Q(enddateofmonth__month=month_num, enddateofmonth__year=int(yr))
						except Exception:
							pass
				if q_filter:
					mo_qs = mo_qs.filter(q_filter)
			elif sel_mode == 'quarter' and selected_quarters_mo:
				# Multi-quarter support for move-out chart
				from django.db.models import Q
				q_filter = Q()
				for pq in selected_quarters_mo:
					parts = re.split('[-_]', pq)
					qpart = parts[0].upper()
					yr = parts[-1]
					qnum = int(re.sub('[^0-9]', '', qpart))
					start_month = (qnum - 1) * 3 + 1
					months_in_quarter = [start_month, start_month + 1, start_month + 2]
					for month_num in months_in_quarter:
						q_filter |= Q(enddateofmonth__month=month_num, enddateofmonth__year=int(yr))
				if q_filter:
					mo_qs = mo_qs.filter(q_filter)
			elif sel_mode == 'year' and selected_years_mo and len(selected_years_mo) == 1:
				# Single year selected: filter to that year and show monthly breakdown
				yr = selected_years_mo[0]
				if yr and yr != 'all':
					try:
						mo_qs = mo_qs.filter(enddateofmonth__year=int(yr))
					except Exception:
						pass
			elif year and months:
				month_nums = []
				for m in months:
					try:
						month_nums.append(list(_calendar.month_abbr).index(m))
					except Exception:
						pass
				if month_nums:
					mo_qs = mo_qs.filter(enddateofmonth__month__in=month_nums, enddateofmonth__year=int(year))
				else:
					mo_qs = mo_qs.filter(enddateofmonth__year=int(year))
			elif year and year != 'all':
				try:
					mo_qs = mo_qs.filter(enddateofmonth__year=int(year))
				except Exception:
					pass
		else:
			# show_by_year is True: filter by multiple years or 'all'
			if sel_mode == 'year' and selected_years_mo:
				# Multi-year support for move-out chart
				from django.db.models import Q
				q_filter = Q()
				for yr in selected_years_mo:
					if yr and yr != 'all':
						try:
							q_filter |= Q(enddateofmonth__year=int(yr))
						except Exception:
							pass
				if q_filter:
					mo_qs = mo_qs.filter(q_filter)

		# Pick top N categories overall to keep chart readable
		top_n = 6
		top_cats_qs = mo_qs.values('moveout_category').annotate(total=Sum('move_out_count')).order_by('-total')[:top_n]
		top_cats = [r.get('moveout_category') for r in list(top_cats_qs) if r.get('moveout_category')]

		# grouped single query: bucket + category -> sum
		if show_by_year:
			grouped = (mo_qs
					 .annotate(year=ExtractYear('enddateofmonth'))
					 .values('year', 'moveout_category')
					 .annotate(sum_count=Sum('move_out_count'))
					 .order_by('year'))
		else:
			grouped = (mo_qs
					 .annotate(year=ExtractYear('enddateofmonth'), month=ExtractMonth('enddateofmonth'))
					 .values('year', 'month', 'moveout_category')
					 .annotate(sum_count=Sum('move_out_count'))
					 .order_by('year', 'month'))

		rows = list(grouped)

		# build labels (last 6 buckets by default, or all if multiple periods selected) and initialize series map
		labels = []
		if show_by_year:
			years = sorted({int(r.get('year')) for r in rows if r.get('year') is not None})
			# When multiple years selected, show all; otherwise show last 6
			if selected_years_mo and len(selected_years_mo) > 1:
				labels = [str(y) for y in years]
			else:
				labels = [str(y) for y in years][-6:]
		else:
			from datetime import datetime as _dt
			month_keys = []
			for r in rows:
				y = int(r.get('year') or 0)
				m = int(r.get('month') or 0)
				if y and m:
					month_keys.append((y, m))
			month_keys = sorted(set(month_keys))
			# When multiple quarters/months selected, show all; otherwise show last 6
			if (selected_quarters_mo and len(selected_quarters_mo) > 1) or (selected_months_mo and len(selected_months_mo) > 1):
				labels = [ _dt(y, m, 1).strftime('%b-%y') for (y,m) in month_keys]
			else:
				labels = [ _dt(y, m, 1).strftime('%b-%y') for (y,m) in month_keys][-6:]

		# initialize series for top categories (if none found, use any categories present)
		if not top_cats:
			top_cats = sorted({r.get('moveout_category') for r in rows if r.get('moveout_category')})[:top_n]

		series_map = {cat: [0]*len(labels) for cat in top_cats}

		# fill series_map with sums from rows
		for r in rows:
			cat = r.get('moveout_category')
			if not cat or cat not in series_map:
				continue
			if show_by_year:
				key = str(int(r.get('year') or 0))
				if key in labels:
					idx = labels.index(key)
					series_map[cat][idx] = int(r.get('sum_count') or 0)
			else:
				y = int(r.get('year') or 0)
				m = int(r.get('month') or 0)
				try:
					key = _dt(y, m, 1).strftime('%b-%y')
				except Exception:
					continue
				if key in labels:
					idx = labels.index(key)
					series_map[cat][idx] = int(r.get('sum_count') or 0)

		# prepare Chart.js datasets
		palette = ['#1E40AF', '#059669', '#5B21B6', '#EA580C', '#7C2D12', '#0E555A']
		datasets = []
		for i, cat in enumerate(top_cats):
			datasets.append({'label': cat, 'data': series_map.get(cat, []), 'backgroundColor': palette[i % len(palette)]})

		chart_moveout = {'labels': labels, 'datasets': datasets}
	except Exception:
		# keep default empty chart_moveout if anything fails
		pass


	# Convert selected_month to JSON-safe format for template JS consumption
	# Use request.GET.getlist to ensure we get ALL selected months from URL
	selected_months_from_url = request.GET.getlist('period_month')
	if selected_months_from_url:
		selected_months_json = json.dumps(selected_months_from_url)
	else:
		selected_months_raw = svc_ctx.get('period_month')
		if isinstance(selected_months_raw, list):
			selected_months_json = json.dumps(selected_months_raw)
		elif selected_months_raw:
			selected_months_json = json.dumps([selected_months_raw])
		else:
			selected_months_json = json.dumps([])

	# Build renewal tracking URL with dashboard's selected period
	_rt_url = reverse('renewal_tracking_drillthrough')
	try:
		from dateutil.relativedelta import relativedelta as _rtrd
		_rt_period = svc_ctx.get('period_month') or svc_ctx.get('selected_period')
		if _rt_period and sel_mode == 'month':
			# Parse "Mar-2026" or "Mar 2026" format
			import calendar as _rt_cal
			_rt_match = re.match(r'([A-Za-z]{3})[- ](\d{4})', _rt_period)
			if _rt_match:
				_rt_mon_abbr, _rt_yr = _rt_match.groups()
				_rt_mon_num = list(_rt_cal.month_abbr).index(_rt_mon_abbr)
				_rt_start = date(int(_rt_yr), _rt_mon_num, 1)
				_rt_end = _rt_start + _rtrd(months=1) - timedelta(days=1)
				_rt_url += f'?expiry_start={_rt_start.isoformat()}&expiry_end={_rt_end.isoformat()}'
		elif not _rt_period:
			# Default: current month
			_rt_start = date.today().replace(day=1)
			_rt_end = _rt_start + _rtrd(months=1) - timedelta(days=1)
			_rt_url += f'?expiry_start={_rt_start.isoformat()}&expiry_end={_rt_end.isoformat()}'
	except Exception:
		pass

	context = {
		'user': user,
		'properties': svc_ctx.get('properties_page'),
		'kpi': svc_ctx.get('kpi'),
		'finance_kpi': finance_kpi_display,
		'sso_claims': sso_claims,
		'sso_profile': sso_profile,
		'sso_groups': sso_groups,
		'sso_group_names': request.sso_group_names,
		'period_options': svc_ctx.get('periods'),
	# Ensure templates see a concrete selected_period so client UI (filter pane)
	# can initialize correctly. Prefer svc_ctx.selected_period, otherwise
	# fall back to the explicit period_month/period_quarter/period_year values
	# that the PageService may set when defaulting to the latest month.
	'selected_period': (svc_ctx.get('selected_period') or svc_ctx.get('period_month') or svc_ctx.get('period_quarter') or svc_ctx.get('period_year')),
		'period_display_label': svc_ctx.get('period_display_label'),  # Comprehensive label for multi-period display
		'selected_year': svc_ctx.get('period_year'),
		'selected_years': svc_ctx.get('period_years', []),  # List of selected years
		'selected_quarter': svc_ctx.get('period_quarter'),
		'selected_quarters': svc_ctx.get('period_quarters', []),  # List of selected quarters
		'selected_month': svc_ctx.get('period_month'),
		'selected_month_json': selected_months_json,
		'selected_period_mode': svc_ctx.get('period_mode'),
		'renewal_tracking_url': _rt_url,
		# Use filtered properties so the table reflects applied filters (period/investor/etc.)
		'all_properties': svc_ctx.get('properties_list'),
		# Conditionally exclude BLACKSTONE/LIVCOR from the investors dropdown for
		# periods after June 2025 unless the user explicitly selected that investor.
		'unfiltered_investors': svc_unfiltered_ctx.get('investors'),
		'investors': None,
		'regional_managers': svc_unfiltered_ctx.get('managers'),
		# Deduplicate communities list by property_name (when multi-period, same property appears multiple times)
		'communities': list({(p.get('property_name') or p.get('name') or p.get('community') or str(p)): p for p in (svc_ctx.get('properties_list') or [])}.values()),
		'inv_to_regional': svc_unfiltered_ctx.get('investor_managers'),
		'inv_reg_to_communities': inv_reg_to_communities,
		'inv_to_regional_json': json.dumps(svc_unfiltered_ctx.get('investor_managers', {})),
		'inv_reg_to_communities_json': json.dumps(inv_reg_to_communities),
		'chart_rent_json': json.dumps(svc_ctx.get('chart_rent', {})),
		'chart_occrev_json': json.dumps(svc_ctx.get('chart_occrev', {})),
		'chart_correlation_json': json.dumps(svc_ctx.get('chart_correlation', {})),
		'chart_renewals_json': json.dumps(chart_renewals),
		'chart_expense_json': json.dumps(chart_expense),
		'chart_moveout_json': json.dumps(chart_moveout),
		'delinquency_chart_data': chart_delinquency,
		'exposure_chart_data': chart_exposure,
		'avg_turn_time_chart_data': chart_avg_turn_time,
		'service_requests_chart_data': chart_service_requests,
		'renewal_conversion_chart_data': chart_renewal_conversion,
	}

	# Build drill-through URL that preserves compatible filters from the main dashboard.
	drill_filter_keys = {field['key'] for field in TOTAL_UNIT_FILTER_FIELDS}
	drill_pairs = []
	if hasattr(request.GET, 'lists'):
		for key, values in request.GET.lists():
			if key in drill_filter_keys:
				for val in values:
					if val:
						drill_pairs.append((key, val))
	return_target = request.get_full_path()
	if return_target:
		drill_pairs.append(('return_url', return_target))
	base_drill_url = reverse('total_units_drillthrough')
	if drill_pairs:
		context['total_unit_drill_url'] = f"{base_drill_url}?{urlencode(drill_pairs, doseq=True)}"
	else:
		context['total_unit_drill_url'] = base_drill_url

	# Build occupancy drill-through URL with same filter/period context
	occupancy_drill_url = reverse('occupancy_drillthrough')
	if drill_pairs:
		context['occupancy_drill_url'] = f"{occupancy_drill_url}?{urlencode(drill_pairs, doseq=True)}"
	else:
		context['occupancy_drill_url'] = occupancy_drill_url

	# Apply KPI overrides computed by the consolidated monthly aggregation (if any)
	try:
		kpi = context.get('kpi') or {}
		for k, v in (kpi_overrides or {}).items():
			kpi[k] = v
		context['kpi'] = kpi
		# Compute vacant_units for occupancy card sub-line
		kpi['vacant_units'] = int(kpi.get('total_units') or 0) - int(kpi.get('occupied_units') or 0)
	except Exception:
		pass

	chart_props = dict(svc_ctx.get('chart_properties', {}) or {})

	context['chart_properties_json'] = json.dumps(chart_props)

	# Build property_list (name-only list) for shared property modal partial
	_ap = context.get('all_properties') or []
	context['property_list'] = sorted(set(
		(p.get('property_name') or p) for p in _ap if (p.get('property_name') if isinstance(p, dict) else p)
	))
	context['total_properties_count'] = len(context['property_list'])

	# Support multi-select: pass arrays instead of single values
	context['selected_investor'] = request.GET.getlist('investor') or [request.GET.get('investor', '')]
	context['selected_regional_manager'] = request.GET.getlist('regional_manager') or [request.GET.get('regional_manager', '')]
	context['selected_community'] = request.GET.getlist('community') or [request.GET.get('community', '')]
	context['selected_month'] = request.GET.getlist('period_month') or [request.GET.get('period_month', '')]
	# Filter out empty strings
	context['selected_investor'] = [i for i in context['selected_investor'] if i]
	context['selected_regional_manager'] = [rm for rm in context['selected_regional_manager'] if rm]
	context['selected_community'] = [c for c in context['selected_community'] if c]
	context['selected_month'] = [m for m in context['selected_month'] if m]

	# Provide plural aliases expected by filter panel templates for chip rendering
	context['selected_investors'] = list(context['selected_investor'])
	context['selected_regional_managers'] = list(context['selected_regional_manager'])
	context['selected_communities'] = list(context['selected_community'])

	# Build conditional investors list: start from unfiltered set provided by PageService
	try:
		_unfiltered_investors = context.pop('unfiltered_investors', svc_unfiltered_ctx.get('investors') or [])
		# Determine whether selected period is after June 2025 using same logic as earlier
		def _period_after_jun_2025_local(mode, year, months_list, quarter):
			import re, calendar
			try:
				if mode == 'month' and months_list:
					mval = months_list if isinstance(months_list, str) else (months_list[0] if months_list else '')
					mm = re.match(r'([A-Za-z]{3})[- ](\d{4})', mval)
					if mm:
						mon_abbr, yr = mm.groups()
						mon_num = list(calendar.month_abbr).index(mon_abbr)
						yr = int(yr)
						return (yr > 2025) or (yr == 2025 and mon_num > 6)
				if mode == 'quarter' and quarter:
					mm = re.search(r'Q(\d)', quarter, re.I)
					yy = re.search(r'(\d{4})', quarter)
					if mm and yy:
						qnum = int(mm.group(1))
						yr = int(yy.group(1))
						return (yr > 2025) or (yr == 2025 and qnum >= 3)
				if mode == 'year' and year and str(year).isdigit():
					return int(year) > 2025
			except Exception:
				return False
			return False

		sel_mode = svc_ctx.get('period_mode') or (params.get('period_mode') if hasattr(params, 'get') else None)
		sel_period = svc_ctx.get('selected_period') or svc_ctx.get('period_month') or svc_ctx.get('period_quarter') or svc_ctx.get('period_year')
		year, months = parse_period(sel_period) if sel_period else (None, None)
		exclude_blackstone = _period_after_jun_2025_local(sel_mode, year, sel_period, svc_ctx.get('period_quarter'))
		selected_inv_list = context.get('selected_investor', [])  # now an array
		# Business rule: when period is after Jun-2025, hide BLACKSTONE/LIVCOR unless
		# the user explicitly selected BLACKSTONE/LIVCOR. If the user selected other
		# investors but not BLACKSTONE, do not surface BLACKSTONE in the dropdown.
		if exclude_blackstone:
			# normalize selected list for comparison
			sel_up = [s.upper() for s in selected_inv_list]
			livcor_selected = any(x in sel_up for x in ['BLACKSTONE/LIVCOR', 'LIVCOR'])
			if livcor_selected:
				# user explicitly selected Livcor/BLACKSTONE — preserve it and any missing selections
				missing_invs = [inv for inv in selected_inv_list if inv and inv not in _unfiltered_investors]
				if missing_invs:
					context['investors'] = _unfiltered_investors + missing_invs
				else:
					context['investors'] = _unfiltered_investors
			else:
				# period is after Jun-2025 and user did NOT explicitly choose Livcor — hide it
				context['investors'] = [i for i in _unfiltered_investors if i.upper() not in ['BLACKSTONE/LIVCOR', 'LIVCOR']]
		else:
			# Not excluded by period — preserve the full list; ensure selected investors are present if explicitly chosen
			missing_invs = [inv for inv in selected_inv_list if inv and inv not in _unfiltered_investors]
			if missing_invs:
				# keep selected investors visible even if not in unfiltered (edge-case)
				context['investors'] = _unfiltered_investors + missing_invs
			else:
				context['investors'] = _unfiltered_investors
	except Exception:
		# On failure default to unmodified list
		context['investors'] = svc_unfiltered_ctx.get('investors')

	# Attach SSO-derived access flags so templates and AJAX fragments honor group visibility.
	context = _apply_sso_context(context, request)
	is_xhr = request.META.get('HTTP_X_REQUESTED_WITH') == 'XMLHttpRequest' or request.headers.get('x-requested-with') == 'XMLHttpRequest'
	if is_xhr:
		# Check if requesting JSON format (for modal chart updates)
		if request.GET.get('format') == 'json':
			return JsonResponse({
				'chart_occrev_json': context.get('chart_occrev_json'),
				'chart_properties_json': context.get('chart_properties_json'),
				'chart_correlation_json': context.get('chart_correlation_json'),
				'chart_rent_json': context.get('chart_rent_json'),
				'delinquency_data': context.get('delinquency_chart_data'),
				'exposure_data': context.get('exposure_chart_data'),
				'avg_turn_time_data': context.get('avg_turn_time_chart_data'),
				'service_requests_data': context.get('service_requests_chart_data'),
				'renewal_conversion_data': context.get('renewal_conversion_chart_data'),
				'selected_period': svc_ctx.get('selected_period')
			})
		# Default AJAX response for KPI/table updates
		kpi_html = render_to_string('dashboard/partials/_kpi_cards.html', context=context, request=request)
		table_html = render_to_string('dashboard/partials/_property_table.html', context=context, request=request)
		return JsonResponse({'kpi_html': kpi_html, 'table_html': table_html, 'selected_period': svc_ctx.get('selected_period')})

	return render(request, 'dashboard/dashboard.html', context)


@login_required
def property_snapshots_api(request):
	"""AJAX endpoint: returns per-property KPI data on demand (lazy-loaded)."""
	allowed_property_numbers, allowed_property_names = _get_user_property_access(request)
	snap = {}

	# Extract UI filters once (shared across all query sections)
	inv_list = [v for v in request.GET.getlist('investor') if v]
	mgr_list = [v for v in request.GET.getlist('regional_manager') if v]
	comm_list = [v for v in request.GET.getlist('community') if v]

	# ── Operational KPIs from OlympusLeaseKpisTrendMonthly ──
	try:
		kpi_qs = OlympusLeaseKpisTrendMonthly.objects.exclude(investor__icontains='livcor')
		if allowed_property_numbers is not None:
			kpi_qs = kpi_qs.filter(property_number__in=allowed_property_numbers) if allowed_property_numbers else kpi_qs.none()
		elif allowed_property_names is not None:
			kpi_qs = kpi_qs.filter(property_name__in=allowed_property_names) if allowed_property_names else kpi_qs.none()
		if inv_list:
			kpi_qs = kpi_qs.filter(investor__in=inv_list)
		if mgr_list:
			kpi_qs = kpi_qs.filter(regional_area_manager__in=mgr_list)
		if comm_list:
			kpi_qs = kpi_qs.filter(property_name__in=comm_list)
		latest = kpi_qs.aggregate(latest=Max('enddateofmonth'))['latest']
		if latest:
			rows = list(kpi_qs.filter(enddateofmonth=latest).values(
				'property_name', 'exposure', 'delinquency',
				'renewel_conversion', 'expirations', 'renewed',
				'service_request', 'average_turn_time',
			))
			exp, deli, rc, sr, att = [], [], [], [], []
			for r in rows:
				name = r['property_name']
				if not name:
					continue
				if r['exposure'] is not None:
					exp.append({'name': name, 'value': round(float(r['exposure']) * 100, 2)})
				if r['delinquency'] is not None and 0 <= r['delinquency'] <= 1:
					deli.append({'name': name, 'value': round(float(r['delinquency']) * 100, 2)})
				if r['renewel_conversion'] is not None:
					_rc_row = {'name': name, 'value': round(float(r['renewel_conversion']) * 100, 2)}
					if r['expirations'] is not None:
						_rc_row['expirations'] = int(r['expirations'])
					if r['renewed'] is not None:
						_rc_row['renewed'] = int(r['renewed'])
					rc.append(_rc_row)
				if r['service_request'] is not None:
					sr.append({'name': name, 'value': int(r['service_request'])})
				if r['average_turn_time'] is not None:
					att.append({'name': name, 'value': int(r['average_turn_time'])})
			snap['exposure'] = {'label': 'Exposure (8 wks)', 'unit': '%', 'rows': exp}
			snap['delinquency'] = {'label': 'Delinquency', 'unit': '%', 'rows': deli}
			snap['renewal_conversion'] = {'label': 'Renewal Conversion', 'unit': '%', 'rows': rc}
			snap['service_requests'] = {'label': 'Service Requests', 'unit': '', 'rows': sr}
			snap['avg_turn_time'] = {'label': 'Avg Turn Time', 'unit': ' days', 'rows': att}
	except Exception:
		pass

	# ── Override avg_turn_time with AVG(turn_time_measure_second) from drill-through ──
	try:
		_att_where = ['turn_time_measure_second IS NOT NULL']
		_att_params = []
		if allowed_property_names is not None:
			if allowed_property_names:
				_att_where.append('property_name IN (' + ','.join(['%s'] * len(allowed_property_names)) + ')')
				_att_params.extend(allowed_property_names)
			else:
				_att_where.append('1=0')
		_att_where.append("LOWER(COALESCE(investor, '')) NOT LIKE %s")
		_att_params.append('%livcor%')
		if inv_list:
			_att_where.append('investor IN (' + ','.join(['%s'] * len(inv_list)) + ')')
			_att_params.extend(inv_list)
		if comm_list:
			_att_where.append('property_name IN (' + ','.join(['%s'] * len(comm_list)) + ')')
			_att_params.extend(comm_list)
		_att_w = ' WHERE ' + ' AND '.join(_att_where)
		with connection.cursor() as _cur:
			_cur.execute(
				'SELECT property_name, AVG(turn_time_measure_second) '
				'FROM web_ai.avg_turn_time_drill_through'
				+ _att_w +
				' GROUP BY property_name ORDER BY property_name',
				_att_params,
			)
			_att_rows = []
			for _pn, _avg in _cur.fetchall():
				_pn = (_pn or '').strip()
				if _pn and _avg is not None:
					_att_rows.append({'name': _pn, 'value': round(float(_avg), 1)})
		if _att_rows:
			snap['avg_turn_time'] = {'label': 'Avg Turn Time', 'unit': ' days', 'rows': _att_rows}
	except Exception as _att_exc:
		print(f'[SNAPSHOT] avg_turn_time drill-through fallback failed: {_att_exc}')

	# ── Override service_requests with avg days_open from drill-through ──
	try:
		with connection.cursor() as cur:
			_sr_where = ["status NOT IN ('Complete', 'Canceled')", 'days_open > 0']
			_sr_params = []
			if allowed_property_names is not None:
				if allowed_property_names:
					_sr_where.append('property_name IN (' + ','.join(['%s'] * len(allowed_property_names)) + ')')
					_sr_params.extend(allowed_property_names)
				else:
					_sr_where.append('1=0')
			if comm_list:
				_sr_where.append('property_name IN (' + ','.join(['%s'] * len(comm_list)) + ')')
				_sr_params.extend(comm_list)
			_sr_w = ' WHERE ' + ' AND '.join(_sr_where)
			cur.execute(
				f'SELECT property_name, AVG(days_open), COUNT(*) '
				f'FROM web_ai.service_request_drill_through'
				f'{_sr_w} GROUP BY property_name '
				f'ORDER BY property_name',
				_sr_params
			)
			_sr_rows = []
			for _pn, _avg, _cnt in cur.fetchall():
				_pn = (_pn or '').strip()
				if _pn and _avg is not None:
					_sr_rows.append({'name': _pn, 'value': round(float(_avg), 2), 'count': int(_cnt or 0)})
			if _sr_rows:
				snap['service_requests'] = {'label': 'Service Requests', 'unit': ' days', 'rows': _sr_rows}
	except Exception:
		pass

	# ── Override delinquency with SUM(total_delinquent) from drill-through ──
	try:
		_del_where = ["LOWER(COALESCE(investor,'')) NOT LIKE '%%livcor%%'", 'total_delinquent::numeric > 0']
		_del_params = []
		if allowed_property_names is not None:
			if allowed_property_names:
				_del_where.append('property_name IN (' + ','.join(['%%s'] * len(allowed_property_names)) + ')')
				_del_params.extend(allowed_property_names)
			else:
				_del_where.append('1=0')
		elif allowed_property_numbers is not None:
			if allowed_property_numbers:
				_del_where.append('property_name IN (' + ','.join(['%%s'] * len(allowed_property_numbers)) + ')')
				_del_params.extend(str(n) for n in allowed_property_numbers)
			else:
				_del_where.append('1=0')
		if comm_list:
			_del_where.append('property_name IN (' + ','.join(['%%s'] * len(comm_list)) + ')')
			_del_params.extend(comm_list)
		_del_w = ' WHERE ' + ' AND '.join(_del_where)
		with connection.cursor() as _cur:
			_cur.execute(
				f'SELECT property_name, SUM(total_delinquent::numeric), COUNT(DISTINCT unit_number)'
				f' FROM web_ai.delinquency_drill_through{_del_w}'
				f' AND "Fiscal As Of month Year" = (SELECT MAX("Fiscal As Of month Year") FROM web_ai.delinquency_drill_through)'
				f' GROUP BY property_name ORDER BY property_name',
				_del_params
			)
			_del_rows = []
			for _pn, _total, _units in _cur.fetchall():
				_pn = (_pn or '').strip()
				if _pn and _total is not None and float(_total) > 0:
					_del_rows.append({'name': _pn, 'value': round(float(_total), 2), 'count': int(_units or 0)})
			if _del_rows:
				snap['delinquency'] = {'label': 'Delinquency', 'unit': '', 'rows': _del_rows}
	except Exception as _del_exc:
		print(f'Delinquency drill-through override failed: {_del_exc}')

	# ── Exposure from total_unit_occupancy_drill_through ──
	try:
		drill_cols = _get_total_unit_drill_columns()

		prop_col_exp = (
			_find_exact_column(drill_cols, 'property_name')
			or _find_column_by_keywords(drill_cols, ['property', 'name'])
			or _find_column_by_keywords(drill_cols, ['community'])
		)
		unit_type_col = next((c for c in [
			_find_exact_column(drill_cols, 'type'),
			_find_exact_column(drill_cols, 'Unit Type'),
			_find_exact_column(drill_cols, 'Vacant Status'),
			_find_column_by_keywords(drill_cols, ['vacant', 'status']),
			_find_column_by_keywords(drill_cols, ['unit', 'type']),
			_find_column_by_keywords(drill_cols, TOTAL_UNIT_METRIC_HINTS['unit_type']),
		] if c), None)
		move_out_col = next((c for c in [
			_find_exact_column(drill_cols, 'move_out_date'),
			_find_exact_column(drill_cols, 'move_out'),
			_find_column_by_keywords(drill_cols, ['move', 'out', 'date']),
			_find_column_by_keywords(drill_cols, ['move', 'out']),
		] if c), None)

		inv_col_exp = _find_column_by_keywords(drill_cols, ['investor'])
		if prop_col_exp and unit_type_col and move_out_col:
			pident_exp = _quote_ident(prop_col_exp)
			tident = _quote_ident(unit_type_col)
			mident = _quote_ident(move_out_col)
			cutoff = (date.today() + timedelta(days=56)).strftime('%Y-%m-%d')
			rls_clauses_exp = []
			rls_params_exp = []
			# None = full access (corporate/regional/developer); [] = no access.
			# Prefer property_name filtering — this view has property_name but may not have property_number.
			if allowed_property_names is not None:
				if allowed_property_names:
					ph = ','.join(['%s'] * len(allowed_property_names))
					rls_clauses_exp.append(f"TRIM({pident_exp}::text) IN ({ph})")
					rls_params_exp.extend(allowed_property_names)
				else:
					rls_clauses_exp.append('1=0')  # empty list = no access
			elif allowed_property_numbers is not None:
				if allowed_property_numbers:
					# Fallback: try property_number column, then community ILIKE
					pnum_col = _find_column_by_keywords(drill_cols, ['property', 'number'])
					if pnum_col:
						ph = ','.join(['%s'] * len(allowed_property_numbers))
						rls_clauses_exp.append(f"TRIM({_quote_ident(pnum_col)}::text) IN ({ph})")
						rls_params_exp.extend(str(n) for n in allowed_property_numbers)
					else:
						comm_col_rls = _find_column_by_keywords(drill_cols, ['community'])
						if comm_col_rls:
							clause_parts = [f"TRIM({_quote_ident(comm_col_rls)}::text) ILIKE %s" for _ in allowed_property_numbers]
							rls_clauses_exp.append('(' + ' OR '.join(clause_parts) + ')')
							rls_params_exp.extend(f'{n}-%' for n in allowed_property_numbers)
						else:
							rls_clauses_exp.append('1=0')
				else:
					rls_clauses_exp.append('1=0')  # empty list = no access
			# else: both None — full access, no property filter
				# Both lists empty → user has no assigned properties → deny all
				rls_clauses_exp.append('1=0')
			if inv_col_exp:
				rls_clauses_exp.append(f"LOWER(TRIM({_quote_ident(inv_col_exp)}::text)) NOT LIKE %s")
				rls_params_exp.append('%livcor%')
			if inv_list and inv_col_exp:
				ph = ','.join(['%s'] * len(inv_list))
				rls_clauses_exp.append(f"{_quote_ident(inv_col_exp)} IN ({ph})")
				rls_params_exp.extend(inv_list)
			if comm_list:
				ph = ','.join(['%s'] * len(comm_list))
				rls_clauses_exp.append(f"TRIM({pident_exp}::text) IN ({ph})")
				rls_params_exp.extend(comm_list)
			where_exp = (' WHERE ' + ' AND '.join(rls_clauses_exp)) if rls_clauses_exp else ''
			exp_sql = f"""
				SELECT
					{pident_exp} AS property_name,
					COUNT(*) AS total_units,
					COUNT(*) FILTER (
						WHERE {tident} IN (%s, %s)
						  AND {mident}::date <= %s
					) AS vacant_not_leased,
					COUNT(*) FILTER (
						WHERE {tident} = %s
						  AND {mident}::date <= %s
					) AS ntv_not_leased
				FROM {TOTAL_UNIT_DRILL_VIEW}
				{where_exp}
				GROUP BY {pident_exp}
				ORDER BY {pident_exp}
			"""
			exp_params = [
				VACANT_NOT_LEASED_STATUSES[0], VACANT_NOT_LEASED_STATUSES[1], cutoff,
				NTV_NOT_LEASED_STATUS, cutoff,
			] + rls_params_exp
			with connection.cursor() as cur:
				cur.execute(exp_sql, exp_params)
				exp_rows = []
				for name, total, vacant, ntv in cur.fetchall():
					if not name or not total:
						continue
					exp_pct = round((((vacant or 0) + (ntv or 0)) / total) * 100, 2)
					exp_rows.append({
						'name': name, 'value': exp_pct,
						'vacant': int(vacant or 0), 'ntv': int(ntv or 0), 'total': int(total),
					})
			snap['exposure'] = {'label': 'Exposure (8 wks)', 'unit': '%', 'rows': exp_rows}
	except Exception as _exp_exc:
		import traceback
		print(f'[SNAPSHOT] Exposure query failed: {_exp_exc}')
		traceback.print_exc()

	# ── Occupancy from OlympusLeaseTrendAnalysis (lightweight) ──
	try:
		occ_qs = OlympusLeaseTrendAnalysis.objects.exclude(investor__icontains='livcor')
		if allowed_property_numbers is not None:
			occ_qs = occ_qs.filter(property_number__in=allowed_property_numbers) if allowed_property_numbers else occ_qs.none()
		elif allowed_property_names is not None:
			occ_qs = occ_qs.filter(property_name__in=allowed_property_names) if allowed_property_names else occ_qs.none()
		if inv_list:
			occ_qs = occ_qs.filter(investor__in=inv_list)
		if mgr_list:
			occ_qs = occ_qs.filter(regional_area_manager__in=mgr_list)
		if comm_list:
			occ_qs = occ_qs.filter(property_name__in=comm_list)
		occ_latest = occ_qs.aggregate(latest=Max('snapshotdate'))['latest']
		if occ_latest:
			occ_rows_raw = list(occ_qs.filter(snapshotdate=occ_latest).values(
				'property_name', 'total_units', 'occupied_units',
			))
			occ_rows = []
			for r in occ_rows_raw:
				name = r['property_name']
				total = r['total_units'] or 0
				occupied = r['occupied_units'] or 0
				if name and total > 0:
					occ_rows.append({
						'name': name,
						'value': round(occupied / total * 100, 2),
						'occupied': int(occupied),
						'total': int(total),
						'vacant': int(total - occupied),
					})
			snap['occupancy'] = {'label': 'Occupancy', 'unit': '%', 'rows': occ_rows}
	except Exception:
		pass

	# ── Financial KPIs from FinanceKpiScorecard ──
	try:
		fin_qs = FinanceKpiScorecard.objects.exclude(investor__icontains='livcor')
		if allowed_property_numbers is not None:
			fin_qs = fin_qs.filter(property_id__in=allowed_property_numbers) if allowed_property_numbers else fin_qs.none()
		elif allowed_property_names is not None:
			fin_qs = fin_qs.filter(community__in=allowed_property_names) if allowed_property_names else fin_qs.none()
		if inv_list:
			fin_qs = fin_qs.filter(investor__in=inv_list)
		if mgr_list:
			fin_qs = fin_qs.filter(regional_area_manager__in=mgr_list)
		if comm_list:
			fin_qs = fin_qs.filter(community__in=comm_list)
		fin_latest = fin_qs.aggregate(latest=Max('month_end_date'))['latest']
		if fin_latest:
			# Query fields without the problematic noi_as_%_of_revenue column
			# (the % in that db_column name breaks psycopg3 parameter parsing)
			fin_rows = list(fin_qs.filter(month_end_date=fin_latest).values(
				'community', 'executed_rent_yoy', 'in_place_rent_per_sqft',
				'yoy_operating_revenue', 'yoy_operating_expense',
			))
			# Community names have number prefixes (e.g. "119-Olympus Waterford");
			# strip to match property_name used by other snapshot metrics.
			import re as _fin_re
			def _strip_comm_prefix(c):
				return _fin_re.sub(r'^\d+-', '', c).strip() if c else c

			er, ipr, yor, ye = [], [], [], []
			_seen_er, _seen_ipr, _seen_yor, _seen_ye = set(), set(), set(), set()
			for fr in fin_rows:
				fname = _strip_comm_prefix(fr['community'])
				if not fname:
					continue
				if fr['executed_rent_yoy'] is not None and fname not in _seen_er:
					_seen_er.add(fname)
					er.append({'name': fname, 'value': round(float(fr['executed_rent_yoy']), 2)})
				if fr['in_place_rent_per_sqft'] is not None and fname not in _seen_ipr:
					_seen_ipr.add(fname)
					ipr.append({'name': fname, 'value': round(float(fr['in_place_rent_per_sqft']), 2)})
				if fr['yoy_operating_revenue'] is not None and fname not in _seen_yor:
					_seen_yor.add(fname)
					yor.append({'name': fname, 'value': round(float(fr['yoy_operating_revenue']), 2)})
				if fr['yoy_operating_expense'] is not None and fname not in _seen_ye:
					_seen_ye.add(fname)
					ye.append({'name': fname, 'value': round(float(fr['yoy_operating_expense']), 2)})
			snap['executed_rent_yoy'] = {'label': 'Executed Rent YoY', 'unit': '%', 'rows': er}
			snap['in_place_rent_per_sqft'] = {'label': 'In-Place Rent / Sq.Ft.', 'unit': '', 'prefix': '$', 'rows': ipr}
			snap['yoy_operating_revenue'] = {'label': 'YoY Operating Revenue', 'unit': '%', 'rows': yor}
			snap['yoy_expense'] = {'label': 'YoY Expense', 'unit': '%', 'rows': ye}

			# Fetch noi_as_%_of_revenue via raw SQL (% in column name breaks ORM)
			noi = []
			_seen_noi = set()
			try:
				_noi_where = ["investor NOT ILIKE '%%livcor%%'"]
				_noi_params = []
				_noi_where.append("month_end_date = %s")
				_noi_params.append(fin_latest)
				if comm_list:
					_noi_where.append("community IN %s")
					_noi_params.append(tuple(comm_list))
				with connection.cursor() as cur:
					cur.execute(
						'SELECT community, "noi_as_%%_of_revenue" FROM web_ai.finance_kpi_scorecard WHERE '
						+ ' AND '.join(_noi_where),
						_noi_params,
					)
					for row in cur.fetchall():
						fname = _strip_comm_prefix(row[0])
						if fname and row[1] is not None and fname not in _seen_noi:
							_seen_noi.add(fname)
							noi.append({'name': fname, 'value': round(float(row[1]), 2)})
			except Exception:
				pass
			snap['noi_percent_revenue'] = {'label': 'NOI as % of Revenue', 'unit': '%', 'rows': noi}
	except Exception:
		pass

	# ── Fallback: compute Executed Rent YoY from OlympusLeaseTrendAnalysis ──
	# If the scorecard had no per-property executed_rent_yoy values, compute
	# YoY change in effective_rent from the trend analysis table.
	if not snap.get('executed_rent_yoy', {}).get('rows'):
		try:
			ert_qs = OlympusLeaseTrendAnalysis.objects.exclude(investor__icontains='livcor')
			if allowed_property_numbers is not None:
				ert_qs = ert_qs.filter(property_number__in=allowed_property_numbers) if allowed_property_numbers else ert_qs.none()
			elif allowed_property_names is not None:
				ert_qs = ert_qs.filter(property_name__in=allowed_property_names) if allowed_property_names else ert_qs.none()
			if inv_list:
				ert_qs = ert_qs.filter(investor__in=inv_list)
			if mgr_list:
				ert_qs = ert_qs.filter(regional_area_manager__in=mgr_list)
			if comm_list:
				ert_qs = ert_qs.filter(property_name__in=comm_list)

			curr_latest = ert_qs.aggregate(latest=Max('snapshotdate'))['latest']
			if curr_latest:
				prior_target = curr_latest.replace(year=curr_latest.year - 1)
				# Find closest snapshot to the prior year date
				prior_date = (
					ert_qs.filter(snapshotdate__lte=prior_target)
					.aggregate(latest=Max('snapshotdate'))['latest']
				)
				if prior_date:
					curr_rows = {
						r['property_name']: float(r['effective_rent'] or 0)
						for r in ert_qs.filter(snapshotdate=curr_latest).values('property_name', 'effective_rent')
						if r['property_name'] and r['effective_rent']
					}
					prior_rows = {
						r['property_name']: float(r['effective_rent'] or 0)
						for r in ert_qs.filter(snapshotdate=prior_date).values('property_name', 'effective_rent')
						if r['property_name'] and r['effective_rent']
					}
					er_yoy = []
					for name, curr_val in curr_rows.items():
						prior_val = prior_rows.get(name)
						if prior_val and prior_val > 0 and curr_val > 0:
							yoy_pct = ((curr_val - prior_val) / prior_val) * 100
							er_yoy.append({'name': name, 'value': round(yoy_pct, 2)})
					if er_yoy:
						snap['executed_rent_yoy'] = {'label': 'Executed Rent YoY', 'unit': '%', 'rows': er_yoy}
		except Exception as exc:
			import traceback
			print(f'Executed Rent YoY fallback failed: {exc}')
			traceback.print_exc()

	# ── Enrich executed_rent_yoy rows with curr_rent + dollar_change ──
	try:
		if snap.get('executed_rent_yoy', {}).get('rows'):
			_er_qs = OlympusLeaseTrendAnalysis.objects.exclude(investor__icontains='livcor')
			if allowed_property_numbers is not None:
				_er_qs = _er_qs.filter(property_number__in=allowed_property_numbers) if allowed_property_numbers else _er_qs.none()
			elif allowed_property_names is not None:
				_er_qs = _er_qs.filter(property_name__in=allowed_property_names) if allowed_property_names else _er_qs.none()
			_er_latest = _er_qs.aggregate(latest=Max('snapshotdate'))['latest']
			if _er_latest:
				_er_prior_target = _er_latest.replace(year=_er_latest.year - 1)
				_er_prior_date = _er_qs.filter(snapshotdate__lte=_er_prior_target).aggregate(latest=Max('snapshotdate'))['latest']
				_er_curr = {
					r['property_name']: round(float(r['effective_rent']), 2)
					for r in _er_qs.filter(snapshotdate=_er_latest).values('property_name', 'effective_rent')
					if r['property_name'] and r['effective_rent']
				}
				_er_prior = {}
				if _er_prior_date:
					_er_prior = {
						r['property_name']: round(float(r['effective_rent']), 2)
						for r in _er_qs.filter(snapshotdate=_er_prior_date).values('property_name', 'effective_rent')
						if r['property_name'] and r['effective_rent']
					}
				for row in snap['executed_rent_yoy']['rows']:
					curr_r = _er_curr.get(row['name'])
					prior_r = _er_prior.get(row['name'])
					if curr_r is not None:
						row['curr_rent'] = curr_r
					if curr_r is not None and prior_r is not None:
						row['dollar_change'] = round(curr_r - prior_r, 2)
						row['prior_rent'] = prior_r
	except Exception:
		pass

	# ── Fallback: In-Place Rent/SqFt from OlympusLeaseTrendAnalysis ──
	if not snap.get('in_place_rent_per_sqft', {}).get('rows'):
		try:
			ipr_qs = OlympusLeaseTrendAnalysis.objects.exclude(investor__icontains='livcor')
			if allowed_property_numbers is not None:
				ipr_qs = ipr_qs.filter(property_number__in=allowed_property_numbers) if allowed_property_numbers else ipr_qs.none()
			elif allowed_property_names is not None:
				ipr_qs = ipr_qs.filter(property_name__in=allowed_property_names) if allowed_property_names else ipr_qs.none()
			if inv_list:
				ipr_qs = ipr_qs.filter(investor__in=inv_list)
			if mgr_list:
				ipr_qs = ipr_qs.filter(regional_area_manager__in=mgr_list)
			if comm_list:
				ipr_qs = ipr_qs.filter(property_name__in=comm_list)
			ipr_latest = ipr_qs.aggregate(latest=Max('snapshotdate'))['latest']
			if ipr_latest:
				ipr_rows = []
				for r in ipr_qs.filter(snapshotdate=ipr_latest).values('property_name', 'avg_amount_per_sqft'):
					name = r['property_name']
					val = r['avg_amount_per_sqft']
					if name and val and float(val) > 0:
						ipr_rows.append({'name': name, 'value': round(float(val), 2)})
				if ipr_rows:
					snap['in_place_rent_per_sqft'] = {'label': 'In-Place Rent / Sq.Ft.', 'unit': '', 'prefix': '$', 'rows': ipr_rows}
		except Exception as exc:
			print(f'In-Place Rent/SqFt fallback failed: {exc}')

	# ── Fallback: YoY Revenue, YoY Expense, NOI% from OlympusLeaseKpisTrendMonthly ──
	_need_rev = not snap.get('yoy_operating_revenue', {}).get('rows')
	_need_exp = not snap.get('yoy_expense', {}).get('rows')
	_need_noi = not snap.get('noi_percent_revenue', {}).get('rows')
	if _need_rev or _need_exp or _need_noi:
		try:
			fin_qs = OlympusLeaseKpisTrendMonthly.objects.exclude(investor__icontains='livcor')
			if allowed_property_numbers is not None:
				fin_qs = fin_qs.filter(property_number__in=allowed_property_numbers) if allowed_property_numbers else fin_qs.none()
			elif allowed_property_names is not None:
				fin_qs = fin_qs.filter(property_name__in=allowed_property_names) if allowed_property_names else fin_qs.none()
			if inv_list:
				fin_qs = fin_qs.filter(investor__in=inv_list)
			if mgr_list:
				fin_qs = fin_qs.filter(regional_area_manager__in=mgr_list)
			if comm_list:
				fin_qs = fin_qs.filter(property_name__in=comm_list)

			curr_month = fin_qs.aggregate(latest=Max('enddateofmonth'))['latest']
			if curr_month:
				prior_month = curr_month.replace(year=curr_month.year - 1)
				# Find closest prior year month
				prior_actual = (
					fin_qs.filter(enddateofmonth__lte=prior_month)
					.aggregate(latest=Max('enddateofmonth'))['latest']
				)
				curr_data = {
					r['property_name']: r
					for r in fin_qs.filter(enddateofmonth=curr_month).values(
						'property_name', 'total_rental_income', 'total_operating_expense',
					)
					if r['property_name']
				}

				prior_data = {}
				if prior_actual:
					prior_data = {
						r['property_name']: r
						for r in fin_qs.filter(enddateofmonth=prior_actual).values(
							'property_name', 'total_rental_income', 'total_operating_expense',
						)
						if r['property_name']
					}

				rev_rows, exp_rows, noi_rows = [], [], []
				for name, curr in curr_data.items():
					prior = prior_data.get(name, {})
					c_rev = float(curr.get('total_rental_income') or 0)
					c_exp = float(curr.get('total_operating_expense') or 0)
					p_rev = float(prior.get('total_rental_income') or 0)
					p_exp = float(prior.get('total_operating_expense') or 0)

					if _need_rev and p_rev > 0 and c_rev > 0:
						rev_rows.append({'name': name, 'value': round(((c_rev - p_rev) / p_rev) * 100, 2)})
					if _need_exp and p_exp > 0 and c_exp > 0:
						exp_rows.append({'name': name, 'value': round(((c_exp - p_exp) / p_exp) * 100, 2)})
					if _need_noi and c_rev > 0:
						noi_pct = ((c_rev - c_exp) / c_rev) * 100
						noi_rows.append({'name': name, 'value': round(noi_pct, 2)})

				if rev_rows:
					snap['yoy_operating_revenue'] = {'label': 'YoY Operating Revenue', 'unit': '%', 'rows': rev_rows}
				if exp_rows:
					snap['yoy_expense'] = {'label': 'YoY Expense', 'unit': '%', 'rows': exp_rows}
				if noi_rows:
					snap['noi_percent_revenue'] = {'label': 'NOI as % of Revenue', 'unit': '%', 'rows': noi_rows}
		except Exception as exc:
			import traceback
			print(f'Financial KPI fallback from monthly table failed: {exc}')
			traceback.print_exc()

	# ── Trade Out per property from trade_out_drill_through ──
	try:
		from django.db import connection as _to_conn
		_to_rls = []
		_to_params = []
		if allowed_property_names:
			ph = ','.join(['%s'] * len(allowed_property_names))
			_to_rls.append(f"TRIM(property_name::text) IN ({ph})")
			_to_params.extend(allowed_property_names)
		elif allowed_property_numbers:
			ph = ','.join(['%s'] * len(allowed_property_numbers))
			_to_rls.append(f"property_number IN ({ph})")
			_to_params.extend(allowed_property_numbers)
		_to_rls.append("LOWER(TRIM(investor::text)) NOT LIKE %s")
		_to_params.append('%livcor%')
		if inv_list:
			ph = ','.join(['%s'] * len(inv_list))
			_to_rls.append(f"investor IN ({ph})")
			_to_params.extend(inv_list)
		if comm_list:
			ph = ','.join(['%s'] * len(comm_list))
			_to_rls.append(f"TRIM(property_name::text) IN ({ph})")
			_to_params.extend(comm_list)
		_to_where = (' WHERE ' + ' AND '.join(_to_rls)) if _to_rls else ''
		_to_sql = f"""
			SELECT property_name,
				AVG(("Trade Out $")::numeric) AS avg_trade_out,
				AVG(("Trade Out %%")::numeric) AS avg_trade_pct,
				COUNT(*) AS lease_count,
				SUM(CASE WHEN ("Trade Out $")::numeric > 0 THEN 1 ELSE 0 END) AS positive_count
			FROM web_ai.trade_out_drill_through
			{_to_where}
			GROUP BY property_name
			HAVING COUNT(*) >= 1
			ORDER BY property_name
		"""
		with _to_conn.cursor() as _cur:
			_cur.execute(_to_sql, _to_params)
			_to_rows = []
			for _name, _avg, _pct, _cnt, _pos in _cur.fetchall():
				if _name and _avg is not None:
					_to_rows.append({
						'name': _name,
						'value': round(float(_avg), 2),
						'pct': round(float(_pct) * 100, 2) if _pct is not None else None,
						'count': int(_cnt),
						'positive': int(_pos or 0),
					})
		if _to_rows:
			snap['trade_out'] = {'label': 'Trade Out Analysis', 'unit': '', 'prefix': '$', 'rows': _to_rows}
	except Exception as _to_exc:
		print(f'Trade Out snapshot failed: {_to_exc}')

	# ── Enrich snapshot rows with YoY data ──

	# 1. Operational KPIs YoY from OlympusLeaseKpisTrendMonthly
	try:
		_yq = OlympusLeaseKpisTrendMonthly.objects.exclude(investor__icontains='livcor')
		if allowed_property_numbers is not None:
			_yq = _yq.filter(property_number__in=allowed_property_numbers) if allowed_property_numbers else _yq.none()
		elif allowed_property_names is not None:
			_yq = _yq.filter(property_name__in=allowed_property_names) if allowed_property_names else _yq.none()
		if inv_list:
			_yq = _yq.filter(investor__in=inv_list)
		if mgr_list:
			_yq = _yq.filter(regional_area_manager__in=mgr_list)
		if comm_list:
			_yq = _yq.filter(property_name__in=comm_list)
		_yl = _yq.aggregate(latest=Max('enddateofmonth'))['latest']
		if _yl:
			_yp_target = _yl.replace(year=_yl.year - 1)
			_yp = _yq.filter(enddateofmonth__lte=_yp_target).aggregate(latest=Max('enddateofmonth'))['latest']
			if _yp:
				_py = {}
				for r in _yq.filter(enddateofmonth=_yp).values(
					'property_name', 'delinquency', 'renewel_conversion',
					'service_request', 'average_turn_time',
				):
					if r['property_name'] and r['property_name'] not in _py:
						_py[r['property_name']] = r
				_ops_yoy = {
						'renewal_conversion': ('renewel_conversion', lambda v: round(float(v) * 100, 2) if v is not None else None),
						'avg_turn_time': ('average_turn_time', lambda v: int(v) if v is not None else None),
				}
				for sk, (dbf, conv) in _ops_yoy.items():
					if sk in snap and snap[sk].get('rows'):
						for row in snap[sk]['rows']:
							pd = _py.get(row['name'])
							if pd and pd.get(dbf) is not None:
								pv = conv(pd[dbf])
								if pv is not None:
									row['yoy'] = round(row['value'] - pv, 2)
	except Exception:
		pass

	# 1b. Service Requests YoY: compare current avg days_open (open only) vs prior year
	try:
		if 'service_requests' in snap and snap['service_requests'].get('rows'):
			_sr_py_where = ["status NOT IN ('Complete', 'Canceled')", 'days_open > 0']
			_sr_py_params = []
			if allowed_property_names is not None:
				if allowed_property_names:
					_sr_py_where.append('property_name IN (' + ','.join(['%s'] * len(allowed_property_names)) + ')')
					_sr_py_params.extend(allowed_property_names)
				else:
					_sr_py_where.append('1=0')
			_sr_py_w = ' WHERE ' + ' AND '.join(_sr_py_where)
			with connection.cursor() as _cur:
				_cur.execute(
					f'SELECT property_name, AVG(days_open)'
					f' FROM web_ai.service_request_drill_through{_sr_py_w}'
					f" AND created_date < (CURRENT_DATE - INTERVAL '1 year')"
					f" AND created_date >= (CURRENT_DATE - INTERVAL '2 years')"
					f' GROUP BY property_name',
					_sr_py_params
				)
				_sr_py = {(r[0] or '').strip(): round(float(r[1]), 2) for r in _cur.fetchall() if r[0] and r[1] is not None}
			for row in snap['service_requests']['rows']:
				pv = _sr_py.get(row['name'])
				if pv is not None:
					row['yoy'] = round(row['value'] - pv, 2)
	except Exception:
		pass

	# 2. Occupancy YoY from OlympusLeaseTrendAnalysis
	try:
		if 'occupancy' in snap and snap['occupancy'].get('rows'):
			_oq = OlympusLeaseTrendAnalysis.objects.exclude(investor__icontains='livcor')
			if allowed_property_numbers is not None:
				_oq = _oq.filter(property_number__in=allowed_property_numbers) if allowed_property_numbers else _oq.none()
			elif allowed_property_names is not None:
				_oq = _oq.filter(property_name__in=allowed_property_names) if allowed_property_names else _oq.none()
			if inv_list:
				_oq = _oq.filter(investor__in=inv_list)
			if mgr_list:
				_oq = _oq.filter(regional_area_manager__in=mgr_list)
			if comm_list:
				_oq = _oq.filter(property_name__in=comm_list)
			_ol = _oq.aggregate(latest=Max('snapshotdate'))['latest']
			if _ol:
				_op_target = _ol.replace(year=_ol.year - 1)
				_op = _oq.filter(snapshotdate__lte=_op_target).aggregate(latest=Max('snapshotdate'))['latest']
				if _op:
					_occ_py = {}
					for r in _oq.filter(snapshotdate=_op).values('property_name', 'occupied_units', 'total_units'):
						n = r['property_name']
						t = r['total_units'] or 0
						o = r['occupied_units'] or 0
						if n and t > 0 and o <= t and n not in _occ_py:
							_occ_py[n] = round(o / t * 100, 2)
					for row in snap['occupancy']['rows']:
						pv = _occ_py.get(row['name'])
						if pv is not None:
							row['yoy'] = round(row['value'] - pv, 2)
	except Exception:
		pass

	# 3. Financial KPIs YoY from FinanceKpiScorecard
	try:
		if not hasattr(_strip_comm_prefix, '__call__'):
			def _strip_comm_prefix(c):
				return _fin_re.sub(r'^\d+-', '', c).strip() if c else c
		_fq = FinanceKpiScorecard.objects.exclude(investor__icontains='livcor')
		if allowed_property_numbers is not None:
			_fq = _fq.filter(property_id__in=allowed_property_numbers) if allowed_property_numbers else _fq.none()
		elif allowed_property_names is not None:
			_fq = _fq.filter(community__in=allowed_property_names) if allowed_property_names else _fq.none()
		if inv_list:
			_fq = _fq.filter(investor__in=inv_list)
		if mgr_list:
			_fq = _fq.filter(regional_area_manager__in=mgr_list)
		if comm_list:
			_fq = _fq.filter(community__in=comm_list)
		_fl = _fq.aggregate(latest=Max('month_end_date'))['latest']
		if _fl:
			_fp_target = _fl.replace(year=_fl.year - 1)
			_fp = _fq.filter(month_end_date__lte=_fp_target).aggregate(latest=Max('month_end_date'))['latest']
			if _fp:
				# In-Place Rent/SqFt prior year
				_ipr_py = {}
				for r in _fq.filter(month_end_date=_fp).values('community', 'in_place_rent_per_sqft'):
					fn = _strip_comm_prefix(r['community'])
					if fn and r['in_place_rent_per_sqft'] is not None and fn not in _ipr_py:
						_ipr_py[fn] = round(float(r['in_place_rent_per_sqft']), 2)
				if 'in_place_rent_per_sqft' in snap and snap['in_place_rent_per_sqft'].get('rows'):
					for row in snap['in_place_rent_per_sqft']['rows']:
						pv = _ipr_py.get(row['name'])
						if pv is not None and pv > 0:
							row['yoy'] = round(((row['value'] - pv) / pv) * 100, 2)
				# NOI % of Revenue prior year (raw SQL due to % in column name)
				_noi_py = {}
				with connection.cursor() as cur:
					cur.execute(
						'SELECT community, "noi_as_%%_of_revenue" FROM web_ai.finance_kpi_scorecard '
						"WHERE investor NOT ILIKE '%%livcor%%' AND month_end_date = %s",
						[_fp],
					)
					for row in cur.fetchall():
						fn = _strip_comm_prefix(row[0])
						if fn and row[1] is not None and fn not in _noi_py:
							_noi_py[fn] = round(float(row[1]), 2)
				if 'noi_percent_revenue' in snap and snap['noi_percent_revenue'].get('rows'):
					for row in snap['noi_percent_revenue']['rows']:
						pv = _noi_py.get(row['name'])
						if pv is not None:
							row['yoy'] = round(row['value'] - pv, 2)
	except Exception:
		pass

	# ── Enrich noi_percent_revenue rows with revenue + NOI from IncomeStatementActual ──
	try:
		if snap.get('noi_percent_revenue', {}).get('rows'):
			from dashboard.models import IncomeStatementActual as _ISA
			# Match ISA month to the FinanceKpiScorecard date for consistency
			if fin_latest:
				_isa_y, _isa_m = fin_latest.year, fin_latest.month
			else:
				_isa_agg = _ISA.objects.filter(is_mtd=False).aggregate(latest_y=Max('year'), latest_m=Max('month'))
				_isa_y, _isa_m = _isa_agg['latest_y'], _isa_agg['latest_m']
			if _isa_y and _isa_m:
				_isa_qs = _ISA.objects.filter(is_mtd=False, year=_isa_y, month=_isa_m)
				if allowed_property_names is not None:
					if allowed_property_names:
						_isa_qs = _isa_qs.filter(property_name__in=allowed_property_names)
					else:
						_isa_qs = _isa_qs.none()
				_rev_map = {
					r['property_name']: float(r['amount'])
					for r in _isa_qs.filter(account_name='Total Operating Revenue').values('property_name', 'amount')
					if r['property_name'] and r['amount'] is not None
				}
				_noi_map = {
					r['property_name']: float(r['amount'])
					for r in _isa_qs.filter(account_name='Net Operating Income').values('property_name', 'amount')
					if r['property_name'] and r['amount'] is not None
				}
				for row in snap['noi_percent_revenue']['rows']:
					rev = _rev_map.get(row['name'])
					noi = _noi_map.get(row['name'])
					if rev is not None:
						row['revenue'] = round(rev, 0)
					if noi is not None:
						row['implied_noi'] = round(noi, 0)
	except Exception:
		pass

	# Fill defaults for any missing keys
	defaults = [
		('occupancy', 'Occupancy', '%'), ('exposure', 'Exposure (8 wks)', '%'),
		('delinquency', 'Delinquency', '%'), ('renewal_conversion', 'Renewal Conversion', '%'),
		('trade_out', 'Trade Out Analysis', ''),
		('service_requests', 'Service Requests', ''), ('avg_turn_time', 'Avg Turn Time', ' days'),
		('executed_rent_yoy', 'Executed Rent YoY', '%'), ('in_place_rent_per_sqft', 'In-Place Rent / Sq.Ft.', ''),
		('yoy_operating_revenue', 'YoY Operating Revenue', '%'), ('yoy_expense', 'YoY Expense', '%'),
		('noi_percent_revenue', 'NOI as % of Revenue', '%'),
	]
	for k, lbl, u in defaults:
		snap.setdefault(k, {'label': lbl, 'unit': u, 'rows': []})

	# ── Property info (city, state, units) from analytics.dim_info_property ──
	try:
		_pi = {}
		with connection.cursor() as cur:
			cur.execute(
				"SELECT property_name, city, state, units FROM analytics.dim_info_property "
				"WHERE property_name IS NOT NULL"
			)
			for _pn, _pc, _ps, _pu in cur.fetchall():
				_pn = (_pn or '').strip()
				_pc = (_pc or '').strip()
				_ps = (_ps or '').strip()
				if _pn and (_pn not in _pi or (not _pi[_pn].get('city') and _pc)):
					_pi[_pn] = {'city': _pc, 'state': _ps, 'units': _pu}
		# Alias map: snapshot name -> dim_info name (for name mismatches)
		_pi_aliases = {
			'Alleia Luxury': 'Alleia Luxury Apartments',
			'Anatole on Briarwood': 'Anatole at Briarwood',
			'Angelene Apartments': 'Angelene',
			'Fifteen': 'FIfteen',
			'Mirador': 'BREIT Olympus MF Mirador LLC',
			'Stovall': 'BREIT Olympus MF Stovall LLC',
			'Ocio Plaza Del Rio': 'Ocio Plaza del Rio',
			'Olympus 7th Street Station': 'Olympus at 7th Street Station',
			'Olympus Alameda - Phase l': 'Markana / AKA Alameda Phase 1',
			'Olympus Alameda - Phase ll': 'Olympus Alameda Phase 2',
			'Olympus Encantada - Santa Monica': 'Encantada at Santa Monica',
			'Olympus Las Colinas': 'Olympus Las Colinas (Mandalay on the Lake )',
			'Olympus Woodbridge': 'Olympus Woodbridge (Mansions)',
			'Olympus at Daybreak': 'Olympus Daybreak',
			'Olympus at Waterside Estates': 'Olympus Waterside Estates',
			'Regency Apartment Homes': 'Regency Apartments',
			'The Legends at White Oak': 'Legends at White Oak',
			'The Village at Apison Pike': 'Village at Apison Pike',
			'Oceanside Lantana': 'Town Lantana',
		}
		for _alias, _canonical in _pi_aliases.items():
			if _alias not in _pi and _canonical in _pi:
				_pi[_alias] = _pi[_canonical]
		snap['_prop_info'] = _pi
	except Exception:
		pass

	return JsonResponse(snap)


# ─────────────────────────────────────────────────────────────────────────────────
# OCCUPANCY EOM DRILL-THROUGH
# ─────────────────────────────────────────────────────────────────────────────────

def occupancy_eom_drillthrough_view(request):
	"""
	Occupancy End-of-Month drill-through view.
	Displays property-level occupancy % in a pivot table: properties as rows, months as columns.
	Data source: OlympusLeaseTrendAnalysis.percentage_occupacy
	"""
	_apply_sso_context({}, request)

	raw_allowed_numbers, raw_allowed_names = _get_user_property_access(request)
	if raw_allowed_numbers is None and raw_allowed_names is None:
		allowed_numbers: List[int] = []
		allowed_names: List[str] = []
		rls_active = False
	else:
		allowed_number_set: Set[int] = set()
		for num in (raw_allowed_numbers or []):
			try:
				if num is None:
					continue
				allowed_number_set.add(int(num))
			except (TypeError, ValueError):
				continue
		allowed_numbers = sorted(allowed_number_set)
		allowed_names = sorted({str(name).strip() for name in (raw_allowed_names or []) if name and str(name).strip()})
		rls_active = True

	no_property_access = rls_active and not (allowed_numbers or allowed_names)

	base_queryset = OlympusLeaseTrendAnalysis.objects.all()
	if rls_active:
		property_conditions = Q()
		if allowed_numbers:
			property_conditions |= Q(property_number__in=allowed_numbers)
		if allowed_names:
			property_conditions |= Q(property_name__in=allowed_names)
		if property_conditions:
			base_queryset = base_queryset.filter(property_conditions)
		else:
			base_queryset = OlympusLeaseTrendAnalysis.objects.none()

	base_queryset = base_queryset.exclude(investor__icontains='livcor')

	# Get filter parameters
	community = request.GET.get('community', '')
	regional_vp = request.GET.get('regional_vp', '')
	regional_manager = request.GET.get('regional_manager', '')
	investor = request.GET.get('investor', '')
    
	# Get period mode (monthly, quarterly, yearly)
	period_mode = request.GET.get('period_mode', 'monthly')
    
	# Build base query
	qs = base_queryset
	
	# Apply filters
	if community and community.lower() not in ['', 'all']:
		qs = qs.filter(property_name=community)
	if regional_vp and regional_vp.lower() not in ['', 'all']:
		qs = qs.filter(regional_director=regional_vp)
	if regional_manager and regional_manager.lower() not in ['', 'all']:
		qs = qs.filter(regional_area_manager=regional_manager)
	if investor and investor.lower() not in ['', 'all']:
		qs = qs.filter(investor=investor)
	
	# Fetch all records with required fields
	records = qs.values(
		'property_name',
		'property_number',
		'snapshotdate',
		'percentage_occupacy',
		'investor',
		'regional_director',
		'regional_area_manager'
	).order_by('property_name', 'snapshotdate')
	
	# Build property × period pivot table
	property_data = {}  # {property_name: {period_key: occupancy_value}}
	period_sort_values = {}  # {period_key: datetime_for_sorting}
	
	for record in records:
		prop_name = record['property_name'] or 'Unknown'
		snapshot_date = record['snapshotdate']
		occupancy = record['percentage_occupacy']
		
		if not snapshot_date or occupancy is None:
			continue
		
		# Generate period key based on period_mode
		if period_mode == 'yearly':
			period_key = snapshot_date.strftime('%Y')
		elif period_mode == 'quarterly':
			quarter = (snapshot_date.month - 1) // 3 + 1
			period_key = f"Q{quarter}-{snapshot_date.year}"
		else:  # monthly (default)
			period_key = snapshot_date.strftime('%b-%Y')
		
		if period_key not in period_sort_values:
			if period_mode == 'yearly':
				period_sort_values[period_key] = datetime(int(period_key), 1, 1)
			elif period_mode == 'quarterly':
				quarter_str, year_str = period_key.split('-')
				quarter = int(quarter_str.replace('Q', ''))
				month = (quarter - 1) * 3 + 1
				period_sort_values[period_key] = datetime(int(year_str), month, 1)
			else:
				period_sort_values[period_key] = datetime.strptime(period_key, '%b-%Y')
		
		# Initialize property dict if not exists
		if prop_name not in property_data:
			property_data[prop_name] = {
				'property_name': prop_name,
				'investor': record['investor'],
				'regional_vp': record['regional_director'],
				'regional_manager': record['regional_area_manager'],
				'periods': {}
			}
		
		# Store occupancy value for this property-period combination
		# If multiple snapshots exist for same period, take the latest (or average)
		if period_key not in property_data[prop_name]['periods']:
			property_data[prop_name]['periods'][period_key] = []
		property_data[prop_name]['periods'][period_key].append(occupancy)
	
	# Sort periods with newest first
	sorted_periods = sorted(
		period_sort_values.keys(),
		key=lambda key: period_sort_values[key],
		reverse=True
	)
	
	# Calculate average occupancy for each property-period cell
	for prop_name in property_data:
		for period_key in property_data[prop_name]['periods']:
			values = property_data[prop_name]['periods'][period_key]
			avg_occupancy = round(sum(values) / len(values), 2) if values else 0.0
			property_data[prop_name]['periods'][period_key] = avg_occupancy
	
	# Convert to list for template
	property_rows = []
	for prop_name, data in sorted(property_data.items()):
		row = {
			'property_name': prop_name,
			'investor': data['investor'],
			'regional_manager': data['regional_manager'],
			'regional_vp': data['regional_vp'],
			'period_values': [data['periods'].get(p, None) for p in sorted_periods]
		}
		property_rows.append(row)
	
	# Fetch filter choices for dropdown population
	investors = base_queryset.values_list('investor', flat=True).distinct().order_by('investor')
	communities = base_queryset.values_list('property_name', flat=True).distinct().order_by('property_name')
	regional_vps = base_queryset.values_list('regional_director', flat=True).distinct().order_by('regional_director')
	regional_managers = base_queryset.values_list('regional_area_manager', flat=True).distinct().order_by('regional_area_manager')
	
	# Filter out None/empty values
	investors = [i for i in investors if i]
	communities = [c for c in communities if c]
	regional_vps = [r for r in regional_vps if r]
	regional_managers = [r for r in regional_managers if r]
	
	context = {
		'property_rows': property_rows,
		'period_columns': sorted_periods,
		'period_mode': period_mode,
		'selected_community': community,
		'selected_regional_vp': regional_vp,
		'selected_regional_manager': regional_manager,
		'selected_investor': investor,
		'investors': investors,
		'communities': communities,
		'regional_vps': regional_vps,
		'regional_managers': regional_managers,
		'total_properties': len(property_rows),
		'total_periods': len(sorted_periods),
		'dashboard_return_url': reverse('dashboard'),
		'rls_active': rls_active,
		'allowed_property_numbers': allowed_numbers,
		'allowed_property_names': allowed_names,
		'no_property_access': no_property_access,
		'drillthrough_page_title': 'Occupancy End-of-Month Drill-Through',
	}

	context = _apply_sso_context(context, request)
	return render(request, 'dashboard/occupancy_eom_drillthrough.html', context)


def occupancy_eom_drillthrough_csv(request):
	"""CSV export for occupancy EOM drill-through data."""
	import csv
    
	_apply_sso_context({}, request)

	raw_allowed_numbers, raw_allowed_names = _get_user_property_access(request)
	if raw_allowed_numbers is None and raw_allowed_names is None:
		allowed_numbers: List[int] = []
		allowed_names: List[str] = []
		rls_active = False
	else:
		allowed_number_set: Set[int] = set()
		for num in (raw_allowed_numbers or []):
			try:
				if num is None:
					continue
				allowed_number_set.add(int(num))
			except (TypeError, ValueError):
				continue
		allowed_numbers = sorted(allowed_number_set)
		allowed_names = sorted({str(name).strip() for name in (raw_allowed_names or []) if name and str(name).strip()})
		rls_active = True

	base_queryset = OlympusLeaseTrendAnalysis.objects.all()
	if rls_active:
		property_conditions = Q()
		if allowed_numbers:
			property_conditions |= Q(property_number__in=allowed_numbers)
		if allowed_names:
			property_conditions |= Q(property_name__in=allowed_names)
		if property_conditions:
			base_queryset = base_queryset.filter(property_conditions)
		else:
			base_queryset = OlympusLeaseTrendAnalysis.objects.none()

	base_queryset = base_queryset.exclude(investor__icontains='livcor')

	# Reuse the same query logic as the main view
	# Get filter parameters
	community = request.GET.get('community', '')
	regional_vp = request.GET.get('regional_vp', '')
	regional_manager = request.GET.get('regional_manager', '')
	investor = request.GET.get('investor', '')
	period_mode = request.GET.get('period_mode', 'monthly')
    
	# Build base query
	qs = base_queryset
	
	# Apply filters
	if community and community.lower() not in ['', 'all']:
		qs = qs.filter(property_name=community)
	if regional_vp and regional_vp.lower() not in ['', 'all']:
		qs = qs.filter(regional_director=regional_vp)
	if regional_manager and regional_manager.lower() not in ['', 'all']:
		qs = qs.filter(regional_area_manager=regional_manager)
	if investor and investor.lower() not in ['', 'all']:
		qs = qs.filter(investor=investor)
	
	# Fetch all records
	records = qs.values(
		'property_name',
		'property_number',
		'snapshotdate',
		'percentage_occupacy',
		'investor',
		'regional_director',
		'regional_area_manager'
	).order_by('property_name', 'snapshotdate')
	
	# Build pivot table
	property_data = {}
	period_sort_values = {}
	
	for record in records:
		prop_name = record['property_name'] or 'Unknown'
		snapshot_date = record['snapshotdate']
		occupancy = record['percentage_occupacy']
		
		if not snapshot_date or occupancy is None:
			continue
		
		if period_mode == 'yearly':
			period_key = snapshot_date.strftime('%Y')
		elif period_mode == 'quarterly':
			quarter = (snapshot_date.month - 1) // 3 + 1
			period_key = f"Q{quarter}-{snapshot_date.year}"
		else:
			period_key = snapshot_date.strftime('%b-%Y')
		
		if period_key not in period_sort_values:
			if period_mode == 'yearly':
				period_sort_values[period_key] = datetime(int(period_key), 1, 1)
			elif period_mode == 'quarterly':
				quarter_str, year_str = period_key.split('-')
				quarter = int(quarter_str.replace('Q', ''))
				month = (quarter - 1) * 3 + 1
				period_sort_values[period_key] = datetime(int(year_str), month, 1)
			else:
				period_sort_values[period_key] = datetime.strptime(period_key, '%b-%Y')
		
		if prop_name not in property_data:
			property_data[prop_name] = {
				'property_name': prop_name,
				'investor': record['investor'],
				'regional_vp': record['regional_director'],
				'regional_manager': record['regional_area_manager'],
				'periods': {}
			}
		
		if period_key not in property_data[prop_name]['periods']:
			property_data[prop_name]['periods'][period_key] = []
		property_data[prop_name]['periods'][period_key].append(occupancy)
	
	# Sort periods newest-first
	sorted_periods = sorted(
		period_sort_values.keys(),
		key=lambda key: period_sort_values[key],
		reverse=True
	)
	
	# Calculate averages
	for prop_name in property_data:
		for period_key in property_data[prop_name]['periods']:
			values = property_data[prop_name]['periods'][period_key]
			avg_occupancy = round(sum(values) / len(values), 2) if values else 0.0
			property_data[prop_name]['periods'][period_key] = avg_occupancy
	
	# Create CSV response
	response = HttpResponse(content_type='text/csv')
	response['Content-Disposition'] = f'attachment; filename="occupancy_eom_{period_mode}.csv"'
	
	writer = csv.writer(response)
	
	# Write header
	header = ['Property Name', 'Investor', 'Regional Manager', 'Regional VP'] + sorted_periods
	writer.writerow(header)
	
	# Write data rows
	for prop_name, data in sorted(property_data.items()):
		row = [
			prop_name,
			data['investor'] or '',
			data['regional_manager'] or '',
			data['regional_vp'] or ''
		]
		row.extend([data['periods'].get(p, '') for p in sorted_periods])
		writer.writerow(row)
	
	return response


@login_required
def demographics_analytics(request):
	"""Demographics analytics page with professional insights.
	
	Analyzes resident demographic data from web_ai.demographics materialized view
	including age distribution, gender, employment, income levels, and residency patterns.
	"""
	from dashboard.models import Demographics
	from django.db.models import Avg, Count, Max, Min, Sum
	import json
	
	# Resolve SSO context and row-level security constraints.
	_apply_sso_context({}, request)
	allowed_numbers_raw, allowed_names_raw = _get_user_property_access(request)
	if allowed_numbers_raw is None and allowed_names_raw is None:
		allowed_numbers = []
		allowed_names = []
		rls_active = False
	else:
		allowed_numbers = sorted({int(num) for num in (allowed_numbers_raw or []) if isinstance(num, (int, str)) and str(num).strip().isdigit()})
		allowed_names = sorted({str(name).strip() for name in (allowed_names_raw or []) if str(name).strip()})
		rls_active = True
	no_property_access = rls_active and not (allowed_numbers or allowed_names)

	# Get filter parameters
	property_filter = [p for p in request.GET.getlist('property') if p]
	status_filter = request.GET.get('status', 'current')  # current, former, all

	# Base queryset restricted by RLS before applying user filters
	# Exclude test/support accounts (materialized view is read-only)
	base_queryset = Demographics.objects.exclude(
		Q(first_name__icontains='support')
		| Q(first_name__iexact='sample', last_name__iexact='prospect')
		| Q(first_name__iregex=r'^(test|testing)$')
		| Q(last_name__iregex=r'^(test|testing)$')
		| Q(first_name__iexact='Bee', last_name__iexact='Rosemary')
	)
	if rls_active:
		if allowed_names:
			base_queryset = base_queryset.filter(property_name__in=allowed_names)
		else:
			base_queryset = base_queryset.none()

	# Distinct properties available to the user (respecting RLS)
	all_properties = base_queryset.values_list('property_name', flat=True).distinct().order_by('property_name')

	queryset = base_queryset
	# Apply property filter (only allow properties within the permitted set)
	if property_filter:
		if rls_active and allowed_names:
			allowed_name_set = set(allowed_names)
			property_filter = [prop for prop in property_filter if prop in allowed_name_set]
		queryset = queryset.filter(property_name__in=property_filter)

	# Apply status filter
	if status_filter == 'current':
		queryset = queryset.filter(lease_level_occupancy_status__icontains='Current')
	elif status_filter == 'former':
		queryset = queryset.filter(lease_level_occupancy_status__icontains='Former')

	# Calculate key metrics
	total_residents = queryset.values('resident_member_id').distinct().count()
	
	# Age statistics (age is now IntegerField)
	age_stats = queryset.filter(age__isnull=False, age__gt=0, age__lte=99).aggregate(
		avg_age=Avg('age'),
		min_age=Min('age'),
		max_age=Max('age')
	)
	
	# Income statistics (now DecimalField - can aggregate directly)
	income_stats = queryset.filter(
		current_employment_estimated_annual_income__isnull=False,
		current_employment_estimated_annual_income__gt=0,
		current_employment_estimated_annual_income__lte=5000000,
	).aggregate(
		avg_income=Avg('current_employment_estimated_annual_income'),
		min_income=Min('current_employment_estimated_annual_income'),
		max_income=Max('current_employment_estimated_annual_income'),
		total_estimated_income=Sum('current_employment_estimated_annual_income')
	)
	
	# Gender distribution
	gender_dist = queryset.filter(
		gender__isnull=False
	).exclude(gender='').values('gender').annotate(
		count=Count('site_id_property_unit_number')
	).order_by('-count')
	
	# Age distribution (buckets) - age is now integer
	age_buckets = {}
	try:
		qs_with_age = queryset.filter(age__isnull=False)
		age_buckets = {
			'18-25': qs_with_age.filter(age__gte=18, age__lte=25).count(),
			'26-35': qs_with_age.filter(age__gte=26, age__lte=35).count(),
			'36-45': qs_with_age.filter(age__gte=36, age__lte=45).count(),
			'46-55': qs_with_age.filter(age__gte=46, age__lte=55).count(),
			'56-65': qs_with_age.filter(age__gte=56, age__lte=65).count(),
			'66+': qs_with_age.filter(age__gte=66).count(),
		}
	except Exception:
		age_buckets = {'18-25': 0, '26-35': 0, '36-45': 0, '46-55': 0, '56-65': 0, '66+': 0}
	
	# Employment status
	employment_data = {
		'employed': queryset.filter(current_employment_name__isnull=False).exclude(current_employment_name='').count(),
		'income_reported': queryset.filter(current_employment_estimated_annual_income__isnull=False).count(),
	}
	
	# Marital status distribution
	marital_dist = queryset.filter(
		marital_status__isnull=False
	).exclude(marital_status='').values('marital_status').annotate(
		count=Count('site_id_property_unit_number')
	).order_by('-count')
	
	# Ethnicity distribution
	ethnicity_dist = queryset.filter(
		ethnicity__isnull=False
	).exclude(ethnicity='').values('ethnicity').annotate(
		count=Count('site_id_property_unit_number')
	).order_by('-count')
	
	# Income ranges (income is now DecimalField)
	income_ranges = {}
	try:
		qs_with_income = queryset.filter(current_employment_estimated_annual_income__isnull=False)
		income_ranges = {
			'<30k': qs_with_income.filter(current_employment_estimated_annual_income__lt=30000).count(),
			'30k-50k': qs_with_income.filter(current_employment_estimated_annual_income__gte=30000, current_employment_estimated_annual_income__lt=50000).count(),
			'50k-75k': qs_with_income.filter(current_employment_estimated_annual_income__gte=50000, current_employment_estimated_annual_income__lt=75000).count(),
			'75k-100k': qs_with_income.filter(current_employment_estimated_annual_income__gte=75000, current_employment_estimated_annual_income__lt=100000).count(),
			'100k+': qs_with_income.filter(current_employment_estimated_annual_income__gte=100000).count(),
		}
	except Exception:
		income_ranges = {'<30k': 0, '30k-50k': 0, '50k-75k': 0, '75k-100k': 0, '100k+': 0}
	
	# Lease signer vs occupant
	resident_types = {
		'lease_signers': queryset.filter(lease_signer='Yes').count(),
		'occupants': queryset.filter(occupant='Yes').count(),
		'co_signers': queryset.filter(co_signer='Yes').count(),
		'guarantors': queryset.filter(guarantor='Yes').count(),
	}
	
	# Screening history
	# Criminal history: from demographics background check data
	_s_criminal = queryset.filter(criminal_history='Yes').count()

	# Eviction, broken lease, sued for rent: sourced from actual lease move-out
	# records in analytics.fact_lease (more accurate than screening form fields)
	from django.db import connection as _conn
	_prop_names = list(queryset.values_list('property_name', flat=True).distinct())
	with _conn.cursor() as _cur:
		if _prop_names:
			_placeholders = ','.join(['%s'] * len(_prop_names))
			_cur.execute(f"""
				SELECT
					SUM(CASE WHEN fl.move_out_reason ILIKE '%%evict%%' THEN 1 ELSE 0 END),
					SUM(CASE WHEN fl.move_out_reason ILIKE '%%skip%%'
					          OR fl.move_out_reason ILIKE '%%abandon%%' THEN 1 ELSE 0 END),
					SUM(CASE WHEN fl.move_out_reason ILIKE '%%sued%%'
					          OR fl.move_out_reason ILIKE '%%non-pay%%'
					          OR fl.move_out_reason ILIKE '%%nonpay%%' THEN 1 ELSE 0 END)
				FROM analytics.fact_lease fl
				JOIN analytics.dim_unit du ON fl.site_id_property_unit_number = du.site_id_property_unit_number
				WHERE du.property_name IN ({_placeholders})
			""", _prop_names)
			_row = _cur.fetchone()
			_s_evicted = int(_row[0] or 0)
			_s_broken  = int(_row[1] or 0)
			_s_sued    = int(_row[2] or 0)
		else:
			# No property filter — count across full portfolio
			_cur.execute("""
				SELECT
					SUM(CASE WHEN move_out_reason ILIKE '%%evict%%' THEN 1 ELSE 0 END),
					SUM(CASE WHEN move_out_reason ILIKE '%%skip%%'
					          OR move_out_reason ILIKE '%%abandon%%' THEN 1 ELSE 0 END),
					SUM(CASE WHEN move_out_reason ILIKE '%%sued%%'
					          OR move_out_reason ILIKE '%%non-pay%%'
					          OR move_out_reason ILIKE '%%nonpay%%' THEN 1 ELSE 0 END)
				FROM analytics.fact_lease
				WHERE move_out_reason IS NOT NULL
			""")
			_row = _cur.fetchone()
			_s_evicted = int(_row[0] or 0)
			_s_broken  = int(_row[1] or 0)
			_s_sued    = int(_row[2] or 0)

	_base = total_residents or 1  # avoid div/0
	# For screening rates use fact_lease total as denominator
	screening_stats = {
		'criminal_history':      _s_criminal,
		'evicted':               _s_evicted,
		'sued_rent':             _s_sued,
		'broken_lease':          _s_broken,
		'criminal_history_rate': round(_s_criminal / _base * 100, 2),
		'evicted_rate':          round(_s_evicted   / _base * 100, 2),
		'sued_rent_rate':        round(_s_sued      / _base * 100, 2),
		'broken_lease_rate':     round(_s_broken    / _base * 100, 2),
	}
	
	# Unit count for single-property subtitle — latest snapshot from lease trend data
	selected_unit_count = None
	if len(property_filter) == 1:
		from dashboard.models import OlympusLeaseTrendAnalysis
		_unit_row = (
			OlympusLeaseTrendAnalysis.objects
			.filter(property_name=property_filter[0], total_units__gt=0)
			.order_by('-snapshotdate')
			.values('total_units')
			.first()
		)
		if _unit_row:
			selected_unit_count = _unit_row['total_units']
	
	# Avg annual income by property (top 20, excludes garbage data)
	income_by_property = list(
		queryset.filter(
			current_employment_estimated_annual_income__gt=0,
			current_employment_estimated_annual_income__lte=5000000,
			property_name__isnull=False,
		).exclude(property_name='')
		.values('property_name')
		.annotate(avg_income=Avg('current_employment_estimated_annual_income'))
		.order_by('-avg_income')[:20]
	)

	# Average ledger balance (only positive — amounts owed)
	avg_balance = queryset.filter(
		ledger_balance__isnull=False,
		ledger_balance__gt=0,
	).aggregate(
		avg_balance=Avg('ledger_balance')
	)

	# Top employers (exclude blanks and corporate placeholders)
	top_employers = list(
		queryset.filter(
			current_employment_name__isnull=False,
		).exclude(current_employment_name='')
		.exclude(current_employment_name__startswith='*')
		.values('current_employment_name')
		.annotate(count=Count('resident_member_id'))
		.order_by('-count')[:15]
	)

	top_employers_chart = {
		'labels': [r['current_employment_name'] for r in top_employers],
		'datasets': [{
			'label': 'Employees',
			'data': [r['count'] for r in top_employers],
			'backgroundColor': '#0B3A3F',
			'borderColor': '#0B3A3F',
			'borderRadius': 4,
			'borderSkipped': False,
		}]
	}

	# Prepare chart data
	age_chart_data = {
		'labels': list(age_buckets.keys()),
		'datasets': [{
			'label': 'Residents by Age Group',
			'data': list(age_buckets.values()),
			'backgroundColor': '#59E6F6',
			'borderColor': '#0E555A',
			'borderWidth': 2
		}]
	}
	
	gender_chart_data = {
		'labels': [g['gender'] for g in gender_dist],
		'datasets': [{
			'label': 'Gender Distribution',
			'data': [g['count'] for g in gender_dist],
			'backgroundColor': ['#59E6F6', '#C69A58', '#0E555A', '#95A3B3'],
			'borderWidth': 2
		}]
	}
	
	income_chart_data = {
		'labels': list(income_ranges.keys()),
		'datasets': [{
			'label': 'Income Distribution',
			'data': list(income_ranges.values()),
			'backgroundColor': '#C69A58',
			'borderColor': '#0E555A',
			'borderWidth': 2
		}]
	}
	
	# Prepare chart data
	age_chart_data = {
		'labels': list(age_buckets.keys()),
		'datasets': [{
			'label': 'Residents by Age Group',
			'data': list(age_buckets.values()),
			'backgroundColor': '#59E6F6',
			'borderColor': '#0E555A',
			'borderWidth': 2
		}]
	}
	
	gender_chart_data = {
		'labels': [g['gender'] for g in gender_dist],
		'datasets': [{
			'label': 'Gender Distribution',
			'data': [g['count'] for g in gender_dist],
			'backgroundColor': ['#59E6F6', '#C69A58', '#0E555A', '#95A3B3'],
			'borderWidth': 2
		}]
	}
	
	income_chart_data = {
		'labels': list(income_ranges.keys()),
		'datasets': [{
			'label': 'Income Distribution',
			'data': list(income_ranges.values()),
			'backgroundColor': '#C69A58',
			'borderColor': '#0E555A',
			'borderWidth': 2
		}]
	}
	
	# Avg income by property chart data
	income_by_prop_chart = {
		'labels': [r['property_name'] for r in income_by_property],
		'datasets': [{
			'label': 'Avg Annual Income',
			'data': [round(float(r['avg_income'])) for r in income_by_property],
			'backgroundColor': '#273B56',
			'borderColor': '#273B56',
			'borderRadius': 4,
			'borderSkipped': False,
		}]
	}

	# Get resident data for table (limit to 100 records for performance)
	resident_data = queryset.select_related().only(
		'property_name', 'first_name', 'last_name', 'age', 'gender',
		'marital_status', 'ethnicity', 'current_employment_name',
		'current_employment_estimated_annual_income', 'lease_level_occupancy_status',
		'lease_start_date', 'lease_end_date', 'ledger_balance',
		'lease_signer', 'occupant'
	)[:100]
	
	context = {
		'total_residents': total_residents,
		'age_stats': age_stats,
		'income_stats': income_stats,
		'gender_dist': gender_dist,
		'marital_dist': marital_dist,
		'ethnicity_dist': ethnicity_dist,
		'employment_data': employment_data,
		'resident_types': resident_types,
		'screening_stats': screening_stats,
		'selected_unit_count': selected_unit_count,
		'avg_balance': avg_balance,
		'age_chart_json': json.dumps(age_chart_data),
		'gender_chart_json': json.dumps(gender_chart_data),
		'income_chart_json': json.dumps(income_chart_data),
		'income_by_prop_json': json.dumps(income_by_prop_chart),
		'top_employers_json': json.dumps(top_employers_chart),
		'all_properties': list(all_properties),
		'selected_properties': property_filter,
		'status_filter': status_filter,
		'resident_data': resident_data,
		'rls_active': rls_active,
		'allowed_property_numbers': allowed_numbers,
		'allowed_property_names': allowed_names,
		'no_property_access': no_property_access,
	}

	context = _apply_sso_context(context, request)
	return render(request, 'dashboard/demographics.html', context)


@login_required
def demographics_export_csv(request):
	"""Export filtered demographics data to CSV."""
	from dashboard.models import Demographics
	import csv
	from django.http import HttpResponse
	from datetime import datetime

	_apply_sso_context({}, request)
	allowed_numbers_raw, allowed_names_raw = _get_user_property_access(request)
	if allowed_numbers_raw is None and allowed_names_raw is None:
		allowed_numbers = []
		allowed_names = []
		rls_active = False
	else:
		allowed_numbers = sorted({int(num) for num in (allowed_numbers_raw or []) if isinstance(num, (int, str)) and str(num).strip().isdigit()})
		allowed_names = sorted({str(name).strip() for name in (allowed_names_raw or []) if str(name).strip()})
		rls_active = True
	no_property_access = rls_active and not (allowed_numbers or allowed_names)

	if no_property_access:
		return HttpResponse('You do not have access to demographics data.', status=403)

	# Get filter parameters (same as main view)
	property_filter = [p for p in request.GET.getlist('property') if p]
	status_filter = request.GET.get('status', 'all')

	# Base queryset respecting RLS constraints
	queryset = Demographics.objects.all()
	if rls_active:
		if allowed_names:
			queryset = queryset.filter(property_name__in=allowed_names)
		else:
			queryset = queryset.none()

	# Apply property filter (restrict to allowed set)
	if property_filter:
		if rls_active and allowed_names:
			allowed_name_set = set(allowed_names)
			property_filter = [prop for prop in property_filter if prop in allowed_name_set]
		if property_filter:
			queryset = queryset.filter(property_name__in=property_filter)
		else:
			queryset = queryset.none()

	# Apply status filter
	if status_filter == 'current':
		queryset = queryset.filter(lease_level_occupancy_status__icontains='Current')
	elif status_filter == 'former':
		queryset = queryset.filter(lease_level_occupancy_status__icontains='Former')

	# Limit selected fields to avoid referencing unmanaged columns
	field_names = [
		'property_name',
		'site_id_property_unit_number',
		'unit_number',
		'first_name',
		'last_name',
		'age',
		'gender',
		'marital_status',
		'ethnicity',
		'current_employment_name',
		'current_employment_estimated_annual_income',
		'lease_signer',
		'occupant',
		'lease_start_date',
		'lease_end_date',
		'lease_level_occupancy_status',
		'ledger_balance',
		'criminal_history',
		'has_been_evicted',
		'has_been_sued_for_rent',
		'has_broken_lease',
	]
	queryset = queryset.only(*field_names)

	# Create CSV response
	response = HttpResponse(content_type='text/csv')
	timestamp = datetime.now().strftime('%Y%m%d_%H%M%S')
	filename = f'demographics_export_{timestamp}.csv'
	response['Content-Disposition'] = f'attachment; filename="{filename}"'

	writer = csv.writer(response)
	writer.writerow([
		'Property Name',
		'Site ID',
		'Unit Number',
		'First Name',
		'Last Name',
		'Age',
		'Gender',
		'Marital Status',
		'Ethnicity',
		'Employment Name',
		'Annual Income',
		'Lease Signer',
		'Occupant',
		'Lease Start Date',
		'Lease End Date',
		'Occupancy Status',
		'Ledger Balance',
		'Criminal History',
		'Evicted',
		'Sued for Rent',
		'Broken Lease',
	])

	for record in queryset.iterator():
		writer.writerow([
			record.property_name or '',
			record.site_id_property_unit_number or '',
			record.unit_number or '',
			record.first_name or '',
			record.last_name or '',
			record.age or '',
			record.gender or '',
			record.marital_status or '',
			record.ethnicity or '',
			record.current_employment_name or '',
			record.current_employment_estimated_annual_income or '',
			record.lease_signer or '',
			record.occupant or '',
			record.lease_start_date or '',
			record.lease_end_date or '',
			record.lease_level_occupancy_status or '',
			record.ledger_balance or '',
			record.criminal_history or '',
			record.has_been_evicted or '',
			record.has_been_sued_for_rent or '',
			record.has_broken_lease or '',
		])

	return response


def renewal_conversion_export(request):
	"""Export renewal/expiration data from fact_lease_expiration_renewal as CSV.

	Respects the same dashboard filters (investor, regional_manager, community,
	period_mode, period_month) and RLS property access controls.
	Filters by lease_end_date for the selected month(s).
	"""
	import csv, calendar, re
	from django.http import HttpResponse
	from django.db import connection
	from datetime import datetime

	_apply_sso_context({}, request)
	allowed_property_numbers, allowed_property_names = _get_user_property_access(request)

	# Resolve filters to property_numbers (same logic as the KPI card)
	_filter_qs = OlympusLeaseKpisTrendMonthly.objects.all()
	if allowed_property_numbers is not None:
		_filter_qs = _filter_qs.filter(property_number__in=(allowed_property_numbers or []))
	elif allowed_property_names is not None:
		_filter_qs = _filter_qs.filter(property_name__in=(allowed_property_names or []))

	inv_list = request.GET.getlist('investor')
	regional_list = request.GET.getlist('regional_manager')
	community_list = request.GET.getlist('community')
	if community_list and community_list[0]:
		_filter_qs = _filter_qs.filter(property_name__in=community_list)
	if inv_list and inv_list[0]:
		_filter_qs = _filter_qs.filter(investor__in=inv_list)
	if regional_list and regional_list[0]:
		_filter_qs = _filter_qs.filter(regional_area_manager__in=regional_list)
	_prop_nums = list(_filter_qs.values_list('property_number', flat=True).distinct())

	rc_where = []
	rc_params = []
	if _prop_nums:
		placeholders = ','.join(['%s'] * len(_prop_nums))
		rc_where.append(f"SPLIT_PART(r.site_id_property_unit_number, '-', 2)::int IN ({placeholders})")
		rc_params.extend(_prop_nums)

	# ── Period / month filter on lease_end_date ──
	period_mode = request.GET.get('period_mode', '')
	period_months = request.GET.getlist('period_month')
	period_quarters = request.GET.getlist('period_quarter')
	period_years = request.GET.getlist('period_year')

	date_clauses = []
	if period_mode == 'month' and period_months:
		for pm in period_months:
			mm = re.match(r'([A-Za-z]{3})[- ](\d{4})', pm)
			if mm:
				mon_abbr, yr = mm.groups()
				try:
					mon_num = list(calendar.month_abbr).index(mon_abbr)
					date_clauses.append(f"(EXTRACT(MONTH FROM r.lease_end_date) = %s AND EXTRACT(YEAR FROM r.lease_end_date) = %s)")
					rc_params.extend([mon_num, int(yr)])
				except Exception:
					pass
	elif period_mode == 'quarter' and period_quarters:
		for pq in period_quarters:
			parts = re.split('[-_]', pq)
			qpart = parts[0].upper()
			yr = parts[-1]
			try:
				qnum = int(re.sub('[^0-9]', '', qpart))
				start_month = (qnum - 1) * 3 + 1
				for m in range(start_month, start_month + 3):
					date_clauses.append(f"(EXTRACT(MONTH FROM r.lease_end_date) = %s AND EXTRACT(YEAR FROM r.lease_end_date) = %s)")
					rc_params.extend([m, int(yr)])
			except Exception:
				pass
	elif period_mode == 'year' and period_years:
		for py in period_years:
			if py and py != 'all' and py.isdigit():
				date_clauses.append(f"EXTRACT(YEAR FROM r.lease_end_date) = %s")
				rc_params.append(int(py))

	rc_where.append("r.import_type = 'Current'")
	if date_clauses:
		rc_where.append(f"({' OR '.join(date_clauses)})")

	where_sql = f"WHERE {' AND '.join(rc_where)}" if rc_where else ""

	sql = f"""
		WITH prop AS (
			SELECT DISTINCT ON (property_number) property_number, property_name
			FROM analytics.dim_info_property
			WHERE property_number IS NOT NULL
			ORDER BY property_number, modified_date DESC NULLS LAST
		)
		SELECT d.property_name,
		       r.site_id_property_unit_number,
		       r.floor_plan,
		       r.name,
		       r.actual_rent::numeric,
		       r.other_billings::numeric,
		       r.last_increase,
		       r.last_increase_amount::numeric,
		       r.move_in_date,
		       r.lease_end_date,
		       r.decision,
		       r.new_lease_start_date,
		       r.new_lease_end_date,
		       r.new_lease_term,
		       r.new_rent::numeric,
		       r.new_other_billings::numeric,
		       r.leasing_consultant,
		       r.insert_date
		FROM analytics.fact_lease_expiration_renewal r
		LEFT JOIN prop d ON d.property_number = SPLIT_PART(r.site_id_property_unit_number, '-', 2)::int
		{where_sql}
		ORDER BY d.property_name, r.lease_end_date
	"""

	try:
		with connection.cursor() as cur:
			cur.execute(sql, rc_params)
			rows = cur.fetchall()
	except Exception as exc:
		print(f'[RENEWAL_EXPORT] failed: {exc}')
		return HttpResponse('Failed to export renewal data.', status=500)

	response = HttpResponse(content_type='text/csv')
	timestamp = datetime.now().strftime('%Y%m%d_%H%M%S')
	response['Content-Disposition'] = f'attachment; filename="renewal_conversion_{timestamp}.csv"'

	writer = csv.writer(response)
	writer.writerow([
		'Property Name', 'Site ID / Unit', 'Floor Plan', 'Resident Name',
		'Actual Rent', 'Other Billings', 'Last Increase Date', 'Last Increase Amount',
		'Move In Date', 'Lease End Date', 'Decision',
		'New Lease Start', 'New Lease End', 'New Lease Term',
		'New Rent', 'New Other Billings', 'Leasing Consultant', 'Insert Date',
	])
	for row in rows:
		writer.writerow([v if v is not None else '' for v in row])

	return response


# ─────────────────────────────────────────────────────────────────────────────
# Renewal Tracking Drillthrough
# ─────────────────────────────────────────────────────────────────────────────

ROAR_CTE = '''
WITH latest_snapshot AS (
    SELECT insert_date::date AS max_date
    FROM analytics.fact_unit_renewel_offer_analysis_snapshot
    WHERE insert_date::date >= CURRENT_DATE - INTERVAL '7 days'
    GROUP BY insert_date::date
    ORDER BY COUNT(DISTINCT site_id_property_unit_number) DESC, insert_date::date DESC
    LIMIT 1
),
prop AS (
    SELECT DISTINCT ON (property_number) property_number, property_name
    FROM analytics.dim_info_property
    WHERE property_number IS NOT NULL
    ORDER BY property_number, modified_date DESC NULLS LAST
),
roar_pivoted AS (
    SELECT
        r."Property_Name",
        SPLIT_PART(r.site_id_property_unit_number, '-', 2)::int AS property_number,
        r.site_id_property_unit_number,
        r."Floor_Plan",
        r."Unit_Type",
        r."Current_Lease_Expiration",
        MAX(r."Current_Lease_Effective Rent") AS current_effective_rent,
        MAX(r."Current_Lease_Term") AS current_lease_term,
        MAX(CASE WHEN r."Term" = '12' THEN r."Renewal_Offers_Rent" END) AS offer_12_month,
        MAX(CASE WHEN r."Term" = 'MTM' THEN r."Renewal_Offers_Rent" END) AS offer_mtm,
        MIN(r."Renewal_Offers_Rent") AS best_rate
    FROM analytics.fact_unit_renewel_offer_analysis_snapshot r, latest_snapshot ls
    WHERE r.insert_date::date = ls.max_date
    GROUP BY r."Property_Name", r.site_id_property_unit_number,
             r."Floor_Plan", r."Unit_Type", r."Current_Lease_Expiration"
)
'''

RENEWAL_TRACKING_PAGE_SIZE = 100


def _build_renewal_tracking_filters(request):
	"""Resolve filter parameters and build WHERE clauses for renewal tracking."""
	from datetime import date
	from dateutil.relativedelta import relativedelta

	community_list = request.GET.getlist('community')
	investor_list = request.GET.getlist('investor')
	regional_list = request.GET.getlist('regional_manager')
	floor_plan_list = request.GET.getlist('floor_plan')
	decision_list = request.GET.getlist('decision')
	expiry_start = request.GET.get('expiry_start', '')
	expiry_end = request.GET.get('expiry_end', '')

	# Default expiry range: current month through +2 months
	if not expiry_start and not expiry_end:
		today = date.today()
		expiry_start = today.replace(day=1).isoformat()
		expiry_end = (today.replace(day=1) + relativedelta(months=3) - relativedelta(days=1)).isoformat()

	# Resolve property filters to property_numbers via KPI table (exclude LivCor)
	_filter_qs = OlympusLeaseKpisTrendMonthly.objects.exclude(
		investor__iexact='BLACKSTONE/LIVCOR'
	).exclude(investor__iexact='Livcor')
	_apply_sso_context({}, request)
	allowed_property_numbers, allowed_property_names = _get_user_property_access(request)
	if allowed_property_numbers is not None:
		_filter_qs = _filter_qs.filter(property_number__in=(allowed_property_numbers or []))
	elif allowed_property_names is not None:
		_filter_qs = _filter_qs.filter(property_name__in=(allowed_property_names or []))
	if community_list and community_list[0]:
		_filter_qs = _filter_qs.filter(property_name__in=community_list)
	if investor_list and investor_list[0]:
		_filter_qs = _filter_qs.filter(investor__in=investor_list)
	if regional_list and regional_list[0]:
		_filter_qs = _filter_qs.filter(regional_area_manager__in=regional_list)
	_prop_nums = list(_filter_qs.values_list('property_number', flat=True).distinct())

	where_clauses = []
	params = []

	# Property number filter (RLS + user filters combined)
	if _prop_nums:
		ph = ','.join(['%s'] * len(_prop_nums))
		where_clauses.append(f"rp.property_number IN ({ph})")
		params.extend(_prop_nums)
	elif allowed_property_numbers is not None or allowed_property_names is not None:
		# RLS active but no matching properties
		where_clauses.append('1=0')

	if floor_plan_list and floor_plan_list[0]:
		ph = ','.join(['%s'] * len(floor_plan_list))
		where_clauses.append(f'rp."Floor_Plan" IN ({ph})')
		params.extend(floor_plan_list)
	if decision_list and decision_list[0]:
		ph = ','.join(['%s'] * len(decision_list))
		where_clauses.append(f'ler.decision IN ({ph})')
		params.extend(decision_list)
	if expiry_start:
		where_clauses.append('rp."Current_Lease_Expiration" >= %s')
		params.append(expiry_start)
	if expiry_end:
		where_clauses.append('rp."Current_Lease_Expiration" <= %s')
		params.append(expiry_end)

	where_sql = (' AND '.join(where_clauses)) if where_clauses else '1=1'

	return {
		'where_sql': where_sql,
		'params': params,
		'filters': {
			'community': community_list,
			'investor': investor_list,
			'regional_manager': regional_list,
			'floor_plan': floor_plan_list,
			'decision': decision_list,
			'expiry_start': expiry_start,
			'expiry_end': expiry_end,
		},
		'prop_nums': _prop_nums,
	}


@login_required
def renewal_tracking_drillthrough(request):
	"""Renewal Tracking drillthrough -- unit-level renewal offer analysis from ROAR snapshot."""
	import json
	from django.db import connection
	from django.urls import reverse
	from urllib.parse import urlencode

	ctx = _apply_sso_context({}, request)
	flt = _build_renewal_tracking_filters(request)
	where_sql = flt['where_sql']
	params = flt['params']
	filters = flt['filters']
	prop_nums = flt.get('prop_nums', [])

	with connection.cursor() as cur:
		# ── 1. Metrics ──
		metrics_sql = ROAR_CTE + f"""
		SELECT
			COUNT(*) AS total_units,
			AVG(rp.current_effective_rent) AS avg_eff_rent,
			AVG(rp.offer_12_month) AS avg_12mo_offer,
			AVG(CASE WHEN ler.new_rent IS NOT NULL AND ler.actual_rent IS NOT NULL
				THEN ler.new_rent::numeric - ler.actual_rent::numeric
				ELSE NULL END) AS avg_inc_dollar,
			AVG(CASE WHEN ler.new_rent IS NOT NULL AND ler.actual_rent IS NOT NULL AND ler.actual_rent::numeric > 0
				THEN (ler.new_rent::numeric - ler.actual_rent::numeric) / ler.actual_rent::numeric * 100
				ELSE NULL END) AS avg_inc_pct
		FROM roar_pivoted rp
		LEFT JOIN prop d ON d.property_number = rp.property_number
		LEFT JOIN analytics.fact_lease_expiration_renewal ler
			ON ler.site_id_property_unit_number = rp.site_id_property_unit_number
			AND ler.import_type = 'Current'
			AND ler.lease_end_date = rp."Current_Lease_Expiration"
		WHERE {where_sql}
		"""
		cur.execute(metrics_sql, params)
		m = cur.fetchone()
		total_units = m[0] or 0

		# Renewal rate from decision data
		rate_sql = ROAR_CTE + f"""
		SELECT
			COUNT(*) AS total,
			COUNT(*) FILTER (WHERE ler.decision = 'Renewed') AS renewed
		FROM roar_pivoted rp
		LEFT JOIN prop d ON d.property_number = rp.property_number
		LEFT JOIN analytics.fact_lease_expiration_renewal ler
			ON ler.site_id_property_unit_number = rp.site_id_property_unit_number
			AND ler.import_type = 'Current'
			AND ler.lease_end_date = rp."Current_Lease_Expiration"
		WHERE {where_sql}
		"""
		cur.execute(rate_sql, params)
		rate_row = cur.fetchone()
		renewed_count = rate_row[1] or 0
		renewal_rate = round(renewed_count / rate_row[0] * 100, 1) if rate_row[0] else 0

		# Full-year expirations from fact_lease (captures all historical + future expirations,
		# unlike ROAR which only has the current snapshot and misses already-expired units).
		_exp_start = filters.get('expiry_start', '')
		_yr = _exp_start[:4] if _exp_start else str(date.today().year)
		yr_start = f'{_yr}-01-01'
		yr_end = f'{_yr}-12-31'
		yr_fact_sql = """
			SELECT COUNT(*)
			FROM analytics.fact_lease_expiration_renewal ler
			WHERE ler.import_type = 'Current'
			  AND ler.lease_end_date >= %s AND ler.lease_end_date <= %s
		"""
		yr_params = [yr_start, yr_end]
		if prop_nums:
			_ph = ','.join(['%s'] * len(set(prop_nums)))
			yr_fact_sql += f" AND SPLIT_PART(ler.site_id_property_unit_number, '-', 2)::int IN ({_ph})"
			yr_params.extend(list(set(prop_nums)))
		cur.execute(yr_fact_sql, yr_params)
		full_year_expirations = cur.fetchone()[0] or 0
		exp_pct_of_year = round(total_units / full_year_expirations * 100, 1) if full_year_expirations else 0

		metrics = {
			'total_expirations': total_units,
			'renewal_rate': renewal_rate,
			'renewed_count': renewed_count,
			'avg_increase_dollar': round(float(m[3] or 0), 0),
			'avg_increase_pct': round(float(m[4] or 0), 1),
			'avg_current_eff_rent': round(float(m[1] or 0), 0),
			'avg_12_month_offer': round(float(m[2] or 0), 0),
			'full_year_expirations': full_year_expirations,
			'exp_pct_of_year': exp_pct_of_year,
		}

		# ── 2. Decision Distribution Chart ──
		# Unified query: fact_lease + ler as single source (no ROAR dependency for counts).
		# Priority: Transfer > Skip > Eviction > Notice Given > ET > ler decision > Unknown
		_fl_where = []
		_fl_params = []
		if prop_nums:
			_ph = ','.join(['%s'] * len(set(prop_nums)))
			_fl_where.append(f"SPLIT_PART(fl.site_id_property_unit_number, '-', 2)::int IN ({_ph})")
			_fl_params.extend(list(set(prop_nums)))
		if filters.get('expiry_start'):
			_fl_where.append("fl.lease_end_date >= %s")
			_fl_params.append(filters['expiry_start'])
		if filters.get('expiry_end'):
			_fl_where.append("fl.lease_end_date <= %s")
			_fl_params.append(filters['expiry_end'])
		_fl_where_sql = ' AND '.join(_fl_where) if _fl_where else '1=1'

		_unified_decision_sql = f"""
		SELECT
			CASE
				WHEN fl.move_out_reason ILIKE '%%transfer%%'
				     AND fl.move_out_reason NOT ILIKE '%%employment transfer%%'
				     AND fl.move_out_reason NOT ILIKE '%%military transfer%%'
				     AND fl.move_out_reason NOT ILIKE '%%job transfer%%'
				     AND fl.move_out_reason NOT ILIKE '%%work transfer%%'
				     AND fl.move_out_reason NOT ILIKE '%%transfer for work%%'
				     AND fl.move_out_reason NOT ILIKE '%%transferring for work%%'
				     THEN 'Transferring'
				WHEN (fl.move_out_reason ILIKE '%%skip%%' OR fl.move_out_reason ILIKE '%%abandon%%')
				     AND COALESCE(fl.moved_out_date, fl.scheduled_move_out) IS NOT NULL
				     AND COALESCE(fl.moved_out_date, fl.scheduled_move_out) < fl.lease_end_date
				     THEN 'Skip'
				WHEN fl.move_out_reason ILIKE '%%evict%%' THEN 'Eviction'
				WHEN fl.notice_given_date IS NOT NULL THEN 'Notice Given'
				WHEN COALESCE(fl.moved_out_date, fl.scheduled_move_out) IS NOT NULL
				     AND DATE_TRUNC('month', COALESCE(fl.moved_out_date, fl.scheduled_move_out)) < DATE_TRUNC('month', fl.lease_end_date)
				     THEN 'Early Termination'
				WHEN COALESCE(fl.moved_out_date, fl.scheduled_move_out) IS NOT NULL
				     AND COALESCE(fl.moved_out_date, fl.scheduled_move_out) < fl.lease_end_date
				     THEN 'Notice Given'
				WHEN fl.moved_out_date IS NOT NULL THEN 'Notice Given'
				WHEN ler.decision = 'Renewed' THEN 'Renewed'
				WHEN ler.decision = 'Vacating' THEN 'Notice Given'
				WHEN ler.decision IN ('Transferring', 'Transfer') THEN 'Transferring'
				WHEN ler.decision = 'MTM' THEN 'MTM'
				WHEN ler.decision IS NOT NULL THEN ler.decision
				ELSE 'Unknown'
			END AS category,
			COUNT(DISTINCT fl.site_id_property_unit_number) AS cnt
		FROM analytics.fact_lease fl
		LEFT JOIN analytics.fact_lease_expiration_renewal ler
			ON ler.site_id_property_unit_number = fl.site_id_property_unit_number
			AND ler.import_type = 'Current'
			AND ler.lease_end_date = fl.lease_end_date
		WHERE {_fl_where_sql}
		  AND fl.occupancy_status IN ('Current resident', 'Former resident')
		GROUP BY category
		ORDER BY cnt DESC
		"""
		cur.execute(_unified_decision_sql, _fl_params)
		dec_rows = cur.fetchall()

		decision_chart = {
			'labels': [r[0] for r in dec_rows],
			'values': [r[1] for r in dec_rows],
		}
		total_units = sum(decision_chart['values'])
		metrics['total_expirations'] = total_units
		metrics['exp_pct_of_year'] = round(total_units / metrics['full_year_expirations'] * 100, 1) if metrics['full_year_expirations'] else 0

		# Build decision breakdown (YOY now uses KPI data, computed later)
		_dec_colors = {
			'Renewed': ('#D1FAE5', '#065F46'), 'Notice Given': ('#FEE2E2', '#991B1B'),
			'Vacating': ('#FEE2E2', '#991B1B'),
			'MTM': ('#DBEAFE', '#1E40AF'), 'Unknown': ('#F1F5F9', '#475569'),
			'Moved out': ('#FEF3C7', '#92400E'), 'Transferring': ('#EDE9FE', '#5B21B6'),
			'NTV': ('#FEE2E2', '#991B1B'), 'Renew': ('#D1FAE5', '#065F46'),
			'Transfer': ('#EDE9FE', '#5B21B6'), 'Pending': ('#FEF3C7', '#92400E'),
			'In Process Renewal': ('#FED7AA', '#9A3412'), 'Lease Break': ('#FECACA', '#991B1B'),
			'Early Termination': ('#FEF3C7', '#D97706'), 'Eviction': ('#FECACA', '#DC2626'),
			'Skip': ('#FEE2E2', '#DC2626'),
		}
		_dec_total = sum(decision_chart['values']) or 1
		decision_breakdown = []
		for l, c in zip(decision_chart['labels'], decision_chart['values']):
			cur_pct = round(c / _dec_total * 100, 1)
			entry = {
				'label': l, 'count': c,
				'pct': cur_pct,
				'bg': _dec_colors.get(l, ('#F1F5F9', '#475569'))[0],
				'fg': _dec_colors.get(l, ('#F1F5F9', '#475569'))[1],
			}
			decision_breakdown.append(entry)

		# ── 3. Floor Plan Comparison Chart ──
		fp_sql = ROAR_CTE + f"""
		SELECT
			rp."Floor_Plan",
			COUNT(*) AS cnt,
			ROUND(AVG(rp.current_effective_rent)) AS avg_current,
			ROUND(AVG(rp.offer_12_month)) AS avg_offer
		FROM roar_pivoted rp
		LEFT JOIN prop d ON d.property_number = rp.property_number
		LEFT JOIN analytics.fact_lease_expiration_renewal ler
			ON ler.site_id_property_unit_number = rp.site_id_property_unit_number
			AND ler.import_type = 'Current'
			AND ler.lease_end_date = rp."Current_Lease_Expiration"
		WHERE {where_sql}
			AND rp."Floor_Plan" IS NOT NULL AND rp.offer_12_month IS NOT NULL
		GROUP BY rp."Floor_Plan"
		HAVING COUNT(*) >= 3
		ORDER BY AVG(rp.current_effective_rent) DESC
		LIMIT 20
		"""
		cur.execute(fp_sql, params)
		fp_rows = cur.fetchall()
		floor_plan_chart = {
			'labels': [r[0] for r in fp_rows],
			'current': [int(r[2] or 0) for r in fp_rows],
			'offer': [int(r[3] or 0) for r in fp_rows],
		}

		# ── 4. Paginated Data Table (lazy-loaded) ──
		# Unit detail is NOT loaded on initial page render — loaded via AJAX when requested.
		_load_table = request.GET.get('load_table') == '1'
		page = int(request.GET.get('page', 1))
		offset = (page - 1) * RENEWAL_TRACKING_PAGE_SIZE
		total_count = 0
		total_pages = 1
		data_rows = []

		if _load_table:
			# Build fact_lease-based WHERE (same filters but using fl.* columns)
			_dt_where = []
			_dt_params = []
			if prop_nums:
				_ph = ','.join(['%s'] * len(set(prop_nums)))
				_dt_where.append(f"SPLIT_PART(fl.site_id_property_unit_number, '-', 2)::int IN ({_ph})")
				_dt_params.extend(list(set(prop_nums)))
			if filters.get('expiry_start'):
				_dt_where.append("fl.lease_end_date >= %s")
				_dt_params.append(filters['expiry_start'])
			if filters.get('expiry_end'):
				_dt_where.append("fl.lease_end_date <= %s")
				_dt_params.append(filters['expiry_end'])
			if request.GET.getlist('floor_plan') and request.GET.getlist('floor_plan')[0]:
				_fp = request.GET.getlist('floor_plan')
				_ph = ','.join(['%s'] * len(_fp))
				_dt_where.append(f"COALESCE(rp.\"Floor_Plan\", fl.floor_plan) IN ({_ph})")
				_dt_params.extend(_fp)
			if request.GET.getlist('decision') and request.GET.getlist('decision')[0]:
				_dec = request.GET.getlist('decision')
				_ph = ','.join(['%s'] * len(_dec))
				_dt_where.append(f"ler.decision IN ({_ph})")
				_dt_params.extend(_dec)
			_dt_where_sql = ' AND '.join(_dt_where) if _dt_where else '1=1'

			count_sql = ROAR_CTE + f"""
			SELECT COUNT(DISTINCT fl.site_id_property_unit_number)
			FROM analytics.fact_lease fl
			LEFT JOIN analytics.fact_lease_expiration_renewal ler
				ON ler.site_id_property_unit_number = fl.site_id_property_unit_number
				AND ler.import_type = 'Current'
				AND ler.lease_end_date = fl.lease_end_date
			LEFT JOIN roar_pivoted rp
				ON rp.site_id_property_unit_number = fl.site_id_property_unit_number
				AND rp."Current_Lease_Expiration" = fl.lease_end_date
			WHERE fl.occupancy_status IN ('Current resident', 'Former resident')
			  AND {_dt_where_sql}
			"""
			cur.execute(count_sql, _dt_params)
			total_count = cur.fetchone()[0]
			total_pages = max(1, (total_count + RENEWAL_TRACKING_PAGE_SIZE - 1) // RENEWAL_TRACKING_PAGE_SIZE)
			page = min(page, total_pages)

			data_sql = ROAR_CTE + f"""
			SELECT DISTINCT ON (fl.site_id_property_unit_number)
				COALESCE(d.property_name, rp."Property_Name") AS property_name,
				SPLIT_PART(fl.site_id_property_unit_number, '-', 3) AS unit,
				COALESCE(rp."Floor_Plan", fl.floor_plan) AS floor_plan,
				rp."Unit_Type",
				ler.name AS resident_name,
				ler.move_in_date,
				fl.moved_out_date,
				CASE WHEN ler.move_in_date IS NOT NULL
					THEN EXTRACT(YEAR FROM AGE(CURRENT_DATE, ler.move_in_date)) * 12
						+ EXTRACT(MONTH FROM AGE(CURRENT_DATE, ler.move_in_date))
					ELSE NULL END AS tenure_months,
				fl.lease_end_date AS "Current_Lease_Expiration",
				rp.current_effective_rent,
				ler.actual_rent::numeric AS actual_rent,
				rp.current_lease_term,
				rp.offer_12_month,
				ler.new_rent::numeric AS new_rent,
				ler.new_lease_term,
				CASE WHEN COALESCE(ler.new_rent::numeric, 0) = 0 AND rp.best_rate IS NOT NULL AND ler.actual_rent IS NOT NULL
					THEN rp.best_rate - ler.actual_rent::numeric
					WHEN COALESCE(ler.new_rent::numeric, 0) = 0 THEN NULL
					WHEN ler.actual_rent IS NOT NULL
					THEN ler.new_rent::numeric - ler.actual_rent::numeric
					ELSE NULL END AS dollar_increase,
				CASE WHEN COALESCE(ler.new_rent::numeric, 0) = 0 AND rp.best_rate IS NOT NULL AND ler.actual_rent IS NOT NULL AND ler.actual_rent::numeric > 0
					THEN ROUND((rp.best_rate - ler.actual_rent::numeric) / ler.actual_rent::numeric * 100, 1)
					WHEN COALESCE(ler.new_rent::numeric, 0) = 0 THEN NULL
					WHEN ler.actual_rent IS NOT NULL AND ler.actual_rent::numeric > 0
					THEN ROUND((ler.new_rent::numeric - ler.actual_rent::numeric) / ler.actual_rent::numeric * 100, 1)
					ELSE NULL END AS pct_increase,
				rp.best_rate,
				(SELECT r2."Term"
				 FROM analytics.fact_unit_renewel_offer_analysis_snapshot r2, latest_snapshot ls2
				 WHERE r2.site_id_property_unit_number = fl.site_id_property_unit_number
				   AND r2.insert_date::date = ls2.max_date
				   AND r2."Renewal_Offers_Rent" = rp.best_rate
				 LIMIT 1) AS best_rate_term,
				rp.offer_mtm,
				ler.last_increase,
				ler.last_increase_amount::numeric,
				ler.decision,
				fl.site_id_property_unit_number
			FROM analytics.fact_lease fl
			LEFT JOIN prop d ON d.property_number = SPLIT_PART(fl.site_id_property_unit_number, '-', 2)::int
			LEFT JOIN analytics.fact_lease_expiration_renewal ler
				ON ler.site_id_property_unit_number = fl.site_id_property_unit_number
				AND ler.import_type = 'Current'
				AND ler.lease_end_date = fl.lease_end_date
			LEFT JOIN roar_pivoted rp
				ON rp.site_id_property_unit_number = fl.site_id_property_unit_number
				AND rp."Current_Lease_Expiration" = fl.lease_end_date
			WHERE fl.occupancy_status IN ('Current resident', 'Former resident')
			  AND {_dt_where_sql}
			ORDER BY fl.site_id_property_unit_number, fl.lease_end_date DESC
			"""

			# Wrap to apply sorting and pagination
			data_sql = f"""
			SELECT * FROM ({data_sql}) sub
			ORDER BY property_name, "Current_Lease_Expiration"
			LIMIT %s OFFSET %s
			"""
			cur.execute(data_sql, _dt_params + [RENEWAL_TRACKING_PAGE_SIZE, offset])
			data_rows = cur.fetchall()

		# ── 5. Filter Options ──
		cur.execute("SELECT DISTINCT property_name FROM web_ai.olympus_lease_kpis_trend_monthly WHERE property_name IS NOT NULL AND property_name <> '' ORDER BY property_name")
		community_options = [r[0] for r in cur.fetchall()]
		cur.execute("SELECT DISTINCT investor FROM web_ai.olympus_lease_kpis_trend_monthly WHERE investor IS NOT NULL AND investor <> '' ORDER BY investor")
		investor_options = [r[0] for r in cur.fetchall()]
		cur.execute("SELECT DISTINCT regional_area_manager FROM web_ai.olympus_lease_kpis_trend_monthly WHERE regional_area_manager IS NOT NULL AND regional_area_manager <> '' ORDER BY regional_area_manager")
		regional_options = [r[0] for r in cur.fetchall()]

		fp_opts_sql = ROAR_CTE + """
		SELECT DISTINCT rp."Floor_Plan" FROM roar_pivoted rp
		WHERE rp."Floor_Plan" IS NOT NULL ORDER BY rp."Floor_Plan"
		"""
		cur.execute(fp_opts_sql)
		floor_plan_options = [r[0] for r in cur.fetchall()]

		cur.execute("SELECT DISTINCT decision FROM analytics.fact_lease_expiration_renewal WHERE import_type = 'Current' AND decision IS NOT NULL ORDER BY decision")
		decision_options = [r[0] for r in cur.fetchall()]

	# Load existing override data BEFORE formatting (needed for table columns)
	from dashboard.models import RenewalTrackingOverride
	_site_units = [row[23] for row in data_rows if len(row) > 23 and row[23]]
	overrides_map = {}
	if _site_units:
		for ov in RenewalTrackingOverride.objects.filter(site_id_property_unit_number__in=_site_units):
			key = f"{ov.site_id_property_unit_number}|{ov.lease_expiration.isoformat()}"
			overrides_map[key] = {
				'override_offer': str(ov.override_offer) if ov.override_offer is not None else '',
				'override_pct_increase': str(ov.override_pct_increase) if ov.override_pct_increase is not None else '',
				'contact_1': ov.contact_1 or '',
				'contact_2': ov.contact_2 or '',
				'contact_3': ov.contact_3 or '',
				'contact_4': ov.contact_4 or '',
				'actual_offer': str(ov.actual_offer) if ov.actual_offer is not None else '',
				'term_chosen': ov.term_chosen or '',
				'concession': ov.concession or '',
				'notes': ov.notes or '',
				'renewal_decision': ov.renewal_decision or '',
				'agent_assigned': ov.agent_assigned or '',
				'updated_by': ov.updated_by or '',
				'updated_at': ov.updated_at.strftime('%m/%d/%Y %I:%M %p') if ov.updated_at else '',
			}

	# Format table rows
	# Column indices: 0=Property, 1=Unit, 2=FloorPlan, 3=UnitType, 4=Resident,
	#   5=MoveIn, 6=MoveOut, 7=Tenure, 8=LeaseEnd, 9=CurrEffRent, 10=ActualRent, 11=CurrentTerm,
	#   12=12moOffer, 13=NewRent, 14=NewLeaseTerm, 15=$Inc, 16=%Inc,
	#   17=BestRate, 18=BestRateTerm, 19=MTM, 20=LastIncDate, 21=LastIncAmt, 22=Decision,
	#   23=site_id (hidden)
	#   Then overrides: 24=OverrideOffer, 25=Override%, 26=1stContact, 27=2ndContact, 28=3rdContact, 29=4thContact,
	#   30=ActualOffer, 31=TermChosen, 32=Concession, 33=Notes, 34=RenewalDecision, 35=AgentAssigned
	table_rows = []
	for row in data_rows:
		site_unit = row[23] if len(row) > 23 else ''
		lease_exp_raw = row[8]  # Current_Lease_Expiration (raw date)
		lease_exp_str = lease_exp_raw.strftime('%Y-%m-%d') if hasattr(lease_exp_raw, 'strftime') else str(lease_exp_raw) if lease_exp_raw else ''
		formatted = []
		for i, val in enumerate(row[:23]):
			if val is None:
				formatted.append('-')
			elif i in (5, 6, 8, 20):  # dates (MoveIn, MoveOut, LeaseEnd, LastIncDate)
				formatted.append(val.strftime('%m/%d/%Y') if hasattr(val, 'strftime') else str(val))
			elif i == 7:  # tenure (months → "Xy Zm")
				try:
					m = int(val)
					y, rm = divmod(m, 12)
					formatted.append(f'{y}y {rm}m' if y else f'{rm}m')
				except (ValueError, TypeError):
					formatted.append(str(val))
			elif i in (9, 10, 12, 13, 17, 19):  # currency
				try:
					formatted.append(f'${int(val):,}')
				except (ValueError, TypeError):
					formatted.append(str(val))
			elif i in (11, 14, 18):  # term columns (months)
				try:
					t = str(val).strip()
					if t.upper() == 'MTM':
						formatted.append('MTM')
					else:
						v = int(float(t))
						formatted.append(f'{v} mo' if v else '-')
				except (ValueError, TypeError):
					formatted.append(str(val))
			elif i in (15, 21):  # $ increase / last inc/dec amount
				try:
					v = int(val)
					formatted.append(f'+${v:,}' if v >= 0 else f'-${abs(v):,}')
				except (ValueError, TypeError):
					formatted.append(str(val))
			elif i == 16:  # % increase
				try:
					v = float(val)
					formatted.append(f'+{v:.1f}%' if v >= 0 else f'{v:.1f}%')
				except (ValueError, TypeError):
					formatted.append(str(val))
			else:
				formatted.append(str(val).strip() or '-')

		# Append 12 override columns (22-33)
		ov_key = f"{site_unit}|{lease_exp_str}" if site_unit else ''
		ov = overrides_map.get(ov_key, {})
		ov_offer = ov.get('override_offer', '')
		try:
			formatted.append(f'${int(float(ov_offer)):,}' if ov_offer else '-')
		except (ValueError, TypeError):
			formatted.append('-')
		ov_pct = ov.get('override_pct_increase', '')
		try:
			formatted.append(f'{float(ov_pct):.1f}%' if ov_pct else '-')
		except (ValueError, TypeError):
			formatted.append('-')
		formatted.append(ov.get('contact_1', '') or '-')
		formatted.append(ov.get('contact_2', '') or '-')
		formatted.append(ov.get('contact_3', '') or '-')
		formatted.append(ov.get('contact_4', '') or '-')
		ov_actual = ov.get('actual_offer', '')
		try:
			formatted.append(f'${int(float(ov_actual)):,}' if ov_actual else '-')
		except (ValueError, TypeError):
			formatted.append('-')
		formatted.append(ov.get('term_chosen', '') or '-')
		formatted.append(ov.get('concession', '') or '-')
		formatted.append(ov.get('notes', '') or '-')
		formatted.append(ov.get('renewal_decision', '') or '-')
		formatted.append(ov.get('agent_assigned', '') or '-')

		table_rows.append({'values': formatted, 'site_unit': site_unit or '', 'lease_exp': lease_exp_str})

	table_columns = [
		{'label': 'Property Name'},
		{'label': 'Unit'},
		{'label': 'Floor Plan'},
		{'label': 'Unit Type'},
		{'label': 'Resident'},
		{'label': 'Move-In'},
		{'label': 'Move-Out Date'},
		{'label': 'Tenure'},
		{'label': 'Lease End'},
		{'label': 'Current Eff. Rent'},
		{'label': 'Actual Rent'},
		{'label': 'Current Term'},
		{'label': '12-Mo Offer'},
		{'label': 'New Rent'},
		{'label': 'New Lease Term'},
		{'label': '$ Increase'},
		{'label': '% Increase'},
		{'label': 'Best Rate'},
		{'label': 'Best Rate Term'},
		{'label': 'MTM Offer'},
		{'label': 'Last Inc/Dec Date'},
		{'label': 'Last Inc/Dec Amt'},
		{'label': 'Decision'},
		{'label': 'Override Offer'},
		{'label': 'Override %'},
		{'label': '1st Contact'},
		{'label': '2nd Contact'},
		{'label': '3rd Contact'},
		{'label': '4th Contact'},
		{'label': 'Actual Offer'},
		{'label': 'Term Chosen'},
		{'label': 'Concession'},
		{'label': 'Notes'},
		{'label': 'Renewal Decision'},
		{'label': 'Agent Assigned'},
	]

	# Build pagination
	base_qs = request.GET.copy()
	base_qs.pop('page', None)
	base_url = request.path + '?' + base_qs.urlencode() + '&' if base_qs else request.path + '?'

	pagination = {
		'page': page,
		'total_pages': total_pages,
		'total_count': total_count,
		'start_index': offset + 1,
		'end_index': min(offset + RENEWAL_TRACKING_PAGE_SIZE, total_count),
		'has_prev': page > 1,
		'has_next': page < total_pages,
		'prev_url': f'{base_url}page={page - 1}' if page > 1 else '',
		'next_url': f'{base_url}page={page + 1}' if page < total_pages else '',
	}

	# Build filter blocks for the filter pane
	filter_blocks = [
		{'key': 'community', 'label': 'Property / Community', 'options': community_options, 'selected': filters.get('community', []), 'multi': True},
		{'key': 'investor', 'label': 'Investor', 'options': investor_options, 'selected': filters.get('investor', []), 'multi': True},
		{'key': 'regional_manager', 'label': 'Regional Manager', 'options': regional_options, 'selected': filters.get('regional_manager', []), 'multi': True},
		{'key': 'floor_plan', 'label': 'Floor Plan', 'options': floor_plan_options, 'selected': filters.get('floor_plan', []), 'multi': True},
		{'key': 'decision', 'label': 'Decision', 'options': decision_options, 'selected': filters.get('decision', []), 'multi': True},
	]

	export_qs = request.GET.copy()
	export_qs.pop('page', None)
	export_url = reverse('renewal_tracking_drillthrough_export') + ('?' + export_qs.urlencode() if export_qs else '')

	# ── Total units for selected properties (latest complete snapshot) ──
	if prop_nums:
		import datetime as _dt_mod
		_prop_set = list(set(prop_nums))
		# Find the best recent snapshot (most properties with occupancy data)
		_abs_latest = OlympusLeaseTrendAnalysis.objects.aggregate(
			latest=models.Max('snapshotdate'))['latest']
		_snap_date = _abs_latest
		if _abs_latest:
			_best = OlympusLeaseTrendAnalysis.objects.filter(
				snapshotdate__gte=_abs_latest - _dt_mod.timedelta(days=3),
				percentage_occupacy__gt=0,
			).values('snapshotdate').annotate(
				cnt=models.Count('property_number', distinct=True)
			).order_by('-cnt', '-snapshotdate').first()
			if _best:
				_snap_date = _best['snapshotdate']
		_active_qs = OlympusLeaseTrendAnalysis.objects.filter(
			property_number__in=_prop_set,
			snapshotdate=_snap_date,
			percentage_occupacy__gt=0,
		)
		_active_prop_count = _active_qs.values('property_number').distinct().count()
		total_property_units = _active_qs.aggregate(
			total=models.Sum('total_units'))['total'] or 0
	else:
		_active_prop_count = 0
		total_property_units = 0

	# ── Property display for subtitle ──
	community_list = filters.get('community', [])
	community_selected = [c for c in community_list if c]  # filter empty strings
	if len(community_selected) == 1:
		property_display = community_selected[0]
	elif len(community_selected) > 1:
		property_display = f'{len(community_selected)} Properties'
	else:
		# Use active property count (with occupancy data)
		unique_props = _active_prop_count
		property_display = f'{unique_props} Properties' if unique_props != 1 else (
			OlympusLeaseKpisTrendMonthly.objects.filter(property_number=prop_nums[0])
			.values_list('property_name', flat=True).first() or f'{unique_props} Properties'
		)

	# ── Property list for subtitle popup ──
	# Use fact_lease (covers all properties) instead of ROAR (only ~half).
	_prop_list_where = []
	_prop_list_params = []
	if prop_nums:
		_ph = ','.join(['%s'] * len(set(prop_nums)))
		_prop_list_where.append(f"SPLIT_PART(fl.site_id_property_unit_number, '-', 2)::int IN ({_ph})")
		_prop_list_params.extend(list(set(prop_nums)))
	if filters.get('expiry_start'):
		_prop_list_where.append("fl.lease_end_date >= %s")
		_prop_list_params.append(filters['expiry_start'])
	if filters.get('expiry_end'):
		_prop_list_where.append("fl.lease_end_date <= %s")
		_prop_list_params.append(filters['expiry_end'])
	_prop_list_where_sql = ' AND '.join(_prop_list_where) if _prop_list_where else '1=1'
	_prop_list_sql = f"""
	SELECT dip.property_name AS prop_name,
	       SPLIT_PART(fl.site_id_property_unit_number, '-', 2)::int AS property_number
	FROM analytics.fact_lease fl
	LEFT JOIN (
		SELECT DISTINCT ON (property_number) property_number, property_name
		FROM analytics.dim_info_property
		WHERE property_number IS NOT NULL
		ORDER BY property_number, modified_date DESC NULLS LAST
	) dip ON dip.property_number = SPLIT_PART(fl.site_id_property_unit_number, '-', 2)::int
	WHERE fl.occupancy_status IN ('Current resident', 'Former resident')
	  AND {_prop_list_where_sql}
	GROUP BY prop_name, SPLIT_PART(fl.site_id_property_unit_number, '-', 2)::int
	ORDER BY prop_name
	"""
	_prop_list = []
	_prop_num_set = set()
	with connection.cursor() as _plc:
		_plc.execute(_prop_list_sql, _prop_list_params)
		for r in _plc.fetchall():
			_prop_list.append({'name': r[0] or f'Property {r[1]}', 'property_number': r[1], 'units': 0})
			_prop_num_set.add(r[1])
	# Get actual total_units from latest snapshot
	if _prop_num_set:
		_latest_snap = OlympusLeaseTrendAnalysis.objects.order_by('-snapshotdate').values_list('snapshotdate', flat=True).first()
		if _latest_snap:
			_unit_map = dict(
				OlympusLeaseTrendAnalysis.objects.filter(
					snapshotdate=_latest_snap,
					property_number__in=list(_prop_num_set),
					total_units__gt=0,
				).values_list('property_number', 'total_units')
			)
			_total_units_sum = 0
			for p in _prop_list:
				p['units'] = _unit_map.get(p['property_number'], 0)
				_total_units_sum += p['units']
			total_property_units = _total_units_sum
	_property_count = len(_prop_list)
	# Remove property_number from JSON output
	for p in _prop_list:
		p.pop('property_number', None)

	# ── Format expiry dates for display (YYYY-MM-DD → MM/DD/YYYY) ──
	from datetime import datetime as _dt
	def _fmt_date(s):
		try:
			return _dt.strptime(s, '%Y-%m-%d').strftime('%m/%d/%Y')
		except (ValueError, TypeError):
			return s or ''
	expiry_start_display = _fmt_date(filters.get('expiry_start', ''))
	expiry_end_display = _fmt_date(filters.get('expiry_end', ''))

	# ── Renewals Chart (chunked Trend / Forecast) ──
	# Groups data into chunks matching the selected period length.
	# E.g. if user selects 3 months (Mar-May 2026), Trend shows 4 × 3-month
	# bars going 12 months back; Forecast shows 4 × 3-month bars going forward.
	from dateutil.relativedelta import relativedelta
	import calendar as _cal
	_exp_s_raw = filters.get('expiry_start', '')
	_exp_e_raw = filters.get('expiry_end', '')
	if _exp_s_raw and _exp_e_raw:
		_sel_start_dt = _dt.strptime(_exp_s_raw, '%Y-%m-%d').date()
		_sel_end_dt = _dt.strptime(_exp_e_raw, '%Y-%m-%d').date()
	else:
		_sel_start_dt = date.today().replace(day=1)
		_sel_end_dt = (_sel_start_dt + relativedelta(months=3)) - timedelta(days=1)

	_sel_start_m = _sel_start_dt.replace(day=1)
	# Number of months in the selected period
	_sel_months = ((_sel_end_dt.year - _sel_start_m.year) * 12
	               + _sel_end_dt.month - _sel_start_m.month + 1)
	_sel_months = max(_sel_months, 1)
	# Always use 1-month bars; show 12 months of history / forecast
	_chunk_months = 1
	_num_chunks = 12

	# Property filter clause for fact_lease-only queries (trend/historical)
	_prop_clause_fact = ''
	_prop_params_fact = []
	if prop_nums:
		_ph = ','.join(['%s'] * len(set(prop_nums)))
		_prop_clause_fact = f" AND SPLIT_PART(ler.site_id_property_unit_number, '-', 2)::int IN ({_ph})"
		_prop_params_fact = list(set(prop_nums))

	# Property + floor_plan filter clauses for ROAR-based queries (forecast)
	_roar_prop_clause = ''
	_roar_prop_params = []
	if prop_nums:
		_ph = ','.join(['%s'] * len(set(prop_nums)))
		_roar_prop_clause += f" AND rp.property_number IN ({_ph})"
		_roar_prop_params.extend(list(set(prop_nums)))
	_floor_plan_list = filters.get('floor_plan', [])
	if _floor_plan_list and _floor_plan_list[0]:
		_ph = ','.join(['%s'] * len(_floor_plan_list))
		_roar_prop_clause += f' AND rp."Floor_Plan" IN ({_ph})'
		_roar_prop_params.extend(_floor_plan_list)

	def _build_chunk_label(start_d, end_d):
		"""E.g. 'Mar-May 25' or 'Jun 25' for single month."""
		if start_d.month == end_d.month and start_d.year == end_d.year:
			return f"{_cal.month_abbr[start_d.month]} {str(start_d.year)[2:]}"
		if start_d.year == end_d.year:
			return f"{_cal.month_abbr[start_d.month]}-{_cal.month_abbr[end_d.month]} {str(start_d.year)[2:]}"
		return f"{_cal.month_abbr[start_d.month]} {str(start_d.year)[2:]}-{_cal.month_abbr[end_d.month]} {str(end_d.year)[2:]}"

	def _build_chunked_chart(direction):
		"""Build chart data for 'trend' (backwards) or 'forecast' (forwards).

		Forecast uses the ROAR snapshot (same as page metrics) so numbers match.
		Trend uses fact_lease_expiration_renewal directly since the ROAR snapshot
		only has the current state and cannot provide historical expirations.
		"""
		# Compute chunk boundaries
		chunks = []  # list of (start_date, end_date)
		if direction == 'trend':
			# Going backwards from the month before selection
			cursor = _sel_start_m - relativedelta(months=_chunk_months * _num_chunks)
			for i in range(_num_chunks):
				c_start = cursor + relativedelta(months=_chunk_months * i)
				c_end = c_start + relativedelta(months=_chunk_months) - timedelta(days=1)
				chunks.append((c_start, c_end))
		else:
			# Going forwards from selection start
			for i in range(_num_chunks):
				c_start = _sel_start_m + relativedelta(months=_chunk_months * i)
				c_end = c_start + relativedelta(months=_chunk_months) - timedelta(days=1)
				chunks.append((c_start, c_end))

		if not chunks:
			return {'labels': [], 'datasets': []}

		# Query the full date range in one shot
		full_start = chunks[0][0]
		full_end = chunks[-1][1]

		if direction == 'forecast':
			# ── FORECAST: merge ROAR (near-term) + fact_lease (far-out) ──
			# Query both sources and take the one with more expirations per month.
			_sql_roar = ROAR_CTE + """
				SELECT EXTRACT(YEAR FROM rp."Current_Lease_Expiration")::int AS r_year,
				       EXTRACT(MONTH FROM rp."Current_Lease_Expiration")::int AS r_month,
				       COUNT(*) AS expirations,
				       COUNT(*) FILTER (WHERE ler.decision = 'Renewed') AS renewed,
				       SUM(CASE WHEN ler.decision = 'Renewed'
				                     AND ler.new_rent IS NOT NULL AND ler.actual_rent IS NOT NULL
				                     AND ler.actual_rent::numeric > 0
				                THEN (ler.new_rent::numeric - ler.actual_rent::numeric)
				                     / ler.actual_rent::numeric * 100 END) AS sum_inc_pct,
				       COUNT(CASE WHEN ler.decision = 'Renewed'
				                       AND ler.new_rent IS NOT NULL AND ler.actual_rent IS NOT NULL
				                       AND ler.actual_rent::numeric > 0
				                  THEN 1 END) AS cnt_inc_pct,
				       SUM(CASE WHEN ler.decision = 'Renewed'
				                     AND ler.new_rent IS NOT NULL AND ler.actual_rent IS NOT NULL
				                THEN ler.new_rent::numeric - ler.actual_rent::numeric END) AS sum_inc_amt,
				       COUNT(CASE WHEN ler.decision = 'Renewed'
				                       AND ler.new_rent IS NOT NULL AND ler.actual_rent IS NOT NULL
				                  THEN 1 END) AS cnt_inc_amt
				FROM roar_pivoted rp
				LEFT JOIN analytics.fact_lease_expiration_renewal ler
				    ON ler.site_id_property_unit_number = rp.site_id_property_unit_number
				    AND ler.import_type = 'Current'
				    AND ler.lease_end_date = rp."Current_Lease_Expiration"
				WHERE rp."Current_Lease_Expiration" >= %s
				  AND rp."Current_Lease_Expiration" <= %s
			""" + _roar_prop_clause + """
				GROUP BY r_year, r_month
				ORDER BY r_year, r_month
			"""
			_sql_fact = """
				SELECT EXTRACT(YEAR FROM ler.lease_end_date)::int AS r_year,
				       EXTRACT(MONTH FROM ler.lease_end_date)::int AS r_month,
				       COUNT(*) AS expirations,
				       COUNT(*) FILTER (WHERE ler.decision = 'Renewed') AS renewed,
				       SUM(CASE WHEN ler.decision = 'Renewed'
				                     AND ler.new_rent IS NOT NULL AND ler.actual_rent IS NOT NULL
				                     AND ler.actual_rent::numeric > 0
				                THEN (ler.new_rent::numeric - ler.actual_rent::numeric)
				                     / ler.actual_rent::numeric * 100 END) AS sum_inc_pct,
				       COUNT(CASE WHEN ler.decision = 'Renewed'
				                       AND ler.new_rent IS NOT NULL AND ler.actual_rent IS NOT NULL
				                       AND ler.actual_rent::numeric > 0
				                  THEN 1 END) AS cnt_inc_pct,
				       SUM(CASE WHEN ler.decision = 'Renewed'
				                     AND ler.new_rent IS NOT NULL AND ler.actual_rent IS NOT NULL
				                THEN ler.new_rent::numeric - ler.actual_rent::numeric END) AS sum_inc_amt,
				       COUNT(CASE WHEN ler.decision = 'Renewed'
				                       AND ler.new_rent IS NOT NULL AND ler.actual_rent IS NOT NULL
				                  THEN 1 END) AS cnt_inc_amt
				FROM analytics.fact_lease_expiration_renewal ler
				WHERE ler.import_type = 'Current'
				  AND ler.lease_end_date >= %s AND ler.lease_end_date <= %s
			""" + _prop_clause_fact + """
				GROUP BY r_year, r_month
				ORDER BY r_year, r_month
			"""
			# Run both queries
			_monthly_roar = {}
			with connection.cursor() as _cur:
				_cur.execute(_sql_roar, [full_start, full_end] + _roar_prop_params)
				for row in _cur.fetchall():
					_monthly_roar[(int(row[0]), int(row[1]))] = {
						'exp': row[2] or 0, 'ren': row[3] or 0,
						'sum_pct': float(row[4] or 0), 'cnt_pct': row[5] or 0,
						'sum_amt': float(row[6] or 0), 'cnt_amt': row[7] or 0,
					}
			_monthly_fact = {}
			with connection.cursor() as _cur:
				_cur.execute(_sql_fact, [full_start, full_end] + _prop_params_fact)
				for row in _cur.fetchall():
					_monthly_fact[(int(row[0]), int(row[1]))] = {
						'exp': row[2] or 0, 'ren': row[3] or 0,
						'sum_pct': float(row[4] or 0), 'cnt_pct': row[5] or 0,
						'sum_amt': float(row[6] or 0), 'cnt_amt': row[7] or 0,
					}
			# 3rd source: fact_lease_all_units (active leases — has 2027+ data)
			_prop_clause_allunits = ''
			_prop_params_allunits = []
			if prop_nums:
				_ph = ','.join(['%s'] * len(set(prop_nums)))
				_prop_clause_allunits = f" AND SPLIT_PART(au.site_id_property_unit_number, '-', 2)::int IN ({_ph})"
				_prop_params_allunits = list(set(prop_nums))
			_sql_allunits = """
				SELECT EXTRACT(YEAR FROM au.lease_end)::int AS r_year,
				       EXTRACT(MONTH FROM au.lease_end)::int AS r_month,
				       COUNT(*) AS expirations
				FROM analytics.fact_lease_all_units au
				WHERE au.lease_end >= %s AND au.lease_end <= %s
				  AND au.lease_end < '2028-01-01'
			""" + _prop_clause_allunits + """
				GROUP BY r_year, r_month
				ORDER BY r_year, r_month
			"""
			_monthly_allunits = {}
			with connection.cursor() as _cur:
				_cur.execute(_sql_allunits, [full_start, full_end] + _prop_params_allunits)
				for row in _cur.fetchall():
					_monthly_allunits[(int(row[0]), int(row[1]))] = {
						'exp': row[2] or 0, 'ren': 0,
						'sum_pct': 0.0, 'cnt_pct': 0,
						'sum_amt': 0.0, 'cnt_amt': 0,
					}
			# Merge: ROAR first, then fact_lease, only fall back to all_units
			# when both primary sources have zero data for a month.
			all_months = set(_monthly_roar.keys()) | set(_monthly_fact.keys()) | set(_monthly_allunits.keys())
			monthly = {}
			for ym in all_months:
				roar_d = _monthly_roar.get(ym)
				fact_d = _monthly_fact.get(ym)
				# Prefer ROAR (has all current units), then fact_lease (has decisions)
				if roar_d and fact_d:
					best = roar_d if roar_d['exp'] >= fact_d['exp'] else fact_d
				elif roar_d:
					best = roar_d
				elif fact_d:
					best = fact_d
				else:
					# Neither primary source has data — use all_units as fallback
					allunits_d = _monthly_allunits.get(ym)
					best = allunits_d if allunits_d else {'exp': 0, 'ren': 0, 'sum_pct': 0.0, 'cnt_pct': 0, 'sum_amt': 0.0, 'cnt_amt': 0}
				monthly[ym] = best
		else:
			# ── TREND: use fact_lease directly (historical data) ──
			_sql = """
				SELECT EXTRACT(YEAR FROM ler.lease_end_date)::int AS r_year,
				       EXTRACT(MONTH FROM ler.lease_end_date)::int AS r_month,
				       COUNT(*) AS expirations,
				       COUNT(*) FILTER (WHERE ler.decision = 'Renewed') AS renewed,
				       SUM(CASE WHEN ler.decision = 'Renewed'
				                     AND ler.new_rent IS NOT NULL AND ler.actual_rent IS NOT NULL
				                     AND ler.actual_rent::numeric > 0
				                THEN (ler.new_rent::numeric - ler.actual_rent::numeric)
				                     / ler.actual_rent::numeric * 100 END) AS sum_inc_pct,
				       COUNT(CASE WHEN ler.decision = 'Renewed'
				                       AND ler.new_rent IS NOT NULL AND ler.actual_rent IS NOT NULL
				                       AND ler.actual_rent::numeric > 0
				                  THEN 1 END) AS cnt_inc_pct,
				       SUM(CASE WHEN ler.decision = 'Renewed'
				                     AND ler.new_rent IS NOT NULL AND ler.actual_rent IS NOT NULL
				                THEN ler.new_rent::numeric - ler.actual_rent::numeric END) AS sum_inc_amt,
				       COUNT(CASE WHEN ler.decision = 'Renewed'
				                       AND ler.new_rent IS NOT NULL AND ler.actual_rent IS NOT NULL
				                  THEN 1 END) AS cnt_inc_amt
				FROM analytics.fact_lease_expiration_renewal ler
				WHERE ler.import_type = 'Current'
				  AND ler.lease_end_date >= %s AND ler.lease_end_date <= %s
			""" + _prop_clause_fact + """
				GROUP BY r_year, r_month
				ORDER BY r_year, r_month
			"""
			_params = [full_start, full_end] + _prop_params_fact

		# Fetch monthly data into dict (forecast already set `monthly` above)
		if direction != 'forecast':
			monthly = {}
			with connection.cursor() as _cur:
				_cur.execute(_sql, _params)
				for row in _cur.fetchall():
					monthly[(int(row[0]), int(row[1]))] = {
						'exp': row[2] or 0,
						'ren': row[3] or 0,
						'sum_pct': float(row[4] or 0),
						'cnt_pct': row[5] or 0,
						'sum_amt': float(row[6] or 0),
						'cnt_amt': row[7] or 0,
					}

		# Aggregate each chunk
		labels, d_exp, d_ren, d_pct, d_conv, d_amt = [], [], [], [], [], []
		for c_start, c_end in chunks:
			labels.append(_build_chunk_label(c_start, c_end))
			tot_exp, tot_ren = 0, 0
			tot_sum_pct, tot_cnt_pct = 0.0, 0
			tot_sum_amt, tot_cnt_amt = 0.0, 0
			m = c_start
			while m <= c_end:
				d = monthly.get((m.year, m.month), {})
				tot_exp += d.get('exp', 0)
				tot_ren += d.get('ren', 0)
				tot_sum_pct += d.get('sum_pct', 0)
				tot_cnt_pct += d.get('cnt_pct', 0)
				tot_sum_amt += d.get('sum_amt', 0)
				tot_cnt_amt += d.get('cnt_amt', 0)
				m += relativedelta(months=1)
			d_exp.append(tot_exp)
			d_ren.append(tot_ren)
			d_pct.append(round(tot_sum_pct / tot_cnt_pct, 1) if tot_cnt_pct else 0)
			d_conv.append(round(tot_ren / tot_exp * 100, 1) if tot_exp else 0)
			d_amt.append(round(tot_sum_amt / tot_cnt_amt, 0) if tot_cnt_amt else 0)

		period_label = (
			f"{_cal.month_abbr[full_start.month]} {full_start.year}"
			f" \u2013 {_cal.month_abbr[full_end.month]} {full_end.year}"
		)
		return {
			'labels': labels,
			'period_label': period_label,
			'datasets': [
				{'label': 'Expirations', 'type': 'bar', 'data': d_exp, 'backgroundColor': '#3B82C4', 'borderColor': '#3B82C4', 'yAxisID': 'y'},
				{'label': 'Renewed', 'type': 'bar', 'data': d_ren, 'backgroundColor': '#93B5D6', 'borderColor': '#93B5D6', 'yAxisID': 'y'},
				{'label': 'Rent Renewal Increase %', 'type': 'line', 'data': d_pct, 'borderColor': '#4CAF7D', 'backgroundColor': 'rgba(76,175,125,0.1)', 'borderWidth': 2, 'yAxisID': 'y1', 'fill': False, 'tension': 0.35, 'pointRadius': 4, 'pointBackgroundColor': '#4CAF7D', 'pointBorderColor': '#fff', 'pointBorderWidth': 1.5},
				{'label': 'Renewal Conversion %', 'type': 'line', 'data': d_conv, 'borderColor': '#D4956A', 'backgroundColor': 'rgba(212,149,106,0.1)', 'borderWidth': 2, 'yAxisID': 'y1', 'fill': False, 'tension': 0.35, 'pointRadius': 4, 'pointBackgroundColor': '#D4956A', 'pointBorderColor': '#fff', 'pointBorderWidth': 1.5},
				{'label': 'Rent Renewal Increase $', 'type': 'line', 'data': d_amt, 'borderColor': '#C46B8A', 'backgroundColor': 'rgba(196,107,138,0.1)', 'borderWidth': 2, 'yAxisID': 'y2', 'fill': False, 'tension': 0.35, 'pointRadius': 4, 'pointBackgroundColor': '#C46B8A', 'pointBorderColor': '#fff', 'pointBorderWidth': 1.5},
			],
		}

	chart_trend = _build_chunked_chart('trend')
	chart_forecast = _build_chunked_chart('forecast')
	_chart_period_label = chart_trend.get('period_label', '')
	_fc_period_label = chart_forecast.get('period_label', '')

	# ── Per-month expiration breakdown (when multiple months selected) ──
	monthly_breakdowns = []
	if _sel_months > 1:
		# Unified per-month query: fact_lease + ler (same CASE as summary)
		_mb_unified_sql = f"""
		SELECT
			EXTRACT(YEAR FROM fl.lease_end_date)::int AS r_year,
			EXTRACT(MONTH FROM fl.lease_end_date)::int AS r_month,
			CASE
				WHEN fl.move_out_reason ILIKE '%%transfer%%'
				     AND fl.move_out_reason NOT ILIKE '%%employment transfer%%'
				     AND fl.move_out_reason NOT ILIKE '%%military transfer%%'
				     AND fl.move_out_reason NOT ILIKE '%%job transfer%%'
				     AND fl.move_out_reason NOT ILIKE '%%work transfer%%'
				     AND fl.move_out_reason NOT ILIKE '%%transfer for work%%'
				     AND fl.move_out_reason NOT ILIKE '%%transferring for work%%'
				     THEN 'Transferring'
				WHEN (fl.move_out_reason ILIKE '%%skip%%' OR fl.move_out_reason ILIKE '%%abandon%%')
				     AND COALESCE(fl.moved_out_date, fl.scheduled_move_out) IS NOT NULL
				     AND COALESCE(fl.moved_out_date, fl.scheduled_move_out) < fl.lease_end_date
				     THEN 'Skip'
				WHEN fl.move_out_reason ILIKE '%%evict%%' THEN 'Eviction'
				WHEN fl.notice_given_date IS NOT NULL THEN 'Notice Given'
				WHEN COALESCE(fl.moved_out_date, fl.scheduled_move_out) IS NOT NULL
				     AND DATE_TRUNC('month', COALESCE(fl.moved_out_date, fl.scheduled_move_out)) < DATE_TRUNC('month', fl.lease_end_date)
				     THEN 'Early Termination'
				WHEN COALESCE(fl.moved_out_date, fl.scheduled_move_out) IS NOT NULL
				     AND COALESCE(fl.moved_out_date, fl.scheduled_move_out) < fl.lease_end_date
				     THEN 'Notice Given'
				WHEN fl.moved_out_date IS NOT NULL THEN 'Notice Given'
				WHEN ler.decision = 'Renewed' THEN 'Renewed'
				WHEN ler.decision = 'Vacating' THEN 'Notice Given'
				WHEN ler.decision IN ('Transferring', 'Transfer') THEN 'Transferring'
				WHEN ler.decision = 'MTM' THEN 'MTM'
				WHEN ler.decision IS NOT NULL THEN ler.decision
				ELSE 'Unknown'
			END AS category,
			COUNT(DISTINCT fl.site_id_property_unit_number) AS cnt
		FROM analytics.fact_lease fl
		LEFT JOIN analytics.fact_lease_expiration_renewal ler
			ON ler.site_id_property_unit_number = fl.site_id_property_unit_number
			AND ler.import_type = 'Current'
			AND ler.lease_end_date = fl.lease_end_date
		WHERE {_fl_where_sql}
		  AND fl.occupancy_status IN ('Current resident', 'Former resident')
		GROUP BY r_year, r_month, category
		ORDER BY r_year, r_month, cnt DESC
		"""
		from collections import OrderedDict
		_mb_map = OrderedDict()
		with connection.cursor() as _mb_cur:
			_mb_cur.execute(_mb_unified_sql, _fl_params)
			for row in _mb_cur.fetchall():
				ym = (int(row[0]), int(row[1]))
				if ym not in _mb_map:
					_mb_map[ym] = {}
				_mb_map[ym][row[2]] = _mb_map[ym].get(row[2], 0) + row[3]
		_mb_map = OrderedDict(sorted(_mb_map.items()))
		for (yr, mo), cats in _mb_map.items():
			total = sum(cats.values())
			breakdown = []
			for d, c in sorted(cats.items(), key=lambda x: -x[1]):
				pct = round(c / total * 100, 1) if total else 0
				breakdown.append({'label': d, 'count': c, 'pct': pct})
			month_label = f"{_cal.month_name[mo]} {yr}"
			monthly_breakdowns.append({
				'label': month_label,
				'year': yr,
				'month': mo,
				'total': total,
				'breakdown': breakdown,
			})

	# ── YOY comparison ──
	# Current period: use already-computed ROAR metrics (matches page numbers).
	# Prior year: use fact_lease (ROAR snapshot only has current state).
	_exp_s = filters.get('expiry_start', '')
	_exp_e = filters.get('expiry_end', '')
	_kpi_yoy = {}
	if _exp_s and _exp_e:
		_sel_start = _dt.strptime(_exp_s, '%Y-%m-%d').date().replace(day=1)
		_sel_end = _dt.strptime(_exp_e, '%Y-%m-%d').date()
		# Current period from already-computed metrics
		_cur_exp = metrics['total_expirations']
		_cur_ren = metrics['renewed_count']
		_cur_conv = metrics['renewal_rate']
		_cur_pct = metrics['avg_increase_pct']
		# Prior year from fact_lease
		_py_start = _sel_start - relativedelta(years=1)
		_py_end = _sel_end - relativedelta(years=1)
		_py_fact_sql = """
			SELECT COUNT(*) AS expirations,
			       COUNT(*) FILTER (WHERE ler.decision = 'Renewed') AS renewed,
			       AVG(CASE WHEN ler.decision = 'Renewed'
			                     AND ler.new_rent IS NOT NULL AND ler.actual_rent IS NOT NULL
			                     AND ler.actual_rent::numeric > 0
			                THEN (ler.new_rent::numeric - ler.actual_rent::numeric)
			                     / ler.actual_rent::numeric * 100 END) AS avg_inc_pct
			FROM analytics.fact_lease_expiration_renewal ler
			WHERE ler.import_type = 'Current'
			  AND ler.lease_end_date >= %s AND ler.lease_end_date <= %s
		"""
		_py_params = [_py_start, _py_end]
		if prop_nums:
			_ph = ','.join(['%s'] * len(set(prop_nums)))
			_py_fact_sql += f" AND SPLIT_PART(ler.site_id_property_unit_number, '-', 2)::int IN ({_ph})"
			_py_params.extend(list(set(prop_nums)))
		with connection.cursor() as _yoy_cur:
			_yoy_cur.execute(_py_fact_sql, _py_params)
			_py_row = _yoy_cur.fetchone()
			_py_exp = _py_row[0] or 0
			_py_ren = _py_row[1] or 0
			_py_conv = round(_py_ren / _py_exp * 100, 1) if _py_exp else 0
			_py_pct = round(float(_py_row[2] or 0), 1)
		# YOY diffs
		_kpi_yoy = {
			'expirations': _cur_exp - _py_exp,
			'expirations_pct': round((_cur_exp - _py_exp) / _py_exp * 100, 1) if _py_exp else 0,
			'conversion': round(_cur_conv - _py_conv, 1),
			'rent_pct': round(_cur_pct - _py_pct, 1),
		}

	# ── AJAX table response: return JSON for lazy-loaded data table ──
	if _load_table and request.headers.get('X-Requested-With') == 'XMLHttpRequest':
		return JsonResponse({
			'table_rows': table_rows,
			'pagination': pagination,
			'total_count': total_count,
			'overrides': overrides_map,
		})

	context = {
		'page_title': 'Renewal Tracker',
		'drillthrough_page_title': 'Renewal Tracker',
		'metrics': metrics,
		'decision_chart_json': json.dumps(decision_chart),
		'floor_plan_chart_json': json.dumps(floor_plan_chart),
		'table_rows': table_rows,
		'table_columns': table_columns,
		'table_loaded': _load_table,
		'pagination': pagination,
		'export_url': export_url,
		'filters': filters,
		'filter_blocks': filter_blocks,
		'count_label': 'units',
		'dashboard_return_url': request.GET.get('return_url') or reverse('dashboard'),
		'drill_reset_url': reverse('renewal_tracking_drillthrough'),
		'overrides_json': json.dumps(overrides_map),
		'property_display': property_display,
		'expiry_start_display': expiry_start_display,
		'expiry_end_display': expiry_end_display,
		'decision_breakdown': decision_breakdown,
		'today_display': _dt.now().strftime('%m/%d/%Y'),
		'total_property_units': total_property_units,
		'chart_trend_json': json.dumps(chart_trend),
		'chart_forecast_json': json.dumps(chart_forecast),
		'chart_trend_period_label': _chart_period_label,
		'chart_forecast_period_label': _fc_period_label,
		'kpi_yoy': _kpi_yoy,
		'monthly_breakdowns': monthly_breakdowns,
		'property_count': _property_count,
		'property_list_json': json.dumps(_prop_list),
	}
	context = _apply_sso_context(context, request)
	return render(request, 'dashboard/renewal_tracking_drillthrough.html', context)


@login_required
def renewal_tracking_property_breakdown(request):
	"""API: per-property expiration breakdown for the Renewal Tracker modal.
	Uses the unified fact_lease + LER approach (same as monthly boxes).
	"""
	from django.db import connection

	flt = _build_renewal_tracking_filters(request)
	prop_nums = flt.get('prop_nums', [])

	# Build WHERE for fact_lease
	_fl_where = []
	_fl_params = []
	if prop_nums:
		_ph = ','.join(['%s'] * len(set(prop_nums)))
		_fl_where.append(f"SPLIT_PART(fl.site_id_property_unit_number, '-', 2)::int IN ({_ph})")
		_fl_params.extend(list(set(prop_nums)))

	# Date range from filter
	date_from = flt['filters'].get('expiry_start')
	date_to = flt['filters'].get('expiry_end')
	if date_from:
		_fl_where.append("fl.lease_end_date >= %s")
		_fl_params.append(date_from)
	if date_to:
		_fl_where.append("fl.lease_end_date <= %s")
		_fl_params.append(date_to)

	_fl_where_sql = ' AND '.join(_fl_where) if _fl_where else '1=1'

	sql = f"""
	WITH categorized AS (
		SELECT
			dip.property_name AS prop_name,
			SPLIT_PART(fl.site_id_property_unit_number, '-', 2)::int AS property_number,
			EXTRACT(YEAR FROM fl.lease_end_date)::int AS r_year,
			EXTRACT(MONTH FROM fl.lease_end_date)::int AS r_month,
			fl.site_id_property_unit_number,
			CASE
				WHEN fl.move_out_reason ILIKE '%%transfer%%'
				     AND fl.move_out_reason NOT ILIKE '%%employment transfer%%'
				     AND fl.move_out_reason NOT ILIKE '%%military transfer%%'
				     AND fl.move_out_reason NOT ILIKE '%%job transfer%%'
				     AND fl.move_out_reason NOT ILIKE '%%work transfer%%'
				     AND fl.move_out_reason NOT ILIKE '%%transfer for work%%'
				     AND fl.move_out_reason NOT ILIKE '%%transferring for work%%'
				     THEN 'Transferring'
				WHEN (fl.move_out_reason ILIKE '%%skip%%' OR fl.move_out_reason ILIKE '%%abandon%%')
				     AND COALESCE(fl.moved_out_date, fl.scheduled_move_out) IS NOT NULL
				     AND COALESCE(fl.moved_out_date, fl.scheduled_move_out) < fl.lease_end_date
				     THEN 'Skip'
				WHEN fl.move_out_reason ILIKE '%%evict%%' THEN 'Eviction'
				WHEN fl.notice_given_date IS NOT NULL THEN 'Notice Given'
				WHEN COALESCE(fl.moved_out_date, fl.scheduled_move_out) IS NOT NULL
				     AND DATE_TRUNC('month', COALESCE(fl.moved_out_date, fl.scheduled_move_out)) < DATE_TRUNC('month', fl.lease_end_date)
				     THEN 'Early Termination'
				WHEN COALESCE(fl.moved_out_date, fl.scheduled_move_out) IS NOT NULL
				     AND COALESCE(fl.moved_out_date, fl.scheduled_move_out) < fl.lease_end_date
				     THEN 'Notice Given'
				WHEN fl.moved_out_date IS NOT NULL THEN 'Notice Given'
				WHEN ler.decision = 'Renewed' THEN 'Renewed'
				WHEN ler.decision = 'Vacating' THEN 'Notice Given'
				WHEN ler.decision IN ('Transferring', 'Transfer') THEN 'Transferring'
				WHEN ler.decision = 'MTM' THEN 'MTM'
				WHEN ler.decision IS NOT NULL THEN ler.decision
				ELSE 'Unknown'
			END AS category
		FROM analytics.fact_lease fl
		LEFT JOIN analytics.fact_lease_expiration_renewal ler
			ON ler.site_id_property_unit_number = fl.site_id_property_unit_number
			AND ler.import_type = 'Current'
			AND ler.lease_end_date = fl.lease_end_date
		LEFT JOIN (
			SELECT DISTINCT ON (property_number) property_number, property_name
			FROM analytics.dim_info_property
			WHERE property_number IS NOT NULL
			ORDER BY property_number, modified_date DESC NULLS LAST
		) dip ON dip.property_number = SPLIT_PART(fl.site_id_property_unit_number, '-', 2)::int
		WHERE {_fl_where_sql}
		  AND fl.occupancy_status IN ('Current resident', 'Former resident')
	)
	SELECT
		prop_name, property_number, r_year, r_month,
		COUNT(DISTINCT site_id_property_unit_number) AS expirations,
		COUNT(DISTINCT site_id_property_unit_number) FILTER (WHERE category = 'Renewed') AS renewed,
		COUNT(DISTINCT site_id_property_unit_number) FILTER (WHERE category = 'Notice Given') AS notice_given,
		COUNT(DISTINCT site_id_property_unit_number) FILTER (WHERE category = 'MTM') AS mtm,
		COUNT(DISTINCT site_id_property_unit_number) FILTER (WHERE category = 'Transferring') AS transferring,
		COUNT(DISTINCT site_id_property_unit_number) FILTER (WHERE category = 'Early Termination') AS early_termination,
		COUNT(DISTINCT site_id_property_unit_number) FILTER (WHERE category = 'Skip') AS skip,
		COUNT(DISTINCT site_id_property_unit_number) FILTER (WHERE category = 'Eviction') AS eviction,
		COUNT(DISTINCT site_id_property_unit_number) FILTER (WHERE category = 'Unknown') AS unknown,
		COUNT(DISTINCT site_id_property_unit_number) FILTER (WHERE category NOT IN ('Renewed','Notice Given','MTM','Transferring','Early Termination','Skip','Eviction','Unknown')) AS other
	FROM categorized
	GROUP BY prop_name, property_number, r_year, r_month
	ORDER BY r_year, r_month, expirations DESC
	"""
	with connection.cursor() as cur:
		cur.execute(sql, _fl_params)
		rows = cur.fetchall()

	import calendar as _cal
	months = {}
	for r in rows:
		ym = (r[2], r[3])
		if ym not in months:
			months[ym] = []
		months[ym].append({
			'name': r[0] or f'Property {r[1]}',
			'property_number': r[1],
			'expirations': r[4],
			'renewed': r[5],
			'notice_given': r[6],
			'mtm': r[7],
			'transferring': r[8],
			'early_termination': r[9],
			'skip': r[10],
			'eviction': r[11],
			'unknown': r[12],
			'other': r[13],
		})

	result = []
	for (yr, mo) in sorted(months.keys()):
		props = months[(yr, mo)]
		total = sum(p['expirations'] for p in props)
		result.append({
			'label': f"{_cal.month_name[mo]} {yr}",
			'total': total,
			'properties': props,
		})

	return JsonResponse({'months': result})


@login_required
def renewal_tracking_unit_breakdown(request):
	"""API: unit-level list for a specific month + decision in Renewal Tracker."""
	from django.db import connection

	flt = _build_renewal_tracking_filters(request)
	where_sql = flt['where_sql']
	params = list(flt['params'])

	year = request.GET.get('year')
	month = request.GET.get('month')
	decision = request.GET.get('drill_decision', '')

	if not year or not month:
		return JsonResponse({'units': []})

	# Unified drill-down: fact_lease + ler as single source for ALL decisions
	_ub_where = []
	_ub_params = []
	prop_nums = flt.get('prop_nums', [])
	if prop_nums:
		_ph = ','.join(['%s'] * len(set(prop_nums)))
		_ub_where.append(f"SPLIT_PART(fl.site_id_property_unit_number, '-', 2)::int IN ({_ph})")
		_ub_params.extend(list(set(prop_nums)))
	_ub_where.append("EXTRACT(YEAR FROM fl.lease_end_date)::int = %s")
	_ub_params.append(int(year))
	_ub_where.append("EXTRACT(MONTH FROM fl.lease_end_date)::int = %s")
	_ub_params.append(int(month))
	_ub_where_sql = ' AND '.join(_ub_where) if _ub_where else '1=1'

	# Build the unified CASE as a CTE so we can filter by category
	sql = f"""
	WITH categorized AS (
		SELECT DISTINCT ON (fl.site_id_property_unit_number)
			dip.property_name AS prop_name,
			fl.site_id_property_unit_number,
			fl.floor_plan,
			fl.lease_rent,
			fl.lease_start_date,
			fl.lease_end_date,
			fl.moved_out_date,
			fl.move_out_reason,
			fl.notice_given_date,
			ler.decision AS ler_decision,
			ler.name AS ler_name,
			ler.actual_rent AS ler_actual_rent,
			ler.other_billings AS ler_other_billings,
			ler.last_increase AS ler_last_increase,
			ler.last_increase_amount AS ler_last_increase_amount,
			ler.move_in_date AS ler_move_in_date,
			ler.new_lease_start_date AS ler_new_lease_start,
			ler.new_lease_end_date AS ler_new_lease_end,
			ler.new_lease_term AS ler_new_lease_term,
			ler.new_rent AS ler_new_rent,
			ler.new_other_billings AS ler_new_other_billings,
			ler.leasing_consultant AS ler_leasing_consultant,
			CASE
				WHEN fl.move_out_reason ILIKE '%%transfer%%'
				     AND fl.move_out_reason NOT ILIKE '%%employment transfer%%'
				     AND fl.move_out_reason NOT ILIKE '%%military transfer%%'
				     AND fl.move_out_reason NOT ILIKE '%%job transfer%%'
				     AND fl.move_out_reason NOT ILIKE '%%work transfer%%'
				     AND fl.move_out_reason NOT ILIKE '%%transfer for work%%'
				     AND fl.move_out_reason NOT ILIKE '%%transferring for work%%'
				     THEN 'Transferring'
				WHEN (fl.move_out_reason ILIKE '%%skip%%' OR fl.move_out_reason ILIKE '%%abandon%%')
				     AND COALESCE(fl.moved_out_date, fl.scheduled_move_out) IS NOT NULL
				     AND COALESCE(fl.moved_out_date, fl.scheduled_move_out) < fl.lease_end_date
				     THEN 'Skip'
				WHEN fl.move_out_reason ILIKE '%%evict%%' THEN 'Eviction'
				WHEN fl.notice_given_date IS NOT NULL THEN 'Notice Given'
				WHEN COALESCE(fl.moved_out_date, fl.scheduled_move_out) IS NOT NULL
				     AND DATE_TRUNC('month', COALESCE(fl.moved_out_date, fl.scheduled_move_out)) < DATE_TRUNC('month', fl.lease_end_date)
				     THEN 'Early Termination'
				WHEN COALESCE(fl.moved_out_date, fl.scheduled_move_out) IS NOT NULL
				     AND COALESCE(fl.moved_out_date, fl.scheduled_move_out) < fl.lease_end_date
				     THEN 'Notice Given'
				WHEN fl.moved_out_date IS NOT NULL THEN 'Notice Given'
				WHEN ler.decision = 'Renewed' THEN 'Renewed'
				WHEN ler.decision = 'Vacating' THEN 'Notice Given'
				WHEN ler.decision IN ('Transferring', 'Transfer') THEN 'Transferring'
				WHEN ler.decision = 'MTM' THEN 'MTM'
				WHEN ler.decision IS NOT NULL THEN ler.decision
				ELSE 'Unknown'
			END AS category
		FROM analytics.fact_lease fl
		LEFT JOIN analytics.fact_lease_expiration_renewal ler
			ON ler.site_id_property_unit_number = fl.site_id_property_unit_number
			AND ler.import_type = 'Current'
			AND ler.lease_end_date = fl.lease_end_date
		LEFT JOIN (
			SELECT DISTINCT ON (property_number) property_number, property_name
			FROM analytics.dim_info_property
			WHERE property_number IS NOT NULL
			ORDER BY property_number, modified_date DESC NULLS LAST
		) dip ON dip.property_number = SPLIT_PART(fl.site_id_property_unit_number, '-', 2)::int
		WHERE {_ub_where_sql}
		  AND fl.occupancy_status IN ('Current resident', 'Former resident')
		ORDER BY fl.site_id_property_unit_number, fl.lease_end_date DESC
	)
	SELECT prop_name, site_id_property_unit_number, floor_plan, lease_rent,
	       lease_start_date, lease_end_date, moved_out_date, move_out_reason,
	       notice_given_date, category,
	       ler_decision, ler_name, ler_actual_rent, ler_other_billings,
	       ler_last_increase, ler_last_increase_amount, ler_move_in_date,
	       ler_new_lease_start, ler_new_lease_end, ler_new_lease_term,
	       ler_new_rent, ler_new_other_billings, ler_leasing_consultant
	FROM categorized
	WHERE category = %s
	ORDER BY prop_name, site_id_property_unit_number
	"""
	_ub_params.append(decision)

	def _money(v):
		if v is None: return None
		return float(str(v).replace('$','').replace(',',''))

	units = []
	with connection.cursor() as cur:
		cur.execute(sql, _ub_params)
		for r in cur.fetchall():
			parts = (r[1] or '').split('-')
			unit_num = '-'.join(parts[2:]) if len(parts) > 2 else r[1]
			units.append({
				'property': r[0] or '',
				'unit': unit_num,
				'floor_plan': r[2] or '',
				'rent': _money(r[3]),
				'lease_start': r[4].strftime('%m/%d/%Y') if r[4] else '',
				'expiration': r[5].strftime('%m/%d/%Y') if r[5] else '',
				'move_out_date': r[6].strftime('%m/%d/%Y') if r[6] else '',
				'reason': r[7] or '',
				'notice_date': r[8].strftime('%m/%d/%Y') if r[8] else '',
				'decision': decision,
				'ler_decision': r[10] or '',
				'ler_name': r[11] or '',
				'ler_actual_rent': _money(r[12]),
				'ler_other_billings': _money(r[13]),
				'ler_last_increase': r[14].strftime('%m/%d/%Y') if r[14] else '',
				'ler_last_increase_amt': _money(r[15]),
				'ler_move_in_date': r[16].strftime('%m/%d/%Y') if r[16] else '',
				'ler_new_lease_start': r[17].strftime('%m/%d/%Y') if r[17] else '',
				'ler_new_lease_end': r[18].strftime('%m/%d/%Y') if r[18] else '',
				'ler_new_lease_term': r[19] if r[19] else '',
				'ler_new_rent': _money(r[20]),
				'ler_new_other_billings': _money(r[21]),
				'ler_leasing_consultant': r[22] or '',
			})

	return JsonResponse({'units': units, 'count': len(units), 'is_lease_flag': True})


@login_required
def renewal_tracking_drillthrough_export(request):
	"""CSV or Excel export for renewal tracking drillthrough.
	Pass ?format=xlsx for Excel, otherwise CSV.
	"""
	import csv
	from django.db import connection
	from django.http import HttpResponse
	from datetime import datetime

	_apply_sso_context({}, request)
	flt = _build_renewal_tracking_filters(request)
	export_format = request.GET.get('format', 'csv').lower()
	filters = flt['filters']
	prop_nums = flt.get('prop_nums', [])

	# Build fact_lease-based WHERE (same filters but fl.* columns)
	_ex_where = []
	_ex_params = []
	if prop_nums:
		_ph = ','.join(['%s'] * len(set(prop_nums)))
		_ex_where.append(f"SPLIT_PART(fl.site_id_property_unit_number, '-', 2)::int IN ({_ph})")
		_ex_params.extend(list(set(prop_nums)))
	if filters.get('expiry_start'):
		_ex_where.append("fl.lease_end_date >= %s")
		_ex_params.append(filters['expiry_start'])
	if filters.get('expiry_end'):
		_ex_where.append("fl.lease_end_date <= %s")
		_ex_params.append(filters['expiry_end'])
	if request.GET.getlist('floor_plan') and request.GET.getlist('floor_plan')[0]:
		_fp = request.GET.getlist('floor_plan')
		_ph = ','.join(['%s'] * len(_fp))
		_ex_where.append(f"COALESCE(rp.\"Floor_Plan\", fl.floor_plan) IN ({_ph})")
		_ex_params.extend(_fp)
	if request.GET.getlist('decision') and request.GET.getlist('decision')[0]:
		_dec = request.GET.getlist('decision')
		_ph = ','.join(['%s'] * len(_dec))
		_ex_where.append(f"ler.decision IN ({_ph})")
		_ex_params.extend(_dec)
	_ex_where_sql = ' AND '.join(_ex_where) if _ex_where else '1=1'

	_inner_sql = ROAR_CTE + f"""
	SELECT DISTINCT ON (fl.site_id_property_unit_number)
		COALESCE(d.property_name, rp."Property_Name") AS property_name,
		SPLIT_PART(fl.site_id_property_unit_number, '-', 3) AS unit,
		COALESCE(rp."Floor_Plan", fl.floor_plan) AS floor_plan,
		rp."Unit_Type",
		ler.name AS resident_name,
		ler.move_in_date,
		fl.moved_out_date,
		CASE WHEN ler.move_in_date IS NOT NULL
			THEN EXTRACT(YEAR FROM AGE(CURRENT_DATE, ler.move_in_date)) * 12
				+ EXTRACT(MONTH FROM AGE(CURRENT_DATE, ler.move_in_date))
			ELSE NULL END AS tenure_months,
		fl.lease_end_date AS "Current_Lease_Expiration",
		rp.current_effective_rent,
		ler.actual_rent::numeric AS actual_rent,
		rp.current_lease_term,
		rp.offer_12_month,
		ler.new_rent::numeric AS new_rent,
		ler.new_lease_term,
		CASE WHEN COALESCE(ler.new_rent::numeric, 0) = 0 AND rp.best_rate IS NOT NULL AND ler.actual_rent IS NOT NULL
			THEN rp.best_rate - ler.actual_rent::numeric
			WHEN COALESCE(ler.new_rent::numeric, 0) = 0 THEN NULL
			WHEN ler.actual_rent IS NOT NULL
			THEN ler.new_rent::numeric - ler.actual_rent::numeric
			ELSE NULL END AS dollar_increase,
		CASE WHEN COALESCE(ler.new_rent::numeric, 0) = 0 AND rp.best_rate IS NOT NULL AND ler.actual_rent IS NOT NULL AND ler.actual_rent::numeric > 0
			THEN ROUND((rp.best_rate - ler.actual_rent::numeric) / ler.actual_rent::numeric * 100, 1)
			WHEN COALESCE(ler.new_rent::numeric, 0) = 0 THEN NULL
			WHEN ler.actual_rent IS NOT NULL AND ler.actual_rent::numeric > 0
			THEN ROUND((ler.new_rent::numeric - ler.actual_rent::numeric) / ler.actual_rent::numeric * 100, 1)
			ELSE NULL END AS pct_increase,
		rp.best_rate,
		(SELECT r2."Term"
		 FROM analytics.fact_unit_renewel_offer_analysis_snapshot r2, latest_snapshot ls2
		 WHERE r2.site_id_property_unit_number = fl.site_id_property_unit_number
		   AND r2.insert_date::date = ls2.max_date
		   AND r2."Renewal_Offers_Rent" = rp.best_rate
		 LIMIT 1) AS best_rate_term,
		rp.offer_mtm,
		ler.last_increase,
		ler.last_increase_amount::numeric,
		ler.decision,
		fl.site_id_property_unit_number
	FROM analytics.fact_lease fl
	LEFT JOIN prop d ON d.property_number = SPLIT_PART(fl.site_id_property_unit_number, '-', 2)::int
	LEFT JOIN analytics.fact_lease_expiration_renewal ler
		ON ler.site_id_property_unit_number = fl.site_id_property_unit_number
		AND ler.import_type = 'Current'
		AND ler.lease_end_date = fl.lease_end_date
	LEFT JOIN roar_pivoted rp
		ON rp.site_id_property_unit_number = fl.site_id_property_unit_number
		AND rp."Current_Lease_Expiration" = fl.lease_end_date
	WHERE fl.occupancy_status IN ('Current resident', 'Former resident')
	  AND {_ex_where_sql}
	ORDER BY fl.site_id_property_unit_number, fl.lease_end_date DESC
	"""
	data_sql = f"""
	SELECT * FROM ({_inner_sql}) sub
	ORDER BY property_name, "Current_Lease_Expiration"
	"""

	try:
		with connection.cursor() as cur:
			cur.execute(data_sql, _ex_params)
			rows = cur.fetchall()
	except Exception as exc:
		print(f'[RENEWAL_TRACKING_EXPORT] failed: {exc}')
		return HttpResponse('Failed to export renewal tracking data.', status=500)

	# Load overrides for export rows
	from dashboard.models import RenewalTrackingOverride
	site_units_export = set()
	for row in rows:
		if len(row) > 23 and row[23]:
			site_units_export.add(row[23])
	overrides_export = {}
	if site_units_export:
		for ov in RenewalTrackingOverride.objects.filter(site_id_property_unit_number__in=list(site_units_export)):
			key = f"{ov.site_id_property_unit_number}|{ov.lease_expiration.isoformat()}"
			overrides_export[key] = ov

	headers = [
		'Property Name', 'Unit', 'Floor Plan', 'Unit Type', 'Resident',
		'Move-In', 'Move-Out Date', 'Tenure', 'Lease End', 'Current Eff. Rent', 'Actual Rent', 'Current Term', '12-Mo Offer', 'New Rent', 'New Lease Term',
		'$ Increase', '% Increase', 'Best Rate', 'Best Rate Term', 'MTM Offer', 'Last Inc/Dec Date', 'Last Inc/Dec Amt', 'Decision',
		'Override Offer', 'Override % Increase', '1st Contact', '2nd Contact', '3rd Contact', '4th Contact',
		'Actual Offer', 'Term Chosen', 'Concession', 'Notes', 'Renewal Decision', 'Agent Assigned',
	]

	def _build_row(row):
		display_vals = [v if v is not None else '' for v in row[:23]]
		site_unit = row[23] if len(row) > 23 else ''
		lease_exp = row[8]
		lease_exp_str = lease_exp.isoformat() if hasattr(lease_exp, 'isoformat') else str(lease_exp) if lease_exp else ''
		ov_key = f"{site_unit}|{lease_exp_str}"
		ov = overrides_export.get(ov_key)
		if ov:
			display_vals.extend([
				ov.override_offer or '', ov.override_pct_increase or '',
				ov.contact_1 or '', ov.contact_2 or '', ov.contact_3 or '', ov.contact_4 or '',
				ov.actual_offer or '', ov.term_chosen or '', ov.concession or '',
				ov.notes or '', ov.renewal_decision or '', ov.agent_assigned or '',
			])
		else:
			display_vals.extend([''] * 12)
		return display_vals

	timestamp = datetime.now().strftime('%Y%m%d_%H%M%S')

	# ── Excel export ──
	if export_format == 'xlsx':
		import openpyxl
		from openpyxl.utils import get_column_letter
		from io import BytesIO

		wb = openpyxl.Workbook()
		ws = wb.active
		ws.title = 'Renewal Tracking'

		# Header row (bold)
		from openpyxl.styles import Font, numbers
		bold_font = Font(bold=True)
		for col_idx, h in enumerate(headers, 1):
			cell = ws.cell(row=1, column=col_idx, value=h)
			cell.font = bold_font

		# Column indices (1-based) that should be forced to text
		# Unit (2), Floor Plan (3), Unit Type (4), Current Term (11),
		# New Lease Term (14), Best Rate Term (18)
		text_cols = {2, 3, 4, 11, 14, 18}

		for row_idx, row in enumerate(rows, 2):
			vals = _build_row(row)
			for col_idx, val in enumerate(vals, 1):
				cell = ws.cell(row=row_idx, column=col_idx)
				if col_idx in text_cols:
					# Force text so Excel won't interpret "1-05" as a date
					cell.number_format = '@'
					cell.value = str(val) if val != '' else ''
				else:
					cell.value = val

		# Auto-size columns (approximate)
		for col_idx in range(1, len(headers) + 1):
			col_letter = get_column_letter(col_idx)
			max_len = len(headers[col_idx - 1])
			for row_idx in range(2, min(len(rows) + 2, 52)):  # sample first 50 rows
				cell_val = ws.cell(row=row_idx, column=col_idx).value
				if cell_val is not None:
					max_len = max(max_len, len(str(cell_val)))
			ws.column_dimensions[col_letter].width = min(max_len + 3, 40)

		# Freeze header row
		ws.freeze_panes = 'A2'

		buf = BytesIO()
		wb.save(buf)
		buf.seek(0)
		response = HttpResponse(
			buf.getvalue(),
			content_type='application/vnd.openxmlformats-officedocument.spreadsheetml.sheet',
		)
		response['Content-Disposition'] = f'attachment; filename="renewal_tracking_{timestamp}.xlsx"'
		return response

	# ── CSV export (default) ──
	response = HttpResponse(content_type='text/csv')
	response['Content-Disposition'] = f'attachment; filename="renewal_tracking_{timestamp}.csv"'
	writer = csv.writer(response)
	writer.writerow(headers)
	for row in rows:
		writer.writerow(_build_row(row))
	return response


@login_required
def renewal_tracking_save(request):
	"""AJAX endpoint to save renewal tracking override data."""
	import json as _json
	from dashboard.models import RenewalTrackingOverride

	if request.method != 'POST':
		return JsonResponse({'error': 'POST required'}, status=405)

	try:
		body = _json.loads(request.body)
	except (ValueError, TypeError):
		return JsonResponse({'error': 'Invalid JSON'}, status=400)

	site_unit = body.get('site_unit', '').strip()
	lease_exp = body.get('lease_exp', '').strip()
	if not site_unit or not lease_exp:
		return JsonResponse({'error': 'Missing site_unit or lease_exp'}, status=400)

	ALLOWED_FIELDS = {
		'override_offer', 'override_pct_increase',
		'contact_1', 'contact_2', 'contact_3', 'contact_4',
		'actual_offer', 'term_chosen', 'concession', 'notes',
		'renewal_decision', 'agent_assigned',
	}

	updates = {}
	fields = body.get('fields', {})
	for key, val in fields.items():
		if key not in ALLOWED_FIELDS:
			continue
		if key in ('override_offer', 'override_pct_increase', 'actual_offer'):
			updates[key] = float(val) if val not in (None, '') else None
		else:
			updates[key] = str(val) if val is not None else ''

	if not updates:
		return JsonResponse({'error': 'No valid fields'}, status=400)

	updates['updated_by'] = getattr(request.user, 'email', '') or str(request.user)

	from datetime import date as _date
	lease_date = _date.fromisoformat(lease_exp)

	obj, created = RenewalTrackingOverride.objects.update_or_create(
		site_id_property_unit_number=site_unit,
		lease_expiration=lease_date,
		defaults=updates,
	)
	return JsonResponse({'status': 'ok', 'created': created})


@login_required
def renewal_tracking_agents(request):
	"""Return list of staff/agents for a given property number."""
	from django.db import connection

	prop_num = request.GET.get('property', '').strip()
	if not prop_num:
		return JsonResponse({'agents': []})

	agents = set()
	try:
		with connection.cursor() as cur:
			# Staff from dim_info_property
			cur.execute("""
				SELECT business_manager, asst_manager
				FROM analytics.dim_info_property
				WHERE property_number = %s
				ORDER BY modified_date DESC NULLS LAST LIMIT 1
			""", [int(prop_num)])
			row = cur.fetchone()
			if row:
				for v in row:
					if v and str(v).strip():
						agents.add(str(v).strip())
			# Leasing consultants from fact_lease_expiration_renewal
			cur.execute("""
				SELECT DISTINCT leasing_consultant
				FROM analytics.fact_lease_expiration_renewal
				WHERE SPLIT_PART(site_id_property_unit_number, '-', 2)::int = %s
				  AND import_type = 'Current'
				  AND leasing_consultant IS NOT NULL AND leasing_consultant <> ''
			""", [int(prop_num)])
			for r in cur.fetchall():
				if r[0] and str(r[0]).strip():
					agents.add(str(r[0]).strip())
	except Exception as exc:
		print(f'[RENEWAL_TRACKING_AGENTS] failed: {exc}')

	return JsonResponse({'agents': sorted(agents)})


# ─────────────────────────────────────────────────────────────────────────────
# Portfolio Overview Page
# ─────────────────────────────────────────────────────────────────────────────

# Property-to-state mapping for the Overview page.
# Auto-populated from RevenueManagementPropertyInfo.xlsm
# Update this dict whenever new properties are added.
_PROPERTY_STATE_MAP = {
    '1818 Church': 'TN',
    '206 Apartments': 'OR',
    '207 East': 'WA',
    '930 Central Flats': 'FL',
    'Aiya': 'AZ',
    'Alleia Luxury': 'GA',
    'Anatole on Briarwood': 'TX',
    'Angelene Apartments': 'CA',
    'Avenue 25': 'AZ',
    'Cadia Crossing': 'AZ',
    'Canopy at Citrus Park': 'FL',
    'Canyon Falls': 'ID',
    'Cape House': 'FL',
    'Capital Crest at Godley Station': 'GA',
    'Capitol Flats': 'NM',
    'Carrington Oaks': 'TX',
    'Cedar Park': 'ID',
    'Cielo': 'NC',
    'Cielo on Gilbert': 'AZ',
    'Edgewater at the Cove': 'OR',
    'Eterno': 'FL',
    'Fifteen': 'FL',
    'Forena Revelstoke': 'TX',
    'Fusion': 'CA',
    'Granite 550': 'WY',
    'Harper': 'AZ',
    'Helm': 'WA',
    'Lakeline at Bartram Park': 'FL',
    'Lirio': 'TX',
    'Mirador': 'FL',
    'Miro': 'CA',
    'Monte Viejo': 'AZ',
    'Mountain Trail': 'AZ',
    'Nova North Valley': 'AZ',
    'Oceanside Lantana': 'FL',
    'Ocio Plaza Del Rio': 'AZ',
    'Odyssey Lake': 'GA',
    'Olympus 7th Street Station': 'TX',
    'Olympus Alameda - Phase l': 'NM',
    'Olympus Alameda - Phase ll': 'NM',
    'Olympus Auburn Lakes': 'TX',
    'Olympus Boulevard': 'TX',
    'Olympus Carrington': 'GA',
    'Olympus Chandler at the Park': 'AZ',
    'Olympus Corsair': 'CA',
    'Olympus Emerald Coast': 'FL',
    'Olympus Encantada - San Pedro': 'NM',
    'Olympus Encantada - Santa Monica': 'NM',
    'Olympus Falcon Landing': 'TX',
    'Olympus Fenwick': 'GA',
    'Olympus Grand Crossing': 'TX',
    'Olympus Harbour Island': 'FL',
    'Olympus Highlands North': 'NM',
    'Olympus Hudson Oaks': 'TX',
    'Olympus Las Colinas': 'TX',
    'Olympus Latitude': 'NM',
    'Olympus Midtown': 'TN',
    'Olympus Northpoint': 'NM',
    'Olympus Preserve at Town Center': 'FL',
    'Olympus Rodeo': 'NM',
    'Olympus Sierra Pines': 'TX',
    'Olympus Steelyard': 'AZ',
    'Olympus Stone Glen': 'TX',
    'Olympus Town Center': 'TX',
    'Olympus Waterford': 'TX',
    'Olympus Willow Park': 'TX',
    'Olympus Woodbridge': 'TX',
    'Olympus at Arroyo Verde': 'AZ',
    'Olympus at Daybreak': 'UT',
    'Olympus at Jack Britt': 'NC',
    'Olympus at Memorial': 'TX',
    'Olympus at Ten Mile': 'ID',
    'Olympus at Three Springs': 'CO',
    'Olympus at Waterside Estates': 'TX',
    'Olympus at the Canyons': 'UT',
    'Olympus at the District': 'UT',
    'Olympus de Santa Fe': 'NM',
    'Primrose at Santa Rosa Beach': 'FL',
    'Regency Apartment Homes': 'ND',
    'Reveal Apartments': 'OR',
    'Rocket Pointe': 'CO',
    'Roosevelt Lofts': 'CA',
    'Sedona Ranch': 'TX',
    'Sherman Circle': 'CA',
    'Sierra Canyon': 'AZ',
    'Sire Wellington': 'TX',
    'Solay Fort Worth': 'TX',
    'Sonoma Palms': 'NM',
    'SouthPark Morrison': 'NC',
    'Springville Oaks': 'OR',
    'Stone Gables': 'NC',
    'Stovall': 'FL',
    'Sundance Creek': 'TX',
    'Tacara at Westover Hills': 'TX',
    'The Avalyn': 'CA',
    'The Davis': 'TX',
    'The Enclave': 'GA',
    'The Griff': 'TN',
    'The Guild North Hollywood': 'CA',
    'The Hawthorne': 'FL',
    'The Heights at McArthur Park': 'NC',
    'The Legends at White Oak': 'TN',
    'The Lock at Flatirons': 'CO',
    'The Loop at 2800': 'FL',
    'The Palmer': 'NC',
    'The Plaza Taos': 'AZ',
    'The Point at Town Center': 'FL',
    'The Preserve at Greenway Park': 'WY',
    'The Residences at Escaya': 'CA',
    'The Residences at Stadium Village': '',  # not in property info sheet – update manually
    'The Slate': 'GA',
    'The Tessera': 'AZ',
    'The Village at Apison Pike': 'TN',
    'Town Commons': 'AZ',
    'Tradewinds Apartments': 'TX',
    'Trailside Apartments': 'AZ',
    'University Commons': 'ND',
    'Vive': 'AZ',
    'Waterford at Peoria': 'AZ',
}

_EXCEL_FILE_PATH = (
    r'C:\Users\NehalPatel\OneDrive - Olympus Property'
    r'\Reports\PowerBIReportsFile\RevenueManagementPropertyInfo.xlsm'
)

_PORTFOLIO_EXCEL_PATH = os.path.join(
    os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
    'Olympus Portfolio of Real Estate Owned and Managed.xlsx'
)

def _get_disposed_property_codes():
	"""Return a set of property code strings for disposed (sold) properties from the Portfolio Excel.

	A code is only treated as disposed if ALL rows with that code have a Disposition Date.
	If a code appears again with no Disposition Date (recapitalized / reused), it is active.
	"""
	import openpyxl as _openpyxl
	disposed = set()
	active = set()
	try:
		wb = _openpyxl.load_workbook(_PORTFOLIO_EXCEL_PATH, read_only=True, data_only=True)
		try:
			ws = wb['Portfolio']
			for row in ws.iter_rows(min_row=2, values_only=True):
				if not row[1]:  # No Asset Name — skip blank rows
					continue
				code = str(row[0]).strip() if row[0] is not None else ''
				try:
					code = str(int(float(code)))
				except (ValueError, TypeError):
					pass
				if not code:
					continue
				if row[26]:  # Disposition Date present — disposed entry
					disposed.add(code)
				else:  # No Disposition Date — active entry
					active.add(code)
		finally:
			wb.close()
	except Exception:
		logger.warning('_get_disposed_property_codes: failed to load Portfolio Excel', exc_info=True)
	# A code with any active row is not disposed (handles recapitalized properties)
	return disposed - active


def _load_property_excel_data():
	"""
	Read RevenueManagementPropertyInfo.xlsm and return a dict mapping
	property name → staff/contact details. Excludes Livcor properties.
	Called fresh on each AI chat request so daily Excel updates are reflected.
	"""
	try:
		import openpyxl as _openpyxl
		wb = _openpyxl.load_workbook(_EXCEL_FILE_PATH, read_only=True, keep_vba=False, data_only=True)
		ws = wb['RevenueManagementPropertyInfo']
		result = {}
		for row in ws.iter_rows(min_row=2, values_only=True):
			name = str(row[2]).strip() if row[2] else None
			if not name or name == 'None':
				continue
			investor = str(row[4]).strip() if row[4] else ''
			if 'livcor' in investor.lower() or 'blackstone' in investor.lower():
				continue
			result[name] = {
				'prop_num':         str(row[0]).strip() if row[0] else '',
				'phone':            str(row[8]).strip() if row[8] else '',
				'business_manager': str(row[11]).strip() if row[11] else '',
				'asst_manager':     str(row[13]).strip() if row[13] else '',
				'lead_maintenance': str(row[14]).strip() if row[14] else '',
				'address':          str(row[15]).strip() if row[15] else '',
				'city':             str(row[16]).strip() if row[16] else '',
				'state':            str(row[17]).strip() if row[17] else '',
				'senior_vp':        str(row[20]).strip() if row[20] else '',
				'regional_vp':      str(row[21]).strip() if row[21] else '',
				'regional_manager': str(row[22]).strip() if row[22] else '',
				'accountant':       str(row[24]).strip() if row[24] else '',
				'accounts_payable': str(row[25]).strip() if row[25] else '',
				'marketing_manager':str(row[27]).strip() if row[27] else '',
			}
		wb.close()
		return result
	except Exception:
		return {}


def _build_activity_feed():
	"""Build the Recent Activity feed from fact_lease_report + service requests."""
	from .models import ServiceRequestDrillThrough
	feed = []
	try:
		act_today  = date.today()
		act_back7  = act_today - timedelta(days=7)
		act_fwd7   = act_today + timedelta(days=7)
		_tomorrow  = act_today + timedelta(days=1)

		_mi_sql = '''
			SELECT dip.property_name,
			       COUNT(DISTINCT flr."site_id_property_unit_number") AS cnt
			FROM analytics.fact_lease_report flr
			JOIN analytics.dim_info_property dip
			  ON dip.property_number = SPLIT_PART(flr."site_id_property_unit_number", '-', 2)::int
			WHERE flr."ActualMoveInDate" >= %s AND flr."ActualMoveInDate" <= %s
			  AND (dip.investor IS NULL OR dip.investor NOT ILIKE 'Livcor')
			GROUP BY dip.property_name
			ORDER BY cnt DESC
			LIMIT 5
		'''
		# 1a) Move-ins last 7 days
		with connection.cursor() as _ac:
			_ac.execute(_mi_sql, [act_back7, act_today])
			for pn, cnt in _ac.fetchall():
				if not pn: continue
				feed.append({'type': 'move_in', 'text': f"{cnt} new resident{'s' if cnt != 1 else ''} moved in at {pn}", 'time': 'Last 7 days', 'icon_color': '#5DADE2', 'icon_bg': 'rgba(46,134,193,.18)'})
		# 1b) Move-ins next 7 days
		with connection.cursor() as _ac:
			_ac.execute(_mi_sql, [_tomorrow, act_fwd7])
			for pn, cnt in _ac.fetchall():
				if not pn: continue
				feed.append({'type': 'move_in', 'text': f"{cnt} new resident{'s' if cnt != 1 else ''} will move in at {pn}", 'time': 'Next 7 days', 'icon_color': '#5DADE2', 'icon_bg': 'rgba(46,134,193,.18)'})

		# 2a) Service requests completed last 7 days
		for row in ServiceRequestDrillThrough.objects.filter(created_date__gte=act_back7, created_date__lte=act_today, status='Complete').exclude(investor__iexact='Livcor').values('property_name').annotate(cnt=Count('request_number')).order_by('-cnt')[:5]:
			pn, cnt = row['property_name'] or 'Unknown Property', row['cnt']
			feed.append({'type': 'service', 'text': f"{cnt} service request{'s' if cnt != 1 else ''} completed at {pn}", 'time': 'Last 7 days', 'icon_color': '#E8B74A', 'icon_bg': 'rgba(232,183,74,.15)'})
		# 2b) Service requests pending next 7 days
		for row in ServiceRequestDrillThrough.objects.filter(created_date__gte=_tomorrow, created_date__lte=act_fwd7).exclude(status='Complete').exclude(investor__iexact='Livcor').values('property_name').annotate(cnt=Count('request_number')).order_by('-cnt')[:5]:
			pn, cnt = row['property_name'] or 'Unknown Property', row['cnt']
			feed.append({'type': 'service', 'text': f"{cnt} service request{'s' if cnt != 1 else ''} pending at {pn}", 'time': 'Next 7 days', 'icon_color': '#E8B74A', 'icon_bg': 'rgba(232,183,74,.15)'})

		_mo_sql = '''
			SELECT dip.property_name,
			       COUNT(DISTINCT flr."site_id_property_unit_number") AS cnt
			FROM analytics.fact_lease_report flr
			JOIN analytics.dim_info_property dip
			  ON dip.property_number = SPLIT_PART(flr."site_id_property_unit_number", '-', 2)::int
			WHERE flr."ActualMoveOutDate" >= %s AND flr."ActualMoveOutDate" <= %s
			  AND (dip.investor IS NULL OR dip.investor NOT ILIKE 'Livcor')
			GROUP BY dip.property_name
			ORDER BY cnt DESC
			LIMIT 5
		'''
		# 3a) Move-outs last 7 days
		with connection.cursor() as _ac:
			_ac.execute(_mo_sql, [act_back7, act_today])
			for pn, cnt in _ac.fetchall():
				if not pn: continue
				feed.append({'type': 'move_out', 'text': f"{cnt} unit{'s' if cnt != 1 else ''} vacated at {pn}", 'time': 'Last 7 days', 'icon_color': '#F87171', 'icon_bg': 'rgba(220,38,38,.12)'})
		# 3b) Move-outs next 7 days
		with connection.cursor() as _ac:
			_ac.execute(_mo_sql, [_tomorrow, act_fwd7])
			for pn, cnt in _ac.fetchall():
				if not pn: continue
				feed.append({'type': 'move_out', 'text': f"{cnt} unit{'s' if cnt != 1 else ''} will vacate at {pn}", 'time': 'Next 7 days', 'icon_color': '#F87171', 'icon_bg': 'rgba(220,38,38,.12)'})
	except Exception:
		pass
	return feed


@login_required
def activity_feed_api(request):
	"""JSON endpoint for auto-refreshing the Recent Activity feed."""
	import random
	feed = _build_activity_feed()
	random.shuffle(feed)
	return JsonResponse({'items': feed})


@login_required
def overview_page(request):
	"""High-level portfolio overview page inspired by the Olympus AI dashboard design."""
	_apply_sso_context({}, request)
	allowed_property_numbers, allowed_property_names = _get_user_property_access(request)

	from .models import OlympusLeaseTrendAnalysis, OlympusLeaseKpisTrendMonthly

	# ── Build base querysets – exclude Livcor (no data) ──
	snap_qs = OlympusLeaseTrendAnalysis.objects.exclude(investor__iexact='Livcor')
	kpi_qs  = OlympusLeaseKpisTrendMonthly.objects.exclude(investor__iexact='Livcor')

	if allowed_property_numbers is not None:
		if allowed_property_numbers:
			snap_qs = snap_qs.filter(property_number__in=allowed_property_numbers)
			kpi_qs  = kpi_qs.filter(property_number__in=allowed_property_numbers)
		else:
			snap_qs = snap_qs.none()
			kpi_qs  = kpi_qs.none()
	elif allowed_property_names is not None:
		if allowed_property_names:
			snap_qs = snap_qs.filter(property_name__in=allowed_property_names)
			kpi_qs  = kpi_qs.filter(property_name__in=allowed_property_names)
		else:
			snap_qs = snap_qs.none()
			kpi_qs  = kpi_qs.none()

	# ── Latest dates ──
	latest_snap_date = snap_qs.aggregate(latest=Max('snapshotdate'))['latest']
	# Use last complete KPI month (where revenue data exists)
	latest_kpi_date = (
		kpi_qs.filter(total_rental_income__isnull=False)
		.aggregate(latest=Max('enddateofmonth'))['latest']
	)

	current_snap = snap_qs.filter(snapshotdate=latest_snap_date) if latest_snap_date else snap_qs.none()
	current_kpi  = kpi_qs.filter(enddateofmonth=latest_kpi_date)  if latest_kpi_date  else kpi_qs.none()

	# ── KPI cards ──
	snap_agg = current_snap.aggregate(
		total_units=Sum('total_units'),
		total_properties=Count('property_number', distinct=True),
	)
	total_units      = snap_agg.get('total_units') or 0
	total_properties = snap_agg.get('total_properties') or 0
	# Supplement units for properties not yet in OlympusLeaseTrendAnalysis.
	# Remove each entry once the property lease data feed is active.
	_OVERVIEW_MANUAL_UNITS = {
		139: 384,  # Coronado on Briarwood (acquired Nov 2025, no trend data yet)
		810: 291,  # Terra Apartments (total_units null in actuals)
		804: 216,  # WCW Olympus Bozeman (name mismatch in Excel import)
	}
	_snap_prop_numbers = set(current_snap.values_list('property_number', flat=True))
	for _mn, _mu in _OVERVIEW_MANUAL_UNITS.items():
		if _mn not in _snap_prop_numbers:
			total_units += _mu
	# Occupancy: average of per-property percentage (exclude new/empty properties)
	occ_agg = current_snap.filter(percentage_occupacy__gt=0).aggregate(
		avg_occ_pct=Avg('percentage_occupacy')
	)
	avg_occ = round(occ_agg.get('avg_occ_pct') or 0, 1)

	rev_agg       = current_kpi.aggregate(total=Sum('total_rental_income'))
	total_revenue  = rev_agg.get('total') or 0
	total_revenue_m = round(total_revenue / 1_000_000, 2) if total_revenue else 0

	# Secondary health KPIs (latest complete month)
	# exposure/delinquency are stored as decimal fractions (0.089 = 8.9%)
	health_agg = current_kpi.aggregate(
		avg_exposure=Avg('exposure'),
		total_service_req=Sum('service_request'),
		avg_turn_time=Avg('average_turn_time'),
	)
	# Delinquency: filter out extreme outliers (valid range 0–1 as fraction)
	del_agg = current_kpi.filter(
		delinquency__gte=0, delinquency__lte=1
	).aggregate(avg_delinquency=Avg('delinquency'))
	avg_exposure    = round((health_agg.get('avg_exposure') or 0) * 100, 2)
	avg_delinquency = round((del_agg.get('avg_delinquency') or 0) * 100, 2)
	total_service   = int(health_agg.get('total_service_req') or 0)
	avg_turn        = round(health_agg.get('avg_turn_time') or 0, 1)

	rc_agg = current_kpi.aggregate(
		avg_rc=Avg('renewel_conversion'),
		total_expirations=Sum('expirations'),
		total_renewed=Sum('renewed'),
	)
	avg_renewal_conversion = round((rc_agg.get('avg_rc') or 0) * 100, 1)
	rc_expirations = int(rc_agg.get('total_expirations') or 0)
	rc_renewed     = int(rc_agg.get('total_renewed') or 0)

	# ── Enrichment stats for the four health cards ──
	exposure_unit_count = 0
	delinquency_total_dollars = None
	service_avg_days = None
	turn_unit_count = None
	try:
		_rls_clauses = ["LOWER(COALESCE(investor,'')) NOT LIKE '%%livcor%%'"]
		_rls_params = []
		if allowed_property_names is not None:
			if allowed_property_names:
				_rls_clauses.append('property_name IN (' + ','.join(['%s'] * len(allowed_property_names)) + ')')
				_rls_params.extend(allowed_property_names)
			else:
				_rls_clauses.append('1=0')
		elif allowed_property_numbers is not None:
			if allowed_property_numbers:
				_rls_clauses.append('property_name IN (' + ','.join(['%s'] * len(allowed_property_numbers)) + ')')
				_rls_params.extend(str(n) for n in allowed_property_numbers)
			else:
				_rls_clauses.append('1=0')
		_rls_w = ' WHERE ' + ' AND '.join(_rls_clauses)
		from datetime import timedelta as _td
		_cutoff = (date.today() + _td(days=56)).strftime('%Y-%m-%d')
		with connection.cursor() as _cur:
			_cur.execute(
				f'SELECT COUNT(*) FILTER (WHERE type IN (%s,%s) AND move_out_date::date <= %s)'
				f'  + COUNT(*) FILTER (WHERE type = %s AND move_out_date::date <= %s) '
				f'FROM web_ai.total_unit_occupancy_drill_through {_rls_w}',
				['Vacant Not Leased Not Ready', 'Vacant Not Leased Ready', _cutoff, 'NTV Not Leased', _cutoff] + _rls_params,
			)
			_row = _cur.fetchone()
			if _row and _row[0] is not None:
				exposure_unit_count = int(_row[0])
	except Exception:
		pass
	try:
		_del_clauses = ["LOWER(COALESCE(investor,'')) NOT LIKE '%%livcor%%'", 'total_delinquent IS NOT NULL']
		_del_params = []
		if allowed_property_names is not None:
			if allowed_property_names:
				_del_clauses.append('property_name IN (' + ','.join(['%s'] * len(allowed_property_names)) + ')')
				_del_params.extend(allowed_property_names)
			else:
				_del_clauses.append('1=0')
		elif allowed_property_numbers is not None:
			if allowed_property_numbers:
				_del_clauses.append('property_name IN (' + ','.join(['%s'] * len(allowed_property_numbers)) + ')')
				_del_params.extend(str(n) for n in allowed_property_numbers)
			else:
				_del_clauses.append('1=0')
		_del_w = ' WHERE ' + ' AND '.join(_del_clauses)
		with connection.cursor() as _cur:
			_cur.execute(f'SELECT SUM(total_delinquent::numeric) FROM web_ai.delinquency_drill_through{_del_w}', _del_params)
			_row = _cur.fetchone()
			if _row and _row[0] is not None:
				_amt = float(_row[0])
				delinquency_total_dollars = f'${_amt/1_000_000:.1f}M' if _amt >= 1_000_000 else f'${_amt/1_000:.1f}K'
	except Exception:
		pass
	try:
		_sr_clauses = ["LOWER(COALESCE(investor,'')) NOT LIKE '%%livcor%%'", 'days_open IS NOT NULL', "status NOT IN ('Complete', 'Canceled')"]
		_sr_params = []
		if allowed_property_names is not None:
			if allowed_property_names:
				_sr_clauses.append('property_name IN (' + ','.join(['%s'] * len(allowed_property_names)) + ')')
				_sr_params.extend(allowed_property_names)
			else:
				_sr_clauses.append('1=0')
		elif allowed_property_numbers is not None:
			if allowed_property_numbers:
				_sr_clauses.append('property_name IN (' + ','.join(['%s'] * len(allowed_property_numbers)) + ')')
				_sr_params.extend(str(n) for n in allowed_property_numbers)
			else:
				_sr_clauses.append('1=0')
		_sr_w = ' WHERE ' + ' AND '.join(_sr_clauses)
		with connection.cursor() as _cur:
			_cur.execute(f'SELECT ROUND(AVG(days_open::numeric), 1) FROM web_ai.service_request_drill_through{_sr_w}', _sr_params)
			_row = _cur.fetchone()
			if _row and _row[0] is not None:
				service_avg_days = float(_row[0])
	except Exception:
		pass
	try:
		_att_clauses = ['turn_time_measure_second IS NOT NULL', "LOWER(COALESCE(investor,'')) NOT LIKE '%%livcor%%'"]
		_att_params = []
		if allowed_property_names is not None:
			if allowed_property_names:
				_att_clauses.append('property_name IN (' + ','.join(['%s'] * len(allowed_property_names)) + ')')
				_att_params.extend(allowed_property_names)
			else:
				_att_clauses.append('1=0')
		elif allowed_property_numbers is not None:
			if allowed_property_numbers:
				_att_clauses.append('property_name IN (' + ','.join(['%s'] * len(allowed_property_numbers)) + ')')
				_att_params.extend(str(n) for n in allowed_property_numbers)
			else:
				_att_clauses.append('1=0')
		_att_w = ' WHERE ' + ' AND '.join(_att_clauses)
		with connection.cursor() as _cur:
			_cur.execute(f'SELECT COUNT(DISTINCT unit) FROM web_ai.avg_turn_time_drill_through{_att_w}', _att_params)
			_row = _cur.fetchone()
			if _row and _row[0] is not None:
				turn_unit_count = int(_row[0])
	except Exception:
		pass

	# Trade out enrichment: avg dollar, count, positive count
	avg_trade_out        = None
	trade_out_count      = 0
	trade_out_positive   = 0
	try:
		_to_clauses = ["LOWER(COALESCE(investor,'')) NOT LIKE '%%livcor%%'"]
		_to_params = []
		if allowed_property_names is not None:
			if allowed_property_names:
				_to_clauses.append('property_name IN (' + ','.join(['%%s'] * len(allowed_property_names)) + ')')
				_to_params.extend(allowed_property_names)
			else:
				_to_clauses.append('1=0')
		elif allowed_property_numbers is not None:
			if allowed_property_numbers:
				_to_clauses.append('property_name IN (' + ','.join(['%%s'] * len(allowed_property_numbers)) + ')')
				_to_params.extend(str(n) for n in allowed_property_numbers)
			else:
				_to_clauses.append('1=0')
		_to_w = ' WHERE ' + ' AND '.join(_to_clauses)
		with connection.cursor() as _cur:
			_cur.execute(
				f'SELECT AVG(("Trade Out $")::numeric), COUNT(*),'
				f' SUM(CASE WHEN ("Trade Out $")::numeric > 0 THEN 1 ELSE 0 END)'
				f' FROM web_ai.trade_out_drill_through{_to_w}',
				_to_params
			)
			_row = _cur.fetchone()
			if _row and _row[0] is not None:
				avg_trade_out      = round(float(_row[0]), 2)
				trade_out_count    = int(_row[1] or 0)
				trade_out_positive = int(_row[2] or 0)
	except Exception:
		pass

	# ── 12-month revenue trend ──
	ref_kpi = latest_kpi_date or date.today()
	_sy = ref_kpi.year + (ref_kpi.month - 1 - 11) // 12
	_sm = (ref_kpi.month - 1 - 11) % 12 + 1
	twelve_ago_kpi = date(_sy, _sm, 1)

	rev_rows = (kpi_qs
		.filter(enddateofmonth__gte=twelve_ago_kpi, enddateofmonth__lte=ref_kpi,
				total_rental_income__isnull=False)
		.annotate(yr=ExtractYear('enddateofmonth'), mo=ExtractMonth('enddateofmonth'))
		.values('yr', 'mo')
		.annotate(revenue=Sum('total_rental_income'))
		.order_by('yr', 'mo'))

	rev_labels, rev_data = [], []
	for r in rev_rows:
		try:
			rev_labels.append(datetime(int(r['yr']), int(r['mo']), 1).strftime('%b-%y'))
		except Exception:
			rev_labels.append(f"{r['mo']}-{r['yr']}")
		rev_data.append(round((r['revenue'] or 0) / 1_000_000, 2))

	# ── 12-month occupancy trend ──
	ref_snap = latest_snap_date or date.today()
	_sy2 = ref_snap.year + (ref_snap.month - 1 - 11) // 12
	_sm2 = (ref_snap.month - 1 - 11) % 12 + 1
	twelve_ago_snap = date(_sy2, _sm2, 1)

	occ_rows = (snap_qs
		.filter(snapshotdate__gte=twelve_ago_snap, snapshotdate__lte=ref_snap,
				percentage_occupacy__gt=0)
		.annotate(yr=ExtractYear('snapshotdate'), mo=ExtractMonth('snapshotdate'))
		.values('yr', 'mo')
		.annotate(avg_occ_val=Avg('percentage_occupacy'))
		.order_by('yr', 'mo'))

	occ_labels, occ_data = [], []
	for r in occ_rows:
		try:
			occ_labels.append(datetime(int(r['yr']), int(r['mo']), 1).strftime('%b-%y'))
		except Exception:
			occ_labels.append(f"{r['mo']}-{r['yr']}")
		occ_data.append(round(r['avg_occ_val'] or 0, 1))

	# ── State breakdown (grouped by state via _PROPERTY_STATE_MAP) ──
	prop_snap = list(current_snap.values(
		'property_name', 'total_units', 'occupied_units', 'percentage_occupacy', 'property_number'
	))
	prop_kpi = list(current_kpi.values(
		'property_name', 'total_rental_income', 'delinquency', 'exposure'
	))
	rev_prop_map = {}
	del_prop_map = {}
	exp_prop_map = {}
	for pk in prop_kpi:
		pn = pk['property_name']
		rev_prop_map[pn] = rev_prop_map.get(pn, 0) + (pk['total_rental_income'] or 0)
		d = pk.get('delinquency')
		if d is not None and 0 <= float(d) <= 1:
			del_prop_map[pn] = float(d) * 100
		e = pk.get('exposure')
		if e is not None and 0 <= float(e) <= 1:
			exp_prop_map[pn] = float(e) * 100

	# Build per-property avg concession map from trade_out_drill_through
	con_prop_map = {}
	try:
		_con_clean = "TRIM(REPLACE(REPLACE(\"Current lease Concession\"::text, '$', ''), ',', ''))"
		_con_where_parts = [
			'"Current lease Concession" IS NOT NULL',
			f"{_con_clean} ~ '^[0-9]+(\\.[0-9]+)?$'",
		]
		_con_params = []
		if allowed_property_names is not None:
			if allowed_property_names:
				_ph = ','.join(['%s'] * len(allowed_property_names))
				_con_where_parts.append(f'property_name IN ({_ph})')
				_con_params.extend(allowed_property_names)
			else:
				_con_where_parts.append('1=0')
		_con_w = 'WHERE ' + ' AND '.join(_con_where_parts)
		_con_sql = (
			'SELECT property_name, '
			f"AVG(CASE WHEN {_con_clean} ~ '^[0-9]+(\\.[0-9]+)?$' THEN {_con_clean}::numeric ELSE NULL END) "
			f'FROM web_ai.trade_out_drill_through {_con_w} GROUP BY property_name'
		)
		with connection.cursor() as _cur:
			_cur.execute(_con_sql, _con_params)
			for _pn, _avg in (_cur.fetchall() or []):
				if _pn and _avg is not None:
					con_prop_map[_pn] = float(_avg)
	except Exception as _con_exc:
		print(f'[OVERVIEW] concessions map failed: {_con_exc}')

	state_agg = {}  # state → {units, properties, occ_sum, occ_count, revenue, del_sum, del_count, exp_sum, exp_count, con_sum, con_count}
	for p in prop_snap:
		pname = p['property_name'] or ''
		state = _PROPERTY_STATE_MAP.get(pname, '') or 'Other'
		if state not in state_agg:
			state_agg[state] = {
				'units': 0, 'properties': 0, 'occ_sum': 0, 'occ_count': 0, 'revenue': 0,
				'del_sum': 0, 'del_count': 0, 'exp_sum': 0, 'exp_count': 0, 'con_sum': 0, 'con_count': 0,
			}
		state_agg[state]['units'] += p['total_units'] or 0
		state_agg[state]['properties'] += 1
		pct = p['percentage_occupacy'] or 0
		if pct > 0:
			state_agg[state]['occ_sum'] += pct
			state_agg[state]['occ_count'] += 1
		state_agg[state]['revenue'] += rev_prop_map.get(pname, 0)
		if pname in del_prop_map:
			state_agg[state]['del_sum']   += del_prop_map[pname]
			state_agg[state]['del_count'] += 1
		if pname in exp_prop_map:
			state_agg[state]['exp_sum']   += exp_prop_map[pname]
			state_agg[state]['exp_count'] += 1
		if pname in con_prop_map:
			state_agg[state]['con_sum']   += con_prop_map[pname]
			state_agg[state]['con_count'] += 1

	regional_data = []
	for state, agg in sorted(state_agg.items(), key=lambda x: -x[1]['units']):
		occ_pct = round(agg['occ_sum'] / agg['occ_count'], 1) if agg['occ_count'] else 0
		regional_data.append({
			'name':        state,
			'units':       agg['units'],
			'properties':  agg['properties'],
			'occupancy':   occ_pct,
			'revenue':     round(agg['revenue'] / 1_000_000, 2),
			'delinquency':  round(agg['del_sum'] / agg['del_count'], 2) if agg['del_count'] else None,
			'exposure':     round(agg['exp_sum'] / agg['exp_count'], 2) if agg['exp_count'] else None,
			'concessions':  round(agg['con_sum'] / agg['con_count'], 0) if agg['con_count'] else None,
		})

	# ── Recent Activity feed ──
	activity_feed = _build_activity_feed()

	# ── Property list & unit count from dashboard source ──
	property_list = []
	portfolio_unit_count = 0
	try:
		_occ_view = 'web_ai.total_unit_occupancy_drill_through'
		_plist_sql = (
			"SELECT DISTINCT property_name FROM " + _occ_view
			+ " WHERE property_name IS NOT NULL AND TRIM(property_name::text) <> ''"
		)
		_plist_params = []
		if allowed_property_names is not None:
			if allowed_property_names:
				_plist_sql += f" AND property_name IN ({','.join(['%s'] * len(allowed_property_names))})"
				_plist_params.extend(allowed_property_names)
			else:
				_plist_sql += ' AND 1=0'
		_plist_sql += ' ORDER BY property_name'
		with connection.cursor() as cur:
			cur.execute(_plist_sql, _plist_params)
			property_list = [r[0] for r in cur.fetchall()]
		# Unit count
		_ucount_sql = (
			"SELECT COUNT(*) FROM " + _occ_view
			+ " WHERE property_name IS NOT NULL AND TRIM(property_name::text) <> ''"
		)
		_ucount_params = []
		if allowed_property_names is not None:
			if allowed_property_names:
				_ucount_sql += f" AND property_name IN ({','.join(['%s'] * len(allowed_property_names))})"
				_ucount_params.extend(allowed_property_names)
			else:
				_ucount_sql += ' AND 1=0'
		with connection.cursor() as cur:
			cur.execute(_ucount_sql, _ucount_params)
			portfolio_unit_count = cur.fetchone()[0] or 0
	except Exception as _ov_exc:
		print('Overview property list/unit count failed:', _ov_exc)
		property_list = []
		portfolio_unit_count = 0

	# ── Override exposure with live 8-week calculation (same as Property Dashboard) ──
	live_exposure = avg_exposure  # fallback to KPI-based value
	try:
		_exp_info = _prepare_exposure_drill_query(request)
		if not _exp_info.get('error'):
			_exp_cols    = _exp_info['columns']
			_exp_clauses = _exp_info['filter_clauses']
			_exp_params  = _exp_info['filter_params']
			# Count total units with the same filters
			_where = ' WHERE ' + ' AND '.join(_exp_clauses) if _exp_clauses else ''
			with connection.cursor() as _cur:
				_cur.execute(f"SELECT COUNT(*) FROM {EXPOSURE_DRILL_VIEW}{_where}", _exp_params)
				_tot = (_cur.fetchone() or [0])[0] or 0
			if _tot:
				_unit_type_col = next((c for c in _exp_cols if c.lower() in ('unit type', 'vacant status', 'type')), None)
				_move_out_col  = next((c for c in _exp_cols if 'move' in c.lower() and 'out' in c.lower()), None)
				if not _unit_type_col:
					_unit_type_col = _find_column_by_keywords(_exp_cols, ['unit', 'type']) or _find_column_by_keywords(_exp_cols, ['vacant', 'status'])
				if not _move_out_col:
					_move_out_col = _find_column_by_keywords(_exp_cols, ['move', 'out'])
				if _unit_type_col and _move_out_col:
					_mc = {'unit_type': _unit_type_col, 'move_out_date': _move_out_col}
					_, _ov_ratio = _compute_exposure_8_weeks(_exp_clauses, _exp_params, _mc, _tot)
					if _ov_ratio is not None:
						live_exposure = round(_ov_ratio * 100, 2)
	except Exception as _exp_exc:
		print('Overview live exposure calc failed:', _exp_exc)

	# ── Year-over-Year for Portfolio Health cards ──
	health_yoy = {}
	try:
		if latest_kpi_date:
			py_kpi_date_target = latest_kpi_date.replace(year=latest_kpi_date.year - 1)
			# Find actual prior year KPI month closest to target
			py_kpi_date = (
				kpi_qs.filter(
					enddateofmonth__year=py_kpi_date_target.year,
					enddateofmonth__month=py_kpi_date_target.month,
				).aggregate(latest=Max('enddateofmonth'))
			)['latest']
			if py_kpi_date:
				py_kpi = kpi_qs.filter(enddateofmonth=py_kpi_date)
				py_health = py_kpi.aggregate(
					avg_exposure=Avg('exposure'),
					total_service_req=Sum('service_request'),
					avg_turn_time=Avg('average_turn_time'),
					avg_rc=Avg('renewel_conversion'),
				)
				py_del = py_kpi.filter(
					delinquency__gte=0, delinquency__lte=1
				).aggregate(avg_delinquency=Avg('delinquency'))

				py_exposure_pct = round((py_health.get('avg_exposure') or 0) * 100, 2)
				py_delinquency_pct = round((py_del.get('avg_delinquency') or 0) * 100, 2)
				py_service = int(py_health.get('total_service_req') or 0)
				py_turn = round(py_health.get('avg_turn_time') or 0, 1)
				py_rc   = round((py_health.get('avg_rc') or 0) * 100, 1)

				def _pp_yoy(curr, prior, fmt='pct'):
					"""Percentage-point difference for rate metrics."""
					try:
						c, p = float(curr), float(prior)
						diff = round(c - p, 2)
						if fmt == 'pct':
							c_str = f"{c:.2f}%"
							p_str = f"{p:.2f}%"
						else:
							c_str = f"{c:,.0f}"
							p_str = f"{p:,.0f}"
						return {'pct': abs(diff), 'up': diff > 0,
						        'curr': c_str, 'prior': p_str}
					except Exception:
						return None

				def _pct_yoy(curr, prior, fmt='num'):
					"""Relative % change for count metrics."""
					try:
						c, p = float(curr), float(prior)
						if p == 0:
							return None
						pct = round((c - p) / abs(p) * 100, 1)
						if fmt == 'dec':
							c_str = f"{c:.1f}"
							p_str = f"{p:.1f}"
						else:
							c_str = f"{c:,.0f}"
							p_str = f"{p:,.0f}"
						return {'pct': abs(pct), 'up': pct > 0,
						        'curr': c_str, 'prior': p_str}
					except Exception:
						return None

				# Exposure: use live_exposure for current (pp diff, up = bad)
				health_yoy['exposure'] = _pp_yoy(live_exposure, py_exposure_pct)
				# Delinquency: pp diff, up = bad
				health_yoy['delinquency'] = _pp_yoy(avg_delinquency, py_delinquency_pct)
				# Service requests: relative % change, up = bad
				health_yoy['service_requests'] = _pct_yoy(total_service, py_service)
				# Avg turn time: relative % change, up = bad
				health_yoy['avg_turn_time'] = _pct_yoy(avg_turn, py_turn, 'dec')
				health_yoy['renewal_conversion'] = _pp_yoy(avg_renewal_conversion, py_rc)
				health_yoy['py_label'] = py_kpi_date.strftime('%b %Y')
	except Exception as _yoy_exc:
		print('Overview health YoY failed:', _yoy_exc)
		health_yoy = {}

	context = {
		'total_units':       total_units,
		'total_properties':  total_properties,
		'avg_occupancy':     avg_occ,
		'total_revenue_m':   total_revenue_m,
		'avg_exposure':      live_exposure,
		'avg_delinquency':   avg_delinquency,
		'total_service':     total_service,
		'avg_turn':          avg_turn,
		'health_yoy':        health_yoy,
		'avg_renewal_conversion': avg_renewal_conversion,
		'rc_expirations':         rc_expirations,
		'rc_renewed':             rc_renewed,
		'avg_trade_out':          avg_trade_out,
		'trade_out_count':        trade_out_count,
		'trade_out_positive':     trade_out_positive,
		'exposure_unit_count':       exposure_unit_count,
		'delinquency_total_dollars': delinquency_total_dollars,
		'service_avg_days':          service_avg_days,
		'turn_unit_count':           turn_unit_count,
		'revenue_trend_json':   json.dumps({'labels': rev_labels, 'data': rev_data}),
		'occupancy_trend_json': json.dumps({'labels': occ_labels, 'data': occ_data}),
		'regional_json':        json.dumps(regional_data),
		'period_display':       latest_snap_date.strftime('%b-%Y') if latest_snap_date else '',
		'activity_feed':        activity_feed,
		'property_list':        property_list,
		'portfolio_unit_count': portfolio_unit_count,
	}
	# Embed snapshot data inline so Rankings renders on page load (no AJAX needed)
	try:
		_snap_resp = property_snapshots_api(request)
		context['snapshot_data_json'] = _snap_resp.content.decode('utf-8')
	except Exception:
		context['snapshot_data_json'] = '{}'
	return render(request, 'dashboard/overview.html', context)


def _ai_chat_incidents(request, user_message, mode, page_label, filters_dict, filter_context):
	"""Handle AI chat when on the Critical Incidents page — only answer about incident data."""
	import anthropic as _anthropic
	from django.conf import settings as _settings
	from datetime import date as _date
	from django.db.models import Count, Q, Avg
	from .models import CriticalIncident

	api_key = getattr(_settings, 'ANTHROPIC_API_KEY', '')

	# Build filter context for incidents
	inc_filter_parts = []
	if filters_dict.get('state'): inc_filter_parts.append(f"State: {filters_dict['state']}")
	if filters_dict.get('property'): inc_filter_parts.append(f"Property: {filters_dict['property']}")
	if filters_dict.get('rm'): inc_filter_parts.append(f"Regional Manager: {filters_dict['rm']}")
	if filters_dict.get('issue_type'): inc_filter_parts.append(f"Issue Type: {filters_dict['issue_type']}")
	if filters_dict.get('critical_only'): inc_filter_parts.append("Critical Only")
	if filters_dict.get('view_mode'): inc_filter_parts.append(f"View: {filters_dict['view_mode']}")
	inc_filter_context = '; '.join(inc_filter_parts) if inc_filter_parts else 'No filters applied (all incidents)'

	try:
		today = _date.today()
		all_incidents = CriticalIncident.objects.all()
		pending_qs = all_incidents.filter(is_resolved=False)
		completed_qs = all_incidents.filter(is_resolved=True)

		total_all = all_incidents.count()
		pending_count = pending_qs.count()
		completed_count = completed_qs.count()
		critical_count = all_incidents.filter(is_critical_final=True).count()
		pending_critical = pending_qs.filter(is_critical_final=True).count()

		# Avg days open for pending
		pending_with_dates = list(pending_qs.filter(incident_datetime__isnull=False).values_list('incident_datetime', flat=True))
		avg_days_open = round(sum((today - dt.date()).days for dt in pending_with_dates) / len(pending_with_dates), 1) if pending_with_dates else 0

		# Avg resolution time for completed
		completed_with_dates = completed_qs.filter(incident_datetime__isnull=False, date_resolved__isnull=False)
		resolution_days = []
		for inc in completed_with_dates.values_list('incident_datetime', 'date_resolved'):
			delta = (inc[1] - inc[0].date()).days
			if 0 <= delta <= 3650:
				resolution_days.append(delta)
		avg_resolution = round(sum(resolution_days) / len(resolution_days), 1) if resolution_days else 0

		# By state breakdown
		state_breakdown = list(
			all_incidents.exclude(state='').values('state')
			.annotate(total=Count('id'), critical=Count('id', filter=Q(is_critical_final=True)),
			          pending=Count('id', filter=Q(is_resolved=False)))
			.order_by('-total')
		)
		state_lines = [f"  {s['state']}: {s['total']} total ({s['pending']} pending, {s['critical']} critical)" for s in state_breakdown]
		state_section = '\n'.join(state_lines) if state_lines else '  (no state data)'

		# By issue type
		type_breakdown = list(
			all_incidents.exclude(critical_issue_type='').values('critical_issue_type')
			.annotate(total=Count('id'), pending=Count('id', filter=Q(is_resolved=False)))
			.order_by('-total')
		)
		type_lines = [f"  {t['critical_issue_type']}: {t['total']} total ({t['pending']} pending)" for t in type_breakdown]
		type_section = '\n'.join(type_lines) if type_lines else '  (no issue type data)'

		# By regional manager
		rm_breakdown = list(
			all_incidents.exclude(portfolio='').values('portfolio')
			.annotate(total=Count('id'), pending=Count('id', filter=Q(is_resolved=False)),
			          critical=Count('id', filter=Q(is_critical_final=True)))
			.order_by('-total')[:20]
		)
		rm_lines = [f"  {r['portfolio']}: {r['total']} total ({r['pending']} pending, {r['critical']} critical)" for r in rm_breakdown]
		rm_section = '\n'.join(rm_lines) if rm_lines else '  (no RM data)'

		# By property (top 20)
		prop_breakdown = list(
			all_incidents.exclude(property_name='').values('property_name')
			.annotate(total=Count('id'), pending=Count('id', filter=Q(is_resolved=False)),
			          critical=Count('id', filter=Q(is_critical_final=True)))
			.order_by('-total')[:20]
		)
		prop_lines = [f"  {p['property_name']}: {p['total']} total ({p['pending']} pending, {p['critical']} critical)" for p in prop_breakdown]
		prop_section = '\n'.join(prop_lines) if prop_lines else '  (no property data)'

		# Status breakdown for pending
		status_breakdown = list(
			pending_qs.exclude(incident_status='').values('incident_status')
			.annotate(count=Count('id')).order_by('-count')
		)
		status_lines = [f"  {s['incident_status']}: {s['count']}" for s in status_breakdown]
		status_section = '\n'.join(status_lines) if status_lines else '  (no status data)'

		# Recent pending incidents (oldest 15)
		recent_pending = list(
			pending_qs.filter(incident_datetime__isnull=False)
			.order_by('incident_datetime')[:15]
			.values('property_name', 'state', 'portfolio', 'critical_issue_type',
			        'incident_datetime', 'incident_status', 'is_critical_final', 'description')
		)
		recent_lines = []
		for inc in recent_pending:
			days = (today - inc['incident_datetime'].date()).days
			crit_tag = ' [CRITICAL]' if inc['is_critical_final'] else ''
			desc_short = (inc['description'] or '')[:120]
			recent_lines.append(
				f"  {inc['property_name']} ({inc['state']}) | {days} days open | "
				f"{inc['critical_issue_type']} | Status: {inc['incident_status']}{crit_tag}\n"
				f"    Desc: {desc_short}"
			)
		recent_section = '\n'.join(recent_lines) if recent_lines else '  (no pending incidents)'

		# Last import info
		last_import = CriticalIncident.objects.order_by('-imported_at').values_list('imported_at', flat=True).first()
		last_import_str = last_import.strftime('%B %d, %Y %I:%M %p') if last_import else 'unknown'

		incident_context = (
			f"You are Olympus AI, an intelligent assistant for Olympus Property Management.\n"
			f"You are on the CRITICAL INCIDENT REPORTING page. You ONLY have access to critical incident data.\n"
			f"Do NOT answer questions about portfolio occupancy, revenue, financial data, demographics, or other topics.\n"
			f"If asked about non-incident topics, politely redirect: 'I can only help with critical incident data on this page. "
			f"Please navigate to the main dashboard for portfolio questions.'\n\n"

			f"INCIDENT SUMMARY (as of {today.strftime('%B %d, %Y')}):\n"
			f"- Total incidents: {total_all} | Pending: {pending_count} | Completed: {completed_count}\n"
			f"- Critical incidents: {critical_count} ({pending_critical} pending)\n"
			f"- Avg days open (pending): {avg_days_open} days\n"
			f"- Avg resolution time (completed): {avg_resolution} days\n"
			f"- Last data import: {last_import_str}\n\n"

			f"INCIDENTS BY STATE:\n{state_section}\n\n"

			f"INCIDENTS BY ISSUE TYPE:\n{type_section}\n\n"

			f"INCIDENTS BY REGIONAL MANAGER (top 20):\n{rm_section}\n\n"

			f"INCIDENTS BY PROPERTY (top 20):\n{prop_section}\n\n"

			f"PENDING INCIDENT STATUS BREAKDOWN:\n{status_section}\n\n"

			f"OLDEST PENDING INCIDENTS (up to 15):\n{recent_section}\n\n"

			f"CRITICAL INSTRUCTIONS:\n"
			f"- ONLY answer questions about critical incidents. Do not discuss portfolio financials, occupancy, demographics, etc.\n"
			f"- NEVER invent numbers. Only report exact figures from the data above.\n"
			f"- Always state the data date when reporting metrics.\n"
			f"- Active filters: {inc_filter_context}\n"
			f"- Current mode: {mode.upper()} | Current page: {page_label}\n"
			f"- Format numbers clearly. Use plain language for descriptions."
		)
	except Exception as _ctx_exc:
		import traceback as _tb
		print("ai_chat incidents context error:", _tb.format_exc())
		incident_context = (
			"You are Olympus AI on the Critical Incident Reporting page. "
			f"Incident data failed to load (error: {_ctx_exc}). "
			"Inform the user that incident data could not be retrieved."
		)

	try:
		client = _anthropic.Anthropic(api_key=api_key)
		response = client.messages.create(
			model='claude-sonnet-4-20250514',
			max_tokens=1024,
			system=incident_context,
			messages=[{'role': 'user', 'content': user_message}],
		)
		reply = response.content[0].text
	except Exception as e:
		reply = f'Error communicating with AI: {e}'

	return JsonResponse({'reply': reply})


def ai_chat(request):
	"""Backend endpoint for the Olympus AI chat panel on the Overview page."""
	if request.method != 'POST':
		return JsonResponse({'reply': 'Method not allowed.'}, status=405)

	import anthropic as _anthropic
	from django.conf import settings as _settings

	api_key = getattr(_settings, 'ANTHROPIC_API_KEY', '')
	if not api_key:
		return JsonResponse({'reply': 'AI is not configured. Please add ANTHROPIC_API_KEY to the .env file.'})

	try:
		body = json.loads(request.body)
		user_message = (body.get('message') or '').strip()
		mode = (body.get('mode') or 'chat').strip()
		page = (body.get('page') or 'dashboard').strip()
		filters_dict = body.get('filters') or {}
	except (json.JSONDecodeError, KeyError):
		return JsonResponse({'reply': 'Invalid request.'}, status=400)

	# Build a natural-language filter context string
	filter_parts = []
	if filters_dict.get('property'): filter_parts.append(f"Property filter: {filters_dict['property']}")
	if filters_dict.get('period'):   filter_parts.append(f"Period: {filters_dict['period']}")
	if filters_dict.get('investor'): filter_parts.append(f"Investor: {filters_dict['investor']}")
	if filters_dict.get('manager'):  filter_parts.append(f"Regional Manager: {filters_dict['manager']}")
	if filters_dict.get('status'):   filter_parts.append(f"Resident status: {filters_dict['status']}")
	filter_context = ('; '.join(filter_parts)) if filter_parts else 'No filters applied (full portfolio)'

	page_labels = {
		'dashboard':    'Property Dashboard (occupancy, rents, leasing, move-ins/outs)',
		'overview':     'Portfolio Overview (high-level portfolio health and trends)',
		'financial':    'Financial Reporting (revenue, delinquency, income trends)',
		'demographics': 'Demographics Analytics (resident profiles, age, income, employment, screening)',
		'cards':        'Corporate Card Spend (transaction history, category spend, vendor analysis)',
		'analytics':    'Property Analytics (market rent, leasing velocity, applications, renewals)',
		'incidents':    'Critical Incident Reporting (incident tracking, resolution, state breakdown)',
	}
	page_label = page_labels.get(page, 'Property Dashboard')

	if not user_message:
		return JsonResponse({'reply': 'Please enter a message.'}, status=400)

	# ── INCIDENTS PAGE: build incident-specific context instead of portfolio data ──
	if page == 'incidents':
		return _ai_chat_incidents(request, user_message, mode, page_label, filters_dict, filter_context)

	# Build live portfolio context from DB
	try:
		from datetime import date as _date
		from dashboard.models import OlympusLeaseMoveoutReasonsTrendMonthly as _MoveoutModel

		# ── Current snapshot summary ──────────────────────────────────────────
		snap_latest = OlympusLeaseTrendAnalysis.objects.aggregate(latest=Max('snapshotdate'))['latest']
		base_snap = (
			OlympusLeaseTrendAnalysis.objects
			.filter(snapshotdate=snap_latest)
			.exclude(investor__iexact='Livcor')
		)

		# Apply user-selected filters from the UI
		_f_props = filters_dict.get('properties_list') or []
		_f_prop  = (filters_dict.get('property') or '').strip()
		_f_inv   = (filters_dict.get('investor') or '').strip()
		_f_mgr   = (filters_dict.get('manager') or '').strip()
		if _f_props:
			base_snap = base_snap.filter(property_name__in=_f_props)
		elif _f_prop and 'Properties' not in _f_prop:
			base_snap = base_snap.filter(property_name__iexact=_f_prop)
		if _f_inv:
			base_snap = base_snap.filter(investor__iexact=_f_inv)
		if _f_mgr:
			base_snap = base_snap.filter(regional_area_manager__iexact=_f_mgr)

		snap_agg = base_snap.aggregate(
			total_properties=Count('property_number', distinct=True),
			total_units=Sum('total_units'),
			avg_occupancy=Avg('percentage_occupacy'),
		)

		# ── Current-month MTD move-ins/move-outs (sum of daily counts) ─────────
		# total_move_ins/total_move_outs are daily counts per snapshot row — SUM across the month for MTD total
		snap_month_start = snap_latest.replace(day=1)
		_mtd_base = (
			OlympusLeaseTrendAnalysis.objects
			.filter(snapshotdate__gte=snap_month_start, snapshotdate__lte=snap_latest)
			.exclude(investor__iexact='Livcor')
		)
		if _f_props:
			_mtd_base = _mtd_base.filter(property_name__in=_f_props)
		elif _f_prop and 'Properties' not in _f_prop:
			_mtd_base = _mtd_base.filter(property_name__iexact=_f_prop)
		if _f_inv:
			_mtd_base = _mtd_base.filter(investor__iexact=_f_inv)
		if _f_mgr:
			_mtd_base = _mtd_base.filter(regional_area_manager__iexact=_f_mgr)
		mtd_agg = _mtd_base.aggregate(total_move_ins=Sum('total_move_ins'), total_move_outs=Sum('total_move_outs'))

		# ── Latest complete KPI month ─────────────────────────────────────────
		kpi_latest = (
			OlympusLeaseKpisTrendMonthly.objects
			.filter(total_rental_income__isnull=False)
			.exclude(investor__iexact='Livcor')
			.aggregate(latest=Max('enddateofmonth'))['latest']
		)
		# Build shared KPI filter kwargs matching the user-selected filters
		_kpi_extra = {}
		if _f_props:
			_kpi_extra['property_name__in'] = _f_props
		elif _f_prop and 'Properties' not in _f_prop:
			_kpi_extra['property_name__iexact'] = _f_prop
		if _f_inv:
			_kpi_extra['investor__iexact'] = _f_inv

		kpi_agg = (
			OlympusLeaseKpisTrendMonthly.objects
			.filter(enddateofmonth=kpi_latest, **_kpi_extra)
			.exclude(investor__iexact='Livcor')
			.aggregate(total_revenue=Sum('total_rental_income'), avg_exposure=Avg('exposure'))
		)
		del_agg = (
			OlympusLeaseKpisTrendMonthly.objects
			.filter(enddateofmonth=kpi_latest, delinquency__gte=0, delinquency__lte=1, **_kpi_extra)
			.exclude(investor__iexact='Livcor')
			.aggregate(avg_delinquency=Avg('delinquency'))
		)

		total_props = snap_agg.get('total_properties') or 0
		total_units = snap_agg.get('total_units') or 0
		avg_occ     = round(float(snap_agg.get('avg_occupancy') or 0), 1)
		total_rev   = float(kpi_agg.get('total_revenue') or 0)
		avg_exp     = round(float(kpi_agg.get('avg_exposure') or 0) * 100, 2)
		avg_del     = round(float(del_agg.get('avg_delinquency') or 0) * 100, 2)
		snap_date   = snap_latest.strftime('%B %d, %Y') if snap_latest else 'today'
		kpi_month   = kpi_latest.strftime('%B %Y') if kpi_latest else 'latest month'
		snap_move_ins  = mtd_agg.get('total_move_ins') or 0
		snap_move_outs = mtd_agg.get('total_move_outs') or 0
		snap_cur_month = snap_latest.strftime('%B %Y')

		# ── Per-property current data ─────────────────────────────────────────
		prop_rows = (
			base_snap
			.filter(percentage_occupacy__gt=0)
			.values('property_name', 'property_number', 'total_units', 'occupied_units',
			        'percentage_occupacy', 'regional_area_manager', 'investor',
			        'total_move_ins', 'total_move_outs', 'ntv', 'applications')
			.order_by('property_name')
		)
		# Latest KPI per property for delinquency/exposure/revenue
		kpi_prop_rows = (
			OlympusLeaseKpisTrendMonthly.objects
			.filter(enddateofmonth=kpi_latest, **_kpi_extra)
			.exclude(investor__iexact='Livcor')
			.values('property_number', 'property_name', 'delinquency', 'exposure',
			        'total_rental_income', 'average_turn_time')
		)
		kpi_prop_map = {}
		for r in kpi_prop_rows:
			kpi_prop_map[r['property_number']] = r

		# Load fresh Excel staff data (user updates this file daily)
		excel_data = _load_property_excel_data()

		prop_lines = []
		staff_lines = []
		for p in prop_rows:
			pnum = p['property_number']
			pname = p['property_name'] or ''
			occ  = round(float(p['percentage_occupacy'] or 0), 1)
			units = p['total_units'] or 0
			occ_units = p['occupied_units'] or 0
			state = _PROPERTY_STATE_MAP.get(pname, 'N/A')
			kp = kpi_prop_map.get(pnum, {})
			rev   = f"${float(kp['total_rental_income']):,.0f}" if kp.get('total_rental_income') else 'N/A'
			delin = f"{round(float(kp['delinquency'])*100,1)}%" if kp.get('delinquency') is not None and 0 <= float(kp['delinquency']) <= 1 else 'N/A'
			exp_  = f"{round(float(kp['exposure'])*100,1)}%" if kp.get('exposure') is not None and 0 <= float(kp['exposure']) <= 1 else 'N/A'
			move_in  = p.get('total_move_ins') or 0
			move_out = p.get('total_move_outs') or 0
			ntv_cnt  = p.get('ntv') or 0
			apps     = p.get('applications') or 0
			prop_lines.append(
				f"  {pname} ({state}) | {occ_units}/{units} units | Occ: {occ}% | "
				f"Rev: {rev} | Delinq: {delin} | Exposure: {exp_} | "
				f"Move-ins: {move_in} | Move-outs: {move_out} | NTV: {ntv_cnt} | Apps: {apps} | "
				f"Mgr: {p['regional_area_manager'] or 'N/A'}"
			)
			# Build staff directory line from Excel
			ex = excel_data.get(pname, {})
			if ex:
				city_state = f"{ex.get('city','')}, {ex.get('state','')}" if ex.get('city') else ex.get('state','')
				staff_lines.append(
					f"  {pname} | {city_state} | {ex.get('address','')} | Phone: {ex.get('phone','N/A')}\n"
					f"    Business Manager: {ex.get('business_manager','N/A')}"
					+ (f" | Asst Mgr: {ex['asst_manager']}" if ex.get('asst_manager') else '')
					+ f"\n    Accountant: {ex.get('accountant','N/A')}"
					+ f" | Accts Payable: {ex.get('accounts_payable','N/A')}"
					+ f"\n    Regional Manager: {ex.get('regional_manager','N/A')}"
					+ f" | Regional VP: {ex.get('regional_vp','N/A')}"
					+ f" | Senior VP: {ex.get('senior_vp','N/A')}"
					+ (f"\n    Lead Maintenance: {ex['lead_maintenance']}" if ex.get('lead_maintenance') else '')
					+ (f" | Marketing Mgr: {ex['marketing_manager']}" if ex.get('marketing_manager') else '')
				)
		prop_section  = '\n'.join(prop_lines)  if prop_lines  else '  (no property data available)'
		staff_section = '\n\n'.join(staff_lines) if staff_lines else '  (no staff data available — check Excel file)'

		# ── Monthly occupancy trend (trailing 12 months) ──────────────────────
		from django.db.models.functions import TruncMonth as _TruncMonth
		occ_trend = (
			OlympusLeaseTrendAnalysis.objects
			.exclude(investor__iexact='Livcor')
			.filter(percentage_occupacy__gt=0)
			.annotate(month=_TruncMonth('snapshotdate'))
			.values('month')
			.annotate(avg_occ=Avg('percentage_occupacy'))
			.order_by('-month')[:12]
		)
		occ_trend_lines = [
			f"  {r['month'].strftime('%b %Y')}: {round(float(r['avg_occ']),1)}%"
			for r in occ_trend
		]
		occ_trend_section = '\n'.join(reversed(occ_trend_lines)) if occ_trend_lines else '  (no trend data)'

		# ── Monthly KPI trend (trailing 12 months) ────────────────────────────
		kpi_trend = (
			OlympusLeaseKpisTrendMonthly.objects
			.exclude(investor__iexact='Livcor')
			.filter(total_rental_income__isnull=False)
			.values('enddateofmonth')
			.annotate(
				revenue=Sum('total_rental_income'),
				avg_exp=Avg('exposure'),
			)
			.order_by('-enddateofmonth')[:12]
		)
		kpi_del_trend = (
			OlympusLeaseKpisTrendMonthly.objects
			.exclude(investor__iexact='Livcor')
			.filter(total_rental_income__isnull=False, delinquency__gte=0, delinquency__lte=1)
			.values('enddateofmonth')
			.annotate(avg_del=Avg('delinquency'))
			.order_by('-enddateofmonth')[:12]
		)
		del_by_month = {r['enddateofmonth']: r['avg_del'] for r in kpi_del_trend}
		kpi_trend_lines = []
		for r in kpi_trend:
			m = r['enddateofmonth']
			rev = float(r['revenue'] or 0)
			exp = round(float(r['avg_exp'] or 0)*100,1)
			dl  = round(float(del_by_month.get(m) or 0)*100,1)
			kpi_trend_lines.append(
				f"  {m.strftime('%b %Y')}: Revenue ${rev:,.0f} | Exposure {exp}% | Delinquency {dl}%"
			)
		kpi_trend_section = '\n'.join(reversed(kpi_trend_lines)) if kpi_trend_lines else '  (no KPI trend data)'

		# ── Move-out reasons for latest complete KPI month ────────────────────
		# Apply same property/investor filters as rest of the data
		_moveout_q = _MoveoutModel.objects.filter(enddateofmonth=kpi_latest).exclude(investor__iexact='Livcor')
		if _f_props:
			_moveout_q = _moveout_q.filter(property_name__in=_f_props)
		elif _f_prop and 'Properties' not in _f_prop:
			_moveout_q = _moveout_q.filter(property_name__iexact=_f_prop)
		if _f_inv:
			_moveout_q = _moveout_q.filter(investor__iexact=_f_inv)
		moveout_reasons_qs = list(
			_moveout_q
			.values('moveout_category')
			.annotate(count=Sum('move_out_count'))
			.order_by('-count')
		)
		moveout_total = sum(r['count'] for r in moveout_reasons_qs if r.get('count'))
		moveout_reason_lines = [
			f"  {r['moveout_category']}: {r['count']}"
			for r in moveout_reasons_qs if r.get('count')
		]
		moveout_section = (
			f"  Total move-outs: {moveout_total}\n" + '\n'.join(moveout_reason_lines)
			if moveout_reason_lines else '  (no move-out data for this period/property)'
		)

		# ── Renewals & leasing activity for latest complete KPI month ─────────
		# IMPORTANT: apply the same _kpi_extra filter so property-specific queries stay accurate
		renewals_agg = (
			OlympusLeaseKpisTrendMonthly.objects
			.filter(enddateofmonth=kpi_latest, **_kpi_extra)
			.exclude(investor__iexact='Livcor')
			.aggregate(
				total_expirations=Sum('expirations'),
				total_renewed=Sum('renewed'),
				total_service_requests=Sum('service_request'),
			)
		)
		total_expirations = renewals_agg.get('total_expirations') or 0
		total_renewed = renewals_agg.get('total_renewed') or 0
		# Compute renewal rate directly from counts (renewel_conversion field is often NULL)
		renewal_rate = round(total_renewed / total_expirations * 100, 1) if total_expirations else 0
		total_sr = renewals_agg.get('total_service_requests') or 0

		# ── Per-property renewal history (last 12 months) – shown when a single property is filtered ──
		prop_renewal_section = ''
		if (_f_prop and 'Properties' not in _f_prop) or (len(_f_props) == 1):
			_single_prop = _f_prop or _f_props[0]
			prop_renewal_rows = (
				OlympusLeaseKpisTrendMonthly.objects
				.filter(property_name__iexact=_single_prop)
				.exclude(investor__iexact='Livcor')
				.order_by('-enddateofmonth')[:12]
				.values('enddateofmonth', 'expirations', 'renewed', 'total_rental_income',
				        'delinquency', 'exposure', 'average_turn_time', 'service_request')
			)
			renewal_history_lines = []
			for r in prop_renewal_rows:
				exp = r['expirations'] or 0
				ren = r['renewed'] or 0
				rate = round(ren/exp*100,1) if exp else 0
				rev = f"${float(r['total_rental_income']):,.0f}" if r.get('total_rental_income') else 'N/A'
				delin = f"{round(float(r['delinquency'])*100,1)}%" if r.get('delinquency') is not None and 0 <= float(r['delinquency']) <= 1 else 'N/A'
				exp_  = f"{round(float(r['exposure'])*100,1)}%"  if r.get('exposure')    is not None and 0 <= float(r['exposure']) <= 1    else 'N/A'
				renewal_history_lines.append(
					f"  {r['enddateofmonth'].strftime('%b %Y')}: Expirations={exp} | Renewed={ren} | Rate={rate}% | Revenue={rev} | Delinq={delin} | Exposure={exp_}"
				)
			# Add monthly move-in/move-out totals from OlympusLeaseTrendAnalysis (SUM of daily counts per month)
			from django.db.models.functions import TruncMonth as _TM2
			movein_monthly = (
				OlympusLeaseTrendAnalysis.objects
				.filter(property_name__iexact=_single_prop)
				.exclude(investor__iexact='Livcor')
				.annotate(month=_TM2('snapshotdate'))
				.values('month')
				.annotate(move_ins=Sum('total_move_ins'), move_outs=Sum('total_move_outs'))
				.order_by('-month')[:13]
			)
			# TruncMonth on a DateField returns a date object (not datetime), so skip .date()
			movein_map = {r['month']: (r['move_ins'] or 0, r['move_outs'] or 0) for r in movein_monthly}

			# Merge move-in data into renewal history lines
			merged_lines = []
			for r in prop_renewal_rows:
				exp = r['expirations'] or 0
				ren = r['renewed'] or 0
				rate = round(ren/exp*100,1) if exp else 0
				rev = f"${float(r['total_rental_income']):,.0f}" if r.get('total_rental_income') else 'N/A'
				delin = f"{round(float(r['delinquency'])*100,1)}%" if r.get('delinquency') is not None and 0 <= float(r['delinquency']) <= 1 else 'N/A'
				exp_  = f"{round(float(r['exposure'])*100,1)}%"    if r.get('exposure')    is not None and 0 <= float(r['exposure'])    <= 1 else 'N/A'
				# Get matching move-in/out for this month from snapshot data
				month_key = r['enddateofmonth'].replace(day=1)
				mi, mo = movein_map.get(month_key, ('N/A', 'N/A'))
				merged_lines.append(
					f"  {r['enddateofmonth'].strftime('%b %Y')}: MoveIns={mi} | MoveOuts={mo} | "
					f"Expirations={exp} | Renewed={ren} | Rate={rate}% | Revenue={rev} | Delinq={delin} | Exposure={exp_}"
				)

			if merged_lines:
				prop_renewal_section = (
					f"\n{_single_prop.upper()} — MONTHLY HISTORY (last 12 months, newest first):\n"
					f"  (Move-ins/Move-outs = monthly totals from daily snapshot data)\n"
					+ '\n'.join(merged_lines)
					+ '\n'
				)

		# ── Budget data summary ──────────────────────────────────────────
		from dashboard.models import BudgetLineItem as _BLI
		budget_years = list(_BLI.objects.values_list('year', flat=True).distinct().order_by('year'))
		budget_section = ''
		if budget_years:
			# Build a concise budget summary for AI context
			_budget_lines = []
			_budget_lines.append(f"BUDGET DATA (years available: {', '.join(str(y) for y in budget_years)}):")

			# Per-year portfolio totals (from summary rows)
			for _by in budget_years:
				_yr_rev = _BLI.objects.filter(
					year=_by, account_code='TOTAL_OPERATING_REVENUE', is_summary_line=True
				).aggregate(total=Sum('amount'))['total']
				_yr_exp = _BLI.objects.filter(
					year=_by, account_code='TOTAL_OPERATING_EXPENSE', is_summary_line=True
				).aggregate(total=Sum('amount'))['total']
				_yr_noi = _BLI.objects.filter(
					year=_by, account_code='NET_OPERATING_INCOME', is_summary_line=True
				).aggregate(total=Sum('amount'))['total']
				_yr_capex = _BLI.objects.filter(
					year=_by, account_code='TOTAL_CAPITAL_EXPENDITURES', is_summary_line=True
				).aggregate(total=Sum('amount'))['total']
				_yr_props = _BLI.objects.filter(year=_by).values('property_code').distinct().count()
				_budget_lines.append(
					f"  {_by}: {_yr_props} properties | "
					f"Revenue: ${float(_yr_rev or 0):,.0f} | "
					f"OpEx: ${float(_yr_exp or 0):,.0f} | "
					f"NOI: ${float(_yr_noi or 0):,.0f} | "
					f"CapEx: ${float(_yr_capex or 0):,.0f}"
				)

			# Per-property budget for filtered property (if single property selected)
			if (_f_prop and 'Properties' not in _f_prop) or (len(_f_props) == 1):
				_bp_name = _f_prop or _f_props[0]
				# Find matching property code
				_bp_match = _BLI.objects.filter(property_name__iexact=_bp_name).values_list('property_code', flat=True).first()
				if _bp_match:
					_budget_lines.append(f"\n  BUDGET DETAIL — {_bp_name.upper()} (code {_bp_match}):")
					for _by in budget_years:
						_bp_rows = _BLI.objects.filter(
							property_code=_bp_match, year=_by, is_summary_line=True
						).values('account_name', 'month', 'amount').order_by('month')
						# Group by summary line
						_bp_totals = {}
						for r in _bp_rows:
							key = r['account_name']
							_bp_totals.setdefault(key, 0)
							_bp_totals[key] += float(r['amount'] or 0)
						if _bp_totals:
							_budget_lines.append(f"    {_by}:")
							for k, v in _bp_totals.items():
								_budget_lines.append(f"      {k}: ${v:,.0f}")

			# Top-level subcategory breakdown for latest budget year
			_latest_by = budget_years[-1]
			_subcat_totals = (
				_BLI.objects.filter(year=_latest_by, is_summary_line=False)
				.exclude(category='')
				.values('category', 'subcategory')
				.annotate(total=Sum('amount'))
				.order_by('category', '-total')
			)
			_budget_lines.append(f"\n  {_latest_by} BUDGET BY CATEGORY (all properties):")
			for sc in _subcat_totals:
				if sc['subcategory'] and sc['total']:
					_budget_lines.append(f"    {sc['category']} > {sc['subcategory']}: ${float(sc['total']):,.0f}")

			budget_section = '\n'.join(_budget_lines) + '\n\n'

		# ── Actual Income Statement (trailing 12 months) ────────────────
		from dashboard.models import IncomeStatementActual as _ISA
		actuals_section = ''
		_isa_count = _ISA.objects.count()
		if _isa_count > 0:
			_as_of = _ISA.objects.first().as_of_date
			_actuals_lines = [f"ACTUAL INCOME STATEMENT (portfolio-wide, as of {_as_of}):"]

			# Monthly revenue/expense/NOI actuals
			_act_months = (
				_ISA.objects.filter(account_code__in=[
					'TOTAL_OPERATING_REVENUE', 'TOTAL_OPERATING_EXPENSE', 'NET_OPERATING_INCOME'
				])
				.values('year', 'month', 'is_mtd', 'account_code')
				.annotate(total=Sum('amount'))
				.order_by('year', 'month')
			)
			_act_by_month = {}
			for r in _act_months:
				key = f"{r['year']}-{r['month']:02d}"
				mtd = ' (MTD)' if r['is_mtd'] else ''
				_act_by_month.setdefault(key + mtd, {})[r['account_code']] = float(r['total'])

			for period, vals in _act_by_month.items():
				rev = vals.get('TOTAL_OPERATING_REVENUE', 0)
				exp = vals.get('TOTAL_OPERATING_EXPENSE', 0)
				noi = vals.get('NET_OPERATING_INCOME', 0)
				_actuals_lines.append(f"  {period}: Revenue ${rev:,.0f} | OpEx ${exp:,.0f} | NOI ${noi:,.0f}")

			# Trailing 12-month totals
			_t12_rev = _ISA.objects.filter(account_code='TOTAL_OPERATING_REVENUE').aggregate(t=Sum('amount'))['t']
			_t12_noi = _ISA.objects.filter(account_code='NET_OPERATING_INCOME').aggregate(t=Sum('amount'))['t']
			_t12_capex = _ISA.objects.filter(account_code='TOTAL_CAPITAL_EXPENDITURES').aggregate(t=Sum('amount'))['t']
			_actuals_lines.append(
				f"  TRAILING 12-MONTH TOTALS: Revenue ${float(_t12_rev or 0):,.0f} | "
				f"NOI ${float(_t12_noi or 0):,.0f} | CapEx ${float(_t12_capex or 0):,.0f}"
			)

			actuals_section = '\n'.join(_actuals_lines) + '\n\n'

		# ── Income Statement YoY Summary (2019–2025 + YTD) ───────────────
		from dashboard.models import IncomeStatementSummary as _ISS
		yoy_section = ''
		_iss_count = _ISS.objects.count()
		if _iss_count > 0:
			_yoy_lines = ["INCOME STATEMENT YEAR-OVER-YEAR SUMMARY (portfolio-wide):"]
			_key_accounts = [
				'Total Operating Revenue', 'Total Rental Income', 'Other Income',
				'Total Operating Expense', 'Net Operating Income',
				'Total Operating Cash Flow', 'Capital Expenditures',
				'Net Income', 'Adjusted Net Cash Flow',
			]
			for acct in _key_accounts:
				_annual = list(
					_ISS.objects.filter(account_name=acct, period_type='annual')
					.order_by('year').values_list('year', 'amount')
				)
				_ytd = _ISS.objects.filter(account_name=acct, period_type='ytd').first()
				_prior_ytd = _ISS.objects.filter(account_name=acct, period_type='prior_ytd').first()
				if _annual:
					parts = [f"{y}: ${float(a):,.0f}" for y, a in _annual]
					line = f"  {acct}: " + " | ".join(parts)
					if _ytd and _prior_ytd:
						diff = float(_ytd.period_diff or 0)
						pct = float(_ytd.period_pct_var or 0)
						line += f" || YTD {_ytd.year}: ${float(_ytd.amount):,.0f} vs Prior YTD: ${float(_prior_ytd.amount):,.0f} (Diff: ${diff:,.0f}, {pct:+.1f}%)"
					_yoy_lines.append(line)
			yoy_section = '\n'.join(_yoy_lines) + '\n\n'

		portfolio_context = (
			f"You are Olympus AI, an intelligent assistant for Olympus Property Management.\n"
			f"You have access to live portfolio data as of {snap_date}.\n\n"

			f"PORTFOLIO SUMMARY (Olympus-managed only, excludes Livcor):\n"
			f"- Properties: {total_props} | Total Units: {total_units:,}\n"
			f"- Current Avg Occupancy: {avg_occ}%  [snapshot date: {snap_date}]\n"
			f"- Revenue ({kpi_month}): ${total_rev:,.0f}  [month: {kpi_month}]\n"
			f"- Avg Exposure: {avg_exp}% | Avg Delinquency: {avg_del}%  [month: {kpi_month}]\n"
			f"- Move-ins ({snap_cur_month} MTD, summed daily counts through {snap_date}): {snap_move_ins:,}\n"
			f"- Move-outs ({snap_cur_month} MTD, summed daily counts through {snap_date}): {snap_move_outs:,}\n\n"

			f"LEASING ACTIVITY ({kpi_month} – last complete month):\n"
			f"- Lease Expirations: {total_expirations:,} | Renewals: {total_renewed:,} | Renewal Rate: {renewal_rate}%\n"
			f"  (Note: renewal rate = renewed ÷ expirations; renewel_conversion field is often NULL in source data)\n"
			f"- Service Requests: {total_sr:,}\n\n"

			f"MOVE-OUT REASONS ({kpi_month}):\n{moveout_section}\n\n"

			f"MONTHLY OCCUPANCY TREND (last 12 months):\n{occ_trend_section}\n\n"

			f"MONTHLY FINANCIAL TREND (last 12 months):\n{kpi_trend_section}\n\n"

			+ (prop_renewal_section + '\n' if prop_renewal_section else '')

			+ f"ALL PROPERTIES – FINANCIAL, OCCUPANCY & LEASING (as of {snap_date}):\n"
			f"(Move-ins/Move-outs/NTV/Apps are current month MTD counts from the snapshot)\n"
			f"{prop_section}\n\n"

			f"ALL PROPERTIES – STAFF & CONTACT DIRECTORY (from Excel roster, updated daily):\n{staff_section}\n\n"

			+ (budget_section if budget_section else '')
			+ (actuals_section if actuals_section else '')
			+ (yoy_section if yoy_section else '')

			+ f"CRITICAL INSTRUCTIONS — READ CAREFULLY:\n"
			f"- NEVER invent, estimate, or assume numbers. ONLY report exact figures shown in the data above.\n"
			f"- If a number is not present in the data above, say clearly 'this data is not available'.\n"
			f"- ALWAYS state the data period with every metric you report (e.g. 'as of {snap_date}', 'for {kpi_month}').\n"
			f"- When filters are applied, ONLY use data from the filtered subset — do not mix in portfolio-wide totals.\n"
			f"- Active filters: {filter_context}\n"
			f"- Current mode: {mode.upper()} | Current page: {page_label}\n"
			f"- Tailor your response to what is most relevant on the {page_label} page.\n"
			f"- For staff questions use the STAFF & CONTACT DIRECTORY section.\n"
			f"- Move-in/move-out counts are monthly totals (SUM of daily snapshot values). In the portfolio summary they are {snap_cur_month} MTD. In the per-property history they are full monthly totals.\n"
			f"- Move-out reasons and renewals (expirations/renewed) are from the KPI table for {kpi_month}.\n"
			f"- Format numbers clearly (percentages with %, revenue with $ and commas).\n"
			f"- BUDGET DATA: You have annual budget data by property and account category. You can answer questions about budgeted revenue, expenses, NOI, CapEx, and compare across years/properties. Budget amounts are monthly breakdowns aggregated to annual totals.\n"
			f"- ACTUAL INCOME STATEMENT: You have trailing 12-month actual P&L data (portfolio-wide). You can compare actual vs. budget, show monthly revenue/expense/NOI trends, and identify variances. MTD = month-to-date (partial month).\n"
			f"- YoY INCOME STATEMENT SUMMARY: You have annual income statement totals from 2019-2025 plus current and prior YTD comparisons. Use this to answer year-over-year trend questions, growth rates, and YTD variance analysis.\n\n"
			f"FORMATTING (your output renders as styled markdown):\n"
			f"- Use ## headers for major sections and ### for subsections.\n"
			f"- Use **bold** for key metrics, property names, and important values.\n"
			f"- Present comparisons and multi-property data in markdown tables:\n"
			f"  | Property | Occupancy | Revenue | Status |\n"
			f"  |----------|-----------|---------|--------|\n"
			f"  | Name     | 94.5%     | $150K   | Good   |\n"
			f"- Use > blockquotes for critical findings or executive summaries.\n"
			f"- Use bullet lists for action items and recommendations.\n"
			f"- Use --- horizontal rules to separate major sections."
		)
	except Exception as _ctx_exc:
		import traceback as _tb
		print("ai_chat portfolio context error:", _tb.format_exc())
		portfolio_context = (
			"You are Olympus AI, an intelligent assistant for Olympus Property Management. "
			f"Live portfolio data failed to load (error: {_ctx_exc}). "
			"Do NOT say the system is unavailable or make up data. "
			"State that the data could not be retrieved and describe the error to the user."
		)

	try:
		client = _anthropic.Anthropic(api_key=api_key)
		response = client.messages.create(
			model='claude-sonnet-4-20250514',
			max_tokens=2048,
			system=portfolio_context,
			messages=[{'role': 'user', 'content': user_message}],
		)
		reply = response.content[0].text
	except Exception as e:
		reply = f'Error communicating with AI: {e}'

	return JsonResponse({'reply': reply})


def _ai_agent_incidents(request, user_message, filters_dict, api_key):
	"""Agentic AI for the Critical Incidents page — incident-specific tools only."""
	import anthropic as _anthropic
	from datetime import date as _date
	from django.db.models import Count, Q, Avg
	from .models import CriticalIncident

	tools = [
		{
			'name': 'get_incident_summary',
			'description': 'Get overall incident summary: total, pending, completed, critical counts, avg days open, avg resolution time.',
			'input_schema': {'type': 'object', 'properties': {}, 'required': []},
		},
		{
			'name': 'get_incidents_by_state',
			'description': 'Get incident counts grouped by state with pending/critical breakdowns.',
			'input_schema': {'type': 'object', 'properties': {
				'state': {'type': 'string', 'description': 'Optional 2-letter state code to filter to a single state'},
			}, 'required': []},
		},
		{
			'name': 'get_incidents_by_property',
			'description': 'Get incident counts by property, sorted by most incidents. Optionally filter by state or issue type.',
			'input_schema': {'type': 'object', 'properties': {
				'state': {'type': 'string', 'description': 'Optional state filter'},
				'issue_type': {'type': 'string', 'description': 'Optional issue type filter'},
				'pending_only': {'type': 'boolean', 'description': 'Only show pending incidents (default false)'},
				'limit': {'type': 'integer', 'description': 'Max results (default 15)'},
			}, 'required': []},
		},
		{
			'name': 'get_incidents_by_manager',
			'description': 'Get incident counts by regional manager (portfolio field), with pending/critical breakdowns.',
			'input_schema': {'type': 'object', 'properties': {
				'manager': {'type': 'string', 'description': 'Optional manager name to filter'},
			}, 'required': []},
		},
		{
			'name': 'search_incidents',
			'description': 'Search incidents by keyword, state, property, issue type, status, or date range. Returns individual incident details.',
			'input_schema': {'type': 'object', 'properties': {
				'keyword': {'type': 'string', 'description': 'Search in description, property name, status'},
				'state': {'type': 'string', 'description': '2-letter state code'},
				'property_name': {'type': 'string', 'description': 'Property name (partial match)'},
				'issue_type': {'type': 'string', 'description': 'Issue type filter'},
				'pending_only': {'type': 'boolean', 'description': 'Only pending incidents'},
				'critical_only': {'type': 'boolean', 'description': 'Only critical incidents'},
				'min_days_open': {'type': 'integer', 'description': 'Minimum days since incident'},
				'sort_by': {'type': 'string', 'enum': ['oldest', 'newest', 'days_open'], 'description': 'Sort order'},
				'limit': {'type': 'integer', 'description': 'Max results (default 10)'},
			}, 'required': []},
		},
	]

	def _execute_incident_tool(tool_name, tool_input):
		try:
			today = _date.today()

			if tool_name == 'get_incident_summary':
				all_inc = CriticalIncident.objects.all()
				pending = all_inc.filter(is_resolved=False)
				completed = all_inc.filter(is_resolved=True)
				pending_dates = list(pending.filter(incident_datetime__isnull=False).values_list('incident_datetime', flat=True))
				avg_open = round(sum((today - dt.date()).days for dt in pending_dates) / len(pending_dates), 1) if pending_dates else 0
				res_days = []
				for inc in completed.filter(incident_datetime__isnull=False, date_resolved__isnull=False).values_list('incident_datetime', 'date_resolved'):
					d = (inc[1] - inc[0].date()).days
					if 0 <= d <= 3650: res_days.append(d)
				avg_res = round(sum(res_days) / len(res_days), 1) if res_days else 0
				return {
					'date': today.isoformat(),
					'total': all_inc.count(), 'pending': pending.count(), 'completed': completed.count(),
					'critical': all_inc.filter(is_critical_final=True).count(),
					'pending_critical': pending.filter(is_critical_final=True).count(),
					'avg_days_open': avg_open, 'avg_resolution_days': avg_res,
					'properties_affected': all_inc.values('property_name').distinct().count(),
					'states_affected': all_inc.exclude(state='').values('state').distinct().count(),
				}

			elif tool_name == 'get_incidents_by_state':
				qs = CriticalIncident.objects.exclude(state='')
				if tool_input.get('state'):
					qs = qs.filter(state=tool_input['state'].upper())
				rows = list(qs.values('state').annotate(
					total=Count('id'), pending=Count('id', filter=Q(is_resolved=False)),
					critical=Count('id', filter=Q(is_critical_final=True))
				).order_by('-total'))
				return {'states': rows}

			elif tool_name == 'get_incidents_by_property':
				qs = CriticalIncident.objects.exclude(property_name='')
				if tool_input.get('state'): qs = qs.filter(state=tool_input['state'].upper())
				if tool_input.get('issue_type'): qs = qs.filter(critical_issue_type__icontains=tool_input['issue_type'])
				if tool_input.get('pending_only'): qs = qs.filter(is_resolved=False)
				limit = min(int(tool_input.get('limit') or 15), 30)
				rows = list(qs.values('property_name', 'state').annotate(
					total=Count('id'), pending=Count('id', filter=Q(is_resolved=False)),
					critical=Count('id', filter=Q(is_critical_final=True))
				).order_by('-total')[:limit])
				return {'properties': rows}

			elif tool_name == 'get_incidents_by_manager':
				qs = CriticalIncident.objects.exclude(portfolio='')
				if tool_input.get('manager'): qs = qs.filter(portfolio__icontains=tool_input['manager'])
				rows = list(qs.values('portfolio').annotate(
					total=Count('id'), pending=Count('id', filter=Q(is_resolved=False)),
					critical=Count('id', filter=Q(is_critical_final=True))
				).order_by('-total'))
				return {'managers': rows}

			elif tool_name == 'search_incidents':
				qs = CriticalIncident.objects.all()
				if tool_input.get('keyword'):
					kw = tool_input['keyword']
					qs = qs.filter(Q(description__icontains=kw) | Q(property_name__icontains=kw) | Q(incident_status__icontains=kw))
				if tool_input.get('state'): qs = qs.filter(state=tool_input['state'].upper())
				if tool_input.get('property_name'): qs = qs.filter(property_name__icontains=tool_input['property_name'])
				if tool_input.get('issue_type'): qs = qs.filter(critical_issue_type__icontains=tool_input['issue_type'])
				if tool_input.get('pending_only'): qs = qs.filter(is_resolved=False)
				if tool_input.get('critical_only'): qs = qs.filter(is_critical_final=True)
				if tool_input.get('min_days_open'):
					from datetime import timedelta
					cutoff = today - timedelta(days=tool_input['min_days_open'])
					qs = qs.filter(incident_datetime__date__lte=cutoff, is_resolved=False)

				sort = tool_input.get('sort_by', 'oldest')
				if sort == 'newest': qs = qs.order_by('-incident_datetime')
				elif sort == 'days_open': qs = qs.order_by('incident_datetime')
				else: qs = qs.order_by('incident_datetime')

				limit = min(int(tool_input.get('limit') or 10), 20)
				results = []
				for inc in qs[:limit]:
					days = (today - inc.incident_datetime.date()).days if inc.incident_datetime else None
					results.append({
						'property_name': inc.property_name, 'state': inc.state,
						'regional_manager': inc.portfolio, 'issue_type': inc.critical_issue_type,
						'incident_date': inc.incident_datetime.strftime('%m/%d/%Y') if inc.incident_datetime else None,
						'days_open': days, 'status': inc.incident_status,
						'is_critical': inc.is_critical_final, 'is_resolved': inc.is_resolved,
						'date_resolved': inc.date_resolved.strftime('%m/%d/%Y') if inc.date_resolved else None,
						'description': (inc.description or '')[:200],
					})
				return {'total_matching': qs.count(), 'incidents': results}

			else:
				return {'error': f'Unknown tool: {tool_name}'}

		except Exception as _te:
			import traceback as _tb
			print(f'ai_agent_incidents tool error ({tool_name}):', _tb.format_exc())
			return {'error': str(_te)}

	system_prompt = (
		"You are Olympus AI Agent on the Critical Incident Reporting page. "
		"You have tools to query the critical incident database. Use them to answer questions.\n\n"
		"IMPORTANT: You can ONLY answer questions about critical incidents. "
		"Do NOT answer questions about portfolio financials, occupancy, revenue, demographics, or other topics. "
		"If asked about non-incident topics, politely redirect the user to the main dashboard.\n\n"
		"TOOLS AVAILABLE:\n"
		"- get_incident_summary: overall counts, avg days open, avg resolution time\n"
		"- get_incidents_by_state(state?): state-level breakdown\n"
		"- get_incidents_by_property(state?, issue_type?, pending_only?, limit?): property-level breakdown\n"
		"- get_incidents_by_manager(manager?): regional manager breakdown\n"
		"- search_incidents(keyword?, state?, property_name?, issue_type?, pending_only?, critical_only?, min_days_open?, sort_by?, limit?): search individual incidents\n\n"
		"INSTRUCTIONS:\n"
		"- Call tools as needed to answer the question. You may call multiple tools.\n"
		"- NEVER invent numbers. Only report what tools return.\n"
		"- Be concise but thorough.\n"
		f"- Active filters: {filters_dict}\n"
	)

	try:
		client = _anthropic.Anthropic(api_key=api_key)
		messages = [{'role': 'user', 'content': user_message}]
		MAX_ITERATIONS = 6

		for _ in range(MAX_ITERATIONS):
			response = client.messages.create(
				model='claude-sonnet-4-20250514',
				max_tokens=2048,
				system=system_prompt,
				tools=tools,
				messages=messages,
			)
			if response.stop_reason == 'end_turn':
				reply = next((block.text for block in response.content if hasattr(block, 'text')), 'No response generated.')
				return JsonResponse({'reply': reply})

			if response.stop_reason == 'tool_use':
				messages.append({'role': 'assistant', 'content': response.content})
				tool_results = []
				for block in response.content:
					if block.type == 'tool_use':
						result = _execute_incident_tool(block.name, block.input)
						tool_results.append({
							'type': 'tool_result',
							'tool_use_id': block.id,
							'content': json.dumps(result),
						})
				messages.append({'role': 'user', 'content': tool_results})
				continue
			break

		reply = next((block.text for block in response.content if hasattr(block, 'text')), 'Agent reached maximum steps.')
		return JsonResponse({'reply': reply})
	except Exception as e:
		return JsonResponse({'reply': f'Error communicating with AI: {e}'})


@login_required
def ai_agent(request):
	"""Agentic AI endpoint — Claude uses tool_use to autonomously query live portfolio data."""
	if request.method != 'POST':
		return JsonResponse({'reply': 'Method not allowed.'}, status=405)

	import anthropic as _anthropic
	from django.conf import settings as _settings

	api_key = getattr(_settings, 'ANTHROPIC_API_KEY', '')
	if not api_key:
		return JsonResponse({'reply': 'AI is not configured. Please add ANTHROPIC_API_KEY to the .env file.'})

	try:
		body = json.loads(request.body)
		user_message = (body.get('message') or '').strip()
		page = (body.get('page') or 'dashboard').strip()
		filters_dict = body.get('filters') or {}
	except (json.JSONDecodeError, KeyError):
		return JsonResponse({'reply': 'Invalid request.'}, status=400)

	if not user_message:
		return JsonResponse({'reply': 'Please enter a message.'}, status=400)

	# ── INCIDENTS PAGE: use incident-specific agent tools ──
	if page == 'incidents':
		return _ai_agent_incidents(request, user_message, filters_dict, api_key)

	# ── Tool definitions ───────────────────────────────────────────────────────
	tools = [
		{
			'name': 'get_portfolio_summary',
			'description': 'Get current portfolio-wide KPIs: total properties, units, occupancy, revenue, delinquency, exposure, and MTD move-ins/move-outs.',
			'input_schema': {'type': 'object', 'properties': {}, 'required': []},
		},
		{
			'name': 'get_property_details',
			'description': 'Get full details for a single property by name: occupancy, revenue, delinquency, exposure, move-ins, move-outs, NTV, renewals, and 12-month history.',
			'input_schema': {
				'type': 'object',
				'properties': {
					'property_name': {'type': 'string', 'description': 'Exact or partial property name'},
				},
				'required': ['property_name'],
			},
		},
		{
			'name': 'search_properties',
			'description': (
				'Search and filter all properties by criteria. All parameters are optional. '
				'Returns a ranked list of matching properties with key KPIs.'
			),
			'input_schema': {
				'type': 'object',
				'properties': {
					'min_occupancy':   {'type': 'number', 'description': 'Minimum occupancy % (e.g. 85)'},
					'max_occupancy':   {'type': 'number', 'description': 'Maximum occupancy %'},
					'min_delinquency': {'type': 'number', 'description': 'Minimum delinquency % (e.g. 3)'},
					'max_delinquency': {'type': 'number', 'description': 'Maximum delinquency %'},
					'state':           {'type': 'string', 'description': 'Two-letter state code, e.g. TX'},
					'investor':        {'type': 'string', 'description': 'Investor name filter'},
					'sort_by':         {'type': 'string', 'enum': ['occupancy', 'revenue', 'delinquency', 'exposure', 'units'], 'description': 'Field to sort by'},
					'sort_desc':       {'type': 'boolean', 'description': 'Sort descending (default true)'},
					'limit':           {'type': 'integer', 'description': 'Max results to return (default 10)'},
				},
				'required': [],
			},
		},
		{
			'name': 'get_occupancy_trend',
			'description': 'Get monthly occupancy trend for the last 12 months, optionally scoped to a specific property.',
			'input_schema': {
				'type': 'object',
				'properties': {
					'property_name': {'type': 'string', 'description': 'Optional: specific property name. Leave blank for portfolio-wide trend.'},
				},
				'required': [],
			},
		},
		{
			'name': 'get_financial_trend',
			'description': 'Get monthly revenue, delinquency, and exposure trend for the last 12 months, optionally scoped to a specific property.',
			'input_schema': {
				'type': 'object',
				'properties': {
					'property_name': {'type': 'string', 'description': 'Optional: specific property name. Leave blank for portfolio-wide trend.'},
				},
				'required': [],
			},
		},
		{
			'name': 'get_budget_data',
			'description': (
				'Query budget data by year, property, and/or category. Returns budgeted revenue, expenses, NOI, '
				'CapEx, and detailed account-level breakdowns. Can compare across years.'
			),
			'input_schema': {
				'type': 'object',
				'properties': {
					'year': {'type': 'integer', 'description': 'Budget year (e.g. 2025). If omitted, returns all available years summary.'},
					'property_name': {'type': 'string', 'description': 'Optional: property name to filter by (partial match).'},
					'category': {'type': 'string', 'enum': ['Income', 'Expense', 'CapEx', 'NOI'], 'description': 'Optional: filter by category.'},
					'subcategory': {'type': 'string', 'description': 'Optional: filter by subcategory (e.g. "Payroll & Benefits", "Marketing", "Utility Expense").'},
					'detail_level': {'type': 'string', 'enum': ['summary', 'monthly', 'accounts'], 'description': 'Level of detail: summary (annual totals), monthly (month-by-month), accounts (individual account lines). Default: summary.'},
				},
				'required': [],
			},
		},
		{
			'name': 'get_actuals_data',
			'description': (
				'Query actual (not budget) income statement data — trailing 12-month portfolio P&L. '
				'Returns actual revenue, expenses, NOI, CapEx by month. Use to compare actual vs. budget.'
			),
			'input_schema': {
				'type': 'object',
				'properties': {
					'category': {'type': 'string', 'enum': ['Income', 'Expense', 'CapEx', 'NOI', 'Debt'], 'description': 'Optional: filter by category.'},
					'subcategory': {'type': 'string', 'description': 'Optional: filter by subcategory.'},
					'detail_level': {'type': 'string', 'enum': ['summary', 'monthly', 'accounts'], 'description': 'summary=trailing 12m totals, monthly=month-by-month, accounts=line items. Default: summary.'},
				},
				'required': [],
			},
		},
		{
			'name': 'get_yoy_summary',
			'description': (
				'Query year-over-year income statement summary data (2019-2025 + YTD). '
				'Returns annual totals for key P&L lines, plus YTD comparison with period diff and % variance. '
				'Use for historical trend analysis, growth rates, and YTD performance.'
			),
			'input_schema': {
				'type': 'object',
				'properties': {
					'account_name': {'type': 'string', 'description': 'Optional: specific account name (e.g. "Net Operating Income", "Total Operating Revenue"). If omitted, returns all accounts.'},
					'year': {'type': 'integer', 'description': 'Optional: filter to a specific year.'},
					'period_type': {'type': 'string', 'enum': ['annual', 'ytd', 'prior_ytd', 'all'], 'description': 'Filter by period type. Default: all.'},
				},
				'required': [],
			},
		},
	]

	# ── Tool execution ────────────────────────────────────────────────────────
	def _execute_tool(tool_name, tool_input):
		try:
			if tool_name == 'get_portfolio_summary':
				snap_latest = OlympusLeaseTrendAnalysis.objects.aggregate(latest=Max('snapshotdate'))['latest']
				snap_agg = (
					OlympusLeaseTrendAnalysis.objects
					.filter(snapshotdate=snap_latest)
					.exclude(investor__iexact='Livcor')
					.aggregate(
						total_properties=Count('property_number', distinct=True),
						total_units=Sum('total_units'),
						avg_occupancy=Avg('percentage_occupacy'),
					)
				)
				kpi_latest = (
					OlympusLeaseKpisTrendMonthly.objects
					.filter(total_rental_income__isnull=False)
					.exclude(investor__iexact='Livcor')
					.aggregate(latest=Max('enddateofmonth'))['latest']
				)
				kpi_agg = (
					OlympusLeaseKpisTrendMonthly.objects
					.filter(enddateofmonth=kpi_latest)
					.exclude(investor__iexact='Livcor')
					.aggregate(total_revenue=Sum('total_rental_income'), avg_exposure=Avg('exposure'))
				)
				del_agg = (
					OlympusLeaseKpisTrendMonthly.objects
					.filter(enddateofmonth=kpi_latest, delinquency__gte=0, delinquency__lte=1)
					.exclude(investor__iexact='Livcor')
					.aggregate(avg_delinquency=Avg('delinquency'))
				)
				snap_month_start = snap_latest.replace(day=1)
				mtd_agg = (
					OlympusLeaseTrendAnalysis.objects
					.filter(snapshotdate__gte=snap_month_start, snapshotdate__lte=snap_latest)
					.exclude(investor__iexact='Livcor')
					.aggregate(total_move_ins=Sum('total_move_ins'), total_move_outs=Sum('total_move_outs'))
				)
				return {
					'snapshot_date': snap_latest.strftime('%B %d, %Y'),
					'kpi_month': kpi_latest.strftime('%B %Y'),
					'total_properties': snap_agg.get('total_properties') or 0,
					'total_units': snap_agg.get('total_units') or 0,
					'avg_occupancy_pct': round(float(snap_agg.get('avg_occupancy') or 0), 1),
					'total_revenue': round(float(kpi_agg.get('total_revenue') or 0), 0),
					'avg_delinquency_pct': round(float(del_agg.get('avg_delinquency') or 0) * 100, 2),
					'avg_exposure_pct': round(float(kpi_agg.get('avg_exposure') or 0) * 100, 2),
					'mtd_move_ins': mtd_agg.get('total_move_ins') or 0,
					'mtd_move_outs': mtd_agg.get('total_move_outs') or 0,
				}

			elif tool_name == 'get_property_details':
				prop_name = (tool_input.get('property_name') or '').strip()
				snap_latest = OlympusLeaseTrendAnalysis.objects.aggregate(latest=Max('snapshotdate'))['latest']
				snap_row = (
					OlympusLeaseTrendAnalysis.objects
					.filter(snapshotdate=snap_latest, property_name__icontains=prop_name)
					.exclude(investor__iexact='Livcor')
					.first()
				)
				if not snap_row:
					return {'error': f'No property found matching "{prop_name}"'}
				kpi_latest = (
					OlympusLeaseKpisTrendMonthly.objects
					.filter(total_rental_income__isnull=False)
					.exclude(investor__iexact='Livcor')
					.aggregate(latest=Max('enddateofmonth'))['latest']
				)
				kpi_row = (
					OlympusLeaseKpisTrendMonthly.objects
					.filter(enddateofmonth=kpi_latest, property_number=snap_row.property_number)
					.first()
				)
				history_rows = (
					OlympusLeaseKpisTrendMonthly.objects
					.filter(property_number=snap_row.property_number)
					.exclude(investor__iexact='Livcor')
					.order_by('-enddateofmonth')[:6]
					.values('enddateofmonth', 'total_rental_income', 'delinquency', 'exposure', 'expirations', 'renewed')
				)
				history = []
				for r in history_rows:
					exp = r['expirations'] or 0
					ren = r['renewed'] or 0
					history.append({
						'month': r['enddateofmonth'].strftime('%b %Y'),
						'revenue': round(float(r['total_rental_income'] or 0), 0),
						'delinquency_pct': round(float(r['delinquency'] or 0) * 100, 1) if r.get('delinquency') is not None and 0 <= float(r['delinquency']) <= 1 else None,
						'exposure_pct': round(float(r['exposure'] or 0) * 100, 1) if r.get('exposure') is not None and 0 <= float(r['exposure']) <= 1 else None,
						'renewal_rate_pct': round(ren / exp * 100, 1) if exp else None,
					})
				return {
					'property_name': snap_row.property_name,
					'state': _PROPERTY_STATE_MAP.get(snap_row.property_name, 'N/A'),
					'total_units': snap_row.total_units,
					'occupied_units': snap_row.occupied_units,
					'occupancy_pct': round(float(snap_row.percentage_occupacy or 0), 1),
					'regional_manager': snap_row.regional_area_manager,
					'investor': snap_row.investor,
					'snapshot_date': snap_latest.strftime('%B %d, %Y'),
					'kpi_month': kpi_latest.strftime('%B %Y'),
					'revenue': round(float((kpi_row.total_rental_income if kpi_row else None) or 0), 0),
					'delinquency_pct': round(float(kpi_row.delinquency or 0) * 100, 1) if kpi_row and kpi_row.delinquency is not None and 0 <= float(kpi_row.delinquency) <= 1 else None,
					'exposure_pct': round(float(kpi_row.exposure or 0) * 100, 1) if kpi_row and kpi_row.exposure is not None and 0 <= float(kpi_row.exposure) <= 1 else None,
					'move_ins_mtd': snap_row.total_move_ins,
					'move_outs_mtd': snap_row.total_move_outs,
					'ntv': snap_row.ntv,
					'monthly_history_last_6': history,
				}

			elif tool_name == 'search_properties':
				snap_latest = OlympusLeaseTrendAnalysis.objects.aggregate(latest=Max('snapshotdate'))['latest']
				kpi_latest = (
					OlympusLeaseKpisTrendMonthly.objects
					.filter(total_rental_income__isnull=False)
					.exclude(investor__iexact='Livcor')
					.aggregate(latest=Max('enddateofmonth'))['latest']
				)
				snap_qs = (
					OlympusLeaseTrendAnalysis.objects
					.filter(snapshotdate=snap_latest, percentage_occupacy__gt=0)
					.exclude(investor__iexact='Livcor')
				)
				if tool_input.get('investor'):
					snap_qs = snap_qs.filter(investor__icontains=tool_input['investor'])
				snap_rows = snap_qs.values(
					'property_name', 'property_number', 'total_units', 'occupied_units',
					'percentage_occupacy', 'regional_area_manager', 'investor',
					'total_move_ins', 'total_move_outs', 'ntv',
				)
				kpi_rows = (
					OlympusLeaseKpisTrendMonthly.objects
					.filter(enddateofmonth=kpi_latest)
					.exclude(investor__iexact='Livcor')
					.values('property_number', 'total_rental_income', 'delinquency', 'exposure')
				)
				kpi_map = {r['property_number']: r for r in kpi_rows}

				results = []
				for p in snap_rows:
					occ = round(float(p['percentage_occupacy'] or 0), 1)
					kp = kpi_map.get(p['property_number'], {})
					delin = round(float(kp.get('delinquency') or 0) * 100, 1) if kp.get('delinquency') is not None and 0 <= float(kp.get('delinquency', 0)) <= 1 else None
					exp_ = round(float(kp.get('exposure') or 0) * 100, 1) if kp.get('exposure') is not None and 0 <= float(kp.get('exposure', 0)) <= 1 else None
					rev = round(float(kp.get('total_rental_income') or 0), 0)
					state = _PROPERTY_STATE_MAP.get(p['property_name'], 'N/A')

					# Apply filters
					if tool_input.get('min_occupancy') is not None and occ < tool_input['min_occupancy']:
						continue
					if tool_input.get('max_occupancy') is not None and occ > tool_input['max_occupancy']:
						continue
					if tool_input.get('min_delinquency') is not None and (delin is None or delin < tool_input['min_delinquency']):
						continue
					if tool_input.get('max_delinquency') is not None and (delin is None or delin > tool_input['max_delinquency']):
						continue
					if tool_input.get('state') and state.upper() != tool_input['state'].upper():
						continue

					results.append({
						'property_name': p['property_name'],
						'state': state,
						'total_units': p['total_units'],
						'occupancy_pct': occ,
						'revenue': rev,
						'delinquency_pct': delin,
						'exposure_pct': exp_,
						'regional_manager': p['regional_area_manager'],
					})

				sort_by = tool_input.get('sort_by', 'occupancy')
				sort_desc = tool_input.get('sort_desc', True)
				sort_key_map = {
					'occupancy': 'occupancy_pct', 'revenue': 'revenue',
					'delinquency': 'delinquency_pct', 'exposure': 'exposure_pct', 'units': 'total_units',
				}
				sk = sort_key_map.get(sort_by, 'occupancy_pct')
				results.sort(key=lambda x: (x.get(sk) or 0), reverse=sort_desc)
				limit = min(int(tool_input.get('limit') or 10), 25)
				return {
					'snapshot_date': snap_latest.strftime('%B %d, %Y'),
					'kpi_month': kpi_latest.strftime('%B %Y'),
					'total_matching': len(results),
					'properties': results[:limit],
				}

			elif tool_name == 'get_occupancy_trend':
				prop_name = (tool_input.get('property_name') or '').strip()
				from django.db.models.functions import TruncMonth as _TM
				qs = OlympusLeaseTrendAnalysis.objects.exclude(investor__iexact='Livcor').filter(percentage_occupacy__gt=0)
				if prop_name:
					qs = qs.filter(property_name__icontains=prop_name)
				trend = (
					qs.annotate(month=_TM('snapshotdate'))
					.values('month')
					.annotate(avg_occ=Avg('percentage_occupacy'))
					.order_by('-month')[:12]
				)
				return {
					'scope': prop_name or 'Portfolio',
					'monthly_occupancy': [
						{'month': r['month'].strftime('%b %Y'), 'occupancy_pct': round(float(r['avg_occ']), 1)}
						for r in reversed(list(trend))
					],
				}

			elif tool_name == 'get_financial_trend':
				prop_name = (tool_input.get('property_name') or '').strip()
				qs = OlympusLeaseKpisTrendMonthly.objects.exclude(investor__iexact='Livcor').filter(total_rental_income__isnull=False)
				if prop_name:
					qs = qs.filter(property_name__icontains=prop_name)
				trend = (
					qs.values('enddateofmonth')
					.annotate(revenue=Sum('total_rental_income'), avg_exp=Avg('exposure'))
					.order_by('-enddateofmonth')[:12]
				)
				del_trend = (
					qs.filter(delinquency__gte=0, delinquency__lte=1)
					.values('enddateofmonth')
					.annotate(avg_del=Avg('delinquency'))
					.order_by('-enddateofmonth')[:12]
				)
				del_map = {r['enddateofmonth']: round(float(r['avg_del'] or 0) * 100, 1) for r in del_trend}
				return {
					'scope': prop_name or 'Portfolio',
					'monthly_financials': [
						{
							'month': r['enddateofmonth'].strftime('%b %Y'),
							'revenue': round(float(r['revenue'] or 0), 0),
							'delinquency_pct': del_map.get(r['enddateofmonth']),
							'exposure_pct': round(float(r['avg_exp'] or 0) * 100, 1),
						}
						for r in reversed(list(trend))
					],
				}

			elif tool_name == 'get_budget_data':
				from dashboard.models import BudgetLineItem as _BLI
				year = tool_input.get('year')
				prop_name = (tool_input.get('property_name') or '').strip()
				category = (tool_input.get('category') or '').strip()
				subcategory = (tool_input.get('subcategory') or '').strip()
				detail = (tool_input.get('detail_level') or 'summary').strip()

				qs = _BLI.objects.all()
				if year:
					qs = qs.filter(year=year)
				if prop_name:
					qs = qs.filter(property_name__icontains=prop_name)
				if category:
					qs = qs.filter(category=category)
				if subcategory:
					qs = qs.filter(subcategory__icontains=subcategory)

				available_years = list(qs.values_list('year', flat=True).distinct().order_by('year'))
				if not available_years:
					return {'error': 'No budget data found for the given filters.', 'available_years': list(
						_BLI.objects.values_list('year', flat=True).distinct().order_by('year')
					)}

				if detail == 'monthly':
					# Monthly breakdown
					monthly = (
						qs.filter(is_summary_line=True)
						.values('year', 'month', 'account_name')
						.annotate(total=Sum('amount'))
						.order_by('year', 'month', 'account_name')
					)
					result = {}
					for r in monthly:
						key = f"{r['year']}-{r['month']:02d}"
						result.setdefault(key, {})[r['account_name']] = float(r['total'])
					return {'detail': 'monthly', 'years': available_years, 'data': result}

				elif detail == 'accounts':
					# Individual account lines
					accts = (
						qs.filter(is_summary_line=False)
						.values('account_code', 'account_name', 'category', 'subcategory')
						.annotate(annual_total=Sum('amount'))
						.order_by('category', 'subcategory', '-annual_total')[:50]
					)
					return {
						'detail': 'accounts',
						'years': available_years,
						'accounts': [
							{
								'code': r['account_code'],
								'name': r['account_name'],
								'category': r['category'],
								'subcategory': r['subcategory'],
								'annual_total': float(r['annual_total']),
							}
							for r in accts
						],
					}

				else:  # summary
					# Annual summary totals
					summary = {}
					for y in available_years:
						yr_qs = qs.filter(year=y, is_summary_line=True)
						totals = {}
						for code in ['TOTAL_OPERATING_REVENUE', 'TOTAL_OPERATING_EXPENSE',
									 'NET_OPERATING_INCOME', 'TOTAL_CAPITAL_EXPENDITURES',
									 'ADJUSTED_NET_CASH_FLOW']:
							val = yr_qs.filter(account_code=code).aggregate(t=Sum('amount'))['t']
							if val is not None:
								totals[code] = float(val)
						props_count = qs.filter(year=y).values('property_code').distinct().count()
						summary[str(y)] = {'properties': props_count, **totals}

					# Subcategory breakdown
					subcat_data = (
						qs.filter(is_summary_line=False).exclude(category='')
						.values('year', 'category', 'subcategory')
						.annotate(total=Sum('amount'))
						.order_by('year', 'category', '-total')
					)
					by_year_subcat = {}
					for r in subcat_data:
						yr = str(r['year'])
						by_year_subcat.setdefault(yr, []).append({
							'category': r['category'],
							'subcategory': r['subcategory'],
							'total': float(r['total']),
						})

					return {
						'detail': 'summary',
						'years': available_years,
						'annual_totals': summary,
						'by_subcategory': by_year_subcat,
					}

			elif tool_name == 'get_actuals_data':
				from dashboard.models import IncomeStatementActual as _ISA
				category = (tool_input.get('category') or '').strip()
				subcategory = (tool_input.get('subcategory') or '').strip()
				detail = (tool_input.get('detail_level') or 'summary').strip()

				qs = _ISA.objects.all()
				if category:
					qs = qs.filter(category=category)
				if subcategory:
					qs = qs.filter(subcategory__icontains=subcategory)

				if not qs.exists():
					return {'error': 'No actual income statement data found.'}

				_as_of = _ISA.objects.first().as_of_date

				if detail == 'monthly':
					monthly = (
						qs.filter(is_summary_line=True)
						.values('year', 'month', 'is_mtd', 'account_name')
						.annotate(total=Sum('amount'))
						.order_by('year', 'month', 'account_name')
					)
					result = {}
					for r in monthly:
						mtd = ' (MTD)' if r['is_mtd'] else ''
						key = f"{r['year']}-{r['month']:02d}{mtd}"
						result.setdefault(key, {})[r['account_name']] = float(r['total'])
					return {'detail': 'monthly', 'as_of': str(_as_of), 'data': result}

				elif detail == 'accounts':
					accts = (
						qs.filter(is_summary_line=False)
						.values('account_code', 'account_name', 'category', 'subcategory')
						.annotate(trailing_12m=Sum('amount'))
						.order_by('category', 'subcategory', '-trailing_12m')[:50]
					)
					return {
						'detail': 'accounts',
						'as_of': str(_as_of),
						'accounts': [
							{
								'code': r['account_code'],
								'name': r['account_name'],
								'category': r['category'],
								'subcategory': r['subcategory'],
								'trailing_12m': float(r['trailing_12m']),
							}
							for r in accts
						],
					}

				else:  # summary
					totals = {}
					for code in ['TOTAL_OPERATING_REVENUE', 'TOTAL_OPERATING_EXPENSE',
								 'NET_OPERATING_INCOME', 'TOTAL_CAPITAL_EXPENDITURES']:
						val = qs.filter(account_code=code).aggregate(t=Sum('amount'))['t']
						if val is not None:
							totals[code] = float(val)
					# Subcategory breakdown
					subcat = (
						qs.filter(is_summary_line=False).exclude(category='')
						.values('category', 'subcategory')
						.annotate(total=Sum('amount'))
						.order_by('category', '-total')
					)
					return {
						'detail': 'summary',
						'as_of': str(_as_of),
						'trailing_12m_totals': totals,
						'by_subcategory': [
							{'category': r['category'], 'subcategory': r['subcategory'], 'total': float(r['total'])}
							for r in subcat if r['subcategory']
						],
					}

			elif tool_name == 'get_yoy_summary':
				from dashboard.models import IncomeStatementSummary as _ISS
				qs = _ISS.objects.all()

				acct = tool_input.get('account_name', '')
				if acct:
					qs = qs.filter(account_name__icontains=acct)

				yr = tool_input.get('year')
				if yr:
					qs = qs.filter(year=yr)

				pt = tool_input.get('period_type', 'all')
				if pt and pt != 'all':
					qs = qs.filter(period_type=pt)

				rows = list(qs.order_by('account_name', 'year', 'period_type').values(
					'account_name', 'category', 'year', 'period_type',
					'amount', 'period_diff', 'period_pct_var'
				))

				return {
					'count': len(rows),
					'data': [
						{
							'account': r['account_name'],
							'category': r['category'],
							'year': r['year'],
							'period': r['period_type'],
							'amount': float(r['amount']),
							'period_diff': float(r['period_diff']) if r['period_diff'] is not None else None,
							'pct_var': float(r['period_pct_var']) if r['period_pct_var'] is not None else None,
						}
						for r in rows
					],
				}

			else:
				return {'error': f'Unknown tool: {tool_name}'}

		except Exception as _te:
			import traceback as _tb
			print(f'ai_agent tool error ({tool_name}):', _tb.format_exc())
			return {'error': str(_te)}

	# ── System prompt ─────────────────────────────────────────────────────────
	system_prompt = (
		"You are Olympus AI Agent, an autonomous assistant for Olympus Property Management. "
		"You have access to live portfolio database tools. Use them to answer the user's question accurately.\n\n"
		"TOOLS AVAILABLE:\n"
		"- get_portfolio_summary: overall portfolio KPIs\n"
		"- get_property_details(property_name): full single-property data + 6-month history\n"
		"- search_properties(filters): filter/sort all properties by occupancy, delinquency, revenue, state, etc.\n"
		"- get_occupancy_trend(property_name?): monthly 12-month occupancy trend\n"
		"- get_financial_trend(property_name?): monthly 12-month revenue/delinquency/exposure trend\n"
		"- get_budget_data(year?, property_name?, category?, subcategory?, detail_level?): query budget data — "
		"revenue, expenses, NOI, CapEx by year/property/category. Use detail_level='accounts' for line-item detail, "
		"'monthly' for month-by-month, 'summary' for annual totals. Supports year-over-year comparison.\n"
		"- get_actuals_data(category?, subcategory?, detail_level?): query actual income statement (trailing 12-month "
		"portfolio P&L). Compare actual vs. budget. detail_level: summary, monthly, or accounts.\n\n"
		"INSTRUCTIONS:\n"
		"- Call tools as needed — you may call multiple tools in sequence.\n"
		"- NEVER invent numbers. Only report what the tools return.\n"
		"- Always state the data period (snapshot date / KPI month) with every metric.\n"
		"- Format numbers clearly: $ with commas for revenue, % for rates.\n"
		"- Be concise but thorough. Lead with the answer, support with data.\n"
		f"- Active page: {page} | Active filters: {filters_dict}\n\n"
		"FORMATTING (your output renders as markdown with styled tables):\n"
		"- Use ## headers for major sections and ### for subsections.\n"
		"- Use **bold** for key metrics, property names, and important values.\n"
		"- Present comparisons and multi-property data in markdown tables:\n"
		"  | Property | Occupancy | Revenue | Risk |\n"
		"  |----------|-----------|---------|------|\n"
		"  | Name     | 94.5%     | $150K   | Low  |\n"
		"- Use > blockquotes for critical findings or executive summaries.\n"
		"- Use bullet lists for action items and recommendations.\n"
		"- Use --- horizontal rules to separate major sections.\n"
	)

	# ── Agentic loop ──────────────────────────────────────────────────────────
	try:
		client = _anthropic.Anthropic(api_key=api_key)
		messages = [{'role': 'user', 'content': user_message}]
		MAX_ITERATIONS = 6

		for _ in range(MAX_ITERATIONS):
			response = client.messages.create(
				model='claude-sonnet-4-20250514',
				max_tokens=2048,
				system=system_prompt,
				tools=tools,
				messages=messages,
			)

			# If the model is done, return the text
			if response.stop_reason == 'end_turn':
				reply = next(
					(block.text for block in response.content if hasattr(block, 'text')),
					'No response generated.'
				)
				return JsonResponse({'reply': reply})

			# If tool_use, execute each tool and feed results back
			if response.stop_reason == 'tool_use':
				messages.append({'role': 'assistant', 'content': response.content})
				tool_results = []
				for block in response.content:
					if block.type == 'tool_use':
						result = _execute_tool(block.name, block.input)
						tool_results.append({
							'type': 'tool_result',
							'tool_use_id': block.id,
							'content': json.dumps(result),
						})
				messages.append({'role': 'user', 'content': tool_results})
				continue

			# Unexpected stop reason
			break

		# Fallback: extract any text from last response
		reply = next(
			(block.text for block in response.content if hasattr(block, 'text')),
			'Agent reached maximum steps without a final answer.'
		)
		return JsonResponse({'reply': reply})

	except Exception as e:
		return JsonResponse({'reply': f'Agent error: {e}'})


@login_required
def ai_report_pdf(request):
	"""Generate a PDF report overlaid on the Olympus letterhead."""
	if request.method != 'POST':
		return JsonResponse({'error': 'Method not allowed.'}, status=405)

	import io
	import textwrap
	from datetime import date as _date
	from django.http import HttpResponse
	from reportlab.pdfgen import canvas as rl_canvas
	from reportlab.lib.pagesizes import letter
	from reportlab.lib.units import inch
	from reportlab.lib import colors as rl_colors
	from pypdf import PdfReader, PdfWriter
	import os as _os
	from django.conf import settings as _djsettings

	try:
		body = json.loads(request.body)
		content  = (body.get('content')  or '').strip()
		title    = (body.get('title')    or 'Olympus Portfolio Report').strip()
		filters  = (body.get('filters')  or '').strip()
		page_ctx = (body.get('page')     or '').strip()
	except Exception:
		return JsonResponse({'error': 'Invalid request.'}, status=400)

	if not content:
		return JsonResponse({'error': 'No report content provided.'}, status=400)

	# ── Build content PDF with reportlab ──────────────────────────────────────
	content_buf = io.BytesIO()
	W, H = letter  # 612 x 792 pts
	LEFT   = 1.0 * inch
	RIGHT  = W - 1.0 * inch
	TOP    = H - 2.1 * inch   # leave ~2.1" for letterhead header
	BOTTOM = 0.85 * inch
	LINE_H = 14   # leading for body text

	c = rl_canvas.Canvas(content_buf, pagesize=letter)

	def new_page(first=False):
		if not first:
			c.showPage()
			# Subsequent pages: thin teal top rule only
			c.setStrokeColorRGB(0.05, 0.46, 0.43)
			c.setLineWidth(0.8)
			c.line(LEFT, H - 0.55 * inch, RIGHT, H - 0.55 * inch)
		return TOP if first else H - 0.9 * inch

	y = new_page(first=True)

	# Report title
	c.setFont('Helvetica-Bold', 16)
	c.setFillColorRGB(0.05, 0.22, 0.22)
	c.drawString(LEFT, y, title)
	y -= 22

	# Date + filter line
	today_str = _date.today().strftime('%B %d, %Y')
	meta = today_str
	if filters:
		meta += '  ·  ' + filters
	c.setFont('Helvetica', 9)
	c.setFillColorRGB(0.35, 0.48, 0.52)
	c.drawString(LEFT, y, meta)
	y -= 8

	# Divider under title block
	c.setStrokeColorRGB(0.05, 0.46, 0.43)
	c.setLineWidth(0.75)
	c.line(LEFT, y, RIGHT, y)
	y -= 18

	# ── Render report content ─────────────────────────────────────────────────
	import re as _re
	max_chars = 92        # chars per line at 10pt
	BULLET_GLYPH_X = LEFT + 2   # where the bullet dot sits
	BULLET_TEXT_X  = LEFT + 14  # where bullet text starts (consistent indent)

	def strip_md(text):
		text = _re.sub(r'\*\*(.+?)\*\*', r'\1', text)
		text = _re.sub(r'\*(.+?)\*',     r'\1', text)
		text = _re.sub(r'`(.+?)`',       r'\1', text)
		return text

	def draw_heading(text, font_size):
		"""Draw a section heading with extra top gap; no underline."""
		nonlocal y
		gap = 14 if font_size >= 13 else 10
		y -= gap
		if y < BOTTOM + font_size + 4:
			y = new_page()
		c.setFont('Helvetica-Bold', font_size)
		c.setFillColorRGB(0.05, 0.22, 0.22)
		c.drawString(LEFT, y, text)
		y -= (font_size + 5)
		c.setFont('Helvetica', 10)
		c.setFillColorRGB(0.08, 0.12, 0.14)

	for raw_line in content.splitlines():
		stripped = raw_line.strip()

		# H1: # Title
		if _re.match(r'^#\s+', stripped):
			draw_heading(strip_md(_re.sub(r'^#\s+', '', stripped)), 13)
			continue

		# H2: ## Title
		if _re.match(r'^##\s+', stripped):
			draw_heading(strip_md(_re.sub(r'^##\s+', '', stripped)), 11)
			continue

		# Standalone bold line: **Text** or **Text:**  → sub-heading (10pt bold)
		if _re.match(r'^\*\*[^*]+\*\*\s*$', stripped) or _re.match(r'^\*\*[^*]+:\*\*\s*$', stripped):
			draw_heading(strip_md(stripped), 10)
			continue

		# Bullet point: -, *, •
		if _re.match(r'^[-*\u2022]\s+', stripped):
			bullet_text = strip_md(_re.sub(r'^[-*\u2022]\s+', '', stripped))
			for i, chunk in enumerate(textwrap.wrap(bullet_text, max_chars - 6)):
				if y < BOTTOM + LINE_H:
					y = new_page()
				c.setFont('Helvetica', 10)
				if i == 0:
					c.setFillColorRGB(0.05, 0.46, 0.43)
					c.drawString(BULLET_GLYPH_X, y, '\u2022')
				c.setFillColorRGB(0.08, 0.12, 0.14)
				c.drawString(BULLET_TEXT_X, y, chunk)
				y -= LINE_H
			continue

		# Empty line → small gap
		if not stripped:
			y -= int(LINE_H * 0.4)
			continue

		# Normal paragraph
		if y < BOTTOM + LINE_H:
			y = new_page()
		c.setFont('Helvetica', 10)
		c.setFillColorRGB(0.08, 0.12, 0.14)
		for chunk in textwrap.wrap(strip_md(stripped), max_chars):
			if y < BOTTOM + LINE_H:
				y = new_page()
			c.drawString(LEFT, y, chunk)
			y -= LINE_H

	c.save()
	content_buf.seek(0)

	# ── Merge letterhead (page 1 only) with content PDF ───────────────────────
	letterhead_path = _os.path.join(_djsettings.BASE_DIR, 'static', 'oly letterhead pdf.pdf')
	output_buf = io.BytesIO()
	try:
		letterhead_reader = PdfReader(letterhead_path)
		content_reader    = PdfReader(content_buf)
		writer = PdfWriter()

		for i, content_page in enumerate(content_reader.pages):
			if i == 0 and letterhead_reader.pages:
				# Merge letterhead as background under content
				lh_page = letterhead_reader.pages[0]
				lh_page.merge_page(content_page)
				writer.add_page(lh_page)
			else:
				writer.add_page(content_page)

		writer.write(output_buf)
	except Exception:
		# Fallback: return content PDF without letterhead
		output_buf = content_buf

	output_buf.seek(0)
	filename = title.replace(' ', '_') + '.pdf'
	response = HttpResponse(output_buf.read(), content_type='application/pdf')
	response['Content-Disposition'] = f'attachment; filename="{filename}"'
	return response




# ---------- Market Rent Comparison page ----------





@login_required
def expense_properties_api(request):
    """Return active property list for expense portal."""
    from .models import PropertyMaster
    props = PropertyMaster.objects.all().order_by('property_number')
    result = [{'code': p.property_number, 'name': p.property_name or ''} for p in props]
    return JsonResponse({'properties': result})

@login_required
def expense_portal(request):
    """Expense Portal page."""
    context = {}
    _apply_sso_context(context, request)
    return render(request, 'dashboard/expenses.html', context)

@login_required
def investor_dashboard(request):
    """Investor Financial Dashboard — canonical view at /investor/.

    Uses financial_dashboard.html (the active template).
    The /financial-reporting/ route uses financial_reporting.html (legacy duplicate).
    All new features should go in financial_dashboard.html.
    """
    import json as _json
    from django.core.serializers.json import DjangoJSONEncoder
    from dashboard.financial_data_builder import build_financial_data

    # Use cached dynamic data from database tables (30-min cache)
    _req_year = request.GET.get('year')
    _sel_year = int(_req_year) if _req_year and _req_year.isdigit() else None
    cache_key = f'financial_reporting_d_object_{_sel_year or "default"}'
    if request.GET.get('rebuild') == '1':
        cache.delete(cache_key)
    financial_data_json = cache.get(cache_key)
    if financial_data_json is None:
        try:
            financial_data = build_financial_data(investor_exclude='LivCor', year=_sel_year)
            financial_data_json = _json.dumps(financial_data, cls=DjangoJSONEncoder)
            cache.set(cache_key, financial_data_json, 1800)  # 30 min
            print(f"investor_dashboard: built D object with {len(financial_data.get('props', []))} properties")
        except Exception as exc:
            print(f"investor_dashboard: failed to build financial data: {exc}")
            import traceback
            traceback.print_exc()
            # Fallback to static file
            import os
            data_path = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), 'static', 'financial_data.json')
            try:
                with open(data_path, 'r', encoding='utf-8') as f:
                    financial_data_json = f.read()
            except FileNotFoundError:
                financial_data_json = '{}'
    else:
        print("investor_dashboard: using cached D object")

    context = {
        'page_title': 'Financial Reporting',
        'financial_data_json': financial_data_json,
    }
    return render(request, 'dashboard/financial_dashboard.html', context)


@login_required
def budget_builder_load(request):
    """API: load saved BudgetBuilderEntry rows for a property+year."""
    from dashboard.models import BudgetBuilderEntry
    prop_code = request.GET.get('property_code', '').strip()
    year = request.GET.get('year', '')
    if not prop_code or not year:
        return JsonResponse({'error': 'property_code and year required'}, status=400)
    try:
        year = int(year)
    except ValueError:
        return JsonResponse({'error': 'year must be integer'}, status=400)
    rows = BudgetBuilderEntry.objects.filter(property_code=prop_code, year=year)
    # Return as {account_name__monthIndex: value} matching frontend budget27 keys
    entries = {f"{r.account_name}__{r.month - 1}": r.value for r in rows}
    return JsonResponse({'entries': entries})


@login_required
def budget_builder_save(request):
    """API: upsert BudgetBuilderEntry rows for a property+year."""
    import json as _json
    from dashboard.models import BudgetBuilderEntry
    if request.method != 'POST':
        return JsonResponse({'error': 'POST required'}, status=405)
    try:
        body = _json.loads(request.body)
    except Exception:
        return JsonResponse({'error': 'Invalid JSON'}, status=400)
    prop_code = str(body.get('property_code', '')).strip()
    year = body.get('year')
    entries = body.get('entries', {})
    if not prop_code or not year:
        return JsonResponse({'error': 'property_code and year required'}, status=400)
    try:
        year = int(year)
    except (TypeError, ValueError):
        return JsonResponse({'error': 'year must be integer'}, status=400)
    profile = getattr(request, 'sso_profile', {}) or {}
    user_email = (profile.get('email') or profile.get('upn') or '') if isinstance(profile, dict) else ''
    if not user_email:
        user_email = getattr(getattr(request, 'user', None), 'email', '') or ''
    saved = 0
    for key, value in entries.items():
        try:
            account_name, mi_str = key.rsplit('__', 1)
            month = int(mi_str) + 1  # frontend uses 0-based index
            BudgetBuilderEntry.objects.update_or_create(
                property_code=prop_code, year=year,
                account_name=account_name, month=month,
                defaults={'value': int(value), 'updated_by': user_email},
            )
            saved += 1
        except Exception:
            continue
    return JsonResponse({'status': 'ok', 'saved': saved})


@login_required
def investor_dashboard_data(request):
    """API endpoint: return financial dashboard JSON data."""
    import os
    data_path = os.path.join(
        os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
        'static', 'financial_data.json'
    )
    try:
        with open(data_path, 'r', encoding='utf-8') as f:
            import json as _json
            data = _json.load(f)
        return JsonResponse(data, safe=False)
    except FileNotFoundError:
        return JsonResponse({'error': 'Financial data not found.'}, status=404)


@login_required
def market_rent_page(request):
	"""Render the Market Rent Comparison page."""
	_apply_sso_context({}, request)
	from django.db.models import Max
	import json as _json


	snap_latest = OlympusLeaseTrendAnalysis.objects.aggregate(latest=Max('snapshotdate'))['latest']
	snap_qs = OlympusLeaseTrendAnalysis.objects.filter(
		snapshotdate=snap_latest, percentage_occupacy__gt=0
	).values('property_name', 'total_units', 'occupied_units', 'percentage_occupacy', 'effective_rent')
	snap_map = {r['property_name']: r for r in snap_qs}


	excel_data = _load_property_excel_data()
	locations = {}
	for pname, info in excel_data.items():
		city = (info.get('city') or '').strip()
		state = (info.get('state') or '').strip()
		if not state:
			state = _PROPERTY_STATE_MAP.get(pname, '')
		loc_key = f"{city}, {state}" if city else state
		if not loc_key.strip(', '):
			continue
		snap = snap_map.get(pname, {})
		locations.setdefault(loc_key, []).append({
			'name': pname,
			'units': snap.get('total_units') or 0,
			'occupancy': round(float(snap.get('percentage_occupacy') or 0), 1),
			'eff_rent': round(float(snap.get('effective_rent') or 0), 0),
		})
	for pname, st in _PROPERTY_STATE_MAP.items():
		if pname in excel_data or not st:
			continue
		snap = snap_map.get(pname, {})
		if not snap:
			continue
		locations.setdefault(st, []).append({
			'name': pname,
			'units': snap.get('total_units') or 0,
			'occupancy': round(float(snap.get('percentage_occupacy') or 0), 1),
			'eff_rent': round(float(snap.get('effective_rent') or 0), 0),
		})


	context = {
		'page_title': 'Market Rent Comparison',
		'locations_json': _json.dumps(sorted(locations.keys())),
		'properties_by_location_json': _json.dumps(locations),
	}
	return render(request, 'dashboard/market_rent.html', context)




def _fix_markdown_tables(md):
    import re as _re
    lines = md.splitlines()
    out = []
    i = 0
    while i < len(lines):
        line = lines[i].strip()
        # Detect header: must have at least 3 pipe chars
        if line.count('|') >= 3 and i + 1 < len(lines) and _re.match(r'^[|\s:\-]+$', lines[i+1].strip()):
            # Found a table header + separator
            col_count = line.count('|') - 1
            out.append(lines[i])   # header
            out.append(lines[i+1]) # separator
            i += 2
            # Now collect data rows
            cells = []
            while i < len(lines):
                row_line = lines[i].strip()
                if row_line == '':
                    # Empty line: flush cells and end table
                    if cells:
                        while len(cells) < col_count:
                            cells.append('')
                        out.append('| ' + ' | '.join(cells[:col_count]) + ' |')
                        cells = cells[col_count:]
                    out.append(lines[i])
                    i += 1
                    break
                # Check if it looks like a complete table row
                if row_line.count('|') >= col_count:
                    # Flush any pending cells first
                    if cells:
                        while len(cells) < col_count:
                            cells.append('')
                        out.append('| ' + ' | '.join(cells[:col_count]) + ' |')
                        cells = []
                    out.append(lines[i])
                    i += 1
                    continue
                # Check if line starts new non-table content (heading, etc)
                if row_line.startswith('#') or (row_line.startswith('*') and not row_line.startswith('$')):
                    if cells:
                        while len(cells) < col_count:
                            cells.append('')
                        out.append('| ' + ' | '.join(cells[:col_count]) + ' |')
                        cells = []
                    break
                # It is a cell value - strip leading/trailing pipes
                val = row_line.lstrip('|').rstrip('|').strip()
                if val:
                    cells.append(val)
                if len(cells) >= col_count:
                    out.append('| ' + ' | '.join(cells[:col_count]) + ' |')
                    cells = cells[col_count:]
                i += 1
            # Flush remaining cells
            if cells:
                while len(cells) < col_count:
                    cells.append('')
                out.append('| ' + ' | '.join(cells[:col_count]) + ' |')
        else:
            out.append(lines[i])
            i += 1
    return chr(10).join(out)

@csrf_exempt
def market_rent_search(request):
    """POST API: Use Claude with web search to find competing rents for a location."""
    if request.method != 'POST':
        return JsonResponse({'error': 'Method not allowed'}, status=405)

    import anthropic as _anthropic
    from django.conf import settings as _settings

    api_key = getattr(_settings, 'ANTHROPIC_API_KEY', '')
    if not api_key:
        return JsonResponse({'error': 'AI is not configured. Please add ANTHROPIC_API_KEY to .env.'}, status=500)

    try:
        body = json.loads(request.body)
        location = (body.get('location') or '').strip()
    except (json.JSONDecodeError, KeyError):
        return JsonResponse({'error': 'Invalid request.'}, status=400)

    if not location:
        return JsonResponse({'error': 'Please provide a location.'}, status=400)

    # Match Olympus properties to this location
    excel_data = _load_property_excel_data()
    loc_lower = location.lower()

    # Parse location input: e.g. "Buda, TX" -> city="buda", state="tx"
    loc_parts = [p.strip() for p in loc_lower.replace(',', ' ').split() if p.strip()]
    # Detect 2-letter state abbreviation
    loc_state = ''
    loc_city_parts = []
    for part in loc_parts:
        if len(part) == 2 and part.isalpha():
            loc_state = part
        else:
            loc_city_parts.append(part)
    loc_city = ' '.join(loc_city_parts)

    matched = []
    for pname, state_abbr in _PROPERTY_STATE_MAP.items():
        ep = excel_data.get(pname, {})
        city = ep.get('city', '')
        addr = ep.get('address', '')

        # Match: city must match (if provided), state must match (if provided)
        city_match = not loc_city or loc_city in city.lower() or loc_city in pname.lower()
        state_match = not loc_state or loc_state == state_abbr.lower()
        if city_match and state_match and (loc_city or loc_state):
            matched.append({'name': pname, 'state': state_abbr, 'city': city, 'address': addr})

    # Fallback: if no matches with strict city, try broader match on full location string
    if not matched:
        for pname, state_abbr in _PROPERTY_STATE_MAP.items():
            ep = excel_data.get(pname, {})
            city = ep.get('city', '')
            addr = ep.get('address', '')
            searchable = f"{pname} {city} {state_abbr}".lower()
            if loc_lower.replace(',', ' ').strip() in searchable:
                matched.append({'name': pname, 'state': state_abbr, 'city': city, 'address': addr})

    # Get snapshot data for matched properties
    snap_latest = OlympusLeaseTrendAnalysis.objects.aggregate(latest=Max('snapshotdate'))['latest']
    for mp in matched:
        snap = (OlympusLeaseTrendAnalysis.objects
            .filter(snapshotdate=snap_latest, property_name__iexact=mp['name'])
            .values('total_units', 'occupied_units', 'percentage_occupacy', 'effective_rent', 'market_rent')
            .order_by('property_name')[:1])
        snap = snap[0] if snap else {}
        mp['units'] = snap.get('total_units') or 0
        mp['occupancy'] = round(float(snap.get('percentage_occupacy') or 0), 1)
        mp['eff_rent'] = round(float(snap.get('effective_rent') or 0), 0)
        mp['mkt_rent'] = round(float(snap.get('market_rent') or 0), 0)

    # Build prompt
    prop_lines = []
    for mp in matched:
        prop_lines.append(
            f"- {mp['name']} ({mp['city']}, {mp['state']}): "
            f"{mp['units']} units, {mp['occupancy']}% occupied, "
            f"Eff Rent ${mp['eff_rent']:,.0f}, Mkt Rent ${mp['mkt_rent']:,.0f}, "
            f"Address: {mp['address']}"
        )

    if prop_lines:
        props_text = "\n".join(prop_lines)
    else:
        props_text = f"No Olympus properties matched for {location}. Please search for general market data in this area."

    system_prompt = (
        "You are a market research analyst for Olympus Property. "
        "Research competing apartments using web search. "
        "For each competitor find: name, units, year built, "
        "rent by bedroom (Studio, 1BR, 2BR, 3BR), and concessions."
        "\n\nFORMATTING RULES:"
        "\n1. For EACH Olympus property use heading: ### City — Property (X units, eff ,XXX)"
        "\n2. Then a markdown table of competitors"
        "\n3. Then 1-2 lines of commentary"
        "\n4. End with ### Market Takeaways"
        "\n\nCRITICAL TABLE FORMAT - each row MUST be ONE line with pipes:"
        "\n| Competitor | Units | Year | Studio | 1BR | 2BR | 3BR | Concessions |"
        "\n|---|---|---|---|---|---|---|---|"
        "\n| Sunset Ridge | 250 | 2021 | N/A | ,100-,300 | ,400-,600 | ,700 | 1 month free |"
        "\n| Oak Creek | 180 | 2008 | 50 | ,050 | ,350 | N/A | None |"
        "\n\nIMPORTANT: Put ALL cell values for one competitor on ONE line separated by |."
        " NEVER put a cell value on its own line. "
        "Find 3-6 competitors per property. Use N/A if unavailable."
    )

    user_prompt = (
        f"Research competing apartment rents near {location}.\n\n"
        f"Here are our Olympus properties in this area:\n{props_text}\n\n"
        f"Please search for competing apartment communities near each of our properties "
        f"and compile a comparison of their rents by bedroom type, concessions, and amenities."
    )

    # Call Claude with web search
    try:
        client = _anthropic.Anthropic(api_key=api_key)
        response = client.messages.create(
            model='claude-sonnet-4-20250514',
            max_tokens=16000,
            system=system_prompt,
            tools=[{'type': 'web_search_20250305', 'name': 'web_search', 'max_uses': 20}],
            messages=[{'role': 'user', 'content': user_prompt}],
        )

        # Extract text blocks from response
        result_parts = []
        for block in response.content:
            if hasattr(block, 'text'):
                result_parts.append(block.text)

        result_text = "\n".join(result_parts)
        result_text = _fix_markdown_tables(result_text)

        return JsonResponse({
            'result': result_text,
            'matched_properties': len(matched),
            'location': location,
        })

    except Exception as e:
        return JsonResponse({'error': f'AI request failed: {str(e)}'}, status=500)


def _load_acquisitions_excel():
	"""Read the portfolio Excel and return (D, TP, TL, TS) for the acquisitions dashboard."""
	import os
	import re
	import openpyxl
	from collections import defaultdict
	from datetime import date as _date

	_ACQUISITIONS_EXCEL_PATH = _PORTFOLIO_EXCEL_PATH

	EMPTY_D = {
		'kpi': {
			'total_purchase': 0, 'active_count': 0, 'owned_count': 0,
			'total_units': 0, 'avg_units': 0, 'avg_ppu': 0, 'avg_yb': 0,
			'total_debt': 0, 'loan_count': 0, 'avg_ltv': 0, 'ltv_count': 0,
			'avg_irr': 0, 'avg_em': 0, 'max_irr': 0, 'sold_count': 0,
			'sold_irr_count': 0, 'total_sale': 0, 'total_cost_sold': 0,
			'avg_hold': 0, 'wavg_rate': 0, 'near_term': 0, 'total_equity': 0,
			'total_lifetime': 0, 'unique_states': 0, 'total_aum': 0,
		},
		'acq': {'labels': [], 'volume': [], 'counts': []},
		'ppu': {'labels': [], 'data': []},
		'geo': {'labels': [], 'data': []},
		'ltv': {'labels': ['<50%', '50-60%', '60-70%', '70-80%', '>80%'], 'data': [0, 0, 0, 0, 0]},
		'lender': {'labels': [], 'data': [], 'counts': []},
		'maturity': {'labels': [], 'data': []},
		'ep': {'labels': [], 'units': [], 'counts': []},
		'yb': {'labels': ['Pre-2000', '2000-09', '2010-14', '2015-19', '2020+'], 'data': [0, 0, 0, 0, 0]},
		'top5': [], 'states': [],
	}

	import warnings
	try:
		with warnings.catch_warnings():
			warnings.simplefilter('ignore', UserWarning)
			wb = openpyxl.load_workbook(_ACQUISITIONS_EXCEL_PATH, read_only=True, data_only=True)
	except Exception:
		return EMPTY_D, [], [], []

	# ── Portfolio sheet column indices (0-based) ──
	# Update these if columns are added/removed in the Excel file.
	P_NUM              = 0
	P_ASSET_NAME       = 1
	P_CITY             = 2
	P_STATE            = 3
	P_YEAR_BUILT       = 4
	P_UNITS            = 5
	P_ACQ_DATE         = 6
	P_MGMT_DATE        = 7
	P_PURCHASE_PRICE   = 8
	P_PPU              = 9
	P_CAP_RATE         = 10
	P_TYPE             = 11
	P_SELLER           = 12
	P_SELLER_CONTACT   = 13
	P_EQUITY_PARTNER   = 14
	P_LENDER           = 15
	P_LTV              = 16
	P_INITIAL_LOAN     = 17
	P_CURRENT_LOAN     = 18
	P_EST_VALUE        = 19
	P_EST_PPU          = 20
	P_COST_BASIS       = 21
	P_COST_BASIS_PPU   = 22
	P_NET_EQUITY       = 23
	P_RECAP            = 24
	P_RECAP_PRICE      = 25
	P_DISPOSITION_DATE = 26
	P_SALE_PRICE       = 27
	P_SALE_PPU         = 28
	P_EM               = 29
	P_IRR              = 30

	# ── Read Portfolio sheet ──
	ws_p = wb['Portfolio']
	active_rows, disposed_rows = [], []
	for row in ws_p.iter_rows(min_row=2, values_only=True):
		if not row[P_ASSET_NAME]:
			continue
		if row[P_DISPOSITION_DATE]:  # Disposition Date present → disposed
			disposed_rows.append(row)
		else:
			active_rows.append(row)

	# ── Read Loan List sheet ──
	ws_l = wb['Loan List']
	loan_rows = []
	loan_by_name = defaultdict(list)
	_today = _date.today()
	for row in ws_l.iter_rows(min_row=2, values_only=True):
		if not row[1]:
			continue
		# Col K (idx 10) has CUMPRINC formulas that openpyxl can't evaluate.
		# Replicate: =E + IFERROR(CUMPRINC(F/12, 360, E, 1, DATEDIF(C,TODAY(),"m")-I, 0), 0)
		row = list(row)
		if row[10] is None or row[10] == 0:
			try:
				pv = float(row[4]) if row[4] else 0        # Col E: original loan amount
				rate_raw = row[5]
				annual_rate = None
				if isinstance(rate_raw, (int, float)) and rate_raw > 0:
					annual_rate = float(rate_raw)
				loan_dt = row[2]                            # Col C: loan date
				io_months = int(float(row[8])) if row[8] else 0  # Col I: IO months
				if pv > 0 and annual_rate and annual_rate > 0 and loan_dt and hasattr(loan_dt, 'year'):
					# Replicate Excel DATEDIF(loan_dt, TODAY(), "m") — count complete months
					months_elapsed = (_today.year - loan_dt.year) * 12 + (_today.month - loan_dt.month)
					if _today.day < loan_dt.day:
						months_elapsed -= 1
					amort_months = months_elapsed - io_months
					if amort_months <= 0:
						row[10] = pv  # Still in IO period
					else:
						r = annual_rate / 12
						n = 360
						pmt = pv * r / (1 - (1 + r) ** (-n))
						bal = pv * (1 + r) ** amort_months - pmt * ((1 + r) ** amort_months - 1) / r
						row[10] = max(bal, 0)
				elif pv > 0:
					row[10] = pv  # Fallback to original amount if rate/date missing
			except Exception:
				pass
		row = tuple(row)
		loan_rows.append(row)
		loan_by_name[str(row[1]).strip()].append(row)
	wb.close()

	def _f(v, default=0.0):
		try: return float(v) if v is not None else default
		except: return default

	def _i(v, default=0):
		try: return int(float(v)) if v is not None else default
		except: return default

	def _ds(v):
		if v is None: return ''
		if hasattr(v, 'strftime'): return v.strftime('%Y-%m-%d')
		return str(v)[:10]

	# ── TP: active portfolio ──
	# [name, city, state, units, year_built, purchase_price, ppu, ltv, current_debt, equity_partner, lender, loan_maturity, acq_date]
	TP = []
	for r in active_rows:
		name = str(r[1]).strip()
		loans = loan_by_name.get(name, [])
		lender = str(r[P_LENDER]).strip() if r[P_LENDER] else (str(loans[0][3]).strip() if loans else '')
		loan_mat = _ds(loans[0][6]) if loans else ''
		TP.append([
			name,
			str(r[P_CITY]).strip() if r[P_CITY] else '',
			str(r[P_STATE]).strip() if r[P_STATE] else '',
			_i(r[P_UNITS]),
			str(r[P_YEAR_BUILT]).strip() if r[P_YEAR_BUILT] else None,
			_f(r[P_PURCHASE_PRICE]),
			_f(r[P_PPU]),
			_f(r[P_LTV]) if r[P_LTV] is not None else None,
			_f(r[P_CURRENT_LOAN]),
			str(r[P_EQUITY_PARTNER]).strip() if r[P_EQUITY_PARTNER] else '',
			lender,
			loan_mat,
			_ds(r[P_ACQ_DATE]),
		])

	# ── TL: loan list ──
	# [name, lender, orig_balance, current_balance, rate_str, is_floating, maturity, term, io, prepayment]
	TL = []
	for r in loan_rows:
		if r[12]:  # skip sold properties
			continue
		rate_str = str(r[5]).strip() if r[5] else ''
		is_floating = any(x in rate_str.upper() for x in ('SOFR', 'LIBOR', 'PRIME', '+'))
		if rate_str and not is_floating and '%' not in rate_str:
			try:
				rate_str = f"{float(rate_str) * 100:.3f}".rstrip('0').rstrip('.') + '%'
			except ValueError:
				pass
		TL.append([
			str(r[1]).strip(),
			str(r[3]).strip() if r[3] else '',
			_f(r[4]),
			_f(r[10]),
			rate_str,
			is_floating,
			_ds(r[6]),
			_i(r[7]),
			_i(r[8]),
			str(r[9]).strip() if r[9] else '',
		])

	# ── TS: disposition history ──
	# [name, city, state, units, cost, sale_price, sale_ppu, hold_years, irr, acq_date, sale_date]
	TS = []
	for r in disposed_rows:
		acq_dt, sale_dt = r[P_ACQ_DATE], r[P_DISPOSITION_DATE]
		hold_years = 0.0
		if acq_dt and sale_dt and hasattr(acq_dt, 'year') and hasattr(sale_dt, 'year'):
			hold_years = round((sale_dt - acq_dt).days / 365.25, 2)
		TS.append([
			str(r[P_ASSET_NAME]).strip(),
			str(r[P_CITY]).strip() if r[P_CITY] else '',
			str(r[P_STATE]).strip() if r[P_STATE] else '',
			_i(r[P_UNITS]),
			_f(r[P_PURCHASE_PRICE]),
			_f(r[P_SALE_PRICE]),
			_f(r[P_SALE_PPU]),
			hold_years,
			_f(r[P_IRR]),
			_ds(r[P_ACQ_DATE]),
			_ds(r[P_DISPOSITION_DATE]),
			bool(r[P_RECAP] and str(r[P_RECAP]).strip().upper() == 'X'),  # index 11: is_recap
		])

	# ── Aggregated KPIs ──
	all_units   = [_i(r[P_UNITS]) for r in active_rows if r[P_UNITS]]
	# PPU has formula =Purchase Price/Unit Count; compute if None
	all_ppu     = []
	for r in active_rows:
		if r[P_PPU] is not None:
			all_ppu.append(_f(r[P_PPU]))
		elif _f(r[P_PURCHASE_PRICE]) > 0 and _i(r[P_UNITS]) > 0:
			all_ppu.append(_f(r[P_PURCHASE_PRICE]) / _i(r[P_UNITS]))
	all_yb      = [_i(r[P_YEAR_BUILT]) for r in active_rows if r[P_YEAR_BUILT]]
	# LTV has formula =Initial Loan Balance/Purchase Price; compute if None
	all_ltv     = []
	for r in active_rows:
		ltv = r[P_LTV]
		if ltv is not None:
			all_ltv.append(_f(ltv))
		elif _f(r[P_INITIAL_LOAN]) > 0 and _f(r[P_PURCHASE_PRICE]) > 0:
			all_ltv.append(_f(r[P_INITIAL_LOAN]) / _f(r[P_PURCHASE_PRICE]))
	all_purchase_active = [_f(r[P_PURCHASE_PRICE]) for r in active_rows if r[P_PURCHASE_PRICE]]
	all_est_val = [_f(r[P_EST_VALUE]) for r in active_rows if r[P_EST_VALUE]]
	all_eq      = [_f(r[P_NET_EQUITY]) for r in active_rows if r[P_NET_EQUITY]]

	all_irr    = [_f(r[P_IRR]) for r in disposed_rows if r[P_IRR]]
	all_em     = [_f(r[P_EM]) for r in disposed_rows if r[P_EM]]
	all_sale   = [_f(r[P_SALE_PRICE]) for r in disposed_rows if r[P_SALE_PRICE]]
	all_cost_sold = [_f(r[P_PURCHASE_PRICE]) for r in disposed_rows if r[P_PURCHASE_PRICE]]

	hold_periods = []
	for r in disposed_rows:
		if r[P_ACQ_DATE] and r[P_DISPOSITION_DATE] and hasattr(r[P_ACQ_DATE], 'year') and hasattr(r[P_DISPOSITION_DATE], 'year'):
			hold_periods.append((r[P_DISPOSITION_DATE] - r[P_ACQ_DATE]).days / 365.25)

	loan_balances = [_f(r[10]) for r in loan_rows if r[10] and not r[12]]
	total_debt = sum(loan_balances)

	loan_rates = []
	for r in loan_rows:
		if r[12]:
			continue
		bal = _f(r[10])
		if bal <= 0:
			continue
		rate_raw = r[5]
		rate_str = str(rate_raw).strip() if rate_raw else ''
		# Skip floating-rate loans (SOFR, LIBOR, PRIME, spread notation)
		is_floating = any(x in rate_str.upper() for x in ('SOFR', 'LIBOR', 'PRIME', '+'))
		if is_floating:
			continue
		# Handle float rates (e.g. 0.0587 = 5.87%) and string rates (e.g. "5.87%")
		rate_pct = None
		if isinstance(rate_raw, (int, float)) and rate_raw > 0:
			rate_pct = float(rate_raw) * 100 if rate_raw < 1 else float(rate_raw)
		else:
			m = re.search(r'([\d.]+)\s*%', rate_str)
			if m:
				rate_pct = _f(m.group(1))
		if rate_pct is not None and rate_pct > 0:
			loan_rates.append((rate_pct, bal))
	wavg_rate = round(
		sum(rt * bal for rt, bal in loan_rates) / sum(bal for _, bal in loan_rates), 2
	) if loan_rates else 0.0
	active_loan_rows = [r for r in loan_rows if not r[12]]
	today = _date.today()
	near_term = sum(
		_f(r[10]) for r in active_loan_rows
		if r[6] and hasattr(r[6], 'year')
		and 0 <= (r[6].year - today.year) * 12 + (r[6].month - today.month) <= 18
	)

	# State summary (active)
	state_map = defaultdict(lambda: [0, 0, 0.0])
	for r in active_rows:
		st = str(r[3]).strip() if r[3] else ''
		if st:
			state_map[st][0] += 1
			state_map[st][1] += _i(r[P_UNITS])
			state_map[st][2] += _f(r[P_PURCHASE_PRICE])
	states_sorted = sorted(state_map.items(), key=lambda x: -x[1][1])

	# Acquisition volume by year (all transactions)
	acq_by_year = defaultdict(lambda: [0.0, 0])
	for r in active_rows + disposed_rows:
		if r[P_ACQ_DATE] and hasattr(r[P_ACQ_DATE], 'year') and r[P_PURCHASE_PRICE]:
			yr = str(r[P_ACQ_DATE].year)
			acq_by_year[yr][0] += _f(r[P_PURCHASE_PRICE]) / 1e6
			acq_by_year[yr][1] += 1
	acq_years = sorted(acq_by_year.keys())

	# PPU trend by year (active)
	ppu_by_year = defaultdict(list)
	for r in active_rows:
		if r[P_ACQ_DATE] and hasattr(r[P_ACQ_DATE], 'year') and r[P_PPU]:
			ppu_by_year[str(r[P_ACQ_DATE].year)].append(_f(r[P_PPU]))
	ppu_years = sorted(ppu_by_year.keys())

	# LTV buckets
	ltv_buckets = [0, 0, 0, 0, 0]
	for ltv in all_ltv:
		if ltv < 0.5: ltv_buckets[0] += 1
		elif ltv < 0.6: ltv_buckets[1] += 1
		elif ltv < 0.7: ltv_buckets[2] += 1
		elif ltv < 0.8: ltv_buckets[3] += 1
		else: ltv_buckets[4] += 1

	# Lender distribution (active, by units)
	lender_map = defaultdict(lambda: [0, 0])
	for r in active_rows:
		ldr = str(r[P_LENDER]).strip() if r[P_LENDER] else 'Unknown'
		lender_map[ldr][0] += _i(r[P_UNITS])
		lender_map[ldr][1] += 1
	top_lenders = sorted(lender_map.items(), key=lambda x: -x[1][0])[:10]

	# Debt maturity by year
	mat_by_year = defaultdict(float)
	for r in active_loan_rows:
		if r[6] and hasattr(r[6], 'year') and r[10]:
			mat_by_year[str(r[6].year)] += _f(r[10])
	mat_years = sorted(mat_by_year.keys())

	# Equity partner (active)
	ep_map = defaultdict(lambda: [0, 0])
	for r in active_rows:
		ep = str(r[P_EQUITY_PARTNER]).strip() if r[P_EQUITY_PARTNER] else 'Unknown'
		ep_map[ep][0] += _i(r[P_UNITS])
		ep_map[ep][1] += 1
	top_ep = sorted(ep_map.items(), key=lambda x: -x[1][0])

	# Year-built buckets (active)
	yb_buckets = [0, 0, 0, 0, 0]
	for r in active_rows:
		yb = _i(r[P_YEAR_BUILT])
		if yb < 2000: yb_buckets[0] += 1
		elif yb < 2010: yb_buckets[1] += 1
		elif yb < 2015: yb_buckets[2] += 1
		elif yb < 2020: yb_buckets[3] += 1
		elif yb >= 2020: yb_buckets[4] += 1

	# Top 10 by purchase price — split owned (Olympus equity) vs managed
	def _top5_rows(rows):
		return sorted(
			[(str(r[P_ASSET_NAME]).strip(), str(r[P_CITY] or '').strip(), str(r[P_STATE] or '').strip(),
			  _i(r[P_UNITS]), _f(r[P_PURCHASE_PRICE]), _ds(r[P_ACQ_DATE]))
			 for r in rows if r[P_PURCHASE_PRICE]],
			key=lambda x: -x[4]
		)[:10]

	owned_rows        = [r for r in active_rows if r[P_EQUITY_PARTNER] and 'olympus' in str(r[P_EQUITY_PARTNER]).lower()]
	managed_rows      = [r for r in active_rows if r[P_TYPE] and str(r[P_TYPE]).strip() == '3rd Party']
	third_party_names = [str(r[P_ASSET_NAME]).strip() for r in managed_rows]

	# Units by type + equity partner breakdown
	_type_ep = {}  # type -> {ep -> units}
	for r in active_rows:
		_t = str(r[P_TYPE]).strip() if r[P_TYPE] else 'Unknown'
		_ep = str(r[P_EQUITY_PARTNER]).strip() if r[P_EQUITY_PARTNER] else 'Unknown'
		if _t not in _type_ep:
			_type_ep[_t] = {}
		_type_ep[_t][_ep] = _type_ep[_t].get(_ep, 0) + _i(r[P_UNITS])
	units_by_type = []
	for _t, _ep_map in sorted(_type_ep.items(), key=lambda x: -sum(x[1].values())):
		_partners = [{'label': ep, 'units': u} for ep, u in sorted(_ep_map.items(), key=lambda x: -x[1])]
		units_by_type.append({'label': _t, 'units': sum(_ep_map.values()), 'partners': _partners})
	top5         = _top5_rows(active_rows)   # kept for backwards compat
	top5_owned   = _top5_rows(owned_rows)
	top5_managed = _top5_rows(managed_rows)

	all_purchases_ever = [_f(r[P_PURCHASE_PRICE]) for r in active_rows + disposed_rows if r[P_PURCHASE_PRICE]]

	D = {
		'kpi': {
			'total_purchase':  sum(all_purchase_active),
			'active_count':    len(active_rows),
			'owned_count':     sum(1 for r in active_rows if r[P_EQUITY_PARTNER] and 'olympus' in str(r[P_EQUITY_PARTNER]).lower()),
			'total_units':     sum(t['units'] for t in units_by_type),
			'owned_units':     sum(_i(r[P_UNITS]) for r in owned_rows if r[P_UNITS]),
			'third_party_units': sum(_i(r[P_UNITS]) for r in managed_rows if r[P_UNITS]),
			'units_by_type':   units_by_type,
			'avg_units':       round(sum(all_units) / len(all_units)) if all_units else 0,
			'avg_ppu':         round(sum(all_ppu) / len(all_ppu)) if all_ppu else 0,
			'avg_yb':          round(sum(all_yb) / len(all_yb)) if all_yb else 0,
			'total_debt':      total_debt,
			'loan_count':      sum(1 for r in loan_rows if _f(r[10]) > 0),
			'avg_ltv':         round(sum(all_ltv) / len(all_ltv), 4) if all_ltv else 0,
			'ltv_count':       len(all_ltv),
			'avg_irr':         round(sum(all_irr) / len(all_irr), 4) if all_irr else 0,
			'avg_em':          round(sum(all_em) / len(all_em), 2) if all_em else 0,
			'max_irr':         round(max(all_irr), 4) if all_irr else 0,
			'sold_count':      len(disposed_rows),
			'sold_irr_count':  len(all_irr),
			'total_sale':      sum(all_sale),
			'total_cost_sold': sum(all_cost_sold),
			'avg_hold':        round(sum(hold_periods) / len(hold_periods), 1) if hold_periods else 0,
			'wavg_rate':       wavg_rate,
			'near_term':       near_term,
			'total_equity':    sum(all_eq),
			'total_lifetime':  sum(all_purchases_ever),
			'unique_states':   len(state_map),
			'total_aum':       sum(all_est_val) if all_est_val else sum(all_purchase_active),
		},
		'acq': {
			'labels': acq_years,
			'volume': [round(acq_by_year[y][0]) for y in acq_years],
			'counts': [acq_by_year[y][1] for y in acq_years],
		},
		'ppu': {
			'labels': ppu_years,
			'data':   [round(sum(ppu_by_year[y]) / len(ppu_by_year[y])) for y in ppu_years],
		},
		'geo': {
			'labels': [s[0] for s in states_sorted],
			'data':   [s[1][1] for s in states_sorted],
		},
		'ltv':    {'labels': ['<50%', '50-60%', '60-70%', '70-80%', '>80%'], 'data': ltv_buckets},
		'lender': {
			'labels': [l[0] for l in top_lenders],
			'data':   [l[1][0] for l in top_lenders],
			'counts': [l[1][1] for l in top_lenders],
		},
		'maturity': {
			'labels': mat_years,
			'data':   [round(mat_by_year[y] / 1e6) for y in mat_years],
		},
		'ep': {
			'labels': [e[0] for e in top_ep],
			'units':  [e[1][0] for e in top_ep],
			'counts': [e[1][1] for e in top_ep],
		},
		'yb':     {'labels': ['Pre-2000', '2000-09', '2010-14', '2015-19', '2020+'], 'data': yb_buckets},
		'top5':        top5,
		'top5_owned':        top5_owned,
		'top5_managed':      top5_managed,
		'third_party_names': third_party_names,
		'states': [[s[0], s[1][0], s[1][1], round(s[1][2])] for s in states_sorted],
	}

	return D, TP, TL, TS


@login_required
def acquisitions_dashboard(request):
	"""Acquisitions intelligence dashboard — standalone dark-theme page."""
	import json
	from django.core.cache import cache
	D, TP, TL, TS = _load_acquisitions_excel()

	# Build all-portfolio comps from financial data (cached) — filtered client-side by state/city
	fl_comps = []
	try:
		fin_json = cache.get('financial_reporting_d_object')
		if fin_json:
			fin = json.loads(fin_json)
		else:
			from dashboard.financial_data_builder import build_financial_data
			fin = build_financial_data(investor_exclude='LivCor')
		# Gulf Coast / Panhandle — closest geographic comps to Palmilla (Pensacola, FL)
		gulf_coast = {'Olympus Emerald Coast', 'Primrose at Santa Rosa Beach'}
		for p in fin.get('props', []):
			k = p.get('kpis', {})
			fl_comps.append({
				'name': p['name'],
				'city': p.get('city', ''),
				'state': p.get('state', ''),
				'units': p['units'],
				'rev_pu': k.get('rev_pu', 0),
				'opex_pu': k.get('opex_pu', 0),
				'noi_pu': k.get('noi_pu', 0),
				'noi_margin': round(k.get('noi_margin', 0), 1),
				'vac_pct': round(k.get('vac_pct', 0), 1),
				'is_closest_comp': p['name'] in gulf_coast,
			})
		# Closest comps float to top within each state, then sorted by rev_pu desc
		fl_comps.sort(key=lambda x: (x['state'], not x['is_closest_comp'], -x['rev_pu']))
	except Exception:
		logger.warning('acquisitions_dashboard: failed to build comps', exc_info=True)

	return render(request, 'dashboard/acquisitions.html', {
		'D_json': json.dumps(D),
		'TP_json': json.dumps(TP),
		'TL_json': json.dumps(TL),
		'TS_json': json.dumps(TS),
		'fl_comps_json': json.dumps(fl_comps),
	})



@login_required
def data_verification_page(request):
    """DB / Report File Verification page."""
    return render(request, 'dashboard/data_verification.html')


# ── ShoutOuts extract scanner (shared by page view + AJAX API) ────────────
def _scan_shoutouts_extracts():
    from datetime import datetime, timedelta, date as _date
    import re
    # EXTRACTS_DIR = r"C:\Users\Kbisht1\OneDrive - EXO Edge Advantage India Pvt Ltd\Python Projects\Olympus\ShoutOuts\Extracts"
    import sys as _sys
    EXTRACTS_DIR = (
        r"Z:\ShoutOuts\Extracts"
        if _sys.platform == 'win32'
        else '/media/azure-report-storage/ShoutOuts/Extracts'
    )
    OLD_THRESHOLD_DAYS = 7
    SUFFIXES = {
        '_Boxscore.xls':                    'boxscore',
        '_Leasing Activity Summary.xls':    'leasing',
        '_Service Request Mobile Usage.xls':'service',
    }
    now = datetime.now()

    # Most recent Friday (today if today is Friday).
    # Files for the current cycle contain data up to the Thursday *before* that Friday.
    today = _date.today()
    days_since_fri = (today.weekday() - 4) % 7
    last_friday = today - timedelta(days=days_since_fri)
    prev_thursday = last_friday - timedelta(days=1)   # Thu immediately before last_friday

    def _open_xls(fpath):
        import xlrd, io
        return xlrd.open_workbook(fpath, logfile=io.StringIO())

    def _scan_rows(fpath, start=2, end=10):
        """Yield all non-empty string cell values from rows start..end (0-indexed).
        Supports both Excel (.xls/.xlsx via xlrd) and CSV files."""
        if fpath.lower().endswith('.csv'):
            try:
                import csv as _csv
                with open(fpath, newline='', encoding='utf-8-sig', errors='replace') as _f:
                    for row_idx, row in enumerate(_csv.reader(_f)):
                        if row_idx < start:
                            continue
                        if row_idx >= end:
                            break
                        for cell in row:
                            if isinstance(cell, str) and cell.strip():
                                yield cell
            except Exception:
                return
        else:
            try:
                wb = _open_xls(fpath)
                ws = wb.sheet_by_index(0)
                for row_idx in range(start, min(end, ws.nrows)):
                    for cell in ws.row_values(row_idx):
                        if isinstance(cell, str) and cell.strip():
                            yield cell
            except Exception:
                return

    def _fmt(d):
        return d.strftime('%d %b %Y')

    def _read_boxscore_friday(fpath):
        """Look for 'As of MM/DD/YYYY' in early rows → (date, label)."""
        for cell in _scan_rows(fpath, 2, 8):
            m = re.search(r'As\s+of\s+(\d{1,2}/\d{1,2}/\d{4})', cell, re.IGNORECASE)
            if m:
                try:
                    d = datetime.strptime(m.group(1), '%m/%d/%Y').date()
                    return d, _fmt(d)
                except ValueError:
                    pass
        return None, None

    def _read_leasing_end(fpath):
        """'MM/DD/YYYY through MM/DD/YYYY' → (end_date, range_label)."""
        for cell in _scan_rows(fpath, 2, 10):
            m = re.search(r'(\d{1,2}/\d{1,2}/\d{4})\s+through\s+(\d{1,2}/\d{1,2}/\d{4})', cell, re.IGNORECASE)
            if m:
                start = datetime.strptime(m.group(1), '%m/%d/%Y').date()
                end   = datetime.strptime(m.group(2), '%m/%d/%Y').date()
                return end, f'{_fmt(start)} – {_fmt(end)}'
        return None, None

    def _read_service_end(fpath):
        """'From MM/DD/YYYY to MM/DD/YYYY' → (end_date, range_label)."""
        for cell in _scan_rows(fpath, 2, 10):
            m = re.search(r'From\s+(\d{1,2}/\d{1,2}/\d{4})\s+to\s+(\d{1,2}/\d{1,2}/\d{4})', cell, re.IGNORECASE)
            if m:
                start = datetime.strptime(m.group(1), '%m/%d/%Y').date()
                end   = datetime.strptime(m.group(2), '%m/%d/%Y').date()
                return end, f'{_fmt(start)} – {_fmt(end)}'
        return None, None

    properties = {}
    try:
        fnames = os.listdir(EXTRACTS_DIR)
    except OSError:
        fnames = []

    for fname in fnames:
        if not fname.endswith('.xls'):
            continue
        report_type = prefix = None
        for suffix, rtype in SUFFIXES.items():
            if fname.endswith(suffix):
                report_type = rtype
                prefix = fname[: -len(suffix)]
                break
        if not report_type:
            continue
        parts = prefix.split('_', 1)
        if len(parts) != 2:
            continue
        prop_number, prop_name = parts[0], parts[1]
        if prop_number not in properties:
            properties[prop_number] = {'prop_number': prop_number, 'prop_name': prop_name,
                                        'boxscore': None, 'leasing': None, 'service': None}
        fpath = os.path.join(EXTRACTS_DIR, fname)
        try:
            mtime = datetime.fromtimestamp(os.path.getmtime(fpath))
            mtime_str = mtime.strftime('%d %b %Y')
        except OSError:
            properties[prop_number][report_type] = {'status': 'missing', 'mtime_str': '—', 'fname': fname}
            continue

        readers = {
            'boxscore': (_read_boxscore_friday, last_friday),
            'leasing':  (_read_leasing_end,     prev_thursday),
            'service':  (_read_service_end,     prev_thursday),
        }
        reader_fn, expected_date = readers[report_type]
        file_date, date_range = reader_fn(fpath)
        if file_date is not None:
            status = 'updated' if file_date == expected_date else 'old'
            display_date = file_date.strftime('%d %b %Y')
        else:
            # Can't read date — treat as old so it doesn't silently pass
            status = 'old'
            display_date = mtime_str
            date_range = None

        properties[prop_number][report_type] = {
            'status': status, 'mtime_str': display_date,
            'fname': fname, 'date_range': date_range or '—',
        }

    for key in properties:
        for rt in ('boxscore', 'leasing', 'service'):
            if properties[key][rt] is None:
                properties[key][rt] = {'status': 'missing', 'mtime_str': '—', 'fname': None, 'date_range': '—'}

    prop_list = sorted(properties.values(), key=lambda x: x['prop_number'])
    all_statuses = [p[rt]['status'] for p in prop_list for rt in ('boxscore', 'leasing', 'service')]
    return {
        'prop_list':      prop_list,
        'total_props':    len(prop_list),
        'total_files':    sum(1 for s in all_statuses if s != 'missing'),
        'missing_files':  sum(1 for s in all_statuses if s == 'missing'),
        'outdated_files': sum(1 for s in all_statuses if s == 'old'),
        'extracts_dir':   EXTRACTS_DIR,
    }


def _scan_source_files():
    """Scan Boxscore.csv and PropertyStatus.xlsx in the ShoutOuts folder."""
    from datetime import datetime, timedelta, date as _date
    # SHOUTOUTS_DIR = r"C:\Users\Kbisht1\OneDrive - EXO Edge Advantage India Pvt Ltd\Python Projects\Olympus\ShoutOuts"
    import sys as _sys
    SHOUTOUTS_DIR = (
        r"Z:\ShoutOuts"
        if _sys.platform == 'win32'
        else '/media/azure-report-storage/ShoutOuts'
    )
    SOURCE_FILES = ['PropertyStatus.xlsx']
    today = _date.today()
    last_friday = today - timedelta(days=(today.weekday() - 4) % 7)
    files = []
    for fname in SOURCE_FILES:
        fpath = os.path.join(SHOUTOUTS_DIR, fname)
        if not os.path.exists(fpath):
            files.append({'fname': fname, 'status': 'missing', 'mtime_str': '—'})
        else:
            try:
                mtime = datetime.fromtimestamp(os.path.getmtime(fpath))
                status    = 'updated' if mtime.date() >= last_friday else 'old'
                mtime_str = mtime.strftime('%d %b %Y')
            except OSError:
                status, mtime_str = 'missing', '—'
            files.append({'fname': fname, 'status': status, 'mtime_str': mtime_str})
    return files


@login_required
def processes_page(request):
    """Processes page — ShoutOuts extract file status dashboard."""
    ctx = _scan_shoutouts_extracts()
    rt  = _scan_renewal_trend()
    cr  = _scan_cleaned_reports()
    ctx['rt_prop_list']      = rt['prop_list']
    ctx['rt_total_props']    = rt['total_props']
    ctx['rt_total_files']    = rt['total_files']
    ctx['rt_missing_files']  = rt['missing_files']
    ctx['rt_outdated_files'] = rt['outdated_files']
    ctx['renewal_dir']       = rt['renewal_dir']
    ctx['cr_files']          = cr['files']
    ctx['cr_total_files']    = cr['total_files']
    ctx['cr_present_files']  = cr['present_files']
    ctx['cr_missing_files']  = cr['missing_files']
    ctx['cr_outdated_files'] = cr['outdated_files']
    ctx['cr_last_friday']    = cr['last_friday']
    ctx['cr_cleaned_dir']    = cr['cleaned_dir']
    bs  = _scan_boxscore_summary()
    ctx['bs_fname']          = bs['fname']
    ctx['bs_status']         = bs['status']
    ctx['bs_mtime_str']      = bs['mtime_str']
    ctx['bs_date_in_file']   = bs['date_in_file']
    ctx['bs_expected_range'] = bs['expected_range']
    ctx['source_files']      = _scan_source_files()
    mr  = _scan_monday_reports()
    ctx.update(mr)
    return render(request, 'dashboard/processes.html', ctx)


@login_required
def processes_shoutouts_scan_api(request):
    """AJAX: re-scan the ShoutOuts Extracts folder and return JSON results."""
    data = _scan_shoutouts_extracts()
    # Convert prop_list to JSON-serialisable form
    props_json = []
    for p in data['prop_list']:
        props_json.append({
            'prop_number': p['prop_number'],
            'prop_name':   p['prop_name'],
            'boxscore':    p['boxscore'],
            'leasing':     p['leasing'],
            'service':     p['service'],
        })
    return JsonResponse({
        'total_props':    data['total_props'],
        'total_files':    data['total_files'],
        'missing_files':  data['missing_files'],
        'outdated_files': data['outdated_files'],
        'props':          props_json,
    })


# ── ShoutOuts Box Score Summary scanner ──────────────────────────────────
def _scan_boxscore_summary():
    from datetime import datetime, timedelta, date as _date
    import re, tempfile

    # SHOUTOUTS_DIR = r"C:\Users\Kbisht1\OneDrive - EXO Edge Advantage India Pvt Ltd\Python Projects\Olympus\ShoutOuts"
    import sys as _sys
    SHOUTOUTS_DIR = (
        r"Z:\ShoutOuts"
        if _sys.platform == 'win32'
        else '/media/azure-report-storage/ShoutOuts'
    )
    FNAME = 'Box Score Summary.xlsx'
    fpath = os.path.join(SHOUTOUTS_DIR, FNAME)

    # Expected week: the Fri-to-Thu cycle that ended BEFORE the most recent Friday.
    # i.e. previous Friday → previous Thursday.  Stays fixed until the next Friday rolls over.
    today = _date.today()
    days_since_fri = (today.weekday() - 4) % 7
    this_fri = today - timedelta(days=days_since_fri)
    exp_fri  = this_fri - timedelta(days=7)
    exp_thu  = exp_fri + timedelta(days=6)

    def _fmt(d):
        return f"{d.strftime('%b')} {d.day}, {d.strftime('%Y')}"

    expected_range = f"{_fmt(exp_fri)}-{_fmt(exp_thu)}"

    result = {
        'fname':          FNAME,
        'status':         'missing',
        'mtime_str':      '—',
        'date_in_file':   '—',
        'expected_range': expected_range,
    }

    if not os.path.exists(fpath):
        return result

    try:
        mtime = datetime.fromtimestamp(os.path.getmtime(fpath))
        result['mtime_str'] = mtime.strftime('%d %b %Y')
    except OSError:
        pass

    # Copy to temp — on Windows use CreateFileW (works even when Excel/OneDrive holds
    # an exclusive lock); on Linux just read the file directly.
    tmp = None
    try:
        tmp = tempfile.NamedTemporaryFile(suffix='.xlsx', delete=False)
        tmp.close()

        import sys as _sys2
        if _sys2.platform == 'win32':
            import ctypes, ctypes.wintypes as _wt
            _k32 = ctypes.windll.kernel32
            _GENERIC_READ        = 0x80000000
            _FILE_SHARE_RWD      = 0x00000001 | 0x00000002 | 0x00000004
            _OPEN_EXISTING       = 3
            _FILE_ATTR_NORMAL    = 0x00000080
            _INVALID_HANDLE      = ctypes.c_void_p(-1).value

            _k32.CreateFileW.restype = ctypes.c_void_p
            h = _k32.CreateFileW(
                fpath, _GENERIC_READ, _FILE_SHARE_RWD,
                None, _OPEN_EXISTING, _FILE_ATTR_NORMAL, None
            )
            if h is None or h == _INVALID_HANDLE:
                raise OSError(f"Cannot open locked file: {fpath}")
            try:
                fsize = os.path.getsize(fpath)
                buf   = ctypes.create_string_buffer(fsize)
                read  = ctypes.c_ulong(0)
                _k32.ReadFile(h, buf, fsize, ctypes.byref(read), None)
                raw_bytes = buf.raw[:read.value]
            finally:
                _k32.CloseHandle(h)
            with open(tmp.name, 'wb') as _f:
                _f.write(raw_bytes)
        else:
            import shutil
            shutil.copy2(fpath, tmp.name)

        import openpyxl
        wb = openpyxl.load_workbook(tmp.name, read_only=True, data_only=True)
        ws = wb.active
        rows = list(ws.iter_rows(max_row=5, values_only=True))
        wb.close()

        date_cell = str(rows[2][0]) if len(rows) >= 3 and rows[2] else ''
        raw = date_cell.replace('Date:', '').strip()
        result['date_in_file'] = raw if raw else '—'

        # Parse "Feb 20, 2026-Feb 26, 2026"
        parts = re.split(r'\s*[-\u2013]\s*', raw, maxsplit=1)
        if len(parts) == 2:
            def _parse(s):
                m = re.match(r'(\w+)\s+(\d+),\s+(\d{4})', s.strip())
                if m:
                    return datetime.strptime(
                        f"{m.group(1)} {int(m.group(2)):02d}, {m.group(3)}", '%b %d, %Y'
                    ).date()
                return None
            start = _parse(parts[0])
            end   = _parse(parts[1])
            if start and end:
                result['status'] = 'updated' if (start == exp_fri and end == exp_thu) else 'old'
            else:
                result['status'] = 'old'
        else:
            result['status'] = 'old'
    except Exception:
        result['status'] = 'old'
    finally:
        if tmp:
            try:
                os.unlink(tmp.name)
            except OSError:
                pass

    return result


@login_required
def processes_boxscore_scan_api(request):
    """AJAX: re-scan Box Score Summary.xlsx and return JSON."""
    data = _scan_boxscore_summary()
    return JsonResponse(data)


# ── ShoutOuts Cleaned Reports scanner ────────────────────────────────────
def _scan_cleaned_reports():
    from datetime import datetime, timedelta, date as _date
    # SHOUTOUTS_DIR = r"C:\Users\Kbisht1\OneDrive - EXO Edge Advantage India Pvt Ltd\Python Projects\Olympus\ShoutOuts"
    import sys as _sys
    SHOUTOUTS_DIR = (
        r"Z:\ShoutOuts"
        if _sys.platform == 'win32'
        else '/media/azure-report-storage/ShoutOuts'
    )
    EXPECTED_FILES = [
        'Boxscore.csv',
        'Leasing_Activity_Summary.csv',
        'Service Request Mobile Usage.csv',
        'PropertyStatus_CLEANED.csv',
        'PropertyStatus_CLEANED.xlsx',
        'Renewal Retentions.xlsx',
        'RenewalTrend - BICleaned.xlsx',
    ]

    # Most recent Friday (today if today is Friday)
    today = _date.today()
    days_since_friday = (today.weekday() - 4) % 7
    last_friday = today - timedelta(days=days_since_friday)

    now = datetime.now()
    files = []
    for fname in EXPECTED_FILES:
        fpath = os.path.join(SHOUTOUTS_DIR, fname)
        if not os.path.exists(fpath):
            files.append({'fname': fname, 'status': 'missing', 'mtime_str': '—'})
        else:
            try:
                mtime = datetime.fromtimestamp(os.path.getmtime(fpath))
                status    = 'updated' if mtime.date() >= last_friday else 'old'
                mtime_str = mtime.strftime('%d %b %Y')
            except OSError:
                status, mtime_str = 'missing', '—'
            files.append({'fname': fname, 'status': status, 'mtime_str': mtime_str})

    return {
        'files':          files,
        'total_files':    len(EXPECTED_FILES),
        'present_files':  sum(1 for f in files if f['status'] != 'missing'),
        'missing_files':  sum(1 for f in files if f['status'] == 'missing'),
        'outdated_files': sum(1 for f in files if f['status'] == 'old'),
        'last_friday':    last_friday.strftime('%d %b %Y'),
        'cleaned_dir':    SHOUTOUTS_DIR,
    }


@login_required
def processes_cleaned_scan_api(request):
    """AJAX: re-scan ShoutOuts cleaned report files and return JSON."""
    data = _scan_cleaned_reports()
    return JsonResponse(data)


# ── ShoutOuts RenewalTrend scanner ────────────────────────────────────────
def _scan_renewal_trend():
    from datetime import datetime, timedelta
	# RENEWAL_DIR = r"C:\Users\Kbisht1\Documents\ScreenConnect\Files\RenewalTrend"
    import sys as _sys
    RENEWAL_DIR = (
        r"Z:\Reports\PowerBIReportsFile\Reports\RenewalTrend"
        if _sys.platform == 'win32'
        else '/media/azure-report-storage/Reports/PowerBIReportsFile/Reports/RenewalTrend'
    )
    OLD_THRESHOLD_DAYS = 7
    MARKER = '_Lease Renewal Trend Report_'

    now = datetime.now()
    properties = {}
    try:
        fnames = os.listdir(RENEWAL_DIR)
    except OSError:
        fnames = []

    for fname in fnames:
        if not fname.endswith('.csv') or MARKER not in fname:
            continue
        prefix = fname.split(MARKER)[0]
        parts = prefix.split('_', 1)
        if len(parts) != 2:
            continue
        prop_number, prop_name = parts[0], parts[1]

        fpath = os.path.join(RENEWAL_DIR, fname)
        try:
            mtime = datetime.fromtimestamp(os.path.getmtime(fpath))
            status    = 'updated' if (now - mtime) <= timedelta(days=OLD_THRESHOLD_DAYS) else 'old'
            mtime_str = mtime.strftime('%d %b %Y')
        except OSError:
            status, mtime_str = 'missing', '—'

        # keep only latest file if duplicate prop_number
        if prop_number not in properties or status == 'updated':
            properties[prop_number] = {
                'prop_number': prop_number,
                'prop_name':   prop_name,
                'renewal':     {'status': status, 'mtime_str': mtime_str, 'fname': fname},
            }

    prop_list = sorted(properties.values(), key=lambda x: x['prop_number'])
    all_statuses = [p['renewal']['status'] for p in prop_list]
    return {
        'prop_list':      prop_list,
        'total_props':    len(prop_list),
        'total_files':    sum(1 for s in all_statuses if s != 'missing'),
        'missing_files':  sum(1 for s in all_statuses if s == 'missing'),
        'outdated_files': sum(1 for s in all_statuses if s == 'old'),
        'renewal_dir':    RENEWAL_DIR,
    }


@login_required
def processes_renewal_scan_api(request):
    """AJAX: re-scan the ShoutOuts RenewalTrend folder and return JSON results."""
    data = _scan_renewal_trend()
    props_json = [
        {'prop_number': p['prop_number'], 'prop_name': p['prop_name'], 'renewal': p['renewal']}
        for p in data['prop_list']
    ]
    return JsonResponse({
        'total_props':    data['total_props'],
        'total_files':    data['total_files'],
        'missing_files':  data['missing_files'],
        'outdated_files': data['outdated_files'],
        'props':          props_json,
    })


# ── Monday Reports scanner ────────────────────────────────────────────────
def _scan_monday_reports():
    from datetime import datetime, timedelta, date as _date
    import re as _re, sys as _sys

    BASE = r'Z:' if _sys.platform == 'win32' else '/media/azure-report-storage'

    today = _date.today()
    last_monday   = today - timedelta(days=today.weekday())           # Monday=0
    days_fri      = (today.weekday() - 4) % 7
    last_friday   = today - timedelta(days=days_fri)
    days_sat      = (today.weekday() - 5) % 7
    last_saturday = today - timedelta(days=days_sat)

    def _check_mtime(fpath, ref_date):
        try:
            if not os.path.isfile(fpath):
                # Fallback: case-insensitive scan of the directory
                directory = os.path.dirname(fpath)
                target    = os.path.basename(fpath).lower()
                found     = None
                if os.path.isdir(directory):
                    for entry in os.listdir(directory):
                        if entry.lower() == target:
                            found = os.path.join(directory, entry)
                            break
                if not found:
                    return 'missing', '—'
                fpath = found
            mtime = datetime.fromtimestamp(os.path.getmtime(fpath))
            return ('updated' if mtime.date() >= ref_date else 'old'), mtime.strftime('%d %b %Y')
        except (OSError, ValueError):
            return 'missing', '—'

    def _check_friday_pattern(directory, exact_fname, pattern_re):
        exact = os.path.join(directory, exact_fname)
        if os.path.exists(exact):
            try:
                mtime = datetime.fromtimestamp(os.path.getmtime(exact))
                return 'updated', mtime.strftime('%d %b %Y')
            except OSError:
                pass
        if os.path.isdir(directory):
            try:
                if any(pattern_re.search(f) for f in os.listdir(directory)):
                    return 'old', '—'
            except OSError:
                pass
        return 'missing', '—'

    fri_mddyyyy  = last_friday.strftime('%m.%d.%Y')
    fri_mmdd     = last_friday.strftime('%m%d')
    fri_mmddyyyy = last_friday.strftime('%m%d%Y')

    files = []

    # ── RealPage Monday Reports (mtime >= last Monday) ──
    rp_dir = BASE + ('/Yardi/RealPage_Monday_Reports' if _sys.platform != 'win32' else r'\Yardi\RealPage_Monday_Reports')
    for fname in ['T000000026.csv', 'T000000031.csv',
                  'T000000035.csv', 'T000000036.csv', 'T000000074.csv']:
        st, mt = _check_mtime(os.path.join(rp_dir, fname), last_monday)
        files.append({'fname': fname, 'directory': rp_dir,
                      'expected': 'Mon ' + last_monday.strftime('%d %b %Y'),
                      'status': st, 'mtime_str': mt})

    rp_sub = rp_dir + ('/T000000061' if _sys.platform != 'win32' else r'\T000000061')
    st, mt = _check_mtime(os.path.join(rp_sub, 'T000000061.xls'), last_monday)
    files.append({'fname': 'T000000061.xls', 'directory': rp_sub,
                  'expected': 'Mon ' + last_monday.strftime('%d %b %Y'),
                  'status': st, 'mtime_str': mt})

    # ── Friday-pattern files ──
    eff_dir = BASE + '/Yardi/Effective Rent Unit/Emails'
    st, mt = _check_friday_pattern(eff_dir,
                f'Effective Rent {fri_mddyyyy}.xlsx',
                _re.compile(r'Effective Rent \d{2}\.\d{2}\.\d{4}\.xlsx', _re.I))
    files.append({'fname': 'Effective Rent MM.DD.YYYY.xlsx', 'directory': eff_dir,
                  'expected': f'Effective Rent {fri_mddyyyy}.xlsx',
                  'status': st, 'mtime_str': mt})

    gpr_email_dir = BASE + '/Yardi/Gross Potential Rent/Emails'
    st, mt = _check_friday_pattern(gpr_email_dir,
                f'Gross Potential Rent Report Unit {fri_mddyyyy}.xlsx',
                _re.compile(r'Gross Potential Rent Report Unit \d{2}\.\d{2}\.\d{4}\.xlsx', _re.I))
    files.append({'fname': 'Gross Potential Rent Report Unit MM.DD.YYYY.xlsx', 'directory': gpr_email_dir,
                  'expected': f'Gross Potential Rent Report Unit {fri_mddyyyy}.xlsx',
                  'status': st, 'mtime_str': mt})

    ws_dir = BASE + '/Yardi/Weekly Status Report'
    st, mt = _check_friday_pattern(ws_dir,
                f'weeklystatus {fri_mmdd}.xlsx',
                _re.compile(r'weeklystatus \d{4}\.xlsx', _re.I))
    files.append({'fname': 'weeklystatus MMDD.xlsx', 'directory': ws_dir,
                  'expected': f'weeklystatus {fri_mmdd}.xlsx',
                  'status': st, 'mtime_str': mt})

    dq_dir = BASE + '/Yardi/delinquency'
    st, mt = _check_friday_pattern(dq_dir,
                f'delinquency_{fri_mmddyyyy}.xlsx',
                _re.compile(r'delinquency_\d{8}\.xlsx', _re.I))
    files.append({'fname': 'delinquency_MMDDYYYY.xlsx', 'directory': dq_dir,
                  'expected': f'delinquency_{fri_mmddyyyy}.xlsx',
                  'status': st, 'mtime_str': mt})

    # ── Saturday files ──
    ud_dir = BASE + '/Yardi/Unit Directory'
    st, mt = _check_mtime(os.path.join(ud_dir, 'UnitDirectory_CLEANED.xlsx'), last_saturday)
    files.append({'fname': 'UnitDirectory_CLEANED.xlsx', 'directory': ud_dir,
                  'expected': 'Sat ' + last_saturday.strftime('%d %b %Y'),
                  'status': st, 'mtime_str': mt})

    gpr_dir = BASE + '/Yardi/Gross Potential Rent'
    st, mt = _check_mtime(os.path.join(gpr_dir, 'Gross Potential Rent Report.xlsx'), last_saturday)
    files.append({'fname': 'Gross Potential Rent Report.xlsx', 'directory': gpr_dir,
                  'expected': 'Sat ' + last_saturday.strftime('%d %b %Y'),
                  'status': st, 'mtime_str': mt})

    # ── Monday files ──
    knock_dir = BASE + '/Reports/PowerBIReportsFile/RawReports'
    st, mt = _check_mtime(os.path.join(knock_dir, 'KnockEngagementReport.csv'), last_monday)
    files.append({'fname': 'KnockEngagementReport.csv', 'directory': knock_dir,
                  'expected': 'Mon ' + last_monday.strftime('%d %b %Y'),
                  'status': st, 'mtime_str': mt})

    knock_rpts_dir = BASE + '/Monday Reports/Knock Reports'
    st, mt = _check_mtime(os.path.join(knock_rpts_dir, 'response-time.csv'), last_monday)
    files.append({'fname': 'response-time.csv', 'directory': knock_rpts_dir,
                  'expected': 'Mon ' + last_monday.strftime('%d %b %Y'),
                  'status': st, 'mtime_str': mt})

    return {
        'mr_files':          files,
        'mr_total_files':    len(files),
        'mr_present_files':  sum(1 for f in files if f['status'] == 'updated'),
        'mr_missing_files':  sum(1 for f in files if f['status'] == 'missing'),
        'mr_outdated_files': sum(1 for f in files if f['status'] == 'old'),
        'mr_last_monday':    last_monday.strftime('%d %b %Y'),
    }


@login_required
def processes_monday_scan_api(request):
    """AJAX: re-scan Monday Reports files and return JSON."""
    data = _scan_monday_reports()
    return JsonResponse({
        'files':          data['mr_files'],
        'total_files':    data['mr_total_files'],
        'present_files':  data['mr_present_files'],
        'missing_files':  data['mr_missing_files'],
        'outdated_files': data['mr_outdated_files'],
        'last_monday':    data['mr_last_monday'],
    })


@login_required
def data_verification_occupancy_api(request):
    """API: compare occupancy from report files vs DB."""
    import traceback
    from dashboard.report_verifier import verify_occupancy, _list_report_files, _extract_as_of_date_occupancy, _get_report_dir

    try:
        results, db_snap_date = verify_occupancy()
        # Extract As of Date from first available report
        as_of_date = None
        try:
            rf = _list_report_files(report_dir=_get_report_dir())
            for key, rpts in rf.items():
                if 'All Units - Excel' in rpts:
                    as_of_date = _extract_as_of_date_occupancy(rpts['All Units - Excel'])
                    if as_of_date:
                        break
        except Exception:
            pass
        matched = sum(1 for r in results if r['match'] is True)
        mismatched = sum(1 for r in results if r['match'] is False)
        no_db = sum(1 for r in results if r['db_property'] is None)
        return JsonResponse({
            'status': 'ok',
            'report_name': 'All Units - Excel.xls',
            'as_of_date': as_of_date,
            'db_snapshot_date': db_snap_date,
            'rows': results,
            'summary': {
                'total': len(results),
                'matched': matched,
                'mismatched': mismatched,
                'no_db_match': no_db,
            },
        })
    except Exception as e:
        return JsonResponse({
            'status': 'error',
            'message': str(e),
            'trace': traceback.format_exc(),
        }, status=500)


@login_required
def data_verification_exposure_api(request):
    """API: compare exposure from report files vs DB."""
    import traceback
    from dashboard.report_verifier import verify_exposure, _list_report_files, _extract_as_of_date_availability, _get_report_dir

    try:
        results = verify_exposure()
        as_of_date = None
        try:
            rf = _list_report_files(report_dir=_get_report_dir())
            for key, rpts in rf.items():
                if 'Availability' in rpts:
                    as_of_date = _extract_as_of_date_availability(rpts['Availability'])
                    if as_of_date:
                        break
        except Exception:
            pass
        # Remove status_counts dict (not JSON-friendly as-is, convert to string)
        for r in results:
            sc = r.pop('file_status_counts', {})
            r['file_status_detail'] = ', '.join(f'{k}: {v}' for k, v in sc.items()) if sc else ''
        matched = sum(1 for r in results if r['match'] is True)
        mismatched = sum(1 for r in results if r['match'] is False)
        no_db = sum(1 for r in results if r['db_property'] is None)
        return JsonResponse({
            'status': 'ok',
            'report_name': 'Availability.xls',
            'as_of_date': as_of_date,
            'rows': results,
            'summary': {
                'total': len(results),
                'matched': matched,
                'mismatched': mismatched,
                'no_db_match': no_db,
            },
        })
    except Exception as e:
        return JsonResponse({
            'status': 'error',
            'message': str(e),
            'trace': traceback.format_exc(),
        }, status=500)


@login_required
def data_verification_renewal_api(request):
    """API: compare monthly renewal conversion from report files vs DB."""
    import traceback
    from dashboard.renewal_monthly import verify_renewal_monthly, _list_renewal_files, extract_renewal_as_of_date

    try:
        results = verify_renewal_monthly()
        as_of_date = None
        try:
            rf = _list_renewal_files()
            for key, fp in rf.items():
                as_of_date = extract_renewal_as_of_date(fp)
                if as_of_date:
                    break
        except Exception:
            pass

        matched = 0
        mismatched = 0
        no_db = 0
        for r in results:
            if r['db_property'] is None:
                no_db += 1
            elif r['current_file_rate'] is not None and r['current_db_rate'] is not None:
                diff = abs(r['current_file_rate'] - r['current_db_rate'])
                if diff < 5.0:
                    matched += 1
                else:
                    mismatched += 1
            else:
                no_db += 1

        return JsonResponse({
            'status': 'ok',
            'report_name': 'Lease Expiration Renewal Detail.xls',
            'as_of_date': as_of_date,
            'rows': results,
            'summary': {
                'total': len(results),
                'matched': matched,
                'mismatched': mismatched,
                'no_db_match': no_db,
            },
        })
    except Exception as e:
        return JsonResponse({
            'status': 'error',
            'message': str(e),
            'trace': traceback.format_exc(),
        }, status=500)


@login_required
def data_verification_turn_time_api(request):
    """API: compare monthly turn time from report files vs DB."""
    import traceback
    from dashboard.turn_time_monthly import verify_turn_time_monthly, _list_turnover_files, extract_turnover_file_date

    try:
        results = verify_turn_time_monthly()
        as_of_date = None
        try:
            rf = _list_turnover_files()
            for key, fp in rf.items():
                as_of_date = extract_turnover_file_date(fp)
                if as_of_date:
                    break
        except Exception:
            pass

        matched = 0
        mismatched = 0
        no_db = 0
        for r in results:
            if r['db_property'] is None:
                no_db += 1
            elif r['current_match'] is True:
                matched += 1
            elif r['current_match'] is False:
                mismatched += 1
            else:
                no_db += 1

        return JsonResponse({
            'status': 'ok',
            'report_name': 'Unit turnover.xls',
            'as_of_date': as_of_date,
            'rows': results,
            'summary': {
                'total': len(results),
                'matched': matched,
                'mismatched': mismatched,
                'no_db_match': no_db,
            },
        })
    except Exception as e:
        return JsonResponse({
            'status': 'error',
            'message': str(e),
            'trace': traceback.format_exc(),
        }, status=500)


@login_required
def data_verification_trade_out_api(request):
    """API: compare monthly trade out from CSV file vs DB."""
    import traceback
    from dashboard.trade_out_monthly import verify_trade_out_monthly, CSV_PATH

    try:
        results = verify_trade_out_monthly()
        as_of_date = None
        try:
            import os
            from datetime import datetime
            mtime = os.path.getmtime(CSV_PATH)
            as_of_date = datetime.fromtimestamp(mtime).strftime('%m/%d/%Y')
        except Exception:
            pass

        matched = 0
        mismatched = 0
        no_db = 0
        for r in results:
            if r['db_property'] is None:
                no_db += 1
            elif r['current_match'] is True:
                matched += 1
            elif r['current_match'] is False:
                mismatched += 1
            else:
                no_db += 1

        return JsonResponse({
            'status': 'ok',
            'report_name': 'LeaseTradeoutReport.csv',
            'as_of_date': as_of_date,
            'rows': results,
            'summary': {
                'total': len(results),
                'matched': matched,
                'mismatched': mismatched,
                'no_db_match': no_db,
            },
        })
    except Exception as e:
        return JsonResponse({
            'status': 'error',
            'message': str(e),
            'trace': traceback.format_exc(),
        }, status=500)


@login_required
def data_verification_occupancy_months_api(request):
    """API: get monthly occupancy (EOM + avg) for a single property."""
    import traceback
    from dashboard.report_verifier import verify_occupancy_months
    onesite_id = request.GET.get('onesite_id', '')
    try:
        months = verify_occupancy_months(onesite_id)
        return JsonResponse({'months': months})
    except Exception as e:
        return JsonResponse({'error': str(e), 'trace': traceback.format_exc()}, status=500)


@login_required
def data_verification_delinquency_api(request):
    """API: compare delinquency from report files vs DB drill-through."""
    import traceback
    from dashboard.delinquency_monthly import verify_delinquency

    try:
        results = verify_delinquency()
        as_of_date = results[0]['current_as_of'] if results else None

        matched = sum(1 for r in results if r['current_match'] is True)
        mismatched = sum(1 for r in results if r['current_match'] is False)
        no_db = sum(1 for r in results if r['db_property'] is None)

        return JsonResponse({
            'status': 'ok',
            'report_name': 'Delinquent and Prepaid - Excel.xls',
            'as_of_date': as_of_date,
            'rows': results,
            'summary': {
                'total': len(results),
                'matched': matched,
                'mismatched': mismatched,
                'no_db_match': no_db,
            },
        })
    except Exception as e:
        return JsonResponse({
            'status': 'error',
            'message': str(e),
            'trace': traceback.format_exc(),
        }, status=500)


@login_required
def data_verification_delinquency_months_api(request):
    """API: get month-end delinquency comparison for a single property."""
    import traceback
    from dashboard.delinquency_monthly import verify_delinquency_months

    try:
        onesite_id = request.GET.get('onesite_id', '')
        if not onesite_id:
            return JsonResponse({'status': 'error', 'message': 'onesite_id required'}, status=400)

        months = verify_delinquency_months(onesite_id)
        return JsonResponse({
            'status': 'ok',
            'months': months,
        })
    except Exception as e:
        return JsonResponse({
            'status': 'error',
            'message': str(e),
            'trace': traceback.format_exc(),
        }, status=500)



@login_required
def data_verification_renewal_tracking_api(request):
    """API: Renewal Tracking verification — LER report files vs Olympus AI website.

    Compares Lease Expiration Renewal Detail files (Z drive) against the
    unified fact_lease CASE logic that powers the Renewal Tracking page.
    Checks: Total Expirations, Renewed, Transfers per property per month.
    """
    import traceback
    try:
        from dashboard.renewal_tracking_verifier import verify_renewal_tracking
        result = verify_renewal_tracking()
        return JsonResponse({
            'status': 'ok',
            'report_name': result.get('report_name', 'LER Report File vs Olympus AI Website'),
            'as_of_date': result.get('ler_as_of'),
            'rows': result['rows'],
            'summary': result['summary'],
        })
    except Exception as e:
        return JsonResponse({
            'status': 'error',
            'message': str(e),
            'trace': traceback.format_exc(),
        }, status=500)


# ──────────────────────────────────────────────────────────────────────
# Critical Incident Reporting
# ──────────────────────────────────────────────────────────────────────

@login_required
def critical_incidents(request):
    """Critical Incident Reporting page with Pending/Completed toggle and file upload."""
    import re as _re
    from datetime import date as _date
    from django.db.models import Count, Q, Min, Avg
    from django.db.models.functions import Coalesce
    from .models import CriticalIncident

    context = {}

    # ── Auto-import: if Z: drive file is newer than last import, re-import ──
    upload_message = ''
    _incident_file = _find_incident_file()
    if _incident_file:
        import os
        from datetime import datetime as _dt
        _file_mtime = os.path.getmtime(_incident_file)
        # Track last imported file mtime in a stamp file to avoid re-importing
        _stamp_file = os.path.join(INCIDENT_REPORT_DIR, '.last_import_stamp')
        _last_stamp = 0
        try:
            if os.path.isfile(_stamp_file):
                with open(_stamp_file, 'r') as _sf:
                    _last_stamp = float(_sf.read().strip())
        except (ValueError, OSError):
            pass
        if _file_mtime > _last_stamp:
            # Write stamp FIRST to prevent other requests from also triggering import
            try:
                with open(_stamp_file, 'w') as _sf:
                    _sf.write(str(_file_mtime))
            except OSError:
                pass
            # Run import + AI assessment in a background thread so the page loads immediately
            import threading
            def _bg_import(_file, _stamp, _mtime):
                try:
                    import django
                    django.db.connections.close_all()
                    result = _import_incident_file(_file)
                    if result.startswith('success:'):
                        try:
                            _assess_incident_criticality()
                        except Exception:
                            pass
                except Exception:
                    # If import fails, remove stamp so it retries next time
                    try:
                        os.remove(_stamp)
                    except OSError:
                        pass
            t = threading.Thread(target=_bg_import, args=(_incident_file, _stamp_file, _file_mtime), daemon=True)
            t.start()
            upload_message = 'Import running in background...'

    # ── View toggle: all (default), pending, completed, new ──
    view_mode = request.GET.get('view', 'all')
    if view_mode not in ('all', 'pending', 'completed', 'new'):
        view_mode = 'all'

    # ── Determine "new" incidents (from the latest import batch) ──
    latest_batch = (
        CriticalIncident.objects.order_by('-imported_at')
        .values_list('import_batch', flat=True).first()
    )

    # ── Base queryset ──
    if view_mode == 'pending':
        qs = CriticalIncident.objects.filter(is_resolved=False)
    elif view_mode == 'completed':
        qs = CriticalIncident.objects.filter(is_resolved=True)
    elif view_mode == 'new':
        qs = CriticalIncident.objects.filter(import_batch=latest_batch) if latest_batch else CriticalIncident.objects.none()
    else:  # 'all'
        qs = CriticalIncident.objects.all()

    # ── Filters ──
    state_filter = request.GET.get('state', '')
    property_filter = request.GET.get('property', '')
    rm_filter = request.GET.get('rm', '')
    issue_filter = request.GET.get('issue_type', '')
    critical_only = request.GET.get('critical', '') == '1'
    ai_flagged = request.GET.get('ai_flagged', '') == '1'
    search_q = request.GET.get('q', '').strip()

    if state_filter:
        qs = qs.filter(state=state_filter)
    if property_filter:
        qs = qs.filter(property_name=property_filter)
    if rm_filter:
        qs = qs.filter(portfolio=rm_filter)
    if issue_filter:
        qs = qs.filter(critical_issue_type=issue_filter)
    if critical_only:
        qs = qs.filter(is_critical_final=True)
    if ai_flagged:
        qs = qs.filter(is_critical_ai=True, is_critical_override__isnull=True)
    if search_q:
        qs = qs.filter(
            Q(description__icontains=search_q) |
            Q(property_name__icontains=search_q) |
            Q(portfolio__icontains=search_q) |
            Q(incident_status__icontains=search_q)
        )

    # ── Summary cards ──
    total_count = qs.count()
    critical_count = qs.filter(is_critical_final=True).count()
    properties_affected = qs.values('property_name').distinct().count()

    if view_mode == 'completed':
        # Calculate avg resolution time for completed
        completed_with_dates = qs.filter(
            incident_datetime__isnull=False,
            date_resolved__isnull=False,
        )
        if completed_with_dates.exists():
            resolution_days = []
            for inc in completed_with_dates.values_list('incident_datetime', 'date_resolved'):
                delta = (inc[1] - inc[0].date()).days
                if 0 <= delta <= 3650:
                    resolution_days.append(delta)
            avg_days = sum(resolution_days) / len(resolution_days) if resolution_days else 0
        else:
            avg_days = 0
    else:
        # Calculate avg days open for pending/all/new
        today = _date.today()
        pending_incidents = list(qs.filter(incident_datetime__isnull=False).values_list('incident_datetime', flat=True))
        if pending_incidents:
            avg_days = sum((today - dt.date()).days for dt in pending_incidents) / len(pending_incidents)
        else:
            avg_days = 0

    # ── State summary table ──
    state_summary = (
        qs.values('state')
        .annotate(
            total=Count('id'),
            critical=Count('id', filter=Q(is_critical_final=True)),
        )
        .order_by('-total')
    )

    # ── Incident detail list (always most recent first) ──
    incidents = qs.order_by('-incident_datetime')

    # ── Filter options ──
    all_incidents = CriticalIncident.objects.all()
    states = sorted(set(all_incidents.exclude(state='').values_list('state', flat=True)))
    rms = sorted(set(all_incidents.exclude(portfolio='').values_list('portfolio', flat=True)))
    issue_types = sorted(set(all_incidents.exclude(critical_issue_type='').values_list('critical_issue_type', flat=True)))

    # Property dropdown: only active Olympus properties (exclude LivCor/Blackstone & test)
    # Match incident property names against dim_info_property
    from django.db import connections
    _active_props = set()
    try:
        with connections['analytics'].cursor() as cur:
            cur.execute("""
                SELECT DISTINCT ON (property_number) property_name
                FROM analytics.dim_info_property
                WHERE property_number IS NOT NULL
                  AND property_name IS NOT NULL
                  AND COALESCE(partner, '') NOT ILIKE '%%BLACKSTONE%%'
                  AND COALESCE(partner, '') NOT ILIKE '%%LIVCOR%%'
                  AND COALESCE(investor, '') NOT ILIKE '%%BLACKSTONE%%'
                  AND COALESCE(investor, '') NOT ILIKE '%%LIVCOR%%'
                  AND property_name NOT ILIKE '%%test%%'
                ORDER BY property_number, modified_date DESC NULLS LAST
            """)
            _active_props = {row[0].strip() for row in cur.fetchall() if row[0]}
    except Exception:
        pass
    # Intersect with incident property names that actually have data
    _incident_props = set(all_incidents.exclude(property_name='').values_list('property_name', flat=True))
    if _active_props:
        properties = sorted(_incident_props & _active_props)
    else:
        # Fallback: exclude test properties from incident data
        properties = sorted(p for p in _incident_props if 'test' not in p.lower())

    # ── Last import info (use Z: drive file mod time if available) ──
    last_import = None
    report_date_range = ''
    if _incident_file:
        _mtime = os.path.getmtime(_incident_file)
        last_import = timezone.make_aware(_dt.fromtimestamp(_mtime), timezone=__import__('zoneinfo').ZoneInfo('America/Chicago'))
        # Read cached date range (written during import), or read from Excel
        _cache_file = os.path.join(INCIDENT_REPORT_DIR, '.date_range_cache')
        try:
            if os.path.isfile(_cache_file) and os.path.getmtime(_cache_file) >= _mtime:
                with open(_cache_file, 'r') as _cf:
                    report_date_range = _cf.read().strip()
            else:
                import openpyxl as _opx
                _wb = _opx.load_workbook(_incident_file, read_only=True, data_only=True)
                _ws = _wb.worksheets[0]
                # Date range is in row 2 (merged cell with Portfolio/Property/Dates)
                _row2_val = _ws.cell(2, 1).value
                _wb.close()
                if _row2_val:
                    _row2_str = str(_row2_val)
                    # Extract "Dates: From: MM/DD/YYYY ... - To: MM/DD/YYYY ..."
                    import re as _re2
                    _dates_match = _re2.search(
                        r'From:\s*(\d{2}/\d{2}/\d{4})\s.*?To:\s*(\d{2}/\d{2}/\d{4})',
                        _row2_str,
                    )
                    if _dates_match:
                        report_date_range = f'{_dates_match.group(1)} - {_dates_match.group(2)}'
                    else:
                        _fallback = _re2.search(r'Dates:\s*(.+)', _row2_str)
                        report_date_range = (_fallback.group(1) if _fallback else _row2_str).strip()
                    with open(_cache_file, 'w') as _cf:
                        _cf.write(report_date_range)
        except Exception:
            pass
    if not last_import:
        last_import = CriticalIncident.objects.order_by('-imported_at').values_list('imported_at', flat=True).first()

    # ── Status breakdown for pending ──
    status_breakdown = []
    if view_mode == 'pending':
        status_breakdown = list(
            qs.exclude(incident_status='').values('incident_status')
            .annotate(count=Count('id'))
            .order_by('-count')
        )

    context.update({
        'view_mode': view_mode,
        'incidents': incidents,
        'total_count': total_count,
        'critical_count': critical_count,
        'properties_affected': properties_affected,
        'avg_days': round(avg_days, 1),
        'state_summary': state_summary,
        'states': states,
        'properties': properties,
        'rms': rms,
        'issue_types': issue_types,
        'state_filter': state_filter,
        'property_filter': property_filter,
        'rm_filter': rm_filter,
        'issue_filter': issue_filter,
        'critical_only': critical_only,
        'ai_flagged': ai_flagged,
        'search_q': search_q,
        'last_import': last_import,
        'report_date_range': report_date_range,
        'upload_message': upload_message,
        'status_breakdown': status_breakdown,
        'total_all': CriticalIncident.objects.count(),
        'pending_all': CriticalIncident.objects.filter(is_resolved=False).count(),
        'completed_all': CriticalIncident.objects.filter(is_resolved=True).count(),
        'new_count': CriticalIncident.objects.filter(is_new=True).count(),
        'latest_batch': latest_batch or '',
    })

    context = _apply_sso_context(context, request)
    return render(request, 'dashboard/critical_incidents.html', context)


INCIDENT_REPORT_DIR = r'Z:\Critical Incident Reporting'


def _import_incident_file(file_path):
    """Import incidents from an Excel file on disk. Returns status string."""
    import os
    from dashboard.management.commands.import_incidents import (
        COLUMN_MAP, parse_datetime_str, parse_date_str, clean_text, parse_state,
    )
    from .models import CriticalIncident
    from datetime import date as _date, timedelta
    import openpyxl

    if not os.path.isfile(file_path):
        return f'error:File not found: {file_path}'

    try:
        wb = openpyxl.load_workbook(file_path, read_only=True, data_only=True)
        ws = wb.worksheets[0]

        # Auto-detect header row: find row with "Portfolio" in column A
        header_row = 8  # default for Leonardo
        for r in range(1, 15):
            val = ws.cell(r, 1).value
            if val and str(val).strip().lower() == 'portfolio':
                header_row = r
                break

        data_start = header_row + 1
        batch_id = _date.today().isoformat()
        created = 0
        updated = 0
        skipped = 0

        # NEW = incident_datetime within 7 days before upload day (Tuesday)
        today = _date.today()
        cutoff = today - timedelta(days=7)

        for row in ws.iter_rows(min_row=data_start, max_col=25, values_only=True):
            if not row or not any(row):
                skipped += 1
                continue

            fields = {}
            for col_idx, field_name in COLUMN_MAP.items():
                val = row[col_idx - 1] if col_idx <= len(row) else None
                if field_name in ('incident_datetime', 'reported_datetime'):
                    fields[field_name] = parse_datetime_str(val)
                elif field_name == 'date_resolved':
                    fields[field_name] = parse_date_str(val)
                else:
                    fields[field_name] = clean_text(val)

            if not fields.get('property_name') or not fields.get('incident_datetime'):
                skipped += 1
                continue

            fields['is_resolved'] = fields['date_resolved'] is not None
            fields['state'] = parse_state(fields.get('property_address', ''))
            fields['combined_details'] = '; '.join(filter(None, [
                fields.get('description', ''),
                fields.get('other_services', ''),
                fields.get('resolution_details', ''),
            ]))
            fields['is_critical_final'] = fields.get('is_critical_user', '').strip().lower() == 'yes'  # updated after AI assessment
            fields['import_batch'] = batch_id

            # Duplicate check: match on property address + datetime + issue type
            # (description excluded — it can change between imports)
            lookup = {
                'property_address': fields['property_address'],
                'incident_datetime': fields['incident_datetime'],
                'critical_issue_type': fields.get('critical_issue_type', ''),
            }
            # Mark as NEW if incident occurred within the last 7 days
            inc_dt = fields.get('incident_datetime')
            fields['is_new'] = bool(inc_dt and inc_dt.date() >= cutoff)

            existing = CriticalIncident.objects.filter(**lookup).first()
            if existing:
                for k, v in fields.items():
                    if k not in ('property_address', 'incident_datetime', 'description'):
                        setattr(existing, k, v)
                existing.save()
                updated += 1
            else:
                CriticalIncident.objects.create(**fields)
                created += 1

        wb.close()
        return f'success:Import complete: {created} new, {updated} updated, {skipped} skipped'

    except Exception as e:
        return f'error:Import failed: {str(e)}'


def _assess_incident_criticality():
    """Use AI to assess criticality for incidents not yet evaluated."""
    from .models import CriticalIncident
    from django.conf import settings as _settings
    import json as _json

    api_key = getattr(_settings, 'ANTHROPIC_API_KEY', '')
    if not api_key:
        return

    # Get unassessed incidents (skip ones with manual overrides)
    unassessed = list(
        CriticalIncident.objects.filter(is_critical_ai__isnull=True, is_critical_override__isnull=True)
        .values_list('id', 'property_name', 'critical_issue_type', 'description',
                     'combined_details', 'incident_status')
    )
    if not unassessed:
        return

    import anthropic
    client = anthropic.Anthropic(api_key=api_key)

    SYSTEM = (
        'You are an apartment property management incident assessor. '
        'Determine if each incident is CRITICAL infrastructure.\n\n'
        'CRITICAL means:\n'
        '- Life/safety risk: fire system failure, gas leak, structural collapse, sinkholes, flooding affecting habitability\n'
        '- Major infrastructure failure: water main break, elevator outage, roof failure, gate malfunction causing injury\n'
        '- Loss of essential services: no hot water/heat for residents, building-wide plumbing failure\n'
        '- Active property damage: ongoing flooding, fire damage, sewage backup\n'
        '- Regulatory/code violation: fire suppression down, pool health hazard\n\n'
        'NOT CRITICAL:\n'
        '- Theft, vehicle break-ins, vandalism (property crime)\n'
        '- Noise complaints, resident disputes\n'
        '- Cosmetic damage, individual appliance issues\n'
        '- Identity fraud, lease violations\n'
        '- Minor pest issues, duck/animal nuisance\n\n'
        'Return ONLY a JSON array of objects: [{"id":123,"critical":true,"reason":"brief reason"},...]'
    )

    # Process in batches of 40
    BATCH = 40
    for i in range(0, len(unassessed), BATCH):
        batch = unassessed[i:i + BATCH]
        lines = []
        for row in batch:
            _id, prop, issue, desc, details, status = row
            text = (desc or details or '')[:300]
            lines.append(f'[{_id}] {prop} | {issue} | {text}')

        try:
            resp = client.messages.create(
                model='claude-haiku-4-5-20251001',
                max_tokens=4000,
                system=SYSTEM,
                messages=[{'role': 'user', 'content': '\n'.join(lines)}],
            )
            raw = resp.content[0].text.strip()
            if raw.startswith('```'):
                raw = raw.split('\n', 1)[1].rsplit('```', 1)[0].strip()
            results = _json.loads(raw)

            for item in results:
                try:
                    inc = CriticalIncident.objects.get(id=item['id'])
                    inc.is_critical_ai = bool(item.get('critical', False))
                    inc.ai_critical_reason = (item.get('reason', '') or '')[:200]
                    # Update final: override wins, then user OR AI
                    if inc.is_critical_override is not None:
                        inc.is_critical_final = inc.is_critical_override
                    else:
                        user_says = inc.is_critical_user.strip().lower() == 'yes'
                        inc.is_critical_final = user_says or inc.is_critical_ai
                    inc.save(update_fields=['is_critical_ai', 'ai_critical_reason', 'is_critical_final'])
                except CriticalIncident.DoesNotExist:
                    pass
        except Exception:
            continue  # Skip failed batches, try next


def _find_incident_file():
    """Find the most recent .xlsx file in the incident report folder."""
    import os
    if not os.path.isdir(INCIDENT_REPORT_DIR):
        return None
    xlsx_files = [
        os.path.join(INCIDENT_REPORT_DIR, f)
        for f in os.listdir(INCIDENT_REPORT_DIR)
        if f.endswith(('.xlsx', '.xls'))
    ]
    if not xlsx_files:
        return None
    return max(xlsx_files, key=os.path.getmtime)


@login_required
def critical_incidents_refresh(request):
    """AJAX endpoint: re-import the incident file from Z: drive."""
    from django.http import JsonResponse

    file_path = _find_incident_file()
    if not file_path:
        return JsonResponse({
            'status': 'error',
            'message': 'No incident report file found in Z:\\Critical Incident Reporting',
        })

    result = _import_incident_file(file_path)
    if result.startswith('success:'):
        return JsonResponse({'status': 'ok', 'message': result.replace('success:', '')})
    else:
        return JsonResponse({'status': 'error', 'message': result.replace('error:', '')})


@login_required
def critical_incident_email_report(request):
    """Generate email report for currently-viewed critical incidents.

    Accepts the same query params as the main critical_incidents view:
    view (all/pending/completed/new), state, property, rm, issue_type, critical, q.
    """
    from .models import CriticalIncident
    from django.db.models import Q
    from datetime import date

    # Base queryset — same filter logic as main view
    view_mode = request.GET.get('view', 'pending')
    qs = CriticalIncident.objects.all()
    if view_mode == 'pending':
        qs = qs.filter(is_resolved=False)
    elif view_mode == 'completed':
        qs = qs.filter(is_resolved=True)
    elif view_mode == 'new':
        qs = qs.filter(is_new=True)

    state_filter = request.GET.get('state', '')
    property_filter = request.GET.get('property', '')
    rm_filter = request.GET.get('rm', '')
    issue_filter = request.GET.get('issue_type', '')
    critical_only = request.GET.get('critical', '') == '1'
    search_q = request.GET.get('q', '').strip()

    if state_filter:
        qs = qs.filter(state=state_filter)
    if property_filter:
        qs = qs.filter(property_name=property_filter)
    if rm_filter:
        qs = qs.filter(portfolio=rm_filter)
    if issue_filter:
        qs = qs.filter(critical_issue_type=issue_filter)
    if critical_only:
        qs = qs.filter(is_critical_final=True)
    if search_q:
        qs = qs.filter(
            Q(description__icontains=search_q) |
            Q(property_name__icontains=search_q) |
            Q(portfolio__icontains=search_q) |
            Q(incident_status__icontains=search_q)
        )

    incidents = qs.order_by('property_name', '-incident_datetime')

    # Group by property
    properties = {}
    for inc in incidents:
        name = inc.property_name
        if name not in properties:
            properties[name] = {
                'name': name,
                'state': inc.state,
                'count': 0,
                'incidents': [],
            }
        properties[name]['count'] += 1

        # Description: use description field, fallback to issue type
        desc = (inc.description or '').strip()
        if not desc:
            desc = (inc.critical_issue_type + ' - No Property Description of Incident') if inc.critical_issue_type else 'No Property Description of Incident'

        # Next steps: use next_steps_raw, fallback messages
        next_steps = (inc.next_steps_raw or '').strip()
        if not next_steps or next_steps.upper() == 'NA':
            next_steps = ''

        # Resolution details
        resolution = (inc.resolution_details or '').strip()

        # Build "still needed" text
        if next_steps and resolution:
            still_needed = next_steps
        elif next_steps:
            still_needed = next_steps
        elif resolution:
            still_needed = resolution
        else:
            still_needed = 'No Next Steps / No Resolution Details'

        properties[name]['incidents'].append({
            'days': inc.days_since_incident or 0,
            'issue_type': inc.critical_issue_type or '',
            'status': inc.incident_status or '',
            'description': desc,
            'still_needed': still_needed,
            'date': inc.incident_datetime.strftime('%m/%d/%Y') if inc.incident_datetime else '',
            'regional_manager': inc.portfolio or '',
            'is_critical': inc.is_critical_final,
        })

    prop_list = sorted(properties.values(), key=lambda p: p['name'])
    total_incidents = sum(p['count'] for p in prop_list)

    # Build a human-readable label for the current view
    label_parts = []
    if view_mode == 'pending':
        label_parts.append('pending')
    elif view_mode == 'completed':
        label_parts.append('completed')
    elif view_mode == 'new':
        label_parts.append('new')
    else:
        label_parts.append('all')
    if critical_only:
        label_parts.append('critical')
    if state_filter:
        label_parts.append(state_filter)
    if property_filter:
        label_parts.append(property_filter)
    view_label = ' '.join(label_parts)
    report_date = date.today().strftime('%m/%d/%Y')

    # If ?format=draft, create Outlook draft via COM and display it
    if request.GET.get('format') == 'draft':
        subject_label = view_label.title() if view_label else 'Pending Critical'
        subject = f'{subject_label} Incidents Report - {report_date}'

        # ── AI-summarize descriptions & still-needed in one batch call ──
        summaries = {}
        try:
            import anthropic as _anthropic
            from django.conf import settings as _settings
            _api_key = getattr(_settings, 'ANTHROPIC_API_KEY', '')
            if _api_key and prop_list:
                # Build a numbered list of all incidents for the AI
                lines = []
                idx = 0
                for prop in prop_list:
                    for inc in prop['incidents']:
                        desc = (inc['description'] or '').strip()
                        still = (inc['still_needed'] or '').strip()
                        lines.append(
                            f'[{idx}] Property: {prop["name"]}\n'
                            f'  Description: {desc}\n'
                            f'  Still needed: {still}'
                        )
                        idx += 1

                prompt = (
                    'Summarize each incident below into exactly 2 parts:\n'
                    '- "description": 1-2 sentence summary of what happened\n'
                    '- "still_needed": 1 sentence summary of what is still needed\n\n'
                    'Return ONLY a JSON array in order, like:\n'
                    '[{"description":"...","still_needed":"..."},{"description":"...","still_needed":"..."}]\n\n'
                    'Keep it professional and concise. Do not add any text outside the JSON array.\n\n'
                    + '\n\n'.join(lines)
                )
                client = _anthropic.Anthropic(api_key=_api_key)
                resp = client.messages.create(
                    model='claude-sonnet-4-20250514',
                    max_tokens=4000,
                    messages=[{'role': 'user', 'content': prompt}],
                )
                import json as _json
                raw = resp.content[0].text.strip()
                # Extract JSON array even if wrapped in markdown code block
                if raw.startswith('```'):
                    raw = raw.split('\n', 1)[1].rsplit('```', 1)[0].strip()
                parsed = _json.loads(raw)
                idx = 0
                for prop in prop_list:
                    for inc in prop['incidents']:
                        if idx < len(parsed):
                            summaries[id(inc)] = parsed[idx]
                        idx += 1
        except Exception:
            pass  # Fall back to truncated text if AI fails

        # Build HTML body
        h = '<div style="font-family:Calibri,Arial,sans-serif;font-size:14px;color:#1D1B18;">'
        h += f'<p>Please see the attached critical infrastructure report for {view_label} incidents as of today.</p>'
        h += '<ul style="list-style-type:disc;padding-left:20px;">'
        for prop in prop_list:
            h += f'<li style="margin-top:16px;margin-bottom:0;"><strong style="font-style:italic;">{prop["name"]}</strong>'
            for inc in prop['incidents']:
                h += '<ul style="list-style-type:circle;margin:2px 0 0 20px;">'
                ai = summaries.get(id(inc))
                if ai:
                    desc = ai.get('description', inc['description'] or '')
                    still = ai.get('still_needed', inc['still_needed'] or '')
                else:
                    desc = inc['description'] or ''
                    if len(desc) > 300:
                        desc = desc[:300] + '...'
                    still = inc['still_needed'] or ''
                    if len(still) > 250:
                        still = still[:250] + '...'
                h += f'<li>{desc}</li>'
                h += f'<li>Still needed: {still}</li>'
                h += '</ul>'
            h += '</li>'
        h += '</ul>'

        # Summary table
        all_inc = []
        for prop in prop_list:
            for inc in prop['incidents']:
                all_inc.append({'prop': prop, 'inc': inc})
        all_inc.sort(key=lambda x: x['inc']['days'])

        h += '<table style="border-collapse:collapse;font-size:13px;margin-top:20px;">'
        h += '<tr style="background:#1D4477;color:#fff;">'
        h += '<th style="padding:6px 14px;text-align:left;white-space:nowrap;">Since Incident</th>'
        h += '<th style="padding:6px 14px;text-align:left;">Property</th>'
        h += '<th style="padding:6px 14px;text-align:left;">State</th>'
        h += '<th style="padding:6px 14px;text-align:left;">Critical Issue Type</th>'
        h += '<th style="padding:6px 14px;text-align:left;">Incident Status</th>'
        h += '<th style="padding:6px 14px;text-align:left;">Portfolio</th>'
        h += '</tr>'
        for i, row in enumerate(all_inc):
            bg = '#fff' if i % 2 == 0 else '#F5F5F5'
            h += f'<tr style="background:{bg};">'
            h += f'<td style="padding:4px 14px;text-align:right;font-weight:700;">{row["inc"]["days"]}</td>'
            h += f'<td style="padding:4px 14px;font-weight:600;">{row["prop"]["name"]}</td>'
            h += f'<td style="padding:4px 14px;">{row["prop"]["state"]}</td>'
            h += f'<td style="padding:4px 14px;">{row["inc"]["issue_type"]}</td>'
            h += f'<td style="padding:4px 14px;">{row["inc"]["status"]}</td>'
            h += f'<td style="padding:4px 14px;">{row["inc"]["regional_manager"]}</td>'
            h += '</tr>'
        h += '</table></div>'

        # Return .eml file — X-Unsent: 1 makes Outlook open it as a draft
        import uuid
        to_addr = 'Theresa.Morgan@olympusproperty.com'
        boundary = f'----=_Part_{uuid.uuid4().hex[:12]}'
        eml = f'To: {to_addr}\r\n'
        eml += f'Subject: {subject}\r\n'
        eml += 'X-Unsent: 1\r\n'
        eml += 'MIME-Version: 1.0\r\n'
        eml += f'Content-Type: multipart/alternative; boundary="{boundary}"\r\n\r\n'
        eml += f'--{boundary}\r\n'
        eml += 'Content-Type: text/html; charset=UTF-8\r\n'
        eml += 'Content-Transfer-Encoding: 7bit\r\n\r\n'
        eml += f'<html><body>{h}</body></html>\r\n'
        eml += f'--{boundary}--\r\n'
        response = HttpResponse(eml, content_type='message/rfc822')
        safe_date = report_date.replace('/', '-')
        response['Content-Disposition'] = f'attachment; filename="Critical_Incidents_{safe_date}.eml"'
        return response

    return JsonResponse({
        'properties': prop_list,
        'total_properties': len(prop_list),
        'total_incidents': total_incidents,
        'report_date': report_date,
        'view_label': view_label,
    })


@login_required
def toggle_incident_critical(request):
    """Toggle the critical override for an incident."""
    if request.method != 'POST':
        return JsonResponse({'ok': False, 'error': 'POST required'}, status=405)

    import json as _json
    from .models import CriticalIncident
    from django.utils import timezone as _tz

    try:
        data = _json.loads(request.body)
        inc_id = data.get('id')
        is_critical = data.get('critical')
    except (ValueError, KeyError):
        return JsonResponse({'ok': False, 'error': 'Invalid JSON'}, status=400)

    try:
        inc = CriticalIncident.objects.get(id=inc_id)
    except CriticalIncident.DoesNotExist:
        return JsonResponse({'ok': False, 'error': 'Not found'}, status=404)

    inc.is_critical_override = bool(is_critical)
    inc.is_critical_final = bool(is_critical)
    inc.override_by = request.user.get_full_name() or request.user.username
    inc.override_at = _tz.now()
    inc.save(update_fields=['is_critical_override', 'is_critical_final', 'override_by', 'override_at'])

    return JsonResponse({'ok': True, 'is_critical': inc.is_critical_final})


# ─────────────────────────────────────────────────────────────
# Access Management UI  (spdeveloper only)
# ─────────────────────────────────────────────────────────────

def _require_developer(request):
    """Return HttpResponseForbidden if user is not spdeveloper, else None."""
    group_slugs = getattr(request, 'user_group_slugs', None)
    if group_slugs is None:
        group_slugs = _get_user_group_slugs(request)
    if 'spdeveloper' not in group_slugs:
        from django.http import HttpResponseForbidden
        return render(request, 'dashboard/403.html', status=403)
    return None


@login_required
def access_management(request):
    """Access management UI — read/write for spdeveloper group only."""
    denied = _require_developer(request)
    if denied:
        return denied

    from .models import GroupAccessPolicy, UserAccessOverride, AccessChangeLog

    # ── Page list — read from spdeveloper rows (always has every page) ──────────
    # spdeveloper is FULL_ACCESS_GROUPS so its rows are never toggled via UI,
    # making them the canonical ordered source for the full page list.
    ALL_PAGES = list(
        GroupAccessPolicy.objects
        .filter(group_name='spdeveloper')
        .order_by('id')
        .values_list('page_slug', 'page_label', 'page_url_prefix')
    )
    # spdeveloper is excluded from display: it always has full access (not configurable).
    DISPLAY_GROUPS = ['spcorporate', 'spregionalmanager', 'spbusinessmanager']
    from .page_registry import FULL_ACCESS_GROUPS as _FULL_ACCESS_GROUPS

    actor_email = (
        getattr(request.sso_profile, 'get', lambda k, d=None: d)('email')
        if hasattr(request, 'sso_profile') and isinstance(request.sso_profile, dict)
        else getattr(request.user, 'email', '')
    ) or ''

    # ── Handle POST (policy toggle or override CRUD) ──
    if request.method == 'POST':
        action = request.POST.get('action', '')

        if action == 'toggle_policy':
            group_name = request.POST.get('group_name', '').strip()
            page_slug = request.POST.get('page_slug', '').strip()
            new_val = request.POST.get('is_allowed', 'true').lower() == 'true'
            # spdeveloper is always-full-access — never allow toggling via UI or API
            if (group_name in DISPLAY_GROUPS
                    and group_name not in _FULL_ACCESS_GROUPS
                    and page_slug in {s for s, _, _ in ALL_PAGES}):
                page_label = next((lbl for s, lbl, _ in ALL_PAGES if s == page_slug), page_slug)
                obj, _ = GroupAccessPolicy.objects.get_or_create(
                    group_name=group_name, page_slug=page_slug,
                    defaults={'page_label': page_label, 'page_url_prefix': ''},
                )
                old_val = obj.is_allowed
                obj.is_allowed = new_val
                obj.save()
                AccessChangeLog.objects.create(
                    changed_by=actor_email, action='toggle_policy',
                    target_type='group', target=group_name,
                    page_slug=page_slug, page_label=page_label,
                    details={'old': old_val, 'new': new_val},
                )
                # Invalidate middleware policy cache so change takes effect immediately
                from .middleware import invalidate_policy_cache
                invalidate_policy_cache()
            return JsonResponse({'ok': True})

        elif action == 'add_override':
            email = request.POST.get('email', '').strip().lower()
            page_slug = request.POST.get('page_slug', '').strip()
            override_type = request.POST.get('override_type', '').strip()
            notes = request.POST.get('notes', '').strip()
            page_label = next((lbl for s, lbl, _ in ALL_PAGES if s == page_slug), page_slug)
            if email and page_slug and override_type in ('grant', 'deny'):
                obj, created = UserAccessOverride.objects.update_or_create(
                    email=email, page_slug=page_slug,
                    defaults={
                        'override_type': override_type,
                        'page_label': page_label,
                        'added_by': actor_email,
                        'notes': notes,
                    },
                )
                AccessChangeLog.objects.create(
                    changed_by=actor_email,
                    action='add_override' if created else 'update_override',
                    target_type='email', target=email,
                    page_slug=page_slug, page_label=page_label,
                    details={'override_type': override_type, 'notes': notes},
                )
                return JsonResponse({'ok': True})
            return JsonResponse({'ok': False, 'error': 'Invalid input'}, status=400)

        elif action == 'remove_override':
            override_id = request.POST.get('override_id', '')
            try:
                obj = UserAccessOverride.objects.get(pk=int(override_id))
                AccessChangeLog.objects.create(
                    changed_by=actor_email, action='remove_override',
                    target_type='email', target=obj.email,
                    page_slug=obj.page_slug, page_label=obj.page_label,
                    details={'override_type': obj.override_type},
                )
                obj.delete()
                return JsonResponse({'ok': True})
            except (UserAccessOverride.DoesNotExist, ValueError):
                return JsonResponse({'ok': False, 'error': 'Not found'}, status=404)

    # ── GET: build context ──
    # Policy matrix for DISPLAY_GROUPS only (spdeveloper excluded — always full)
    policies_qs = GroupAccessPolicy.objects.filter(group_name__in=DISPLAY_GROUPS)
    policy_matrix = {}
    for g in DISPLAY_GROUPS:
        policy_matrix[g] = {s: False for s, _, _ in ALL_PAGES}
    for p in policies_qs:
        if p.group_name in policy_matrix and p.page_slug in policy_matrix[p.group_name]:
            policy_matrix[p.group_name][p.page_slug] = p.is_allowed

    overrides = list(UserAccessOverride.objects.order_by('email', 'page_slug').values(
        'id', 'email', 'page_slug', 'page_label', 'override_type', 'added_by', 'added_at', 'notes'
    ))
    audit_log = list(AccessChangeLog.objects.order_by('-timestamp')[:200].values(
        'timestamp', 'changed_by', 'action', 'target_type', 'target',
        'page_slug', 'page_label', 'details'
    ))

    return render(request, 'dashboard/access_management.html', {
        'all_pages': ALL_PAGES,
        'all_groups': DISPLAY_GROUPS,
        'policy_matrix_json': json.dumps(policy_matrix),
        'overrides_json': json.dumps(overrides, default=str),
        'audit_log_json': json.dumps(audit_log, default=str),
        'all_pages_json': json.dumps([{'slug': s, 'label': l} for s, l, _ in ALL_PAGES]),
    })


# ═══════════════════════════════════════════════════════════════════════════
# PORTFOLIO OVERVIEW VERIFICATION
# ═══════════════════════════════════════════════════════════════════════════

@login_required
def overview_verification_page(request):
    """Portfolio Overview Verification – compare overview KPIs against source files."""
    return render(request, 'dashboard/overview_verification.html')


@login_required
def overview_verification_api(request):
    """API: compute all 6 Operational KPI cards from both DB and source files."""
    import traceback
    from concurrent.futures import ThreadPoolExecutor
    from dashboard.report_verifier import (
        verify_occupancy, verify_exposure, get_trade_out_from_db,
        _list_report_files, _get_report_dir,
        _extract_as_of_date_occupancy,
    )

    results = {}

    try:
        # ── 1. DB values (same logic as overview_page view) ──
        from .models import OlympusLeaseTrendAnalysis, OlympusLeaseKpisTrendMonthly

        snap_qs = OlympusLeaseTrendAnalysis.objects.exclude(investor__iexact='Livcor')
        kpi_qs = OlympusLeaseKpisTrendMonthly.objects.exclude(investor__iexact='Livcor')

        latest_snap_date = snap_qs.aggregate(latest=Max('snapshotdate'))['latest']
        latest_kpi_date = (
            kpi_qs.filter(total_rental_income__isnull=False)
            .aggregate(latest=Max('enddateofmonth'))['latest']
        )

        current_snap = snap_qs.filter(snapshotdate=latest_snap_date) if latest_snap_date else snap_qs.none()
        current_kpi = kpi_qs.filter(enddateofmonth=latest_kpi_date) if latest_kpi_date else kpi_qs.none()

        # Occupancy from DB
        occ_agg = current_snap.filter(percentage_occupacy__gt=0).aggregate(
            avg_occ=Avg('percentage_occupacy'),
            total_occ=Sum('occupied_units'),
            total_units=Sum('total_units'),
        )
        db_avg_occ = round(occ_agg.get('avg_occ') or 0, 1)
        db_total_occ = int(occ_agg.get('total_occ') or 0)
        db_total_units_occ = int(occ_agg.get('total_units') or 0)
        db_occ_props = current_snap.filter(percentage_occupacy__gt=0).values('property_number').distinct().count()

        # Exposure from DB
        health_agg = current_kpi.aggregate(
            avg_exposure=Avg('exposure'),
            total_service_req=Sum('service_request'),
            avg_turn_time=Avg('average_turn_time'),
        )
        db_avg_exposure = round((health_agg.get('avg_exposure') or 0) * 100, 2)
        db_total_service = int(health_agg.get('total_service_req') or 0)
        db_avg_turn = round(health_agg.get('avg_turn_time') or 0, 1)

        # Renewal Conversion from DB
        rc_agg = current_kpi.aggregate(
            avg_rc=Avg('renewel_conversion'),
            total_expirations=Sum('expirations'),
            total_renewed=Sum('renewed'),
        )
        db_avg_rc = round((rc_agg.get('avg_rc') or 0) * 100, 1)
        db_rc_expirations = int(rc_agg.get('total_expirations') or 0)
        db_rc_renewed = int(rc_agg.get('total_renewed') or 0)

        # Exposure unit count from drill-through
        db_exposure_units = 0
        try:
            with connection.cursor() as cur:
                _cutoff = (date.today() + timedelta(days=56)).strftime('%Y-%m-%d')
                cur.execute(
                    "SELECT COUNT(*) FILTER (WHERE type IN (%s,%s) AND move_out_date::date <= %s)"
                    " + COUNT(*) FILTER (WHERE type = %s AND move_out_date::date <= %s)"
                    " FROM web_ai.total_unit_occupancy_drill_through"
                    " WHERE LOWER(COALESCE(investor,'')) NOT LIKE '%%livcor%%'",
                    ['Vacant Not Leased Not Ready', 'Vacant Not Leased Ready', _cutoff,
                     'NTV Not Leased', _cutoff],
                )
                row = cur.fetchone()
                if row and row[0]:
                    db_exposure_units = int(row[0])
        except Exception:
            pass

        # Trade Out from DB
        db_avg_trade_out = None
        db_trade_out_count = 0
        db_trade_out_positive = 0
        try:
            with connection.cursor() as cur:
                cur.execute(
                    'SELECT AVG(("Trade Out $")::numeric), COUNT(*),'
                    ' SUM(CASE WHEN ("Trade Out $")::numeric > 0 THEN 1 ELSE 0 END)'
                    ' FROM web_ai.trade_out_drill_through'
                    " WHERE LOWER(COALESCE(investor,'')) NOT LIKE '%%livcor%%'"
                )
                row = cur.fetchone()
                if row and row[0] is not None:
                    db_avg_trade_out = round(float(row[0]), 2)
                    db_trade_out_count = int(row[1] or 0)
                    db_trade_out_positive = int(row[2] or 0)
        except Exception:
            pass

        # Service request avg days from drill-through
        db_service_avg_days = None
        try:
            with connection.cursor() as cur:
                cur.execute(
                    "SELECT ROUND(AVG(days_open::numeric), 1) FROM web_ai.service_request_drill_through"
                    " WHERE LOWER(COALESCE(investor,'')) NOT LIKE '%%livcor%%'"
                    " AND days_open IS NOT NULL AND status NOT IN ('Complete', 'Canceled')"
                )
                row = cur.fetchone()
                if row and row[0] is not None:
                    db_service_avg_days = float(row[0])
        except Exception:
            pass

        # Turn time unit count from drill-through
        db_turn_units = None
        try:
            with connection.cursor() as cur:
                cur.execute(
                    "SELECT COUNT(DISTINCT unit) FROM web_ai.avg_turn_time_drill_through"
                    " WHERE turn_time_measure_second IS NOT NULL"
                    " AND LOWER(COALESCE(investor,'')) NOT LIKE '%%livcor%%'"
                )
                row = cur.fetchone()
                if row and row[0] is not None:
                    db_turn_units = int(row[0])
        except Exception:
            pass

        results['db'] = {
            'snapshot_date': str(latest_snap_date) if latest_snap_date else None,
            'kpi_date': str(latest_kpi_date) if latest_kpi_date else None,
            'occupancy': {
                'avg_pct': db_avg_occ,
                'occupied': db_total_occ,
                'total_units': db_total_units_occ,
                'vacant': db_total_units_occ - db_total_occ,
                'property_count': db_occ_props,
                'formula': 'AVG(percentage_occupacy) WHERE percentage_occupacy > 0, latest snapshot, excl Livcor',
                'source': 'OlympusLeaseTrendAnalysis',
            },
            'exposure': {
                'avg_pct': db_avg_exposure,
                'exposed_units': db_exposure_units,
                'formula': 'AVG(exposure) * 100, latest KPI month, excl Livcor',
                'source': 'OlympusLeaseKpisTrendMonthly + total_unit_occupancy_drill_through',
            },
            'renewal_conversion': {
                'avg_pct': db_avg_rc,
                'renewed': db_rc_renewed,
                'expirations': db_rc_expirations,
                'formula': 'AVG(renewel_conversion) * 100, latest KPI month, excl Livcor',
                'source': 'OlympusLeaseKpisTrendMonthly',
            },
            'trade_out': {
                'avg_dollar': db_avg_trade_out,
                'count': db_trade_out_count,
                'positive': db_trade_out_positive,
                'formula': 'AVG("Trade Out $") from trade_out_drill_through, excl Livcor',
                'source': 'web_ai.trade_out_drill_through',
            },
            'service_requests': {
                'total': db_total_service,
                'avg_days_open': db_service_avg_days,
                'formula': 'SUM(service_request), latest KPI month, excl Livcor',
                'source': 'OlympusLeaseKpisTrendMonthly + service_request_drill_through',
            },
            'avg_turn_time': {
                'avg_days': db_avg_turn,
                'units_in_progress': db_turn_units,
                'formula': 'AVG(average_turn_time), latest KPI month, excl Livcor',
                'source': 'OlympusLeaseKpisTrendMonthly + avg_turn_time_drill_through',
            },
        }

        # ── 2. Source-file values ──
        file_results = {'as_of_date': None}

        # Occupancy from All Units files
        try:
            occ_rows, occ_snap = verify_occupancy()
            file_total_occ = sum(r['file_occupied'] or 0 for r in occ_rows if r['file_occupied'] is not None)
            file_total_vacant = sum(r['file_vacant'] or 0 for r in occ_rows if r['file_vacant'] is not None)
            file_total_units = sum(r['file_total'] or 0 for r in occ_rows if r['file_total'] is not None)
            file_avg_occ = round(
                sum(r['file_percent'] for r in occ_rows if r['file_percent'] is not None)
                / max(sum(1 for r in occ_rows if r['file_percent'] is not None), 1),
                1
            )
            file_occ_props = sum(1 for r in occ_rows if r['file_percent'] is not None)
            # Get as-of date
            try:
                rf = _list_report_files(report_dir=_get_report_dir())
                for key, rpts in rf.items():
                    if 'All Units - Excel' in rpts:
                        aod = _extract_as_of_date_occupancy(rpts['All Units - Excel'])
                        if aod:
                            file_results['as_of_date'] = aod
                            break
            except Exception:
                pass

            file_results['occupancy'] = {
                'avg_pct': file_avg_occ,
                'occupied': file_total_occ,
                'total_units': file_total_units,
                'vacant': file_total_vacant,
                'property_count': file_occ_props,
                'report': 'All Units - Excel.xls (Sheet3)',
                'formula': 'AVG of per-property occupancy % from Unit Count row',
            }

            # Occupancy match detail
            occ_matched = sum(1 for r in occ_rows if r['match'] is True)
            occ_mismatched = sum(1 for r in occ_rows if r['match'] is False)
            file_results['occupancy']['matched'] = occ_matched
            file_results['occupancy']['mismatched'] = occ_mismatched
            file_results['occupancy']['property_rows'] = occ_rows
        except Exception as e:
            file_results['occupancy'] = {'error': str(e)}

        # Exposure from Availability files
        try:
            exp_rows = verify_exposure()
            file_total_exposed = sum(r['file_exposed'] or 0 for r in exp_rows if r['file_exposed'] is not None)
            file_total_units_exp = sum(r['file_total_units'] or 0 for r in exp_rows if r['file_total_units'] is not None)
            file_avg_exp = round(file_total_exposed / max(file_total_units_exp, 1) * 100, 2)
            file_exp_props = sum(1 for r in exp_rows if r['file_exposed'] is not None)

            file_results['exposure'] = {
                'avg_pct': file_avg_exp,
                'exposed_units': file_total_exposed,
                'total_units': file_total_units_exp,
                'property_count': file_exp_props,
                'report': 'Availability.xls (Summary table)',
                'formula': 'SUM(Vacant Not Leased + NTV Not Leased) / SUM(Total Units) * 100',
            }
            exp_matched = sum(1 for r in exp_rows if r['match'] is True)
            exp_mismatched = sum(1 for r in exp_rows if r['match'] is False)
            file_results['exposure']['matched'] = exp_matched
            file_results['exposure']['mismatched'] = exp_mismatched
            file_results['exposure']['property_rows'] = exp_rows
        except Exception as e:
            file_results['exposure'] = {'error': str(e)}

        # Renewal Conversion from Lease Expiration Renewal Detail files
        try:
            from dashboard.renewal_monthly import verify_renewal_monthly
            ren_rows = verify_renewal_monthly()
            file_total_renewed = 0
            file_total_expirations = 0
            file_rc_rates = []
            for r in ren_rows:
                if r.get('current_file_rate') is not None:
                    file_rc_rates.append(r['current_file_rate'])
                if r.get('current_file_renewed') is not None:
                    file_total_renewed += r['current_file_renewed']
                if r.get('current_file_expirations') is not None:
                    file_total_expirations += r['current_file_expirations']
            file_avg_rc = round(sum(file_rc_rates) / max(len(file_rc_rates), 1), 1) if file_rc_rates else None
            file_results['renewal_conversion'] = {
                'avg_pct': file_avg_rc,
                'renewed': file_total_renewed,
                'expirations': file_total_expirations,
                'property_count': len(file_rc_rates),
                'report': 'Lease Expiration Renewal Detail.xls',
                'formula': 'AVG of per-property renewal conversion rate',
            }
            rc_matched = sum(1 for r in ren_rows if r.get('current_file_rate') is not None and r.get('current_db_rate') is not None and abs(r['current_file_rate'] - r['current_db_rate']) < 5.0)
            rc_mismatched = sum(1 for r in ren_rows if r.get('current_file_rate') is not None and r.get('current_db_rate') is not None and abs(r['current_file_rate'] - r['current_db_rate']) >= 5.0)
            file_results['renewal_conversion']['matched'] = rc_matched
            file_results['renewal_conversion']['mismatched'] = rc_mismatched
            file_results['renewal_conversion']['property_rows'] = ren_rows
        except Exception as e:
            file_results['renewal_conversion'] = {'error': str(e)}

        # Avg Turn Time from Unit turnover files
        try:
            from dashboard.turn_time_monthly import verify_turn_time_monthly
            tt_rows = verify_turn_time_monthly()
            file_tt_vals = []
            for r in tt_rows:
                if r.get('current_file_days') is not None:
                    file_tt_vals.append(r['current_file_days'])
            file_avg_tt = round(sum(file_tt_vals) / max(len(file_tt_vals), 1), 1) if file_tt_vals else None
            file_results['avg_turn_time'] = {
                'avg_days': file_avg_tt,
                'property_count': len(file_tt_vals),
                'report': 'Unit turnover.xls',
                'formula': 'AVG of per-property average turn time (days)',
            }
            tt_matched = sum(1 for r in tt_rows if r.get('current_match') is True)
            tt_mismatched = sum(1 for r in tt_rows if r.get('current_match') is False)
            file_results['avg_turn_time']['matched'] = tt_matched
            file_results['avg_turn_time']['mismatched'] = tt_mismatched
            file_results['avg_turn_time']['property_rows'] = tt_rows
        except Exception as e:
            file_results['avg_turn_time'] = {'error': str(e)}

        # Service Requests from BI_Service_Request_List
        try:
            import sys
            sr_csv = (
                r'Z:\BI_Reports\BI_Service_Request_List\final_combined_report.csv'
                if sys.platform == 'win32'
                else '/media/azure-report-storage/BI_Reports/BI_Service_Request_List/final_combined_report.csv'
            )
            sr_open = 0
            sr_total = 0
            sr_days = []
            sr_by_prop = {}
            with open(sr_csv, 'r', encoding='utf-8-sig') as f:
                reader = csv.DictReader(f)
                for row in reader:
                    sr_total += 1
                    status = row.get('Status', '').strip()
                    prop = row.get('Name', '').strip()
                    if status not in ('Complete', 'Canceled'):
                        sr_open += 1
                        if prop not in sr_by_prop:
                            sr_by_prop[prop] = 0
                        sr_by_prop[prop] += 1
                        d = row.get('Days open', '').strip()
                        if d:
                            try:
                                sr_days.append(float(d))
                            except (ValueError, TypeError):
                                pass
            sr_avg_days = round(sum(sr_days) / max(len(sr_days), 1), 1) if sr_days else None
            file_mtime = None
            try:
                file_mtime = datetime.fromtimestamp(os.path.getmtime(sr_csv)).strftime('%m/%d/%Y %I:%M%p')
            except Exception:
                pass
            file_results['service_requests'] = {
                'total': sr_open,
                'avg_days_open': sr_avg_days,
                'total_all_statuses': sr_total,
                'property_count': len(sr_by_prop),
                'report': 'final_combined_report.csv',
                'file_date': file_mtime,
                'formula': 'COUNT where Status NOT IN (Complete, Canceled)',
            }
        except Exception as e:
            file_results['service_requests'] = {'error': str(e)}

        # Trade Out from DB (same source, different aggregation check)
        try:
            to_rows = get_trade_out_from_db()
            file_results['trade_out'] = {
                'avg_dollar': round(sum(r['avg_trade_out_dollar'] for r in to_rows if r['avg_trade_out_dollar']) / max(len([r for r in to_rows if r['avg_trade_out_dollar']]), 1), 2) if to_rows else None,
                'count': sum(r['count'] for r in to_rows),
                'positive': sum(1 for r in to_rows if r['avg_trade_out_dollar'] and r['avg_trade_out_dollar'] > 0),
                'property_count': len(to_rows),
                'report': 'trade_out_drill_through (DB view, last 90 days)',
                'formula': 'AVG of per-property avg Trade Out $',
            }
        except Exception as e:
            file_results['trade_out'] = {'error': str(e)}

        results['file'] = file_results

        return JsonResponse({'status': 'ok', 'data': results})

    except Exception as e:
        return JsonResponse({
            'status': 'error',
            'message': str(e),
            'trace': traceback.format_exc(),
        }, status=500)
