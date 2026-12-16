import os
import subprocess
import sys
from pathlib import Path

import pytest
from cryptography.fernet import Fernet
from django.core.management import call_command
from django.core.management.base import CommandError
from django.db import connection

from apps.core.checks import check_field_encryption_keys
from apps.core.encryption import (
    EncryptionKeyError,
    FieldDecryptionError,
    decrypt_str,
    encrypt_str,
    parse_fernet_keys,
)
from apps.entities.models import KasaAccount, NovaPoshtaAccount

from .conftest import KASA_TOKEN, NP_API_KEY

ROOT = Path(__file__).resolve().parent.parent


def _raw(table: str, column: str, pk: int) -> str:
    with connection.cursor() as cursor:
        cursor.execute(f"SELECT {column} FROM {table} WHERE id = %s", [pk])  # noqa: S608
        return cursor.fetchone()[0]


def _raw_token(account) -> str:
    return _raw(KasaAccount._meta.db_table, "token", account.pk)


# --- key parsing -------------------------------------------------------------------------------


def test_parse_keys_accepts_list_and_strips():
    k1, k2 = Fernet.generate_key().decode(), Fernet.generate_key().decode()
    assert parse_fernet_keys(f" {k1} , {k2} ,") == (k1, k2)


@pytest.mark.parametrize("raw", ["", " , ", "short", "x" * 44])
def test_parse_keys_rejects_invalid_without_echoing(raw):
    with pytest.raises(EncryptionKeyError) as exc:
        parse_fernet_keys(raw)
    if raw.strip(" ,"):
        assert raw not in str(exc.value)


def test_parse_keys_rejects_duplicates():
    key = Fernet.generate_key().decode()
    with pytest.raises(EncryptionKeyError):
        parse_fernet_keys(f"{key},{key}")


def test_bad_second_key_named_by_position():
    key = Fernet.generate_key().decode()
    with pytest.raises(EncryptionKeyError, match="key #2 of 2"):
        parse_fernet_keys(f"{key},not-a-key")


def test_startup_refuses_invalid_key():
    secret_looking = "definitely-not-a-fernet-key-12345"
    env = {
        **os.environ,
        "FIELD_ENCRYPTION_KEY": secret_looking,
        "DJANGO_SETTINGS_MODULE": "config.settings",
    }
    result = subprocess.run(  # noqa: S603 - fixed argv, test only
        [sys.executable, "-c", "import django; django.setup()"],
        cwd=ROOT,
        env=env,
        capture_output=True,
        text=True,
        check=False,
    )
    assert result.returncode != 0
    assert "not a valid Fernet key" in result.stderr
    assert secret_looking not in result.stderr


def test_system_check(settings):
    assert check_field_encryption_keys() == []
    settings.FIELD_ENCRYPTION_KEYS = ("zzz-invalid-key",)
    errors = check_field_encryption_keys()
    assert [e.id for e in errors] == ["core.E010"]
    assert "zzz-invalid-key" not in errors[0].msg


# --- field behaviour ---------------------------------------------------------------------------


@pytest.mark.django_db
def test_db_column_holds_only_ciphertext(kasa_account, np_account):
    raw = _raw_token(kasa_account)
    assert raw != KASA_TOKEN and KASA_TOKEN not in raw
    assert raw.startswith("gAAAA")  # Fernet token, version byte 0x80
    raw_np = _raw(NovaPoshtaAccount._meta.db_table, "api_key", np_account.pk)
    assert NP_API_KEY not in raw_np and raw_np.startswith("gAAAA")
    assert KasaAccount.objects.get(pk=kasa_account.pk).token == KASA_TOKEN


