import io
import sys

import pytest
from django.contrib.auth import get_user_model
from django.core.management import CommandError, call_command

from apps.core.audit import AuditSource
from apps.core.models import AuditLog

User = get_user_model()
GOOD = "Correct-Horse-Battery-9"


def run(*args, stdin=None, monkeypatch=None):
    if stdin is not None:
        monkeypatch.setattr(sys, "stdin", io.StringIO(stdin))
    out = io.StringIO()
    call_command("create_owner", *args, stdout=out, stderr=out)
    return out.getvalue()


@pytest.mark.django_db
def test_password_stdin(monkeypatch, caplog):
    output = run(
        "--username", "andrii", "--password-stdin", stdin=GOOD + "\n", monkeypatch=monkeypatch
    )
    user = User.objects.get(username="andrii")
    assert user.is_owner and user.is_staff and user.is_superuser
    assert user.check_password(GOOD)
    assert GOOD not in output and GOOD not in caplog.text
    entry = AuditLog.objects.for_object(user).get(field="role")
    assert entry.source == AuditSource.SYSTEM and entry.reason == "Команда create_owner"


@pytest.mark.django_db
def test_interactive(monkeypatch):
    monkeypatch.setattr("builtins.input", lambda prompt="": "boss")
    monkeypatch.setattr("getpass.getpass", lambda prompt="": GOOD)
    output = run("--email", "Boss@Example.COM")
    assert "boss" in output and GOOD not in output
    user = User.objects.get(username="boss")
    assert user.is_owner and user.email == "Boss@example.com"


@pytest.mark.django_db
def test_password_mismatch(monkeypatch):
    answers = iter([GOOD, GOOD + "x"])
    monkeypatch.setattr("getpass.getpass", lambda prompt="": next(answers))
    with pytest.raises(CommandError, match="не збігаються"):
        run("--username", "boss")
    assert not User.objects.exists()


@pytest.mark.django_db
@pytest.mark.parametrize(
    ("stdin", "message"),
    [("\n", "порожнім"), ("short\n", "Пароль не підходить"), ("123456789012\n", "не підходить")],
)
def test_bad_passwords(monkeypatch, stdin, message):
    with pytest.raises(CommandError, match=message) as exc:
        run("--username", "boss", "--password-stdin", stdin=stdin, monkeypatch=monkeypatch)
    assert stdin.strip() == "" or stdin.strip() not in str(exc.value)
    assert not User.objects.exists()


@pytest.mark.django_db
def test_existing_username(monkeypatch, owner):
    with pytest.raises(CommandError, match="вже існує"):
        run("--username", "owner", "--password-stdin", stdin=GOOD, monkeypatch=monkeypatch)


@pytest.mark.django_db
def test_stdin_requires_username(monkeypatch):
    with pytest.raises(CommandError, match="--username"):
        run("--password-stdin", stdin=GOOD, monkeypatch=monkeypatch)


@pytest.mark.django_db
def test_empty_username(monkeypatch):
    monkeypatch.setattr("builtins.input", lambda prompt="": "  ")
    with pytest.raises(CommandError, match="Логін"):
        run()


def test_no_password_argument():
    from apps.core.management.commands.create_owner import Command

    parser = Command().create_parser("manage.py", "create_owner")
    options = {a.dest for a in parser._actions}
    assert "password" not in options
