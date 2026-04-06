from django import template
from django.conf import settings

register = template.Library()


@register.simple_tag
def get_env():
    """Return DJANGO_ENV setting for use in templates."""
    return getattr(settings, 'ENV', 'production')
