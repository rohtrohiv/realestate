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


def auth_settings(request):
	azure_enabled = getattr(settings, 'ENABLE_AZURE_SSO', False)
	return {
		'ENABLE_AZURE_SSO': azure_enabled,
		'AZURE_LOGIN_URL_NAME': 'django_auth_adfs:login' if azure_enabled else 'login',
		'AZURE_LOGOUT_URL_NAME': 'django_auth_adfs:logout' if azure_enabled else 'logout',
	}
