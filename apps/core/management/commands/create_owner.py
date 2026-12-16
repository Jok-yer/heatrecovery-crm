"""Create a user with role «Власник».

The password is never taken from a CLI argument (it would end up in shell history and in
`ps`), never printed and never logged: it is read with getpass (no echo) or, for scripts,
from the first line of stdin with --password-stdin.
"""

import getpass
import sys

from django.contrib.auth import get_user_model
from django.contrib.auth.password_validation import validate_password
from django.core.exceptions import ValidationError
from django.core.management.base import BaseCommand, CommandError
from django.db import transaction

from apps.core.audit import AuditSource, audit_context
from apps.core.roles import Role


class Command(BaseCommand):
    help = "Створює користувача з роллю «Власник» (пароль вводиться приховано або з stdin)."

    def add_arguments(self, parser):
        parser.add_argument("--username", help="Логін власника.")
        parser.add_argument("--email", default="", help="Email (необов'язково).")
        parser.add_argument(
            "--password-stdin",
            action="store_true",
            help="Прочитати пароль з першого рядка stdin (для скриптів).",
        )

    def handle(self, *args, username=None, email="", password_stdin=False, **options):
        User = get_user_model()

        if not username:
            if password_stdin:
                raise CommandError("З --password-stdin потрібно вказати --username.")
            username = input("Логін: ").strip()
        username = User.normalize_username(username)
        if not username:
            raise CommandError("Логін не може бути порожнім.")
        if User.objects.filter(username=username).exists():
            raise CommandError(f"Користувач «{username}» вже існує.")

        password = self._read_password(password_stdin)
        user = User(username=username, email=User.objects.normalize_email(email), role=Role.OWNER)
        try:
            validate_password(password, user)
        except ValidationError as exc:
            raise CommandError("Пароль не підходить: " + " ".join(exc.messages)) from None
        user.set_password(password)

        with (
            transaction.atomic(),
            audit_context(source=AuditSource.SYSTEM, reason="Команда create_owner"),
        ):
            user.save()
        self.stdout.write(self.style.SUCCESS(f"Власника «{username}» створено."))

    def _read_password(self, from_stdin: bool) -> str:
        if from_stdin:
            password = sys.stdin.readline().rstrip("\r\n")
        else:
            password = getpass.getpass("Пароль: ")
            if password != getpass.getpass("Пароль ще раз: "):
                raise CommandError("Паролі не збігаються.")
        if not password:
            raise CommandError("Пароль не може бути порожнім.")
        return password
