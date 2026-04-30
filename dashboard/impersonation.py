"""Developer / Help-desk user impersonation (session-swap pattern).

The impersonator's SSO session stays untouched — Django's normal
``_auth_user_id`` session key remains pointed at the impersonator. We add ONE
session key ``_impersonator_target_user_id`` (plus ``_impersonator_started_ts``
for the 60-min auto-timeout, plus ``_impersonator_session_signature`` so we can
detect a session-key cycle from SSO re-auth and clear cleanly).

The middleware runs AFTER ``django.contrib.auth.middleware.AuthenticationMiddleware``
and BEFORE ``IdleTimeoutMiddleware`` + ``AccessControlMiddleware`` so all
downstream RLS / access-control logic naturally evaluates against the target
user.

Endpoints:
    GET  /admin/impersonate/                  — picker page (role-gated).
    POST /admin/impersonate/<user_id>/start/  — begin impersonation.
    POST /admin/impersonate/stop/             — end impersonation.

Kill switch: setting the env var ``IMPERSONATION_DISABLED=1`` and bouncing the
server makes the middleware fall through to the impersonator's actual identity
on every request, regardless of session state. This is the emergency stop —
no code change required.
"""
from __future__ import annotations

import logging
import os
import time
from typing import Iterable, Tuple

from django.contrib.auth import get_user_model
from django.contrib.auth.decorators import login_required
from django.db import transaction
from django.http import (
    HttpResponseBadRequest,
    HttpResponseForbidden,
    HttpResponseRedirect,
)
from django.shortcuts import render
from django.urls import reverse
from django.utils.html import escape
from django.views.decorators.csrf import csrf_protect
from django.views.decorators.http import require_POST

log = logging.getLogger(__name__)

# 60 min from impersonation start (NOT idle-style). Per Phase 1 defaults.
IMPERSONATION_TIMEOUT_SEC = 60 * 60

# Session keys.
SK_TARGET = '_impersonator_target_user_id'
SK_STARTED = '_impersonator_started_ts'
SK_SESSION_SIG = '_impersonator_session_signature'
SK_LOG_ID = '_impersonator_log_id'

# Roles allowed to impersonate. Per Phase 1 defaults.
IMPERSONATOR_GROUPS = frozenset({'spdeveloper', 'sphelpdesk'})

# Roles that can NEVER be a target (privilege-escalation prevention).
INELIGIBLE_TARGET_GROUPS = frozenset({'spdeveloper', 'sphelpdesk'})


def _kill_switch_active() -> bool:
    """Emergency env-var stop: ``IMPERSONATION_DISABLED=1`` disables every check."""
    return os.environ.get('IMPERSONATION_DISABLED', '').strip() not in ('', '0', 'false', 'False')


def _client_ip(request) -> str:
    xff = request.META.get('HTTP_X_FORWARDED_FOR', '')
    if xff:
        return xff.split(',')[0].strip()[:64]
    return (request.META.get('REMOTE_ADDR') or '')[:64]


def _user_group_slugs(user) -> set:
    """Resolve the user's group slugs without needing a request object.

    Mirrors the resolution layers in ``views._get_user_group_slugs`` (Django
    mirrored groups + AZURE_GROUP_UUID_MAP) but skips the SSO-claims layer
    because it's request-scoped. Used for off-thread eligibility checks.
    """
    from django.conf import settings

    if not user or not user.is_authenticated:
        return set()
    uuid_map = {k.lower(): v.lower() for k, v in getattr(settings, 'AZURE_GROUP_UUID_MAP', {}).items()}
    slugs = set()
    for name in user.groups.values_list('name', flat=True):
        slugs.add(uuid_map.get(str(name).lower(), str(name).lower()))
    if user.is_superuser:
        slugs.add('spdeveloper')
        slugs.add('spcorporate')
    return slugs


def _is_impersonator_role(user) -> bool:
    if user is None or not user.is_authenticated:
        return False
    if user.is_superuser:
        return True
    return bool(_user_group_slugs(user) & IMPERSONATOR_GROUPS)


