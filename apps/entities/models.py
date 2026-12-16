"""Юрособи (ТОВ/ФОП), їхні каси Вчасно.Каса і кабінети Нової пошти.

Rules:
- exactly one active default entity (partial unique index + ``save()`` switches atomically);
- entities are never deleted (later stages reference them): deactivate instead;
- secrets (``KasaAccount.token``, ``NovaPoshtaAccount.api_key``) are ``EncryptedTextField``,
  journaled only as the marker "змінено", never rendered back to anyone;
- querysets have ``for_user(user)``: an empty queryset unless the user has the capability.
"""

from __future__ import annotations

from datetime import timedelta

from django.core.exceptions import ValidationError
from django.db import models, transaction
from django.db.models import Q
from django.utils import timezone

from apps.core.audit import AuditedModel, AuditedQuerySet
from apps.core.fields import EncryptedTextField
from apps.core.permissions import Capability, has_capability

from .connection_check import CheckResult, CheckStatus
from .validators import (
    normalize_code,
    normalize_iban,
    normalize_phone,
    validate_cash_register_id,
    validate_edrpou,
    validate_np_ref,
    validate_rnokpp,
    validate_ua_iban,
    validate_ua_phone,
)

ENTITY_DELETE_ERROR = (
    "Юрособу не видаляють: на неї посилаються замовлення, чеки й ТТН. Деактивуйте її."
)


SINGLE_DEFAULT_CONSTRAINT = "entities_single_default"


class LegalEntityQuerySet(AuditedQuerySet):
    def for_user(self, user):
        if not has_capability(user, Capability.MANAGE_LEGAL_ENTITIES):
            return self.none()
        return self

    def active(self):
        return self.filter(active=True)

    def delete(self):
        raise ValidationError(ENTITY_DELETE_ERROR)


