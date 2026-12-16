"""Settings screens: capability matrix, write-only secrets, audit, HTMX connection checks."""

import json
import logging

import httpx
import pytest
from django.urls import reverse

from apps.core.audit import SENSITIVE_MARKER, AuditSource
from apps.core.models import AuditLog
from apps.core.roles import Role
from apps.entities.models import KasaAccount, LegalEntity, NovaPoshtaAccount
from apps.integrations.novaposhta.client import API_URL as NP_URL
from apps.integrations.vchasno_kasa.client import EXECUTE_URL as KASA_URL

from .conftest import FOP_CODE, KASA_TOKEN, NP_API_KEY, TOV_CODE, load_fixture, make_iban

pytestmark = pytest.mark.django_db

NEW_KASA_TOKEN = "kasa-NEW-token-91b2c3d4e5"
NEW_NP_KEY = "np-NEW-apikey-a1b2c3d4e5"
SECRETS = (KASA_TOKEN, NP_API_KEY, NEW_KASA_TOKEN, NEW_NP_KEY)


def _entity_post(**overrides):
    data = {
        "type": "FOP",
        "name": "ФОП Новий",
        "edrpou_or_rnokpp": "3333 3333 33",
        "vat_payer": "",
        "fop_group": "2",
        "iban": " ".join(
            make_iban("3052990000026009999999999")[i : i + 4] for i in range(0, 29, 4)
        ),
        "address": "м. Київ",
        "signer": "ФОП Новий Н. Н.",
        "active": "on",
    }
    data.update(overrides)
    return {k: v for k, v in data.items() if v != ""}


def _urls(entity):
    pk = entity.pk
    return {
        "list": reverse("entities:list"),
        "create": reverse("entities:create"),
        "edit": reverse("entities:edit", args=[pk]),
        "kasa": reverse("entities:kasa", args=[pk]),
        "novaposhta": reverse("entities:novaposhta", args=[pk]),
        "kasa_check": reverse("entities:kasa_check", args=[pk]),
        "kasa_check_status": reverse("entities:kasa_check_status", args=[pk]),
        "novaposhta_check": reverse("entities:novaposhta_check", args=[pk]),
        "novaposhta_check_status": reverse("entities:novaposhta_check_status", args=[pk]),
        "select_sender": reverse("entities:novaposhta_select_sender", args=[pk]),
    }


GET_VIEWS = [
    "list",
    "create",
    "edit",
    "kasa",
    "novaposhta",
    "kasa_check_status",
    "novaposhta_check_status",
]
POST_VIEWS = [
    "create",
    "edit",
    "kasa",
    "novaposhta",
    "kasa_check",
    "novaposhta_check",
    "select_sender",
]


def _assert_no_secrets(content: bytes | str):
    text = content.decode() if isinstance(content, bytes) else content
    for secret in SECRETS:
        assert secret not in text


# --- capability matrix -------------------------------------------------------------------------


@pytest.mark.parametrize("role", [Role.MANAGER, Role.ACCOUNTANT])
@pytest.mark.parametrize("name", GET_VIEWS)
def test_get_forbidden_without_capability(
    client, users_by_role, kasa_account, np_account, role, name
):
    client.force_login(users_by_role[role])
    response = client.get(_urls(kasa_account.legal_entity)[name])
    assert response.status_code == 403
    _assert_no_secrets(response.content)


@pytest.mark.parametrize("role", [Role.MANAGER, Role.ACCOUNTANT])
@pytest.mark.parametrize("name", POST_VIEWS)
def test_post_forbidden_without_capability(
    client, users_by_role, kasa_account, np_account, role, name, respx_mock, celery_eager
):
    entity = kasa_account.legal_entity
    client.force_login(users_by_role[role])
    before = AuditLog.objects.count()
    payload = {**_entity_post(), "secret": NEW_KASA_TOKEN, "cash_register_id": "1", "ref": "x"}
    response = client.post(_urls(entity)[name], payload)
    assert response.status_code == 403
    _assert_no_secrets(response.content)
    assert AuditLog.objects.count() == before
    assert not respx_mock.calls
    kasa_account.refresh_from_db()
    assert kasa_account.token == KASA_TOKEN
    assert LegalEntity.objects.count() == 1


@pytest.mark.parametrize("name", GET_VIEWS)
def test_anonymous_redirected_to_login(client, kasa_account, name):
    response = client.get(_urls(kasa_account.legal_entity)[name])
    assert response.status_code == 302 and response["Location"].startswith("/login/")


