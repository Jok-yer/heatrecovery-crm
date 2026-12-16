import pytest
from django.contrib.auth import get_user_model
from django.core.exceptions import ValidationError
from django.db import IntegrityError, connection, transaction
from django.db.models import ProtectedError

from apps.core import audit
from apps.core.audit import (
    SENSITIVE_MARKER,
    AuditError,
    AuditLogImmutableError,
    AuditSource,
    audit_changes,
    audit_context,
    current_audit_context,
    is_sensitive,
    record_change,
)
from apps.core.checks import check_audit_fields, check_model_audit_fields
from apps.core.models import AuditLog
from apps.core.roles import Role

from .conftest import make_user

User = get_user_model()


def entries(obj, field=None):
    qs = AuditLog.objects.for_object(obj).order_by("id")
    return list(qs.filter(field=field)) if field else list(qs)


# --- user lifecycle is journaled -------------------------------------------------


def test_creation_is_logged_as_system(manager):
    logged = {e.field: e for e in entries(manager)}
    assert set(logged) == {"username", "role", "is_active", "password"}
    assert logged["role"].old_value is None and logged["role"].new_value == "manager"
    assert all(e.source == AuditSource.SYSTEM and e.user is None for e in logged.values())
    assert logged["password"].new_value == SENSITIVE_MARKER


def test_role_change_logged_with_actor_and_reason(owner, manager):
    manager.role = Role.ACCOUNTANT
    with audit_context(user=owner, source=AuditSource.MANUAL, reason="Перевели в бухгалтерію"):
        manager.save()
    (entry,) = entries(manager, "role")[1:]
    assert (entry.old_value, entry.new_value) == ("manager", "accountant")
    assert entry.user == owner
    assert entry.source == AuditSource.MANUAL
    assert entry.reason == "Перевели в бухгалтерію"
    assert entry.object_repr == "manager"
    assert (entry.old_display, entry.new_display, entry.field_label) == (
        "Менеджер",
        "Бухгалтер",
        "роль",
    )


def test_deactivation_logged(owner, manager):
    manager.is_active = False
    with audit_context(user=owner, source=AuditSource.MANUAL):
        manager.save()
    entry = entries(manager, "is_active")[-1]
    assert (entry.old_value, entry.new_value) == (True, False)
    assert (entry.old_display, entry.new_display) == ("так", "ні")


def test_untracked_fields_are_not_logged(manager):
    before = len(entries(manager))
    manager.first_name = "Іван"
    manager.email = "ivan@example.com"
    manager.save()
    manager.save(update_fields=["last_login"])
    assert len(entries(manager)) == before


def test_update_fields_limits_comparison(manager):
    before = len(entries(manager))
    manager.role = Role.ACCOUNTANT
    manager.first_name = "X"
    manager.save(update_fields=["first_name"])  # role not saved -> not logged
    assert len(entries(manager)) == before
    manager.save(update_fields=["role"])
    assert entries(manager, "role")[-1].new_value == "accountant"
    manager.refresh_from_db()
    assert manager.role == Role.ACCOUNTANT and not manager.is_staff


def test_no_change_no_entry(manager):
    before = len(entries(manager))
    manager.save()
    assert len(entries(manager)) == before


def test_password_change_is_masked(manager):
    manager.set_password("another-long-password-1")
    manager.save()
    entry = entries(manager, "password")[-1]
    assert entry.old_value is None and entry.new_value == SENSITIVE_MARKER
    dumped = " ".join(str(e.old_value) + str(e.new_value) for e in AuditLog.objects.all())
    assert manager.password not in dumped
    assert manager.password.split("$")[-1] not in dumped


def test_sensitive_name_heuristic_and_declared():
    assert is_sensitive(User, "password")
    assert is_sensitive(User, "api_key")
    assert is_sensitive(User, "vchasno_token")
    assert is_sensitive(User, "client_secret")
    assert not is_sensitive(User, "role")


def test_record_change_masks_secret_like_field_even_if_not_declared(manager, monkeypatch):
    monkeypatch.setattr(User, "audit_fields", (*User.audit_fields, "api_key"))
    monkeypatch.setattr(User, "audit_sensitive_fields", frozenset())
    with transaction.atomic():
        entry = record_change(
            manager, "api_key", "old-secret", "new-secret", user=None, source="system"
        )
    assert (entry.old_value, entry.new_value) == (None, SENSITIVE_MARKER)


