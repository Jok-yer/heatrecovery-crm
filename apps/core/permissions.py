"""Role-based capabilities: the only place that says which role may do what.

Why a code table and not Django Groups/Permissions: the spec defines three fixed roles and a
handful of business capabilities that do not map to model CRUD ("see cost price", "see API keys").
One in-code table is reviewed in one place, versioned with the code, tested as a full matrix and
cannot drift through admin clicks. Django model permissions are used only by the admin, and the
admin is open to owners only.

Fail closed:
- an unknown capability name raises ``UnknownCapabilityError`` (typos are bugs, not "deny");
- an unknown/empty role, an anonymous or an inactive user has no capabilities.

Superuser is NOT a bypass here: ``is_superuser``/``is_staff`` are derived from ``role`` (see
``User.save`` and the DB check constraint), so the role is the single source of truth.

Usage in later stages::

    from apps.core.permissions import Capability, capability_required, CapabilityRequiredMixin

    @capability_required(Capability.VIEW_REPORTS)
    def sales_report(request): ...

    class LegalEntityUpdate(CapabilityRequiredMixin, UpdateView):
        required_capability = Capability.MANAGE_LEGAL_ENTITIES

    if request.user.has_capability(Capability.VIEW_COST): ...
    {% load capabilities %}{% if user|has_capability:"view_cost" %}...{% endif %}
"""

from collections.abc import Callable, Mapping
from enum import StrEnum
from functools import wraps
from types import MappingProxyType

from django.contrib.auth.mixins import AccessMixin
from django.contrib.auth.views import redirect_to_login
from django.core.exceptions import ImproperlyConfigured, PermissionDenied

from .roles import Role


class Capability(StrEnum):
    VIEW_COST = "view_cost"  # собівартість, маржа
    VIEW_API_KEYS = "view_api_keys"  # токени Вчасно.Каса, ключі НП (навіть замасковані)
    MANAGE_LEGAL_ENTITIES = "manage_legal_entities"  # юрособи, каси, кабінети НП, правила
    MANAGE_USERS = "manage_users"  # користувачі та ролі
    VIEW_AUDIT_LOG = "view_audit_log"  # журнал змін
    VIEW_REPORTS = "view_reports"  # звіти продажів/маржі, ліміти ФОП
    ACCESS_ADMIN = "access_admin"  # Django admin
    MANAGE_CATALOG = "manage_catalog"  # посилання на фід, імпорт каталогу
    IMPORT_COST = "import_cost"  # завантаження й правка собівартості
    MANAGE_CUSTOMERS = "manage_customers"  # створення й редагування клієнтів


class UnknownCapabilityError(LookupError):
    """Raised for a capability name that is not in ``Capability`` (fail closed)."""


ROLE_CAPABILITIES: Mapping[str, frozenset[Capability]] = MappingProxyType(
    {
        Role.OWNER: frozenset(Capability),
        Role.ACCOUNTANT: frozenset(
            {Capability.VIEW_COST, Capability.VIEW_REPORTS, Capability.IMPORT_COST}
        ),
        Role.MANAGER: frozenset({Capability.MANAGE_CUSTOMERS}),
    }
)


def resolve_capability(name: str) -> Capability:
    try:
        return Capability(name)
    except ValueError:
        raise UnknownCapabilityError(f"Unknown capability: {name!r}") from None


def has_capability(user, name: str) -> bool:
    capability = resolve_capability(name)  # validate first: unknown names raise for everyone
    if user is None or not user.is_authenticated or not user.is_active:
        return False
    return capability in ROLE_CAPABILITIES.get(getattr(user, "role", None), frozenset())


def capability_required(name: str, *, login_url: str | None = None) -> Callable:
    """View decorator: anonymous -> login redirect, authenticated without capability -> 403."""
    capability = resolve_capability(name)  # typos fail at import time

    def decorator(view_func):
        @wraps(view_func)
        def _wrapped(request, *args, **kwargs):
            if not request.user.is_authenticated:
                return redirect_to_login(request.get_full_path(), login_url)
            if not has_capability(request.user, capability):
                raise PermissionDenied
            return view_func(request, *args, **kwargs)

        return _wrapped

    return decorator


class CapabilityRequiredMixin(AccessMixin):
    """CBV mixin; set ``required_capability``. Same semantics as ``capability_required``."""

    required_capability: str | None = None

    def dispatch(self, request, *args, **kwargs):
        if not self.required_capability:
            raise ImproperlyConfigured(f"{type(self).__name__} must set required_capability")
        capability = resolve_capability(self.required_capability)
        if not request.user.is_authenticated:
            return self.handle_no_permission()
        if not has_capability(request.user, capability):
            raise PermissionDenied
        return super().dispatch(request, *args, **kwargs)