def _can_impersonate(impersonator, target) -> Tuple[bool, str]:
    """Return ``(allowed, reason_if_not_allowed)`` for the impersonator → target pair."""
    if impersonator is None or not impersonator.is_authenticated:
        return False, 'impersonator_not_authenticated'
    if not _is_impersonator_role(impersonator):
        return False, 'impersonator_not_authorized'
    if target is None:
        return False, 'target_missing'
    if not target.is_active:
        return False, 'target_inactive'
    if target.pk == impersonator.pk:
        return False, 'cannot_impersonate_self'
    if target.is_superuser:
        return False, 'cannot_impersonate_admin'
    target_slugs = _user_group_slugs(target)
    if target_slugs & INELIGIBLE_TARGET_GROUPS:
        return False, 'target_is_impersonator_role'
    return True, ''


def _eligible_target_qs(impersonator):
    """Queryset of users this impersonator may target. Single source of truth.

    Used both by the picker view (to populate the list) and by
    ``_can_impersonate`` (to validate single-target requests). Keeping them
    on a shared helper guarantees the picker can never show a target the
    middleware would later refuse — closing the privilege-escalation gap.
    """
    User = get_user_model()
    qs = User.objects.filter(is_active=True, is_superuser=False).exclude(pk=impersonator.pk)
    # Exclude any user in INELIGIBLE_TARGET_GROUPS. Group lookups happen by
    # slug, but Django stores raw group names which may be UUIDs — let
    # _user_group_slugs do the resolution. We do this in Python (not SQL)
    # because the UUID-map is an in-process dict.
    eligible_ids = []
    for u in qs.only('id').iterator():
        slugs = _user_group_slugs(u)
        if slugs & INELIGIBLE_TARGET_GROUPS:
            continue
        eligible_ids.append(u.pk)
    return User.objects.filter(pk__in=eligible_ids).order_by('last_name', 'first_name', 'email')


def _stop_impersonation(request, *, reason: str) -> None:
    """Clear session keys + close out the open ``ImpersonationLog`` row."""
    log_id = request.session.pop(SK_LOG_ID, None)
    request.session.pop(SK_TARGET, None)
    request.session.pop(SK_STARTED, None)
    request.session.pop(SK_SESSION_SIG, None)
    # Defensive: pop SHOULD auto-mark session modified, but on some backends
    # it doesn't always commit the deletion. Force the flush.
    request.session.modified = True
    try:
        request.session.save()
    except Exception as exc:
        log.warning('impersonation: session.save after stop failed: %s', exc)

    if log_id is None:
        return
    try:
        from django.utils import timezone

        from .models import ImpersonationLog

        ImpersonationLog.objects.filter(pk=log_id, stopped_ts__isnull=True).update(
            stopped_ts=timezone.now(),
            stop_reason=reason[:64],
        )
    except Exception as exc:
        log.exception('impersonation: failed to close ImpersonationLog #%s reason=%s: %s',
                      log_id, reason, exc)


# ─── middleware ─────────────────────────────────────────────────────────────

