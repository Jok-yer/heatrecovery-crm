import pytest
from django.core.exceptions import ValidationError
from django.db import IntegrityError, transaction

from apps.core.audit import SENSITIVE_MARKER, AuditSource, audit_context
from apps.core.models import AuditLog
from apps.entities.models import KasaAccount, LegalEntity, NovaPoshtaAccount
from apps.entities.validators import (
    iban_checksum_ok,
    normalize_iban,
    normalize_phone,
    validate_np_ref,
    validate_ua_iban,
    validate_ua_phone,
)

from .conftest import FOP_CODE, KASA_TOKEN, NP_API_KEY, TOV_CODE, make_entity, make_iban

pytestmark = pytest.mark.django_db


# --- validators -------------------------------------------------------------------------------


def test_make_iban_helper_produces_valid_iban():
    iban = make_iban()
    assert len(iban) == 29 and iban_checksum_ok(iban)
    validate_ua_iban(iban)


def test_iban_normalisation_spaces_and_case():
    iban = make_iban()
    spaced = " ".join(iban[i : i + 4] for i in range(0, 29, 4)).lower()
    assert normalize_iban(spaced) == iban
    validate_ua_iban(spaced)


@pytest.mark.parametrize(
    "value",
    [
        "UA" + "1" * 26,  # too short
        "UA" + "1" * 28,  # too long
        "PL" + "1" * 27,  # not Ukrainian
        "UA12A" + "1" * 24,  # letter inside
    ],
)
def test_iban_format_rejected(value):
    with pytest.raises(ValidationError) as exc:
        validate_ua_iban(value)
    assert exc.value.code == "iban_format"


def test_iban_checksum_rejected():
    iban = make_iban()
    broken = iban[:-1] + str((int(iban[-1]) + 1) % 10)
    with pytest.raises(ValidationError) as exc:
        validate_ua_iban(broken)
    assert exc.value.code == "iban_checksum"


def test_phone_and_ref_validators():
    assert normalize_phone("+38 (063) 000-00-01") == "380630000001"
    assert normalize_phone("0630000001") == "380630000001"
    validate_ua_phone("0630000001")
    with pytest.raises(ValidationError):
        validate_ua_phone("12345")
    validate_np_ref("00000000-0000-0000-0000-00000000a001")
    validate_np_ref("")
    with pytest.raises(ValidationError):
        validate_np_ref("not-a-ref")


# --- LegalEntity validation -------------------------------------------------------------------


def _entity(**overrides):
    values = {
        "type": LegalEntity.Type.TOV,
        "name": "ТОВ",
        "edrpou_or_rnokpp": TOV_CODE,
        "iban": make_iban(),
        "address": "адреса",
        "signer": "підписант",
    }
    values.update(overrides)
    return LegalEntity(**values)


def _errors(entity) -> dict:
    with pytest.raises(ValidationError) as exc:
        entity.full_clean()
    return exc.value.message_dict


@pytest.mark.parametrize("code", ["1234567", "123456789", "1234567a", "2222222222"])
def test_tov_needs_8_digit_edrpou(code):
    assert "edrpou_or_rnokpp" in _errors(_entity(edrpou_or_rnokpp=code))


@pytest.mark.parametrize("code", ["123456789", "12345678901", TOV_CODE])
def test_fop_needs_10_digit_rnokpp(code):
    errors = _errors(_entity(type="FOP", fop_group=2, edrpou_or_rnokpp=code))
    assert "edrpou_or_rnokpp" in errors


def test_codes_with_spaces_are_normalised():
    entity = _entity(edrpou_or_rnokpp=" 1111 1118 ", iban=make_iban().lower())
    entity.full_clean()
    assert entity.edrpou_or_rnokpp == TOV_CODE
    assert entity.iban == make_iban()


def test_fop_group_required_for_fop_and_forbidden_for_tov():
    assert "fop_group" in _errors(_entity(type="FOP", edrpou_or_rnokpp=FOP_CODE))
    assert "fop_group" in _errors(_entity(fop_group=3))
    _entity(type="FOP", edrpou_or_rnokpp=FOP_CODE, fop_group=1).full_clean()


@pytest.mark.parametrize("group", [1, 2])
def test_fop_group_1_2_cannot_be_vat_payer(group):
    errors = _errors(
        _entity(type="FOP", edrpou_or_rnokpp=FOP_CODE, fop_group=group, vat_payer=True)
    )
    assert "vat_payer" in errors


def test_fop_group_3_may_be_vat_payer():
    _entity(type="FOP", edrpou_or_rnokpp=FOP_CODE, fop_group=3, vat_payer=True).full_clean()


def test_bad_iban_reported_on_field():
    assert "iban" in _errors(_entity(iban="UA00"))


def test_db_constraints_back_up_validation(tov):
    with pytest.raises(IntegrityError), transaction.atomic():
        LegalEntity.objects.create(
            type="TOV", name="x", edrpou_or_rnokpp="123", iban=make_iban(), address="a", signer="s"
        )
    with pytest.raises(IntegrityError), transaction.atomic():
        LegalEntity.objects.create(
            type="FOP",
            name="x",
            edrpou_or_rnokpp=FOP_CODE,
            fop_group=None,
            iban=make_iban(),
            address="a",
            signer="s",
        )


# --- default entity ---------------------------------------------------------------------------


