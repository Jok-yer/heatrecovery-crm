"""Model fields. ``EncryptedTextField`` stores only Fernet ciphertext in the database."""

from django.db import models

from .encryption import decrypt_str, encrypt_str

ALLOWED_LOOKUPS = frozenset({"isnull", "exact"})


class EncryptedTextField(models.TextField):
    """Text encrypted at rest with ``MultiFernet`` (keys from ``FIELD_ENCRYPTION_KEY``).

    - In Python the attribute holds plaintext; the column only ever holds ciphertext
      (every write path -- save, update, bulk_create -- goes through ``get_prep_value``).
    - ``""`` / ``None`` mean "not set" and are stored as is (nothing secret to hide).
    - Ciphertext is randomized, so lookups by value are meaningless: only ``isnull`` and
      ``exact`` (useful against ``""``) are allowed.
    - Serialization (``dumpdata``) exports an empty string, never the plaintext. Backups are
      ``pg_dump``, which carries the ciphertext.
    - Use only for secrets that the CRM must send to an API (tokens, API keys). Passwords of
      users are hashed by Django, not encrypted.
    """

    description = "Encrypted text (Fernet)"

    def get_prep_value(self, value):
        value = super().get_prep_value(value)
        if value is None or value == "":
            return value
        return encrypt_str(str(value))

    def from_db_value(self, value, expression, connection):
        if value is None or value == "":
            return value
        return decrypt_str(value, label=self._label())

    def get_lookup(self, lookup_name):
        if lookup_name not in ALLOWED_LOOKUPS:
            return None
        return super().get_lookup(lookup_name)

    def value_to_string(self, obj):
        return ""

    def _label(self) -> str:
        model = getattr(self, "model", None)
        owner = model.__name__ if model is not None else "?"
        return f"{owner}.{self.name}"
