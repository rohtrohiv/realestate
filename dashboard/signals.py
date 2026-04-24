import logging
import threading
import time
from django.contrib.auth.signals import user_logged_in
from django.dispatch import receiver
from django_auth_adfs import signals as adfs_signals

logger = logging.getLogger(__name__)

_thread_local = threading.local()
_SESSION_CLAIMS_KEY = "sso_claims"
_SESSION_ADFS_KEY = "sso_adfs"


def _set_local(name, value):
	setattr(_thread_local, name, value)


def _pop_local(name):
	if hasattr(_thread_local, name):
		value = getattr(_thread_local, name)
		delattr(_thread_local, name)
		return value
	return None


@receiver(adfs_signals.post_authenticate)
def _cache_adfs_claims(sender, user, claims, adfs_response, **kwargs):
	"""Cache SSO claims until the session is available."""
	_set_local("claims", claims or {})
	_set_local("adfs_response", adfs_response or {})


@receiver(user_logged_in)
def _store_claims_in_session(sender, request, user, **kwargs):
	"""Persist cached claims in the authenticated session and resolve group
	names via Microsoft Graph so that subsequent page loads never need to
	call Azure AD."""
	claims = _pop_local("claims") or {}
	request.session[_SESSION_CLAIMS_KEY] = claims

	adfs_response = _pop_local("adfs_response") or {}
	token_snapshot = {}
	if adfs_response:
		token_snapshot = {
			k: adfs_response.get(k)
			for k in ("access_token", "refresh_token", "token_type",
					  "expires_in", "ext_expires_in")
			if adfs_response.get(k)
		}
		if token_snapshot:
			token_snapshot["obtained_at"] = int(time.time())
			request.session[_SESSION_ADFS_KEY] = token_snapshot

	# ── Resolve group UUIDs → display names at login time ──
	group_uuids = claims.get("groups") or []
	if isinstance(group_uuids, str):
		group_uuids = [group_uuids]
	group_uuids = [g for g in group_uuids if g]

	resolved_names = {}
	if group_uuids:
		access_token = token_snapshot.get("access_token")
		resolved_names = _resolve_group_names_at_login(access_token, group_uuids, user)

	# Store results — even if empty/partial, so page loads know resolution
	# was attempted and don't re-try.
	request.session["sso_group_names"] = resolved_names
	request.session["_sso_groups_resolved"] = True


def _resolve_group_names_at_login(access_token, group_uuids, user):
	"""One-shot Graph API call to resolve group UUIDs to display names.

	Returns a dict of {uuid: display_name}. UUIDs that couldn't be resolved
	are mapped to themselves so downstream code can fall back gracefully.
	"""
	resolved = {}

	if not access_token or not group_uuids:
		# No token available — map UUIDs to themselves as fallback
		return {g: g for g in group_uuids}

	try:
		from django_auth_adfs.backend import AdfsBaseBackend
	except ImportError:
		logger.warning("django_auth_adfs not installed — skipping group resolution")
		return {g: g for g in group_uuids}

	try:
		backend = AdfsBaseBackend()
		from django_auth_adfs.config import provider_config
		if not getattr(provider_config, "token_endpoint", None):
			logger.warning("ADFS provider config not ready at login — skipping group resolution")
			return {g: g for g in group_uuids}

		graph_token = backend.get_obo_access_token(access_token)
		if not graph_token:
			logger.warning("OBO token exchange returned None for user %s", getattr(user, "username", None))
			return {g: g for g in group_uuids}

		# Reuse the existing 3-tier resolver from views
		from .views import _fetch_graph_group_names
		resolved = _fetch_graph_group_names(graph_token, group_uuids)
		if resolved:
			logger.info(
				"Login: resolved %d/%d group names for user %s",
				len(resolved), len(group_uuids), getattr(user, "username", None),
			)

	except Exception:
		logger.exception(
			"Login: failed to resolve group names for user %s",
			getattr(user, "username", None),
		)

	# Fill in any UUIDs that weren't resolved so the session has a complete map
	for g in group_uuids:
		if g not in resolved:
			resolved[g] = g

	return resolved