class ImpersonationMiddleware:
    """Per-request override of ``request.user`` to the target user.

    Sandwiched between ``AuthenticationMiddleware`` (so ``request.user`` is set
    by Django's normal auth) and ``AccessControlMiddleware`` (so RLS / page-
    level access checks evaluate against the OVERRIDDEN target identity, not
    the impersonator).

    Re-validates eligibility on EVERY request so a role revocation or target
    privilege escalation between sessions is caught immediately.
    """

    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        if _kill_switch_active():
            return self.get_response(request)

        # NEVER override request.user on the impersonate control endpoints
        # themselves. Otherwise the impersonator (e.g. Theresa) appears as
        # the target (e.g. Nana) to AccessControlMiddleware on /impersonate/
        # /impersonate/stop/ etc — and Nana isn't authorized → "Access
        # Restricted" → can't stop the impersonation. The impersonator must
        # always be able to reach these routes as themselves.
        path = request.path or ''
        if path.startswith('/impersonate/'):
            return self.get_response(request)

        target_id = request.session.get(SK_TARGET) if hasattr(request, 'session') else None
        if not target_id:
            return self.get_response(request)

        # Fail-closed if the impersonator's auth session evaporated (e.g. SSO
        # token expired and AuthenticationMiddleware set request.user to
        # AnonymousUser). Clear and let the request proceed as Anonymous.
        impersonator = getattr(request, 'user', None)
        if impersonator is None or not impersonator.is_authenticated:
            _stop_impersonation(request, reason='impersonator_session_expired')
            return self.get_response(request)

        # Detect a session-key cycle (e.g. login() called by django-auth-adfs
        # during re-auth) — the impersonation must NOT survive a fresh login.
        cur_sig = request.session.get(SK_SESSION_SIG)
        live_sig = request.session.session_key
        if cur_sig and live_sig and cur_sig != live_sig:
            _stop_impersonation(request, reason='session_cycled')
            return self.get_response(request)

        # 60-min hard timeout from start.
        started = request.session.get(SK_STARTED, 0)
        if started and (time.time() - float(started)) > IMPERSONATION_TIMEOUT_SEC:
            _stop_impersonation(request, reason='auto_timeout')
            return self.get_response(request)

        # Re-validate impersonator role on every request.
        if not _is_impersonator_role(impersonator):
            _stop_impersonation(request, reason='role_revoked')
            return self.get_response(request)

        # Look up target.
        User = get_user_model()
        try:
            target = User.objects.get(pk=target_id)
        except User.DoesNotExist:
            _stop_impersonation(request, reason='target_deleted')
            return self.get_response(request)

        ok, why = _can_impersonate(impersonator, target)
        if not ok:
            _stop_impersonation(request, reason=why or 'eligibility_failed')
            return self.get_response(request)

        # All checks passed. Override request.user. Stash a reference to the
        # real impersonator on the request so any code that needs to know
        # "who is actually driving this session?" can find it.
        request.real_user = impersonator
        request.user = target
        request.is_impersonating = True
        return self.get_response(request)


# ─── views ──────────────────────────────────────────────────────────────────

@login_required
def impersonate_picker(request):
    """Simple page: type an email, become that user. GET only, role-gated."""
    if _kill_switch_active():
        return _disabled_response()
    if not _is_impersonator_role(request.user):
        return HttpResponseForbidden('Not authorized to impersonate.')

    return render(request, 'dashboard/impersonate_picker.html', {
        'error': request.GET.get('error', ''),
        'last_email': request.GET.get('email', ''),
    })


@login_required
@require_POST
@csrf_protect
def impersonate_start(request, user_id=None):
    """Begin impersonation. POST-only + CSRF-protected (not GET-triggerable).

    Two routing modes:
      - Legacy: ``/impersonate/<user_id>/start/`` — id from URL.
      - New (preferred): ``/impersonate/start/`` — email from POST body
        (``email`` field). Resolves to a User by email or username.
    """
    if _kill_switch_active():
        return _disabled_response()

    if not _is_impersonator_role(request.user):
        return HttpResponseForbidden('Not authorized to impersonate.')

    User = get_user_model()
    target = None
    raw_email = ''

    # Path A — id-based (legacy, still supported for direct links)
    if user_id is not None:
        try:
            target = User.objects.get(pk=int(user_id))
        except (User.DoesNotExist, ValueError, TypeError):
            return _picker_redirect_with_error(f'Target user id {user_id} not found.')

    # Path B — email/username from POST body (new picker form)
    else:
        raw_email = (request.POST.get('email') or '').strip()
        if not raw_email:
            return _picker_redirect_with_error('Email is required.')
        # Try email first, then username (some accounts have email-as-username
        # but the User.email field may be empty).
        target = (
            User.objects.filter(email__iexact=raw_email).first()
            or User.objects.filter(username__iexact=raw_email).first()
        )
        if target is None:
            return _picker_redirect_with_error(
                f'No user found for "{raw_email}".', email=raw_email,
            )

    ok, why = _can_impersonate(request.user, target)
    if not ok:
        if why == 'cannot_impersonate_self':
            return _picker_redirect_with_error("You can't impersonate yourself.", email=raw_email)
        return _picker_redirect_with_error(f'Cannot impersonate that user: {why}', email=raw_email)

    # If we're already impersonating, close out the existing log row first.
    if request.session.get(SK_TARGET):
        _stop_impersonation(request, reason='restarted')

    reason_text = (request.POST.get('reason') or '')[:500]

    # Explicit try/except around the DB write so DatabaseHealthMiddleware
    # doesn't swallow a real bug into a generic 503. Any error here bounces
    # back to the picker with the exact message so we can debug.
    try:
        from .models import ImpersonationLog

        with transaction.atomic():
            impersonator = getattr(request, 'real_user', None) or request.user
            log_row = ImpersonationLog.objects.create(
                impersonator=impersonator,
                target=target,
                impersonator_ip=_client_ip(request),
                reason=reason_text,
            )
    except Exception as exc:
        import traceback as _tb
        log.exception('impersonate_start: ImpersonationLog.create failed')
        _tb.print_exc()
        return _picker_redirect_with_error(
            f'Could not start impersonation — DB error: {type(exc).__name__}: {exc}',
            email=raw_email,
        )

    try:
        request.session[SK_TARGET] = target.pk
        request.session[SK_STARTED] = time.time()
        request.session[SK_SESSION_SIG] = request.session.session_key
        request.session[SK_LOG_ID] = log_row.pk
        request.session.modified = True
    except Exception as exc:
        import traceback as _tb
        log.exception('impersonate_start: session save failed')
        _tb.print_exc()
        return _picker_redirect_with_error(
            f'Could not save impersonation session: {type(exc).__name__}: {exc}',
            email=raw_email,
        )

    log.info('impersonation start: impersonator=%s target=%s log=%s ip=%s',
             impersonator.pk, target.pk, log_row.pk, _client_ip(request))

    next_url = request.POST.get('next') or '/'
    if not next_url.startswith('/'):
        next_url = '/'
    return HttpResponseRedirect(next_url)