@pytest.mark.django_db
def test_every_write_path_encrypts(tov, fop):
    KasaAccount.objects.bulk_create(
        [KasaAccount(legal_entity=fop, cash_register_id="1", token="bulk-secret-value")]
    )
    account = KasaAccount.objects.get(legal_entity=fop)
    assert "bulk-secret-value" not in _raw_token(account)
    KasaAccount._base_manager.filter(pk=account.pk).update(token="updated-secret-value")
    assert "updated-secret-value" not in _raw_token(account)
    account.refresh_from_db()
    assert account.token == "updated-secret-value"


@pytest.mark.django_db
def test_ciphertext_is_randomised(kasa_account):
    first = _raw_token(kasa_account)
    kasa_account.save()
    assert _raw_token(kasa_account) != first


@pytest.mark.django_db
def test_empty_secret_stored_as_empty(tov):
    account = KasaAccount.objects.create(legal_entity=tov, cash_register_id="1")
    assert _raw_token(account) == ""
    assert KasaAccount.objects.filter(token="").count() == 1
    assert KasaAccount.objects.filter(token__isnull=False).count() == 1


@pytest.mark.django_db
def test_value_lookups_are_refused(kasa_account):
    from django.core.exceptions import FieldError

    with pytest.raises(FieldError):
        list(KasaAccount.objects.filter(token__icontains="kasa"))


@pytest.mark.django_db
def test_serialization_never_exports_plaintext(kasa_account):
    from django.core import serializers

    dumped = serializers.serialize("json", KasaAccount.objects.all())
    assert KASA_TOKEN not in dumped


@pytest.mark.django_db
def test_wrong_key_gives_clear_error_without_ciphertext(kasa_account, settings):
    raw = _raw_token(kasa_account)
    settings.FIELD_ENCRYPTION_KEYS = (Fernet.generate_key().decode(),)
    with pytest.raises(FieldDecryptionError) as exc:
        KasaAccount.objects.get(pk=kasa_account.pk)
    message = str(exc.value)
    assert "KasaAccount.token" in message and "FIELD_ENCRYPTION_KEY" in message
    assert raw not in message and KASA_TOKEN not in message
    assert settings.FIELD_ENCRYPTION_KEYS[0] not in message
    assert exc.value.__cause__ is None and exc.value.__suppress_context__


def test_decrypt_garbage():
    with pytest.raises(FieldDecryptionError):
        decrypt_str("not-a-token", label="x")
    assert decrypt_str(encrypt_str("привіт")) == "привіт"


# --- rotation ----------------------------------------------------------------------------------


@pytest.mark.django_db
def test_rotate_field_keys(kasa_account, np_account, settings, capsys):
    old_key = settings.FIELD_ENCRYPTION_KEYS[0]
    new_key = Fernet.generate_key().decode()
    settings.FIELD_ENCRYPTION_KEYS = (new_key, old_key)
    before = _raw_token(kasa_account)

    call_command("rotate_field_keys")

    out = capsys.readouterr().out
    assert "KasaAccount.token: перешифровано 1" in out
    assert "NovaPoshtaAccount.api_key: перешифровано 1" in out
    after = _raw_token(kasa_account)
    assert after != before
    assert Fernet(new_key.encode()).decrypt(after.encode()).decode() == KASA_TOKEN
    settings.FIELD_ENCRYPTION_KEYS = (new_key,)  # old key dropped
    assert KasaAccount.objects.get(pk=kasa_account.pk).token == KASA_TOKEN
    assert NovaPoshtaAccount.objects.get(pk=np_account.pk).api_key == NP_API_KEY
    assert KASA_TOKEN not in out and NP_API_KEY not in out


@pytest.mark.django_db
def test_rotate_fails_atomically_with_unknown_key(kasa_account, np_account, settings):
    before_kasa = _raw_token(kasa_account)
    settings.FIELD_ENCRYPTION_KEYS = (Fernet.generate_key().decode(),)
    with pytest.raises(CommandError) as exc:
        call_command("rotate_field_keys")
    assert "Нічого не змінено" in str(exc.value)
    assert before_kasa not in str(exc.value)
    assert _raw_token(kasa_account) == before_kasa