class LegalEntity(AuditedModel):
    class Type(models.TextChoices):
        TOV = "TOV", "ТОВ"
        FOP = "FOP", "ФОП"

    class FopGroup(models.IntegerChoices):
        GROUP_1 = 1, "1 група"
        GROUP_2 = 2, "2 група"
        GROUP_3 = 3, "3 група"

    type = models.CharField("тип", max_length=3, choices=Type.choices)
    name = models.CharField("назва", max_length=255)
    edrpou_or_rnokpp = models.CharField(
        "ЄДРПОУ / РНОКПП",
        max_length=10,
        unique=True,
        help_text="ТОВ — код ЄДРПОУ (8 цифр); ФОП — РНОКПП (10 цифр).",
    )
    vat_payer = models.BooleanField("платник ПДВ", default=False)
    fop_group = models.PositiveSmallIntegerField(
        "група ФОП", choices=FopGroup.choices, null=True, blank=True
    )
    iban = models.CharField("IBAN", max_length=29)
    address = models.TextField("адреса")
    signer = models.CharField("підписант", max_length=255)
    is_default = models.BooleanField("за замовчуванням", default=False)
    active = models.BooleanField("активна", default=True)
    created_at = models.DateTimeField("створено", auto_now_add=True)
    updated_at = models.DateTimeField("оновлено", auto_now=True)

    objects = LegalEntityQuerySet.as_manager()

    audit_fields = (
        "type",
        "name",
        "edrpou_or_rnokpp",
        "vat_payer",
        "fop_group",
        "iban",
        "address",
        "signer",
        "is_default",
        "active",
    )

    class Meta:
        verbose_name = "юрособа"
        verbose_name_plural = "юрособи"
        ordering = ["-is_default", "-active", "name"]
        constraints = [
            models.UniqueConstraint(
                fields=["is_default"],
                condition=Q(is_default=True),
                name=SINGLE_DEFAULT_CONSTRAINT,
            ),
            models.CheckConstraint(
                condition=Q(type="TOV", fop_group__isnull=True)
                | Q(type="FOP", fop_group__isnull=False, fop_group__in=[1, 2, 3]),
                name="entities_fop_group_matches_type",
            ),
            models.CheckConstraint(
                condition=Q(type="TOV", edrpou_or_rnokpp__regex=r"^[0-9]{8}$")
                | Q(type="FOP", edrpou_or_rnokpp__regex=r"^[0-9]{10}$"),
                name="entities_code_matches_type",
            ),
            models.CheckConstraint(
                condition=~Q(is_default=True, active=False),
                name="entities_default_is_active",
            ),
            models.CheckConstraint(
                condition=Q(iban__regex=r"^UA[0-9]{27}$"), name="entities_iban_format"
            ),
        ]

    def __str__(self) -> str:
        return self.name

    def __repr__(self) -> str:
        return f"<LegalEntity #{self.pk} {self.type}>"

    @property
    def is_fop(self) -> bool:
        return self.type == self.Type.FOP

    def _stored_default(self) -> bool:
        if self.pk is None:
            return False
        return type(self)._base_manager.filter(pk=self.pk, is_default=True).exists()

    def get_constraints(self):
        # The single-default index is satisfied by save() (it unsets the previous default),
        # so model validation must not reject "make this one the default".
        return [
            (model, [c for c in constraints if c.name != SINGLE_DEFAULT_CONSTRAINT])
            for model, constraints in super().get_constraints()
        ]

    def clean_fields(self, exclude=None):
        self.edrpou_or_rnokpp = normalize_code(self.edrpou_or_rnokpp)
        self.iban = normalize_iban(self.iban)
        super().clean_fields(exclude=exclude)

    def clean(self):
        super().clean()
        errors: dict[str, list[str]] = {}

        validate = validate_rnokpp if self.is_fop else validate_edrpou
        try:
            validate(self.edrpou_or_rnokpp)
        except ValidationError as exc:
            errors.setdefault("edrpou_or_rnokpp", []).extend(exc.messages)
        try:
            validate_ua_iban(self.iban)
        except ValidationError as exc:
            errors.setdefault("iban", []).extend(exc.messages)

        if self.is_fop and self.fop_group is None:
            errors.setdefault("fop_group", []).append("Для ФОП оберіть групу.")
        if not self.is_fop and self.fop_group is not None:
            errors.setdefault("fop_group", []).append("Група буває лише у ФОП.")
        if self.is_fop and self.fop_group in (1, 2) and self.vat_payer:
            errors.setdefault("vat_payer", []).append("ФОП 1–2 групи не може бути платником ПДВ.")

        if self.is_default and not self.active:
            errors.setdefault("active", []).append("Юрособа за замовчуванням має бути активною.")
        if not self.is_default and self._stored_default():
            errors.setdefault("is_default", []).append(
                "Це юрособа за замовчуванням. Щоб зняти позначку, зробіть основною іншу юрособу."
            )
        if errors:
            raise ValidationError(errors)

    def save(self, *args, **kwargs):
        """Keep exactly one default: the first active entity becomes default, and making
        another one default unsets the previous one in the same transaction (journaled)."""
        update_fields = kwargs.get("update_fields")
        if update_fields is not None and "is_default" not in update_fields:
            return super().save(*args, **kwargs)
        manager = type(self)._base_manager
        with transaction.atomic():
            # Lock every row: serialises concurrent default switches (see SPEC: one default).
            list(manager.select_for_update().order_by("pk").values_list("pk", flat=True))
            others = manager.filter(is_default=True).exclude(pk=self.pk)
            if self.active and not self.is_default and not others.exists():
                self.is_default = True
            if self.is_default:
                for other in others:
                    other.is_default = False
                    # AuditedModel.save (journaled), skipping this default logic.
                    super(LegalEntity, other).save(update_fields=["is_default", "updated_at"])
            return super().save(*args, **kwargs)

    def delete(self, *args, **kwargs):
        raise ValidationError(ENTITY_DELETE_ERROR)


class AccountQuerySet(AuditedQuerySet):
    """Secret-bearing accounts: need both ``manage_legal_entities`` and ``view_api_keys``."""

    def for_user(self, user):
        if not (
            has_capability(user, Capability.MANAGE_LEGAL_ENTITIES)
            and has_capability(user, Capability.VIEW_API_KEYS)
        ):
            return self.none()
        return self


class ConnectionCheckFields(models.Model):
    """Result of the last «Перевірити підключення». Not journaled, never contains secrets."""

    STALE_AFTER = timedelta(minutes=3)
    CHECK_FIELDS = (
        "last_check_status",
        "last_check_at",
        "last_check_message",
        "last_check_details",
    )

    last_check_status = models.CharField(
        "стан перевірки", max_length=10, choices=CheckStatus.choices, default=CheckStatus.NEVER
    )
    last_check_at = models.DateTimeField("час перевірки", null=True, blank=True)
    last_check_message = models.TextField("результат перевірки", blank=True)
    last_check_details = models.JSONField("деталі перевірки", default=dict, blank=True)

    class Meta:
        abstract = True

    @property
    def check_pending(self) -> bool:
        return self.last_check_status == CheckStatus.PENDING

    @property
    def check_is_stale(self) -> bool:
        return bool(
            self.check_pending
            and self.last_check_at
            and timezone.now() - self.last_check_at > self.STALE_AFTER
        )

    def mark_check_pending(self) -> None:
        self.last_check_status = CheckStatus.PENDING
        self.last_check_at = timezone.now()
        self.last_check_message = ""
        self.save(update_fields=list(self.CHECK_FIELDS))

    def record_check(self, result: CheckResult) -> None:
        self.last_check_status = result.status
        self.last_check_at = timezone.now()
        self.last_check_message = result.message
        self.last_check_details = result.details
        self.save(update_fields=list(self.CHECK_FIELDS))


