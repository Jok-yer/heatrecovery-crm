import pytest
from django.contrib.auth.models import AnonymousUser
from django.core.exceptions import ImproperlyConfigured, PermissionDenied
from django.http import HttpResponse
from django.template import Context, Template
from django.test import RequestFactory
from django.views import View

from apps.core.permissions import (
    ROLE_CAPABILITIES,
    Capability,
    CapabilityRequiredMixin,
    UnknownCapabilityError,
    capability_required,
    has_capability,
)
from apps.core.roles import Role

C = Capability
EXPECTED = {
    Role.OWNER: set(Capability),
    Role.ACCOUNTANT: {C.VIEW_COST, C.VIEW_REPORTS, C.IMPORT_COST},
    Role.MANAGER: {C.MANAGE_CUSTOMERS},
}


def test_table_covers_every_role_exactly():
    assert set(ROLE_CAPABILITIES) == set(Role.values)
    assert {role: set(caps) for role, caps in ROLE_CAPABILITIES.items()} == EXPECTED


@pytest.mark.parametrize("role", list(Role))
@pytest.mark.parametrize("capability", list(Capability))
def test_capability_matrix(users_by_role, role, capability):
    user = users_by_role[role]
    expected = capability in EXPECTED[role]
    assert user.has_capability(capability) is expected
    assert user.has_capability(capability.value) is expected  # plain strings work too


def test_spec_rules(users_by_role):
    manager, accountant, owner = (
        users_by_role[r] for r in (Role.MANAGER, Role.ACCOUNTANT, Role.OWNER)
    )
    assert not manager.has_capability("view_cost")
    assert not manager.has_capability("view_api_keys")
    assert not accountant.has_capability("view_api_keys")
    assert accountant.has_capability("view_cost") and accountant.has_capability("view_reports")
    assert [u for u in users_by_role.values() if u.has_capability("view_audit_log")] == [owner]


def test_role_helpers(users_by_role):
    assert users_by_role[Role.OWNER].is_owner
    assert users_by_role[Role.MANAGER].is_manager
    assert users_by_role[Role.ACCOUNTANT].is_accountant
    assert not users_by_role[Role.MANAGER].is_owner


@pytest.mark.parametrize("subject", [None, AnonymousUser()])
def test_unknown_capability_raises_for_everyone(owner, subject):
    with pytest.raises(UnknownCapabilityError):
        owner.has_capability("view_everything")
    with pytest.raises(UnknownCapabilityError):
        has_capability(subject, "view_cots")


def test_anonymous_and_none_have_nothing():
    assert not has_capability(AnonymousUser(), C.VIEW_COST)
    assert not has_capability(None, C.VIEW_COST)


def test_inactive_owner_has_nothing(owner):
    owner.is_active = False
    assert not owner.has_capability(C.VIEW_AUDIT_LOG)


def test_unknown_role_fails_closed(owner):
    owner.role = "ghost"
    assert not owner.has_capability(C.VIEW_COST)


def test_superuser_flag_is_not_a_bypass(manager):
    manager.is_superuser = True  # in-memory only; DB constraint forbids saving it
    assert not manager.has_capability(C.VIEW_API_KEYS)


def test_decorator_rejects_unknown_name_at_definition():
    with pytest.raises(UnknownCapabilityError):
        capability_required("nope")


@capability_required(C.VIEW_COST)
def cost_view(request):
    return HttpResponse("ok")


class CostView(CapabilityRequiredMixin, View):
    required_capability = C.VIEW_COST

    def get(self, request):
        return HttpResponse("ok")


def _request(user):
    request = RequestFactory().get("/cost/?x=1")
    request.user = user
    return request


@pytest.mark.parametrize("view", [cost_view, CostView.as_view()])
def test_access_wrappers(view, users_by_role):
    assert view(_request(users_by_role[Role.ACCOUNTANT])).status_code == 200
    assert view(_request(users_by_role[Role.OWNER])).status_code == 200
    with pytest.raises(PermissionDenied):
        view(_request(users_by_role[Role.MANAGER]))
    response = view(_request(AnonymousUser()))
    assert response.status_code == 302
    assert response["Location"].startswith("/login/?next=")


def test_mixin_without_capability_is_misconfigured(owner):
    class Broken(CapabilityRequiredMixin, View):
        pass

    with pytest.raises(ImproperlyConfigured):
        Broken.as_view()(_request(owner))


def test_mixin_unknown_capability_raises(owner):
    class Typo(CapabilityRequiredMixin, View):
        required_capability = "view_cots"

    with pytest.raises(UnknownCapabilityError):
        Typo.as_view()(_request(owner))


def test_template_filter(owner, manager):
    template = Template(
        '{% load capabilities %}{% if u|has_capability:"view_cost" %}yes{% else %}no{% endif %}'
    )
    assert template.render(Context({"u": owner})) == "yes"
    assert template.render(Context({"u": manager})) == "no"
    bad = Template('{% load capabilities %}{% if u|has_capability:"bogus" %}x{% endif %}')
    with pytest.raises(UnknownCapabilityError):
        bad.render(Context({"u": owner}))
