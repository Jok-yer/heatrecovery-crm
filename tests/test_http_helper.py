"""Streaming download helper used by the catalog import."""

import io

import httpx
import pytest

from apps.integrations.http import HttpFailure, download_to_file

URL = "https://feeds.example.invalid/f?key=TOPSECRET"
TIMEOUT = httpx.Timeout(5.0)


def get(**kwargs):
    out = io.BytesIO()
    size = download_to_file(URL, out, max_bytes=1000, timeout=TIMEOUT, label="t", **kwargs)
    return size, out.getvalue()


def test_ok(respx_mock):
    respx_mock.get(URL).mock(return_value=httpx.Response(200, content=b"abc"))
    assert get() == (3, b"abc")


def test_redirect_is_followed(respx_mock):
    respx_mock.get(URL).mock(
        return_value=httpx.Response(302, headers={"location": "https://cdn.example.invalid/x"})
    )
    respx_mock.get("https://cdn.example.invalid/x").mock(
        return_value=httpx.Response(200, content=b"x")
    )
    assert get() == (1, b"x")


def test_redirect_loop_is_a_client_error(respx_mock):
    respx_mock.get(URL).mock(return_value=httpx.Response(302, headers={"location": URL}))
    with pytest.raises(HttpFailure) as exc:
        get()
    assert exc.value.kind == "client"


def test_too_large_by_header_and_by_stream(respx_mock):
    respx_mock.get(URL).mock(
        return_value=httpx.Response(200, headers={"content-length": "5000"}, content=b"x")
    )
    with pytest.raises(HttpFailure) as exc:
        get()
    assert exc.value.kind == "too_large"
    respx_mock.get(URL).mock(return_value=httpx.Response(200, content=b"x" * 2000))
    with pytest.raises(HttpFailure) as exc:
        get()
    assert exc.value.kind == "too_large"


def test_4xx_not_retried_5xx_retried(respx_mock, no_sleep):
    route = respx_mock.get(URL).mock(return_value=httpx.Response(403))
    with pytest.raises(HttpFailure) as exc:
        get()
    assert (exc.value.kind, exc.value.status_code, route.call_count) == ("client", 403, 1)
    calls_before = route.call_count
    route = respx_mock.get(URL).mock(return_value=httpx.Response(500))
    with pytest.raises(HttpFailure) as exc:
        get()
    assert (exc.value.kind, route.call_count - calls_before, no_sleep) == (
        "server",
        4,
        [1.0, 2.0, 4.0],
    )


def test_retry_resets_partial_output(respx_mock, no_sleep):
    respx_mock.get(URL).mock(
        side_effect=[httpx.ReadTimeout("t"), httpx.Response(200, content=b"ok")]
    )
    assert get() == (2, b"ok")


def test_overall_deadline(respx_mock):
    respx_mock.get(URL).mock(return_value=httpx.Response(200, content=b"abc"))
    with pytest.raises(HttpFailure) as exc:
        get(deadline=-1)
    assert exc.value.kind == "timeout"


def test_url_never_logged(respx_mock, no_sleep, caplog):
    import logging

    caplog.set_level(logging.DEBUG)
    respx_mock.get(URL).mock(side_effect=httpx.ConnectError("boom"))
    with pytest.raises(HttpFailure):
        get()
    assert "TOPSECRET" not in caplog.text
