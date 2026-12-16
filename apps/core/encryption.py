"""Field encryption with Fernet (cryptography), keys only from the environment.

``FIELD_ENCRYPTION_KEY`` holds one or more Fernet keys separated by commas. The FIRST key
encrypts; every key decrypts (``MultiFernet``). Key rotation:

1. put a new key in front: ``FIELD_ENCRYPTION_KEY=<new>,<old>`` and restart;
2. ``python manage.py rotate_field_keys`` re-encrypts every encrypted column with ``<new>``;
3. drop ``<old>`` from the variable and restart.

Nothing here ever puts a key, a plaintext or a ciphertext into an exception message or a log.

This module must stay importable from ``config/settings.py``: no Django imports at module level.
"""

from __future__ import annotations

from functools import lru_cache

from cryptography.fernet import Fernet, InvalidToken, MultiFernet


class EncryptionKeyError(ValueError):
    """FIELD_ENCRYPTION_KEY is missing or contains an invalid Fernet key."""


class FieldDecryptionError(Exception):
    """A stored ciphertext cannot be decrypted with any configured key."""


GENERATE_HINT = (
    'python -c "from cryptography.fernet import Fernet; print(Fernet.generate_key().decode())"'
)


def parse_fernet_keys(raw: str) -> tuple[str, ...]:
    """Split a comma-separated key list and validate every key. Never echoes a key back."""
    keys = tuple(part.strip() for part in (raw or "").split(",") if part.strip())
    if not keys:
        raise EncryptionKeyError(
            f"FIELD_ENCRYPTION_KEY is empty; generate a key with: {GENERATE_HINT}"
        )
    for position, key in enumerate(keys, start=1):
        try:
            Fernet(key)
        except (ValueError, TypeError):
            raise EncryptionKeyError(
                f"FIELD_ENCRYPTION_KEY: key #{position} of {len(keys)} is not a valid Fernet key "
                f"(32 url-safe base64-encoded bytes); generate one with: {GENERATE_HINT}"
            ) from None
    if len(set(keys)) != len(keys):
        raise EncryptionKeyError("FIELD_ENCRYPTION_KEY: the same key is listed twice")
    return keys


@lru_cache(maxsize=8)
def _multifernet(keys: tuple[str, ...]) -> MultiFernet:
    return MultiFernet([Fernet(key) for key in keys])


def get_multifernet() -> MultiFernet:
    from django.conf import settings

    return _multifernet(tuple(settings.FIELD_ENCRYPTION_KEYS))


def encrypt_str(plaintext: str) -> str:
    return get_multifernet().encrypt(plaintext.encode("utf-8")).decode("ascii")


def _decryption_error(label: str) -> FieldDecryptionError:
    return FieldDecryptionError(
        f"Не вдалося розшифрувати {label}: жоден ключ із FIELD_ENCRYPTION_KEY не підходить "
        "(ключ змінено без ротації або дані пошкоджені). Поверніть попередній ключ у кінець "
        "списку FIELD_ENCRYPTION_KEY і виконайте rotate_field_keys."
    )


def decrypt_str(ciphertext: str, *, label: str = "поле") -> str:
    try:
        return get_multifernet().decrypt(ciphertext.encode("ascii")).decode("utf-8")
    except (InvalidToken, UnicodeError, ValueError, TypeError):
        raise _decryption_error(label) from None


def rotate_ciphertext(ciphertext: str, *, label: str = "поле") -> str:
    """Re-encrypt ``ciphertext`` with the first (primary) key; the plaintext stays in C code."""
    try:
        return get_multifernet().rotate(ciphertext.encode("ascii")).decode("ascii")
    except (InvalidToken, UnicodeError, ValueError, TypeError):
        raise _decryption_error(label) from None
