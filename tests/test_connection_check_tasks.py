"""Connection-check Celery tasks end to end (eager Celery + respx mocks)."""

import logging

import httpx
import pytest

from apps.entities.connection_check import CheckStatus
from apps.integrations.novaposhta.client import API_URL as NP_URL
from apps.integrations.novaposhta.tasks import check_novaposhta_connection
from apps.integrations.vchasno_kasa.client import EXECUTE_URL as KASA_URL
from apps.integrations.vchasno_kasa.tasks import check_kasa_connection

from .conftest import KASA_TOKEN, NP_API_KEY, load_fixture

pytestmark = pytest.mark.django_db

NP_OK = "novaposhta/getCounterparties_sender_success.json"


def _kasa(respx_mock, fixture="vchasno_kasa/task18_success.json", **override):
    payload = load_fixture(fixture)
    payload["info"] = {**payload.get("info", {}), **override}
    return respx_mock.post(KASA_URL).mock(return_value=httpx.Response(200, json=payload))


def test_kasa_task_ok(kasa_account, respx_mock, celery_eager, caplog):
    caplog.set_level(logging.DEBUG)
    _kasa(respx_mock)
    result = check_kasa_connection.delay(kasa_account.pk)
    assert result.get() == "ok"
    kasa_account.refresh_from_db()
    assert kasa_account.last_check_status == CheckStatus.OK
    assert kasa_account.last_check_at is not None
    assert "Каса ФН 4000000001 (фіскальна)" in kasa_account.last_check_message
    assert kasa_account.last_check_details["fisid"] == "4000000001"
    assert KASA_TOKEN not in caplog.text
    assert KASA_TOKEN not in str(kasa_account.last_check_details)


def test_task_args_and_result_carry_no_secret(kasa_account, np_account, celery_eager, respx_mock):
    _kasa(respx_mock)
    respx_mock.post(NP_URL).mock(return_value=httpx.Response(200, json=load_fixture(NP_OK)))
    for task, account in (
        (check_kasa_connection, kasa_account),
        (check_novaposhta_connection, np_account),
    ):
        signature = task.s(account.pk)
        assert signature.args == (account.pk,) and not signature.kwargs
        result = signature.apply()
        dump = repr(signature) + repr(result.args) + repr(result.kwargs) + repr(result.result)
        assert KASA_TOKEN not in dump and NP_API_KEY not in dump


@pytest.mark.parametrize(
    ("override", "test_mode", "expected"),
    [
        ({"fisid": "4000000999"}, False, "не збігається з указаним"),
        ({"edrpou": "99999999"}, False, "токен каси іншої юрособи"),
        ({"isFis": 0}, False, "тестова (нефіскальна) каса"),
        ({}, True, "фіскальна (бойова) каса"),
    ],
)
def test_kasa_task_warnings(kasa_account, respx_mock, celery_eager, override, test_mode, expected):
    kasa_account.test_mode = test_mode
    kasa_account.save()
    _kasa(respx_mock, **override)
    assert check_kasa_connection.delay(kasa_account.pk).get() == "warning"
    kasa_account.refresh_from_db()
    assert any(expected in w for w in kasa_account.last_check_details["warnings"])


def test_kasa_api_warnings_are_shown(kasa_account, respx_mock, celery_eager):
    payload = {**load_fixture("vchasno_kasa/task18_success.json"), "warnings": ["увага X"]}
    respx_mock.post(KASA_URL).mock(return_value=httpx.Response(200, json=payload))
    check_kasa_connection.delay(kasa_account.pk).get()
    kasa_account.refresh_from_db()
    assert kasa_account.last_check_details["warnings"] == ["Попередження Вчасно.Каса: увага X"]


@pytest.mark.parametrize(
    ("response", "message"),
    [
        (httpx.Response(401), "не прийняла токен"),
        (httpx.Response(200, json=load_fixture("vchasno_kasa/task18_error.json")), "1020"),
        (httpx.Response(503), "тимчасово недоступний"),
    ],
)
def test_kasa_task_errors(kasa_account, respx_mock, celery_eager, no_sleep, response, message):
    respx_mock.post(KASA_URL).mock(return_value=response)
    assert check_kasa_connection.delay(kasa_account.pk).get() == "error"
    kasa_account.refresh_from_db()
    assert kasa_account.last_check_status == CheckStatus.ERROR
    assert message in kasa_account.last_check_message
    assert KASA_TOKEN not in kasa_account.last_check_message