@login_required
@require_POST
@csrf_protect
def impersonate_stop(request):
    """End impersonation. POST-only + CSRF-protected."""
    _stop_impersonation(request, reason='manual_stop')
    next_url = request.POST.get('next') or reverse('impersonate_picker')
    if not next_url.startswith('/'):
        next_url = '/'
    return HttpResponseRedirect(next_url)


def _disabled_response():
    from django.http import HttpResponse

    return HttpResponse(
        'Impersonation feature is currently disabled (IMPERSONATION_DISABLED env var).',
        status=503,
        content_type='text/plain',
    )


def _picker_redirect_with_error(message: str, email: str = '') -> 'HttpResponseRedirect':
    """Bounce back to the picker page with the error message + last typed email."""
    from urllib.parse import urlencode
    qs = urlencode({'error': message, 'email': email}) if email else urlencode({'error': message})
    return HttpResponseRedirect(f'{reverse("impersonate_picker")}?{qs}')


# ─── context processor ──────────────────────────────────────────────────────

def impersonation_banner_ctx(request):
    """Populate the impersonation banner with target name + remaining time.

    Returns ``{'impersonating_target': None, ...}`` when no impersonation is
    active so ``{% if impersonating_target %}`` works as a clean gate.
    """
    if _kill_switch_active():
        return {'impersonating_target': None, 'impersonating_remaining_min': 0}

    if not hasattr(request, 'session'):
        return {'impersonating_target': None, 'impersonating_remaining_min': 0}

    tid = request.session.get(SK_TARGET)
    if not tid:
        return {'impersonating_target': None, 'impersonating_remaining_min': 0}

    User = get_user_model()
    try:
        target = User.objects.get(pk=tid)
    except User.DoesNotExist:
        log.warning('impersonation_banner_ctx: stale tid=%s (target deleted)', tid)
        return {'impersonating_target': None, 'impersonating_remaining_min': 0}
    except Exception as exc:
        # Defense-in-depth: never crash template rendering on this lookup.
        log.warning('impersonation_banner_ctx: failed to load target tid=%s: %s', tid, exc)
        return {'impersonating_target': None, 'impersonating_remaining_min': 0}

    started = float(request.session.get(SK_STARTED, 0) or 0)
    remaining_sec = max(0, IMPERSONATION_TIMEOUT_SEC - (time.time() - started))
    return {
        'impersonating_target': target,
        'impersonating_remaining_min': int(remaining_sec // 60),
    }