# --- record_change contract -----------------------------------------------------


def test_record_change_rejects_untracked_field(manager):
    with pytest.raises(AuditError, match="not in audit_fields"), transaction.atomic():
        record_change(manager, "email", "a", "b", user=None, source=AuditSource.SYSTEM)


def test_record_change_rejects_unsaved_object(db):
    with pytest.raises(AuditError, match="unsaved"), transaction.atomic():
        record_change(User(username="x"), "role", "a", "b", user=None, source="system")


def test_manual_change_requires_user(manager):
    with pytest.raises(AuditError, match="manual"):
        with audit_context(source=AuditSource.MANUAL):
            pass
    from django.contrib.auth.models import AnonymousUser

    with pytest.raises(AuditError), transaction.atomic():
        record_change(manager, "role", "a", "b", user=AnonymousUser(), source="manual")


def test_unknown_source_rejected(manager):
    with pytest.raises(ValueError), transaction.atomic():
        record_change(manager, "role", "a", "b", user=None, source="magic")


def test_context_is_restored():
    assert current_audit_context().source == AuditSource.SYSTEM
    with audit_context(source=AuditSource.RULE, reason="Правило #1") as ctx:
        assert current_audit_context() is ctx
        with audit_context(source=AuditSource.INTEGRATION):
            assert current_audit_context().source == AuditSource.INTEGRATION
        assert current_audit_context().reason == "Правило #1"
    assert current_audit_context().source == AuditSource.SYSTEM


@pytest.mark.django_db(transaction=True)
def test_record_change_requires_transaction():
    user = make_user("tx-user")
    with pytest.raises(AuditError, match="transaction"):
        record_change(user, "role", "manager", "owner", user=None, source="system")


def test_rollback_removes_change_and_entry(owner, manager):
    before = AuditLog.objects.count()
    with pytest.raises(RuntimeError), transaction.atomic():
        manager.role = Role.ACCOUNTANT
        with audit_context(user=owner, source=AuditSource.MANUAL):
            manager.save()
        assert AuditLog.objects.count() == before + 1
        raise RuntimeError("boom")
    assert AuditLog.objects.count() == before
    manager.refresh_from_db()
    assert manager.role == Role.MANAGER


def test_audit_changes_helper(manager):
    with transaction.atomic():
        created = audit_changes(manager, {}, user=None, source="system", created=True)
        assert {e.field for e in created} == {"username", "role", "is_active", "password"}
        changed = audit_changes(
            manager, {"role": "owner", "username": "manager"}, user=None, source="rule"
        )
    assert [(e.field, e.old_value, e.new_value) for e in changed] == [("role", "owner", "manager")]


def test_created_skips_empty_values(manager):
    manager.username = ""
    with transaction.atomic():
        created = audit_changes(manager, {}, user=None, source="system", created=True)
    assert "username" not in {e.field for e in created}


def test_normalize_model_and_fk_values(owner, manager):
    assert audit._normalize(manager, "role", owner) == {"pk": owner.pk, "repr": "owner"}
    entry = AuditLog.objects.for_object(manager).first()
    assert audit._normalize(entry, "user", owner.pk) == {"pk": owner.pk, "repr": "owner"}
    assert audit._normalize(entry, "user", 999999) == {"pk": 999999, "repr": None}
    assert audit._normalize(entry, "user", None) is None
    assert audit._normalize(entry, "not_a_field", 5) == 5


def test_display_helpers(owner):
    entry = AuditLog.objects.for_object(owner).first()
    assert entry._display({"pk": 3, "repr": "ТОВ"}) == "ТОВ"
    assert entry._display({"pk": 3, "repr": None}) == "#3"
    assert entry._display(None) == "—"
    assert entry._display("plain") == "plain"
    assert "owner" in str(entry)
    entry.field = "removed_field"
    assert entry.field_label == "removed_field"
    assert entry._display("x") == "x"


# --- append-only ------------------------------------------------------------------


def test_auditlog_orm_is_append_only(manager):
    entry = AuditLog.objects.for_object(manager).first()
    entry.reason = "підправимо"
    with pytest.raises(AuditLogImmutableError):
        entry.save()
    with pytest.raises(AuditLogImmutableError):
        entry.delete()
    with pytest.raises(AuditLogImmutableError):
        AuditLog.objects.filter(pk=entry.pk).update(reason="x")
    with pytest.raises(AuditLogImmutableError):
        AuditLog.objects.all().delete()
    with pytest.raises(AuditLogImmutableError):
        AuditLog.objects.bulk_update([entry], ["reason"])
    entry = AuditLog.objects.get(pk=entry.pk)
    assert entry.reason == ""


