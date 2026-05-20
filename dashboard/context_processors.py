from django.conf import settings
from django.urls import reverse


LABEL_OVERRIDES = {
	'dashboard': 'Dashboard',
	'analytics': 'Property Analytics',
	'analytics/query': 'Query Builder',
	'financial-reporting': 'Financial Reporting',
	'demographics': 'Demographics',
	'card-transactions': 'Corporate Card Spend',
	'drillthrough': 'Drillthrough',
	'drillthrough/units': 'Unit Drillthrough',
	'drillthrough/occupancy': 'Occupancy Drillthrough',
	'drillthrough/exposure': 'Exposure Drillthrough',
	'drillthrough/delinquency': 'Delinquency Drillthrough',
	'drillthrough/service-request': 'Service Request Drillthrough',
	'drillthrough/avg-turn-time': 'Average Turn Time',
	'drillthrough/trade-out': 'Trade-Out Drillthrough',
	'drillthrough/move-out-reasons': 'Move-Out Reasons',
	'units': 'Units',
	'occupancy': 'Occupancy Drillthrough',
	'exposure': 'Exposure Drillthrough',
	'delinquency': 'Delinquency Drillthrough',
	'service-request': 'Service Request Drillthrough',
	'avg-turn-time': 'Average Turn Time',
	'trade-out': 'Trade-Out Drillthrough',
	'move-out-reasons': 'Move-Out Reasons',
	'drill-data': 'Drill Data',
	'export': 'Export',
	'detail': 'Detail',
}


def _segment_label(segment: str, is_last: bool) -> str:
	parts = segment.lower().split('/')
	for length in range(len(parts), 0, -1):
		candidate = '/'.join(parts[-length:])
		if candidate in LABEL_OVERRIDES:
			return LABEL_OVERRIDES[candidate]

	cleaned = parts[-1].replace('-', ' ').replace('_', ' ').strip()
	if not cleaned:
		return 'Detail' if is_last else 'Section'

	if is_last and (any(ch.isdigit() for ch in cleaned) or len(cleaned) > 24):
		return 'Detail'

	return cleaned.title()


def breadcrumbs(request):
	path = request.path.split('?', 1)[0]

	segments = [seg for seg in path.strip('/').split('/') if seg]
	if 'detail' in segments:
		detail_index = segments.index('detail')
		segments = segments[:detail_index + 1]

	crumbs = []
	try:
		dashboard_url = reverse('dashboard')
	except Exception:
		dashboard_url = '/'

	crumbs.append({'label': 'Dashboard', 'url': dashboard_url})

	accumulated = []
	for idx, segment in enumerate(segments):
		if segment.lower() == 'dashboard':
			continue

		accumulated.append(segment)
		if segment.lower() == 'drillthrough' and idx != len(segments) - 1:
			continue

		joined = '/'.join(accumulated)
		target = '/' + joined + '/'
		label = _segment_label(joined, idx == len(segments) - 1)
		crumbs.append({'label': label, 'url': target})

	return {'breadcrumbs': crumbs}


def nav_permissions(request):
	"""
	Exposes nav access flags to every template.

	nav_full_access  — True for spdeveloper / superuser (show all nav items).
	nav_allowed_prefixes — set of URL prefixes the user can reach, combining
	  group-policy allowed prefixes WITH user-level Access Management overrides
	  (grants add; denies remove). Without this merge, granting a user
	  individual access to a page lets them load the URL but hides the menu
	  link, which surprised Theresa on 2026-05-19.

	Usage in templates:
	  {% if nav_full_access or '/insights/revenue/' in nav_allowed_prefixes %}
	"""
	if not getattr(request, 'user', None) or not request.user.is_authenticated:
		return {'nav_full_access': False, 'nav_allowed_prefixes': frozenset()}

	group_slugs = getattr(request, 'user_group_slugs', set())

	if 'spdeveloper' in group_slugs or request.user.is_superuser:
		return {'nav_full_access': True, 'nav_allowed_prefixes': frozenset()}

	try:
		from dashboard.middleware import _get_allowed_prefixes_cached
		allowed = set(_get_allowed_prefixes_cached(group_slugs, request))
	except Exception:
		allowed = set()

	# Layer user-level overrides on top of group policy so the menu reflects
	# what the user can actually visit.
	try:
		from dashboard.models import UserAccessOverride, GroupAccessPolicy
		email = (getattr(request.user, 'email', '') or '').strip()
		if email:
			rows = list(
				UserAccessOverride.objects.filter(email__iexact=email)
				.values_list('page_slug', 'override_type')
			)
			if rows:
				slugs = [s for s, _ in rows]
				prefix_map = dict(
					GroupAccessPolicy.objects.filter(
						group_name='spdeveloper', page_slug__in=slugs
					).values_list('page_slug', 'page_url_prefix')
				)
				for slug, kind in rows:
					prefix = prefix_map.get(slug)
					if not prefix:
						continue
					if kind == 'grant':
						allowed.add(prefix)
					elif kind == 'deny':
						allowed.discard(prefix)
	except Exception:
		pass

	return {'nav_full_access': False, 'nav_allowed_prefixes': frozenset(allowed)}


def auth_settings(request):
	azure_enabled = getattr(settings, 'ENABLE_AZURE_SSO', False)
	return {
		'ENABLE_AZURE_SSO': azure_enabled,
		'AZURE_LOGIN_URL_NAME': 'django_auth_adfs:login' if azure_enabled else 'login',
		'AZURE_LOGOUT_URL_NAME': 'django_auth_adfs:logout' if azure_enabled else 'logout',
	}


def sso_profile_context(request):
	"""
	Make SSO group names and profile available on every page.
	Uses the same sources as _resolve_sso_context:
	  - sso_claims: from request.sso_claims (set by ADFS middleware) or session['sso_claims']
	  - group display names: from session['sso_group_names'] (cached after first dashboard load)
	"""
	if not getattr(request, 'user', None) or not request.user.is_authenticated:
		return {}

	session = getattr(request, 'session', None)

	# Read claims — prefer request attribute (set by ADFS middleware on every request)
	sso_claims = (
		getattr(request, 'sso_claims', None)
		or (session.get('sso_claims') if session else None)
		or {}
	)

	group_uuids = sso_claims.get('groups', [])
	if isinstance(group_uuids, str):
		group_uuids = [group_uuids]

	# Resolve display names from session cache (populated after first visit to dashboard)
	session_group_names = (session.get('sso_group_names') if session else None) or {}

	sso_group_names = {
		uuid: session_group_names.get(uuid, uuid)
		for uuid in group_uuids
	}

	sso_profile = {
		'object_id': sso_claims.get('oid'),
		'email': sso_claims.get('email') or sso_claims.get('upn') or sso_claims.get('unique_name'),
		'name': sso_claims.get('name'),
		'given_name': sso_claims.get('given_name'),
		'family_name': sso_claims.get('family_name'),
		'groups': group_uuids,
	}

	# Olly AI access tier
	try:
		from dashboard.views import _get_olly_tier
		olly_tier = _get_olly_tier(request.user)
	except Exception:
		olly_tier = 'none'

	return {
		'sso_group_names': sso_group_names,
		'sso_profile': sso_profile,
		'IDLE_SESSION_TIMEOUT': getattr(settings, 'IDLE_SESSION_TIMEOUT', 1800),
		'olly_tier': olly_tier,
	}