def test_kasa_task_timeout_and_network(kasa_account, respx_mock, celery_eager, no_sleep):
    respx_mock.post(KASA_URL).mock(side_effect=httpx.ReadTimeout("t"))
    check_kasa_connection.delay(kasa_account.pk).get()
    kasa_account.refresh_from_db()
    assert "25 секунд" in kasa_account.last_check_message
    assert kasa_account.last_check_details == {"kind": "timeout"}


def test_unexpected_crash_is_reported_plainly(kasa_account, celery_eager, monkeypatch, caplog):
    from apps.integrations.vchasno_kasa import tasks

    def boom(self):
        raise RuntimeError(f"leak {KASA_TOKEN}")

    monkeypatch.setattr(tasks.VchasnoKasaClient, "get_prro_status", boom)
    assert check_kasa_connection.delay(kasa_account.pk).get() == "error"
    kasa_account.refresh_from_db()
    assert "Непередбачена помилка" in kasa_account.last_check_message
    assert KASA_TOKEN not in caplog.text and "RuntimeError" in caplog.text


def test_missing_account(celery_eager, db):
    assert check_kasa_connection.delay(123456).get() == "missing"
    assert check_novaposhta_connection.delay(123456).get() == "missing"


def test_np_task_ok_with_matching_code(np_account, respx_mock, celery_eager, caplog):
    caplog.set_level(logging.DEBUG)
    respx_mock.post(NP_URL).mock(return_value=httpx.Response(200, json=load_fixture(NP_OK)))
    assert check_novaposhta_connection.delay(np_account.pk).get() == "ok"
    np_account.refresh_from_db()
    senders = np_account.senders_from_check
    assert [s["code_matches"] for s in senders] == [True, False]
    assert NP_API_KEY not in caplog.text and NP_API_KEY not in str(np_account.last_check_details)


def test_np_task_warns_on_foreign_code_and_unknown_sender(fop, respx_mock, celery_eager):
    from apps.entities.models import NovaPoshtaAccount

    account = NovaPoshtaAccount(legal_entity=fop, sender_ref="00000000-0000-0000-0000-0000000000ff")
    account.set_api_key(NP_API_KEY)
    account.save()
    respx_mock.post(NP_URL).mock(return_value=httpx.Response(200, json=load_fixture(NP_OK)))
    assert check_novaposhta_connection.delay(account.pk).get() == "warning"
    account.refresh_from_db()
    warnings = account.last_check_details["warnings"]
    assert any("іншої юрособи" in w for w in warnings)
    assert any("Збереженого відправника немає" in w for w in warnings)


def test_np_task_warns_on_empty_cabinet(np_account, respx_mock, celery_eager):
    respx_mock.post(NP_URL).mock(
        return_value=httpx.Response(200, json={**load_fixture(NP_OK), "data": []})
    )
    assert check_novaposhta_connection.delay(np_account.pk).get() == "warning"
    np_account.refresh_from_db()
    assert "немає жодного відправника" in np_account.last_check_details["warnings"][0]


def test_np_task_errors(np_account, respx_mock, celery_eager, no_sleep):
    respx_mock.post(NP_URL).mock(
        return_value=httpx.Response(
            200, json=load_fixture("novaposhta/getCounterparties_error.json")
        )
    )
    assert check_novaposhta_connection.delay(np_account.pk).get() == "error"
    np_account.refresh_from_db()
    assert "не прийняла API-ключ" in np_account.last_check_message
    assert NP_API_KEY not in np_account.last_check_message


def test_np_task_crash(np_account, celery_eager, monkeypatch):
    from apps.integrations.novaposhta import tasks

    monkeypatch.setattr(
        tasks.NovaPoshtaClient,
        "get_sender_counterparties",
        lambda self: (_ for _ in ()).throw(ValueError("x")),
    )
    assert check_novaposhta_connection.delay(np_account.pk).get() == "error"


def test_np_task_without_key(np_account, celery_eager, respx_mock):
    np_account.clear_api_key()
    np_account.save()
    check_novaposhta_connection.delay(np_account.pk).get()
    np_account.refresh_from_db()
    assert "API-ключ Нової пошти не збережено" in np_account.last_check_message
    assert not respx_mock.calls


def test_tasks_registered_under_stable_names():
    from config.celery import app

    app.loader.import_default_modules()
    assert "integrations.vchasno_kasa.check_connection" in app.tasks
    assert "integrations.novaposhta.check_connection" in app.tasks