@pytest.mark.parametrize(
    "sql",
    [
        "UPDATE core_auditlog SET reason = 'hacked' WHERE id = %s",
        "DELETE FROM core_auditlog WHERE id = %s",
    ],
)
def test_auditlog_db_trigger_blocks_raw_sql(manager, sql):
    entry = AuditLog.objects.for_object(manager).first()
    with pytest.raises(IntegrityError, match="append-only"), transaction.atomic():
        with connection.cursor() as cursor:
            cursor.execute(sql, [entry.pk])
    entry = AuditLog.objects.get(pk=entry.pk)
    assert entry.reason == ""


def test_actor_cannot_be_deleted(owner, manager):
    manager.role = Role.ACCOUNTANT
    with audit_context(user=owner, source=AuditSource.MANUAL):
        manager.save()
    make_user("owner2", Role.OWNER)
    with pytest.raises(ProtectedError):
        owner.delete()


# --- bulk writes of tracked fields are blocked -----------------------------------


def test_queryset_update_of_tracked_field_blocked(manager):
    with pytest.raises(AuditError, match="role"):
        User.objects.filter(pk=manager.pk).update(role=Role.OWNER)
    with pytest.raises(AuditError):
        User.objects.bulk_update([manager], ["is_active"])
    assert User.objects.filter(pk=manager.pk).update(first_name="Ок") == 1
    manager.first_name = "Ще"
    User.objects.bulk_update([manager], ["first_name"])


# --- role -> admin flags, last owner -------------------------------------------------


def test_admin_flags_follow_role(owner, manager):
    assert owner.is_staff and owner.is_superuser
    assert not manager.is_staff and not manager.is_superuser
    manager.is_staff = True
    manager.save()
    manager.refresh_from_db()
    assert not manager.is_staff
    manager.role = Role.OWNER
    manager.save()
    manager.refresh_from_db()
    assert manager.is_staff and manager.is_superuser


def test_db_constraint_forbids_staff_manager(manager):
    with pytest.raises(IntegrityError), transaction.atomic():
        User.objects.filter(pk=manager.pk).update(is_staff=True, is_superuser=True)


def test_create_superuser_is_owner(db):
    su = User.objects.create_superuser("root", "r@example.com", "pass-12345-xyz")
    assert su.role == Role.OWNER and su.is_superuser
    with pytest.raises(ValueError):
        User.objects.create_superuser("x", None, "pass-12345-xyz", role=Role.MANAGER)


@pytest.mark.parametrize(("attr", "value"), [("role", Role.MANAGER), ("is_active", False)])
def test_last_owner_cannot_be_removed(owner, attr, value):
    setattr(owner, attr, value)
    with pytest.raises(ValidationError):
        owner.clean()
    with pytest.raises(ValidationError):
        owner.save()
    owner.refresh_from_db()
    assert owner.is_owner and owner.is_active


def test_owner_can_be_demoted_if_another_exists(owner):
    make_user("owner2", Role.OWNER)
    owner.role = Role.MANAGER
    owner.clean()
    owner.save()
    owner.refresh_from_db()
    assert owner.is_manager


def test_last_owner_cannot_be_deleted(owner):
    with pytest.raises(ValidationError):
        owner.delete()


def test_manager_can_be_deleted_without_journal_refs(manager):
    manager.delete()
    assert not User.objects.filter(pk=manager.pk).exists()
    # the journal keeps the history of the deleted object
    assert AuditLog.objects.filter(object_repr="manager").exists()


# --- system check -------------------------------------------------------------------


def test_system_check_clean():
    assert check_audit_fields() == []


def test_system_check_reports_misconfiguration(monkeypatch):
    monkeypatch.setattr(User, "audit_fields", ("role", "nope", "groups"))
    monkeypatch.setattr(User, "audit_sensitive_fields", frozenset({"password"}))
    ids = sorted(e.id for e in check_model_audit_fields(User))
    assert ids == ["core.E001", "core.E002", "core.E003"]


def test_explicit_pk_insert_is_logged_as_creation(db):
    user = User(pk=424242, username="preset")
    user.save()
    assert {e.field for e in entries(user)} >= {"username", "role"}
    assert all(e.old_value is None for e in entries(user))
