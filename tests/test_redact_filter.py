import logging

import pytest

from apps.core.logging import RedactFilter, redact


@pytest.mark.parametrize(
    "raw",
    [
        "+380631234567",
        "380631234567",
        "0631234567",
        "+38 063 123 45 67",
        "063-123-45-67",
        "(063) 123 45 67",
    ],
)
def test_phones_are_masked(raw):
    assert redact(f"Клієнт {raw} просить передзвонити") == "Клієнт *** просить передзвонити"


def test_non_phone_numbers_survive():
    text = "Order 12345 total 1500.50 UAH, id 1234567890123"
    assert redact(text) == text


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("token=abc123", "token=***"),
        ("api_key: SECRETVALUE", "api_key: ***"),
        ("password=hunter2&x=1", "password=***&x=1"),
        ('{"secret": "top secret value", "a": 1}', '{"secret": ***, "a": 1}'),
        ("Authorization: Bearer abc.def.ghi", "Authorization: ***"),
        ("access_token=zzz", "access_token=***"),
    ],
)
def test_secrets_are_masked(raw, expected):
    assert redact(raw) == expected


def test_filter_masks_formatted_args():
    record = logging.LogRecord(
        "t", logging.INFO, __file__, 1, "call %s with api_key=%s", ("+380501112233", "k-1"), None
    )
    assert RedactFilter().filter(record) is True
    assert record.getMessage() == "call *** with api_key=***"


def test_filter_masks_dict_args():
    record = logging.LogRecord("t", logging.INFO, __file__, 1, "%(a)s", ({"a": "token=x"},), None)
    RedactFilter().filter(record)
    assert "x" not in record.getMessage().replace("token", "")


def test_filter_installed_on_console_handler(caplog):
    from django.conf import settings

    assert settings.LOGGING["handlers"]["console"]["filters"] == ["redact"]