@pytest.mark.parametrize("name", ["list", "create", "edit", "kasa", "novaposhta"])
def test_owner_can_open(client, owner, kasa_account, np_account, name):
    client.force_login(owner)
    response = client.get(_urls(kasa_account.legal_entity)[name])
    assert response.status_code == 200
    _assert_no_secrets(response.content)


def test_unknown_entity_is_404(client, owner, db):
    client.force_login(owner)
    assert client.get(reverse("entities:kasa", args=[999])).status_code == 404


def test_nav_link_only_for_capability(client, owner, manager, accountant):
    for user, visible in ((owner, True), (manager, False), (accountant, False)):
        client.force_login(user)
        content = client.get(reverse("dashboard")).content.decode()
        assert (reverse("entities:list") in content) is visible


def test_list_shows_entities_and_account_state(client, owner, kasa_account, fop):
    client.force_login(owner)
    content = client.get(reverse("entities:list")).content.decode()
    assert TOV_CODE in content and FOP_CODE in content
    assert "за замовчуванням" in content and "не налаштовано" in content
    _assert_no_secrets(content)


# --- legal entity create / edit ----------------------------------------------------------------


def test_create_entity_normalises_and_journals(client, owner, tov):
    client.force_login(owner)
    response = client.post(reverse("entities:create"), _entity_post())
    assert response.status_code == 302
    entity = LegalEntity.objects.get(edrpou_or_rnokpp="3333333333")
    assert entity.iban == make_iban("3052990000026009999999999")
    assert entity.fop_group == 2 and not entity.is_default
    rows = AuditLog.objects.for_object(entity)
    assert rows.filter(field="name").exists()
    assert {r.source for r in rows} == {AuditSource.MANUAL}
    assert {r.user_id for r in rows} == {owner.pk}
    assert {r.reason for r in rows} == {"Налаштування юрособи"}


def test_create_entity_validation_errors_shown(client, owner, db):
    client.force_login(owner)
    response = client.post(
        reverse("entities:create"),
        _entity_post(edrpou_or_rnokpp="123", iban="UA00", fop_group="2", vat_payer="on"),
    )
    assert response.status_code == 200
    content = response.content.decode()
    assert "РНОКПП ФОП — рівно 10 цифр." in content
    assert "IBAN має бути український" in content
    assert "не може бути платником ПДВ" in content
    assert not LegalEntity.objects.exists()


def test_switch_default_via_form(client, owner, tov, fop):
    client.force_login(owner)
    data = _entity_post(
        name=fop.name,
        edrpou_or_rnokpp=fop.edrpou_or_rnokpp,
        fop_group="3",
        iban=fop.iban,
        is_default="on",
    )
    assert client.post(reverse("entities:edit", args=[fop.pk]), data).status_code == 302
    fop.refresh_from_db()
    tov.refresh_from_db()
    assert fop.is_default and not tov.is_default


# --- secret-bearing forms ----------------------------------------------------------------------


def test_kasa_create_secret_write_only(client, owner, tov, caplog):
    caplog.set_level(logging.DEBUG)
    client.force_login(owner)
    url = reverse("entities:kasa", args=[tov.pk])
    # token required on first save
    response = client.post(url, {"cash_register_id": "4000000001"})
    assert response.status_code == 200 and "Вставте токен каси" in response.content.decode()

    response = client.post(
        url, {"cash_register_id": "4000 0000 01", "secret": NEW_KASA_TOKEN, "test_mode": "on"}
    )
    assert response.status_code == 302
    account = KasaAccount.objects.get(legal_entity=tov)
    assert account.token == NEW_KASA_TOKEN and account.cash_register_id == "4000000001"
    assert account.token_updated_at is not None

    page = client.get(url).content.decode()
    _assert_no_secrets(page)
    assert "Збережено" in page and "Замінити токен" in page
    assert 'value="' + NEW_KASA_TOKEN not in page

    token_rows = AuditLog.objects.for_object(account).filter(field="token")
    assert [r.new_value for r in token_rows] == [SENSITIVE_MARKER]
    assert token_rows[0].user == owner and token_rows[0].source == AuditSource.MANUAL
    _assert_no_secrets(json.dumps(list(AuditLog.objects.values("old_value", "new_value"))))
    _assert_no_secrets(caplog.text)


def test_invalid_post_never_echoes_secret(client, owner, kasa_account):
    client.force_login(owner)
    response = client.post(
        reverse("entities:kasa", args=[kasa_account.legal_entity_id]),
        {"cash_register_id": "abc", "secret": NEW_KASA_TOKEN},
    )
    assert response.status_code == 200
    assert "лише цифри" in response.content.decode()
    _assert_no_secrets(response.content)
    kasa_account.refresh_from_db()
    assert kasa_account.token == KASA_TOKEN


