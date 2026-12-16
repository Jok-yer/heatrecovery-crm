import logging
import os
import subprocess
import sys
from pathlib import Path

import pytest
from django.conf import settings

from apps.core.logging import RedactFilter

ROOT = Path(__file__).resolve().parent.parent


@pytest.mark.parametrize("name", ["SECRET_KEY", "FIELD_ENCRYPTION_KEY"])
def test_placeholder_secrets_refused(name):
    env = {**os.environ, name: "change-me"}
    result = subprocess.run(  # noqa: S603 - fixed argv, test only
        [sys.executable, "-c", "import django; django.setup()"],
        cwd=ROOT,
        env={**env, "DJANGO_SETTINGS_MODULE": "config.settings"},
        capture_output=True,
        text=True,
        check=False,
    )
    assert result.returncode != 0
    assert f"{name} is not set" in result.stderr
    assert "change-me" not in result.stderr.split("ImproperlyConfigured")[-1]


def test_security_defaults():
    assert settings.SESSION_COOKIE_HTTPONLY and settings.CSRF_COOKIE_HTTPONLY
    assert settings.SESSION_COOKIE_AGE <= 24 * 60 * 60
    assert settings.X_FRAME_OPTIONS == "DENY"
    assert settings.SECURE_CONTENT_TYPE_NOSNIFF
    assert settings.SECURE_PROXY_SSL_HEADER == ("HTTP_X_FORWARDED_PROTO", "https")
    assert settings.SECURE_HSTS_SECONDS >= 60 * 60 * 24 * 180
    assert settings.CELERY_WORKER_HIJACK_ROOT_LOGGER is False
    assert settings.LOGGING["loggers"]["django"]["handlers"] == ["console"]
    min_len = next(
        v["OPTIONS"]["min_length"]
        for v in settings.AUTH_PASSWORD_VALIDATORS
        if v["NAME"].endswith("MinimumLengthValidator")
    )
    assert min_len >= 12


def test_hsts_only_on_https(client, db):
    assert "Strict-Transport-Security" not in client.get("/healthz")
    response = client.get("/healthz", headers={"X-Forwarded-Proto": "https"})
    assert response["Strict-Transport-Security"].startswith("max-age=")


def test_tracebacks_are_redacted():
    try:
        raise RuntimeError("NP call failed apiKey=abc123 phone +380631234567")
    except RuntimeError:
        record = logging.LogRecord(
            "t", logging.ERROR, __file__, 1, "failed", None, sys.exc_info(), sinfo="token=zzz"
        )
    RedactFilter().filter(record)
    rendered = logging.Formatter().format(record)
    assert "abc123" not in rendered and "380631234567" not in rendered and "zzz" not in rendered
    assert "RuntimeError" in rendered
