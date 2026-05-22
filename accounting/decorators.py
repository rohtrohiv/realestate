"""Access-control decorator for the accounting agent.

Theresa keeps `spdeveloper` group access (which already grants her every page
in the dashboard) so she doesn't need an explicit ``AccountingUserRole`` row.
Everyone else must have a row in ``accounting_user_role``.
"""
from functools import wraps

from django.http import HttpResponseForbidden


def _has_role(user) -> bool:
    """True if the user has an ``AccountingUserRole`` row."""
    return hasattr(user, "accountinguserrole")


def _in_spdeveloper(request) -> bool:
    """True if the request user is in the spdeveloper Azure group."""
    slugs = getattr(request, "user_group_slugs", None) or set()
    return "spdeveloper" in slugs


def accounting_user_required(view_func):
    """Allow only LivCor accountants (via AccountingUserRole) and spdevelopers."""

    @wraps(view_func)
    def wrapped(request, *args, **kwargs):
        user = request.user
        if not user.is_authenticated:
            return HttpResponseForbidden("Authentication required.")
        if _in_spdeveloper(request) or user.is_superuser or _has_role(user):
            return view_func(request, *args, **kwargs)
        return HttpResponseForbidden(
            "You do not have access to the accounting agent. "
            "Contact Theresa Morgan if you believe this is in error."
        )

    return wrapped