def test_empty_secret_keeps_existing(client, owner, kasa_account):
    client.force_login(owner)
    last_id = AuditLog.objects.order_by("-id").values_list("id", flat=True).first() or 0
    response = client.post(
        reverse("entities:kasa", args=[kasa_account.legal_entity_id]),
        {"cash_register_id": "4000000001", "secret": ""},
    )
    assert response.status_code == 302
    kasa_account.refresh_from_db()
    assert kasa_account.token == KASA_TOKEN
    assert not AuditLog.objects.filter(field="token", id__gt=last_id).exists()


def test_replace_and_clear_secret(client, owner, kasa_account):
    client.force_login(owner)
    url = reverse("entities:kasa", args=[kasa_account.legal_entity_id])
    client.post(url, {"cash_register_id": "4000000001", "secret": NEW_KASA_TOKEN})
    kasa_account.refresh_from_db()
    assert kasa_account.token == NEW_KASA_TOKEN

    response = client.post(
        url, {"cash_register_id": "4000000001", "secret": "x1", "clear_secret": "on"}
    )
    assert "Оберіть одне" in response.content.decode()

    client.post(url, {"cash_register_id": "4000000001", "clear_secret": "on"})
    kasa_account.refresh_from_db()
    assert kasa_account.token == ""
    page = client.get(url).content.decode()
    assert "Ще не збережено" in page


def test_secret_with_whitespace_rejected(client, owner, kasa_account):
    client.force_login(owner)
    response = client.post(
        reverse("entities:kasa", args=[kasa_account.legal_entity_id]),
        {"cash_register_id": "4000000001", "secret": "abc def"},
    )
    assert "не повинно містити пробілів" in response.content.decode()


def test_np_settings_save(client, owner, tov):
    client.force_login(owner)
    url = reverse("entities:novaposhta", args=[tov.pk])
    response = client.post(
        url,
        {
            "secret": NEW_NP_KEY,
            "sender_phone": "+38 063 000 00 01",
            "sender_contact_ref": "00000000-0000-0000-0000-00000000b001",
            "sender_ref": "bad",
        },
    )
    assert response.status_code == 200 and "Ref Нової пошти" in response.content.decode()
    response = client.post(
        url,
        {
            "secret": NEW_NP_KEY,
            "sender_phone": "+38 063 000 00 01",
            "sender_contact_ref": "00000000-0000-0000-0000-00000000b001",
        },
    )
    assert response.status_code == 302
    account = NovaPoshtaAccount.objects.get(legal_entity=tov)
    assert account.api_key == NEW_NP_KEY and account.sender_phone == "380630000001"
    _assert_no_secrets(client.get(url).content)
    phone_row = AuditLog.objects.for_object(account).get(field="sender_phone")
    assert phone_row.new_value == SENSITIVE_MARKER


# --- connection checks (Celery eager + respx) --------------------------------------------------


def test_kasa_check_end_to_end_htmx(client, owner, kasa_account, celery_eager, respx_mock, caplog):
    caplog.set_level(logging.DEBUG)
    route = respx_mock.post(KASA_URL).mock(
        return_value=httpx.Response(200, json=load_fixture("vchasno_kasa/task18_success.json"))
    )
    client.force_login(owner)
    urls = _urls(kasa_account.legal_entity)
    response = client.post(urls["kasa_check"], headers={"HX-Request": "true"})
    assert response.status_code == 200
    content = response.content.decode()
    assert 'id="check-kasa"' in content and "Підключення працює" in content
    assert "4000000001" in content and "фіскальна" in content
    assert "hx-trigger" not in content  # finished: no more polling
    assert json.loads(route.calls.last.request.content) == {"fiscal": {"task": 18}}
    _assert_no_secrets(content)
    _assert_no_secrets(caplog.text)

    status = client.get(urls["kasa_check_status"]).content.decode()
    assert "Підключення працює" in status


def test_kasa_check_without_htmx_redirects(client, owner, kasa_account, celery_eager, respx_mock):
    respx_mock.post(KASA_URL).mock(return_value=httpx.Response(401))
    client.force_login(owner)
    urls = _urls(kasa_account.legal_entity)
    response = client.post(urls["kasa_check"])
    assert response.status_code == 302 and response["Location"] == urls["kasa"]
    page = client.get(urls["kasa"]).content.decode()
    assert "Вчасно.Каса не прийняла токен" in page
    _assert_no_secrets(page)


