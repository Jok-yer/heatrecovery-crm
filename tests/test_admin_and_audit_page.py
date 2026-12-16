import pytest
from django.contrib.auth import get_user_model
from django.db import transaction
from django.urls import reverse

from apps.core.admin import ADMIN_REASON
from apps.core.audit import SENSITIVE_MARKER, AuditSource, record_change
from apps.core.models import AuditLog
from apps.core.roles import Role

User = get_user_model()


# --- admin: owners only --------------------------------------------------------------


def test_admin_open_for_owner(client, owner):
    client.force_login(owner)
    assert client.get(reverse("admin:index")).status_code == 200
    assert client.get(reverse("admin:core_user_changelist")).status_code == 200
    assert client.get(reverse("admin:core_auditlog_changelist")).status_code == 200


@pytest.mark.parametrize("role", [Role.MANAGER, Role.ACCOUNTANT])
def test_admin_closed_for_other_roles(client, users_by_role, role):
    client.force_login(users_by_role[role])
    for url in (reverse("admin:index"), reverse("admin:core_user_changelist")):
        response = client.get(url)
        assert response.status_code == 302
        assert response["Location"].startswith(reverse("admin:login"))


def test_admin_login_rejects_manager(client, manager):
    response = client.post(
        reverse("admin:login"), {"username": "manager", "password": "pass-12345-xyz"}
    )
    assert response.status_code == 200  # form re-rendered with an error, no session
    assert client.get(reverse("admin:index")).status_code == 302


def test_admin_anonymous_redirected(client, db):
    assert client.get(reverse("admin:index")).status_code == 302


def _change_payload(user, **overrides):
    data = {
        "username": user.username,
        "first_name": user.first_name,
        "last_name": user.last_name,
        "email": user.email,
        "role": user.role,
        "is_active": "on" if user.is_active else "",
    }
    data.update(overrides)
    return {k: v for k, v in data.items() if v != ""}


def test_owner_changes_role_in_admin_is_journaled(client, owner, manager):
    client.force_login(owner)
    url = reverse("admin:core_user_change", args=[manager.pk])
    response = client.post(url, _change_payload(manager, role=Role.ACCOUNTANT))
    assert response.status_code == 302, response.content.decode()[:2000]
    manager.refresh_from_db()
    assert manager.role == Role.ACCOUNTANT
    entry = AuditLog.objects.for_object(manager).filter(field="role").first()
    assert (entry.old_value, entry.new_value) == ("manager", "accountant")
    assert entry.user == owner and entry.source == AuditSource.MANUAL
    assert entry.reason == ADMIN_REASON


def test_admin_cannot_remove_last_owner(client, owner):
    client.force_login(owner)
    url = reverse("admin:core_user_change", args=[owner.pk])
    response = client.post(url, _change_payload(owner, role=Role.MANAGER))
    assert response.status_code == 200
    assert "останнього активного власника" in response.content.decode()
    owner.refresh_from_db()
    assert owner.is_owner


def test_admin_add_user_with_role(client, owner):
    client.force_login(owner)
    response = client.post(
        reverse("admin:core_user_add"),
        {
            "username": "buh",
            "role": Role.ACCOUNTANT,
            "password1": "very-long-password-42",
            "password2": "very-long-password-42",
            "usable_password": "true",
        },
    )
    assert response.status_code == 302, response.content.decode()[:2000]
    created = User.objects.get(username="buh")
    assert created.is_accountant and not created.is_staff
    entry = AuditLog.objects.for_object(created).get(field="role")
    assert entry.user == owner and entry.source == AuditSource.MANUAL


def test_admin_password_change_is_masked_and_attributed(client, owner, manager):
    client.force_login(owner)
    url = reverse("admin:auth_user_password_change", args=[manager.pk])
    response = client.post(
        url,
        {"password1": "brand-new-password-77", "password2": "brand-new-password-77"},
    )
    assert response.status_code == 302, response.content.decode()[:2000]
    entry = AuditLog.objects.for_object(manager).filter(field="password").first()
    assert entry.new_value == SENSITIVE_MARKER and entry.user == owner


def test_admin_user_delete_disabled(client, owner, manager):
    client.force_login(owner)
    response = client.get(reverse("admin:core_user_delete", args=[manager.pk]))
    assert response.status_code == 403


def test_admin_auditlog_read_only(client, owner):
    client.force_login(owner)
    entry = AuditLog.objects.first()
    assert client.get(reverse("admin:core_auditlog_add")).status_code == 403
    change_url = reverse("admin:core_auditlog_change", args=[entry.pk])
    assert client.get(change_url).status_code == 200  # view-only
    client.post(change_url, {"reason": "edited"})
    assert AuditLog.objects.get(pk=entry.pk).reason == ""
    assert client.get(reverse("admin:core_auditlog_delete", args=[entry.pk])).status_code == 403


# --- /audit/ -------------------------------------------------------------------------


def test_audit_page_owner_only(client, users_by_role):
    url = reverse("audit_log")
    for role, expected in ((Role.MANAGER, 403), (Role.ACCOUNTANT, 403), (Role.OWNER, 200)):
        client.force_login(users_by_role[role])
        response = client.get(url)
        assert response.status_code == expected
    assert "Журнал змін" in response.content.decode()
    assert "Менеджер" in response.content.decode()  # choice labels, not raw values


def test_audit_page_403_is_ukrainian(client, manager):
    client.force_login(manager)
    assert "Доступ заборонено" in client.get(reverse("audit_log")).content.decode()


def test_audit_page_anonymous_redirect(client, db):
    response = client.get(reverse("audit_log"))
    assert response.status_code == 302
    assert response["Location"].startswith(reverse("login"))


def test_nav_link_only_for_owner(client, owner, manager):
    url = reverse("audit_log")
    client.force_login(manager)
    assert url not in client.get(reverse("dashboard")).content.decode()
    client.force_login(owner)
    assert url in client.get(reverse("dashboard")).content.decode()


def test_audit_page_filters(client, owner, manager):
    with transaction.atomic():
        record_change(
            manager,
            "role",
            "manager",
            "accountant",
            user=owner,
            source="manual",
            reason="unique-why",
        )
    client.force_login(owner)
    url = reverse("audit_log")

    def listed(**params):
        return list(client.get(url, params).context["entries"])

    assert all(e.source == "manual" for e in listed(source="manual"))
    assert [e.reason for e in listed(user=owner.pk)] == ["unique-why"]
    assert [e.reason for e in listed(q="unique-why")] == ["unique-why"]
    ct = AuditLog.objects.first().content_type_id
    assert len(listed(model=ct)) == AuditLog.objects.count()
    # invalid values are ignored rather than erroring
    assert len(listed(source="bogus", user="x", model="y")) == AuditLog.objects.count()


def test_audit_page_paginates(client, owner):
    with transaction.atomic():
        for i in range(55):
            record_change(owner, "role", "a", str(i), user=None, source="system")
    client.force_login(owner)
    response = client.get(reverse("audit_log"), {"source": "system"})
    assert response.context["is_paginated"]
    assert len(response.context["entries"]) == 50
    assert "source=system&amp;page=2" in response.content.decode()
    page2 = client.get(reverse("audit_log"), {"source": "system", "page": 2})
    assert page2.status_code == 200 and len(page2.context["entries"]) > 0