def test_first_active_entity_becomes_default(tov):
    assert tov.is_default


def test_exactly_one_default_switch_is_atomic_and_journaled(tov, fop, owner):
    assert LegalEntity.objects.filter(is_default=True).count() == 1
    fop.is_default = True
    with audit_context(user=owner, source=AuditSource.MANUAL, reason="switch"):
        fop.full_clean()
        fop.save()
    tov.refresh_from_db()
    assert fop.is_default and not tov.is_default
    assert LegalEntity.objects.filter(is_default=True).count() == 1
    entries = AuditLog.objects.filter(field="is_default").order_by("id")
    unset = entries.get(object_id=str(tov.pk), new_value=False)
    assert unset.user == owner and unset.source == AuditSource.MANUAL


def test_cannot_unset_the_only_default(tov):
    tov.is_default = False
    assert "is_default" in _errors(tov)


def test_default_must_be_active(tov):
    tov.active = False
    assert "active" in _errors(tov)
    with pytest.raises(IntegrityError), transaction.atomic():
        LegalEntity._base_manager.filter(pk=tov.pk).update(active=False)


def test_partial_unique_index_on_default(tov, fop):
    with pytest.raises(IntegrityError), transaction.atomic():
        LegalEntity._base_manager.filter(pk=fop.pk).update(is_default=True)


def test_inactive_entity_is_not_auto_default(db):
    entity = make_entity(active=False)
    assert not entity.is_default


def test_save_with_update_fields_skips_default_logic(tov):
    tov.name = "Нова назва"
    tov.save(update_fields=["name", "updated_at"])
    tov.refresh_from_db()
    assert tov.name == "Нова назва" and tov.is_default


# --- deletion protection, repr ----------------------------------------------------------------


def test_entities_are_never_deleted(tov):
    with pytest.raises(ValidationError):
        tov.delete()
    with pytest.raises(ValidationError):
        LegalEntity.objects.all().delete()
    assert LegalEntity.objects.filter(pk=tov.pk).exists()


def test_account_protects_entity(kasa_account):
    from django.db.models import ProtectedError
    from django.db.models.deletion import Collector

    with pytest.raises(ProtectedError):
        Collector(using="default").collect([kasa_account.legal_entity])


def test_repr_and_str_never_contain_secrets(kasa_account, np_account):
    for obj in (kasa_account, np_account, kasa_account.legal_entity):
        assert KASA_TOKEN not in repr(obj) + str(obj)
        assert NP_API_KEY not in repr(obj) + str(obj)
    assert "LegalEntity" in repr(kasa_account.legal_entity)


# --- accounts: audit --------------------------------------------------------------------------


def test_account_secret_changes_are_journaled_as_marker(tov, owner):
    with audit_context(user=owner, source=AuditSource.MANUAL, reason="setup"):
        account = KasaAccount(legal_entity=tov, cash_register_id="4000000001")
        account.set_token(KASA_TOKEN)
        account.save()
        account.set_token(KASA_TOKEN + "-new")
        account.save()
    rows = AuditLog.objects.for_object(account).filter(field="token")
    assert rows.count() == 2
    assert {r.new_value for r in rows} == {SENSITIVE_MARKER}
    assert all(r.old_value is None and r.user == owner for r in rows)
    dump = repr(list(AuditLog.objects.values()))
    assert KASA_TOKEN not in dump


def test_np_phone_is_marker_only(np_account, owner):
    np_account.sender_phone = "380630000001"
    with audit_context(user=owner, source=AuditSource.MANUAL, reason="phone"):
        np_account.save()
    row = AuditLog.objects.for_object(np_account).get(field="sender_phone")
    assert row.new_value == SENSITIVE_MARKER
    assert "380630000001" not in repr(list(AuditLog.objects.values()))


def test_check_fields_are_not_journaled(np_account):
    from apps.entities.connection_check import CheckResult, CheckStatus

    before = AuditLog.objects.count()
    np_account.mark_check_pending()
    assert np_account.check_pending and not np_account.check_is_stale
    np_account.record_check(CheckResult(CheckStatus.OK, "ok", {"senders": []}))
    assert AuditLog.objects.count() == before


def test_stale_pending_check(np_account):
    from datetime import timedelta

    from django.utils import timezone

    np_account.mark_check_pending()
    np_account.last_check_at = timezone.now() - timedelta(minutes=10)
    assert np_account.check_is_stale


def test_clear_secrets(kasa_account, np_account):
    kasa_account.clear_token()
    kasa_account.save()
    np_account.clear_api_key()
    np_account.save()
    kasa_account.refresh_from_db()
    np_account.refresh_from_db()
    assert not kasa_account.has_token and not np_account.has_api_key


def test_np_clean_normalises_phone(np_account):
    np_account.sender_phone = "063 000 00 01"
    np_account.full_clean()
    assert np_account.sender_phone == "380630000001"


def test_account_querysets_fail_closed(kasa_account, np_account, users_by_role):
    from apps.core.roles import Role

    for role, user in users_by_role.items():
        expected = 1 if role == Role.OWNER else 0
        assert KasaAccount.objects.for_user(user).count() == expected
        assert NovaPoshtaAccount.objects.for_user(user).count() == expected
        assert LegalEntity.objects.for_user(user).count() == expected
    assert LegalEntity.objects.active().count() == 1
