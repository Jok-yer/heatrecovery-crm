import json
import logging

import httpx
import pytest

from apps.integrations.errors import ErrorKind, IntegrationError
from apps.integrations.vchasno_kasa.client import (
    EXECUTE_URL,
    TaskNotAllowedError,
    VchasnoKasaClient,
)

from .conftest import KASA_TOKEN, load_fixture

SUCCESS = "vchasno_kasa/task18_success.json"
TEST_REGISTER = "vchasno_kasa/task18_test_register.json"
ERROR = "vchasno_kasa/task18_error.json"


@pytest.fixture
def client():
    return VchasnoKasaClient(KASA_TOKEN)


def test_task18_request_follows_documented_protocol(respx_mock, client):
    route = respx_mock.post(EXECUTE_URL).mock(
        return_value=httpx.Response(200, json=load_fixture(SUCCESS))
    )
    status = client.get_prro_status()
    request = route.calls.last.request
    assert str(request.url) == "https://kasa.vchasno.ua/api/v3/fiscal/execute"
    assert request.headers["authorization"] == KASA_TOKEN  # no "Bearer"
    assert request.headers["content-type"] == "application/json"
    assert json.loads(request.content) == {"fiscal": {"task": 18}}
    assert status.fisid == "4000000001" and status.edrpou == "11111118"
    assert status.is_fiscal is True
    assert status.shift_label == "закрита" and status.online_label == "онлайн"


def test_test_register_and_open_shift(respx_mock, client):
    respx_mock.post(EXECUTE_URL).mock(
        return_value=httpx.Response(200, json=load_fixture(TEST_REGISTER))
    )
    status = client.get_prro_status()
    assert status.is_fiscal is False
    assert status.shift_label == "відкрита" and status.shift_id == "100"


@pytest.mark.parametrize("task", [0, 1, 2, 3, 10, 11, 14, 17, 19, "18", 18.0, True, None])
def test_refuses_every_task_except_18(respx_mock, client, task):
    with pytest.raises(TaskNotAllowedError) as exc:
        client.execute(task)
    assert exc.value.kind == ErrorKind.NOT_ALLOWED
    assert not respx_mock.calls  # refused before any request


def test_logical_error_res_nonzero(respx_mock, client):
    respx_mock.post(EXECUTE_URL).mock(return_value=httpx.Response(200, json=load_fixture(ERROR)))
    with pytest.raises(IntegrationError) as exc:
        client.get_prro_status()
    assert exc.value.kind == ErrorKind.REJECTED and exc.value.code == 1020
    message = str(exc.value)
    assert "1020" in message and "не активна" in message
    assert "ручне виправлення" in message  # res_action 3


def test_unknown_res_uses_errortxt_and_scrubs_token(respx_mock, client):
    payload = {
        **load_fixture(ERROR),
        "res": 1001,
        "res_action": 1,
        "errortxt": f"bad input near {KASA_TOKEN}",
        "error_extra": "field X",
    }
    respx_mock.post(EXECUTE_URL).mock(return_value=httpx.Response(200, json=payload))
    with pytest.raises(IntegrationError) as exc:
        client.get_prro_status()
    message = str(exc.value)
    assert KASA_TOKEN not in message and "***" in message
    assert "Деталі: field X" in message and "Спробуйте ще раз" in message


def test_401_means_wrong_token(respx_mock, client, no_sleep):
    route = respx_mock.post(EXECUTE_URL).mock(return_value=httpx.Response(401))
    with pytest.raises(IntegrationError) as exc:
        client.get_prro_status()
    assert exc.value.kind == ErrorKind.AUTH and route.call_count == 1
    assert "токен" in str(exc.value)


def test_5xx_retried_three_times(respx_mock, client, no_sleep):
    route = respx_mock.post(EXECUTE_URL).mock(return_value=httpx.Response(503))
    with pytest.raises(IntegrationError) as exc:
        client.get_prro_status()
    assert route.call_count == 4 and no_sleep == [1.0, 2.0, 4.0]
    assert exc.value.kind == ErrorKind.SERVICE


def test_5xx_then_success(respx_mock, client, no_sleep):
    respx_mock.post(EXECUTE_URL).mock(
        side_effect=[httpx.Response(500), httpx.Response(200, json=load_fixture(SUCCESS))]
    )
    assert client.get_prro_status().fisid == "4000000001"


def test_timeout(respx_mock, client, no_sleep):
    route = respx_mock.post(EXECUTE_URL).mock(side_effect=httpx.ConnectTimeout("slow"))
    with pytest.raises(IntegrationError) as exc:
        client.get_prro_status()
    assert exc.value.kind == ErrorKind.TIMEOUT and route.call_count == 4
    assert "25 секунд" in str(exc.value)


def test_network_error(respx_mock, client, no_sleep):
    respx_mock.post(EXECUTE_URL).mock(side_effect=httpx.ConnectError("refused"))
    with pytest.raises(IntegrationError) as exc:
        client.get_prro_status()
    assert exc.value.kind == ErrorKind.NETWORK


@pytest.mark.parametrize(
    "response",
    [
        httpx.Response(200, text="not json"),
        httpx.Response(200, json={"no": "res"}),
        httpx.Response(403),
    ],
)
def test_malformed_answers(respx_mock, client, response):
    respx_mock.post(EXECUTE_URL).mock(return_value=response)
    with pytest.raises(IntegrationError) as exc:
        client.get_prro_status()
    assert exc.value.kind == ErrorKind.SERVICE


def test_warnings_and_missing_info(respx_mock, client):
    payload = {**load_fixture(SUCCESS), "warnings": "одне попередження", "info": None}
    respx_mock.post(EXECUTE_URL).mock(return_value=httpx.Response(200, json=payload))
    status = client.get_prro_status()
    assert status.warnings == ["одне попередження"]
    assert status.is_fiscal is None and status.shift_label == "невідомо"


def test_no_token_means_config_error():
    with pytest.raises(IntegrationError) as exc:
        VchasnoKasaClient("")
    assert exc.value.kind == ErrorKind.CONFIG


@pytest.mark.django_db
def test_built_from_legal_entity_only(tov, kasa_account, respx_mock):
    route = respx_mock.post(EXECUTE_URL).mock(
        return_value=httpx.Response(200, json=load_fixture(SUCCESS))
    )
    tov.refresh_from_db()
    VchasnoKasaClient.from_legal_entity(tov).get_prro_status()
    assert route.calls.last.request.headers["authorization"] == KASA_TOKEN


@pytest.mark.django_db
def test_entity_without_account(fop):
    with pytest.raises(IntegrationError) as exc:
        VchasnoKasaClient.from_legal_entity(fop)
    assert exc.value.kind == ErrorKind.CONFIG


def test_nothing_secret_in_logs_or_repr(respx_mock, client, caplog, no_sleep):
    caplog.set_level(logging.DEBUG)
    respx_mock.post(EXECUTE_URL).mock(
        side_effect=[httpx.ReadTimeout("t"), httpx.Response(200, json=load_fixture(SUCCESS))]
    )
    client.get_prro_status()
    assert KASA_TOKEN not in caplog.text
    assert "Vchasno.Kasa task 18" in caplog.text
    assert KASA_TOKEN not in repr(client)
