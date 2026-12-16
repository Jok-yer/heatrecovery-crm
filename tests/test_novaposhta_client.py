import json
import logging

import httpx
import pytest

from apps.integrations.errors import ErrorKind, IntegrationError
from apps.integrations.novaposhta.client import API_URL, NovaPoshtaClient

from .conftest import NP_API_KEY, load_fixture

SUCCESS = "novaposhta/getCounterparties_sender_success.json"
ERROR = "novaposhta/getCounterparties_error.json"


@pytest.fixture
def client():
    return NovaPoshtaClient(NP_API_KEY)


def test_request_follows_documented_protocol(respx_mock, client):
    route = respx_mock.post(API_URL).mock(
        return_value=httpx.Response(200, json=load_fixture(SUCCESS))
    )
    senders = client.get_sender_counterparties()
    body = json.loads(route.calls.last.request.content)
    assert body == {
        "apiKey": NP_API_KEY,
        "modelName": "Counterparty",
        "calledMethod": "getCounterparties",
        "methodProperties": {"CounterpartyProperty": "Sender"},
    }
    assert route.calls.last.request.headers["content-type"] == "application/json"
    assert [s.ref for s in senders] == [
        "00000000-0000-0000-0000-00000000a001",
        "00000000-0000-0000-0000-00000000a002",
    ]
    first = senders[0]
    assert first.edrpou == "11111118" and first.counterparty_type == "Organization"
    assert first.ownership_form == "ТОВ" and first.description == "ТОВ ТЕСТОВИЙ ВІДПРАВНИК"


def test_logical_error_with_http_200(respx_mock, client):
    respx_mock.post(API_URL).mock(return_value=httpx.Response(200, json=load_fixture(ERROR)))
    with pytest.raises(IntegrationError) as exc:
        client.get_sender_counterparties()
    assert exc.value.kind == ErrorKind.AUTH  # error text mentions the API key
    assert "Нова пошта не прийняла API-ключ" in str(exc.value)
    assert exc.value.code == "TEST0001"
    assert NP_API_KEY not in str(exc.value)


def test_logical_error_not_about_key(respx_mock, client):
    payload = {**load_fixture(ERROR), "errors": ["Something else went wrong"], "errorCodes": []}
    respx_mock.post(API_URL).mock(return_value=httpx.Response(200, json=payload))
    with pytest.raises(IntegrationError) as exc:
        client.get_sender_counterparties()
    assert exc.value.kind == ErrorKind.REJECTED
    assert "Something else went wrong" in str(exc.value)


def test_error_text_echoing_the_key_is_scrubbed(respx_mock, client):
    payload = {**load_fixture(ERROR), "errors": {"0": f"bad value {NP_API_KEY}"}}
    respx_mock.post(API_URL).mock(return_value=httpx.Response(200, json=payload))
    with pytest.raises(IntegrationError) as exc:
        client.get_sender_counterparties()
    assert NP_API_KEY not in str(exc.value) and "***" in str(exc.value)


def test_5xx_is_retried_then_succeeds(respx_mock, client, no_sleep):
    route = respx_mock.post(API_URL).mock(
        side_effect=[
            httpx.Response(502),
            httpx.Response(503),
            httpx.Response(200, json=load_fixture(SUCCESS)),
        ]
    )
    assert len(client.get_sender_counterparties()) == 2
    assert route.call_count == 3
    assert no_sleep == [1.0, 2.0]


def test_5xx_gives_up_after_three_retries(respx_mock, client, no_sleep):
    route = respx_mock.post(API_URL).mock(return_value=httpx.Response(500))
    with pytest.raises(IntegrationError) as exc:
        client.get_sender_counterparties()
    assert route.call_count == 4  # 1 attempt + 3 retries
    assert exc.value.kind == ErrorKind.SERVICE and exc.value.code == 500
    assert no_sleep == [1.0, 2.0, 4.0]


def test_timeout(respx_mock, client, no_sleep):
    respx_mock.post(API_URL).mock(side_effect=httpx.ReadTimeout("timed out"))
    with pytest.raises(IntegrationError) as exc:
        client.get_sender_counterparties()
    assert exc.value.kind == ErrorKind.TIMEOUT
    assert "не відповіла вчасно" in str(exc.value)
    assert exc.value.__cause__ is None


def test_network_error(respx_mock, client, no_sleep):
    respx_mock.post(API_URL).mock(side_effect=httpx.ConnectError("dns"))
    with pytest.raises(IntegrationError) as exc:
        client.get_sender_counterparties()
    assert exc.value.kind == ErrorKind.NETWORK


def test_logical_errors_are_not_retried(respx_mock, client, no_sleep):
    route = respx_mock.post(API_URL).mock(
        return_value=httpx.Response(200, json=load_fixture(ERROR))
    )
    with pytest.raises(IntegrationError):
        client.get_sender_counterparties()
    assert route.call_count == 1 and no_sleep == []


@pytest.mark.parametrize(
    "response",
    [httpx.Response(200, text="<html>"), httpx.Response(200, json=[1]), httpx.Response(404)],
)
def test_malformed_answers(respx_mock, client, response):
    respx_mock.post(API_URL).mock(return_value=response)
    with pytest.raises(IntegrationError) as exc:
        client.get_sender_counterparties()
    assert exc.value.kind == ErrorKind.SERVICE


def test_non_list_data_is_empty(respx_mock, client):
    respx_mock.post(API_URL).mock(
        return_value=httpx.Response(200, json={"success": True, "data": None})
    )
    assert client.get_sender_counterparties() == []


def test_only_verified_methods_allowed(respx_mock, client):
    with pytest.raises(IntegrationError) as exc:
        client.call("InternetDocument", "save", {})
    assert exc.value.kind == ErrorKind.NOT_ALLOWED
    assert not respx_mock.calls


def test_no_key_means_config_error():
    with pytest.raises(IntegrationError) as exc:
        NovaPoshtaClient("")
    assert exc.value.kind == ErrorKind.CONFIG


@pytest.mark.django_db
def test_built_from_legal_entity_only(tov, np_account, respx_mock):
    route = respx_mock.post(API_URL).mock(
        return_value=httpx.Response(200, json=load_fixture(SUCCESS))
    )
    tov.refresh_from_db()
    NovaPoshtaClient.from_legal_entity(tov).get_sender_counterparties()
    assert json.loads(route.calls.last.request.content)["apiKey"] == NP_API_KEY


@pytest.mark.django_db
def test_entity_without_account(fop):
    with pytest.raises(IntegrationError) as exc:
        NovaPoshtaClient.from_legal_entity(fop)
    assert exc.value.kind == ErrorKind.CONFIG


def test_nothing_secret_in_logs_or_repr(respx_mock, client, caplog, no_sleep):
    caplog.set_level(logging.DEBUG)
    respx_mock.post(API_URL).mock(
        side_effect=[httpx.Response(500), httpx.Response(200, json=load_fixture(SUCCESS))]
    )
    client.get_sender_counterparties()
    assert NP_API_KEY not in caplog.text
    assert "NP Counterparty.getCounterparties" in caplog.text
    assert NP_API_KEY not in repr(client)
    err = IntegrationError(ErrorKind.AUTH, "x", code=1)
    assert "auth" in repr(err)
