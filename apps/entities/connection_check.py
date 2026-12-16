"""Connection-check result shared by the Вчасно.Каса and Нова пошта checks."""

from dataclasses import dataclass, field

from django.db import models


class CheckStatus(models.TextChoices):
    NEVER = "never", "Ще не перевірялось"
    PENDING = "pending", "Перевіряється…"
    OK = "ok", "Підключення працює"
    WARNING = "warning", "Працює, є зауваження"
    ERROR = "error", "Помилка"


@dataclass(frozen=True)
class CheckResult:
    """``message`` is shown to the owner as is: plain Ukrainian, never a secret."""

    status: CheckStatus
    message: str
    details: dict = field(default_factory=dict)

    @classmethod
    def error(cls, message: str, **details) -> "CheckResult":
        return cls(CheckStatus.ERROR, message, details)