def test_pending_check_polls(client, owner, kasa_account, monkeypatch):
    from apps.integrations.vchasno_kasa import tasks

    sent = []
    monkeypatch.setattr(tasks.check_kasa_connection, "delay", lambda *a, **k: sent.append(a))
    client.force_login(owner)
    urls = _urls(kasa_account.legal_entity)
    content = client.post(urls["kasa_check"], headers={"HX-Request": "true"}).content.decode()
    assert sent == [(kasa_account.pk,)]  # only the primary key goes to the broker
    assert f'hx-get="{urls["kasa_check_status"]}"' in content and "every 2s" in content
    assert "Перевіряється" in content


def test_check_without_secret_does_not_enqueue(client, owner, kasa_account, monkeypatch):
    from apps.integrations.vchasno_kasa import tasks

    kasa_account.clear_token()
    kasa_account.save()
    monkeypatch.setattr(
        tasks.check_kasa_connection, "delay", lambda *a, **k: pytest.fail("must not enqueue")
    )
    client.force_login(owner)
    content = client.post(
        _urls(kasa_account.legal_entity)["kasa_check"], headers={"HX-Request": "true"}
    ).content.decode()
    assert "Спершу збережіть токен каси" in content


def test_check_before_account_exists(client, owner, tov):
    client.force_login(owner)
    urls = _urls(tov)
    assert client.post(urls["kasa_check"]).status_code == 400
    assert client.get(urls["novaposhta_check_status"]).status_code == 400
    assert client.post(urls["select_sender"], {"ref": "x"}).status_code == 400


def test_np_check_and_select_sender(client, owner, np_account, celery_eager, respx_mock):
    respx_mock.post(NP_URL).mock(
        return_value=httpx.Response(
            200, json=load_fixture("novaposhta/getCounterparties_sender_success.json")
        )
    )
    client.force_login(owner)
    urls = _urls(np_account.legal_entity)
    content = client.post(urls["novaposhta_check"], headers={"HX-Request": "true"}).content.decode()
    assert "Відправників у кабінеті: 2" in content
    assert "ТОВ ТЕСТОВИЙ ВІДПРАВНИК" in content and "Обрати" in content
    _assert_no_secrets(content)

    ref = "00000000-0000-0000-0000-00000000a001"
    assert client.post(urls["select_sender"], {"ref": ref}).status_code == 302
    np_account.refresh_from_db()
    assert np_account.sender_ref == ref
    assert np_account.sender_description == "ТОВ ТЕСТОВИЙ ВІДПРАВНИК"
    row = AuditLog.objects.for_object(np_account).get(field="sender_ref")
    assert row.user == owner and row.reason.startswith("Обрано відправника")

    page = client.get(urls["novaposhta"]).content.decode()
    assert "Обраний відправник: ТОВ ТЕСТОВИЙ ВІДПРАВНИК" in page and "обрано" in page

    client.post(urls["select_sender"], {"ref": "00000000-0000-0000-0000-000000000000"})
    np_account.refresh_from_db()
    assert np_account.sender_ref == ref  # unknown ref ignored


def test_np_form_sender_ref_description_from_check(client, owner, np_account):
    np_account.last_check_details = {
        "senders": [{"ref": "00000000-0000-0000-0000-00000000a009", "description": "Склад"}]
    }
    np_account.save(update_fields=["last_check_details"])
    client.force_login(owner)
    client.post(
        reverse("entities:novaposhta", args=[np_account.legal_entity_id]),
        {"sender_ref": "00000000-0000-0000-0000-00000000a009"},
    )
    np_account.refresh_from_db()
    assert np_account.sender_description == "Склад"


def test_admin_never_shows_secrets(client, owner, kasa_account, np_account):
    client.force_login(owner)
    for url in (
        reverse("admin:entities_kasaaccount_changelist"),
        reverse("admin:entities_kasaaccount_change", args=[kasa_account.pk]),
        reverse("admin:entities_novaposhtaaccount_changelist"),
        reverse("admin:entities_novaposhtaaccount_change", args=[np_account.pk]),
        reverse("admin:entities_legalentity_changelist"),
        reverse("admin:entities_legalentity_change", args=[kasa_account.legal_entity_id]),
    ):
        response = client.get(url)
        assert response.status_code == 200, url
        _assert_no_secrets(response.content)
    assert (
        client.post(
            reverse("admin:entities_kasaaccount_change", args=[kasa_account.pk]), {"token": "x"}
        ).status_code
        == 403
    )
