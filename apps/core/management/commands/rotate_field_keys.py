"""Re-encrypt every ``EncryptedTextField`` column with the first key of FIELD_ENCRYPTION_KEY.

Works on ciphertext directly (``MultiFernet.rotate``): values do not change, so nothing is
journaled and no plaintext passes through Python objects of the models. All-or-nothing: one
undecryptable value rolls the whole run back.
"""

from django.apps import apps
from django.core.management.base import BaseCommand, CommandError
from django.db import connection, transaction

from apps.core.encryption import FieldDecryptionError, rotate_ciphertext
from apps.core.fields import EncryptedTextField


def encrypted_fields():
    for model in apps.get_models():
        if model._meta.proxy or not model._meta.managed:
            continue
        for field in model._meta.concrete_fields:
            if isinstance(field, EncryptedTextField):
                yield model, field


class Command(BaseCommand):
    help = "Перешифрувати всі зашифровані поля першим ключем із FIELD_ENCRYPTION_KEY."

    def handle(self, *args, **options):
        qn = connection.ops.quote_name
        total = 0
        try:
            with transaction.atomic():
                for model, field in encrypted_fields():
                    table, column = qn(model._meta.db_table), qn(field.column)
                    pk = qn(model._meta.pk.column)
                    label = f"{model.__name__}.{field.name}"
                    with connection.cursor() as cursor:
                        cursor.execute(
                            f"SELECT {pk}, {column} FROM {table} "  # noqa: S608 - quoted identifiers
                            f"WHERE {column} IS NOT NULL AND {column} <> '' FOR UPDATE"
                        )
                        rows = cursor.fetchall()
                        for row_pk, ciphertext in rows:
                            rotated = rotate_ciphertext(ciphertext, label=f"{label} (id={row_pk})")
                            cursor.execute(
                                f"UPDATE {table} SET {column} = %s WHERE {pk} = %s",  # noqa: S608
                                [rotated, row_pk],
                            )
                    total += len(rows)
                    self.stdout.write(f"{label}: перешифровано {len(rows)}")
        except FieldDecryptionError as exc:
            raise CommandError(f"{exc} Нічого не змінено.") from None
        self.stdout.write(self.style.SUCCESS(f"Готово: перешифровано значень — {total}."))
