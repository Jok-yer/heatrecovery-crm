"""Validators and normalisers for Ukrainian requisites (ЄДРПОУ, РНОКПП, IBAN, телефон, Ref НП)."""

import re

from django.core.exceptions import ValidationError

_SPACES_RE = re.compile(r"[\s\-]+")
UA_IBAN_RE = re.compile(r"^UA\d{27}$")
UUID_RE = re.compile(r"^[0-9a-fA-F]{8}-(?:[0-9a-fA-F]{4}-){3}[0-9a-fA-F]{12}$")
UA_PHONE_RE = re.compile(r"^380\d{9}$")


def normalize_code(value: str) -> str:
    return _SPACES_RE.sub("", value or "")


def validate_edrpou(value: str) -> None:
    if not re.fullmatch(r"\d{8}", value or ""):
        raise ValidationError("Код ЄДРПОУ ТОВ — рівно 8 цифр.", code="edrpou")


def validate_rnokpp(value: str) -> None:
    if not re.fullmatch(r"\d{10}", value or ""):
        raise ValidationError("РНОКПП ФОП — рівно 10 цифр.", code="rnokpp")


def normalize_iban(value: str) -> str:
    return _SPACES_RE.sub("", value or "").upper()


def iban_checksum_ok(iban: str) -> bool:
    """ISO 13616 mod-97 check: move the first 4 chars to the end, letters -> 10..35."""
    rearranged = iban[4:] + iban[:4]
    digits = "".join(str(int(ch, 36)) for ch in rearranged)
    return int(digits) % 97 == 1


def validate_ua_iban(value: str) -> None:
    iban = normalize_iban(value)
    if not UA_IBAN_RE.fullmatch(iban):
        raise ValidationError(
            "IBAN має бути український: UA і 27 цифр (29 символів).", code="iban_format"
        )
    if not iban_checksum_ok(iban):
        raise ValidationError(
            "IBAN не проходить перевірку контрольної суми — перевірте цифри.",
            code="iban_checksum",
        )


def validate_np_ref(value: str) -> None:
    if value and not UUID_RE.fullmatch(value):
        raise ValidationError(
            "Ref Нової пошти має формат xxxxxxxx-xxxx-xxxx-xxxx-xxxxxxxxxxxx.", code="np_ref"
        )


def normalize_phone(value: str) -> str:
    digits = re.sub(r"\D", "", value or "")
    if len(digits) == 10 and digits.startswith("0"):
        digits = "38" + digits
    return digits


def validate_ua_phone(value: str) -> None:
    if value and not UA_PHONE_RE.fullmatch(normalize_phone(value)):
        raise ValidationError("Телефон у форматі 380XXXXXXXXX.", code="phone")


def validate_cash_register_id(value: str) -> None:
    if not re.fullmatch(r"\d{1,20}", value or ""):
        raise ValidationError("Фіскальний номер ПРРО — лише цифри.", code="fisid")
