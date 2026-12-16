"""{% load capabilities %}{% if user|has_capability:"view_cost" %}...{% endif %}

An unknown capability name raises (fail closed) -- a typo breaks the page and the tests.
"""

from django import template

from apps.core.permissions import has_capability as _has_capability

register = template.Library()


@register.filter
def has_capability(user, name: str) -> bool:
    return _has_capability(user, name)