class KasaAccount(ConnectionCheckFields, AuditedModel):
    """Каса юрособи у Вчасно.Каса (хмарний ПРРО)."""

    legal_entity = models.OneToOneField(
        LegalEntity, on_delete=models.PROTECT, related_name="kasa_account", verbose_name="юрособа"
    )
    cash_register_id = models.CharField(
        "фіскальний номер ПРРО",
        max_length=20,
        validators=[validate_cash_register_id],
        help_text="Фіскальний номер каси (ФН ПРРО) з кабінету Вчасно.Каса.",
    )
    token = EncryptedTextField("токен каси", blank=True)
    token_updated_at = models.DateTimeField("токен оновлено", null=True, blank=True)
    auto_open_shift = models.BooleanField("відкривати зміну автоматично", default=False)
    test_mode = models.BooleanField(
        "тестова каса",
        default=True,
        help_text="Тестова каса Вчасно.Каса: чеки не фіскальні, клієнтам їх не видають.",
    )
    created_at = models.DateTimeField("створено", auto_now_add=True)
    updated_at = models.DateTimeField("оновлено", auto_now=True)

    objects = AccountQuerySet.as_manager()

    audit_fields = ("legal_entity", "cash_register_id", "token", "auto_open_shift", "test_mode")
    audit_sensitive_fields = frozenset({"token"})

    class Meta:
        verbose_name = "каса Вчасно.Каса"
        verbose_name_plural = "каси Вчасно.Каса"

    def __str__(self) -> str:
        return f"Каса {self.cash_register_id or '—'}"

    def __repr__(self) -> str:
        return f"<KasaAccount #{self.pk} entity={self.legal_entity_id}>"

    @property
    def has_token(self) -> bool:
        return bool(self.token)

    def set_token(self, value: str) -> None:
        self.token = value
        self.token_updated_at = timezone.now()

    def clear_token(self) -> None:
        self.token = ""
        self.token_updated_at = timezone.now()


class NovaPoshtaAccount(ConnectionCheckFields, AuditedModel):
    """Кабінет Нової пошти юрособи (API 2.0) і дані відправника."""

    legal_entity = models.OneToOneField(
        LegalEntity,
        on_delete=models.PROTECT,
        related_name="novaposhta_account",
        verbose_name="юрособа",
    )
    api_key = EncryptedTextField("API-ключ", blank=True)
    api_key_updated_at = models.DateTimeField("ключ оновлено", null=True, blank=True)
    sender_ref = models.CharField(
        "Ref відправника", max_length=36, blank=True, validators=[validate_np_ref]
    )
    sender_description = models.CharField("відправник", max_length=255, blank=True)
    sender_contact_ref = models.CharField(
        "Ref контактної особи", max_length=36, blank=True, validators=[validate_np_ref]
    )
    sender_address_ref = models.CharField(
        "Ref адреси відправника", max_length=36, blank=True, validators=[validate_np_ref]
    )
    sender_phone = models.CharField(
        "телефон відправника", max_length=12, blank=True, validators=[validate_ua_phone]
    )
    created_at = models.DateTimeField("створено", auto_now_add=True)
    updated_at = models.DateTimeField("оновлено", auto_now=True)

    objects = AccountQuerySet.as_manager()

    audit_fields = (
        "legal_entity",
        "api_key",
        "sender_ref",
        "sender_contact_ref",
        "sender_address_ref",
        "sender_phone",
    )
    audit_sensitive_fields = frozenset({"api_key", "sender_phone"})

    class Meta:
        verbose_name = "кабінет Нової пошти"
        verbose_name_plural = "кабінети Нової пошти"

    def __str__(self) -> str:
        return f"Кабінет НП #{self.pk or '—'}"

    def __repr__(self) -> str:
        return f"<NovaPoshtaAccount #{self.pk} entity={self.legal_entity_id}>"

    @property
    def has_api_key(self) -> bool:
        return bool(self.api_key)

    def set_api_key(self, value: str) -> None:
        self.api_key = value
        self.api_key_updated_at = timezone.now()

    def clear_api_key(self) -> None:
        self.api_key = ""
        self.api_key_updated_at = timezone.now()

    def clean_fields(self, exclude=None):
        self.sender_phone = normalize_phone(self.sender_phone) if self.sender_phone else ""
        super().clean_fields(exclude=exclude)

    @property
    def senders_from_check(self) -> list[dict]:
        return list((self.last_check_details or {}).get("senders", []))
