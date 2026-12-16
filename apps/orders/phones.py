"""Phone normalisation to E.164. Phones are personal data: never log them."""

from __future__ import annotations

import re

from django.core.exceptions import ValidationError

E164_RE = re.compile(r"^\+[1-9][0-9]{7,14}$")
_ALLOWED = re.compile(r"^\+?[0-9\s\-().]+$")

INVALID_PHONE = "Некоректний номер телефону. Приклад: +380671234567 або 067 123 45 67."


def normalize_phone(raw: str | None) -> str:
    """Return ``+380XXXXXXXXX`` for Ukrainian numbers or ``+<digits>`` for other valid
    international numbers (explicit ``+`` or ``00`` prefix required). Raise ValidationError."""
    text = (raw or "").strip()
    if not text or not _ALLOWED.match(text):
        raise ValidationError(INVALID_PHONE)
    plus = text.startswith("+")
    digits = re.sub(r"\D", "", text)
    if not plus and digits.startswith("00"):
        plus, digits = True, digits[2:]

    if plus:
        candidate = f"+{digits}"
    elif len(digits) == 10 and digits.startswith("0"):
        candidate = f"+38{digits}"
    elif len(digits) == 12 and digits.startswith("380"):
        candidate = f"+{digits}"
    elif len(digits) == 11 and digits.startswith("80"):  # «8 (067) …»
        candidate = f"+3{digits}"
    else:
        raise ValidationError(INVALID_PHONE)

    if candidate.startswith("+380") and not re.fullmatch(r"\+380[3-9][0-9]{8}", candidate):
        raise ValidationError(INVALID_PHONE)
    if not E164_RE.match(candidate):
        raise ValidationError(INVALID_PHONE)
    return candidate
