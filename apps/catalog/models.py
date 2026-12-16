"""Каталог: категорії, бренди, товари, налаштування фіду та історія імпортів.

Rules:
- ``Product.external_id`` (the feed's offer id) is the upsert key; ``sku`` (the feed's
  ``article``/``vendorCode``) is NOT unique -- real feeds repeat articles;
- only ``cost`` and ``active`` are journaled. Prices and the rest come from the feed on every
  import and must not flood the journal; products are created with ``bulk_create`` (not journaled);
- products are never deleted: a vanished offer becomes ``active=False``;
- ``ProductQuerySet.for_user`` hides cost data from users without ``view_cost``;
- the feed URL holds an access key: ``EncryptedTextField``, write-only, journaled as «змінено».
"""

from __future__ import annotations

import re
from datetime import timedelta
from decimal import Decimal
from html import unescape

from django.conf import settings
from django.db import models
from django.db.models import F, Q
from django.db.models.functions import Lower
from django.utils import timezone
from django.utils.html import strip_tags

from apps.core.audit import AuditedModel, AuditedQuerySet
from apps.core.fields import EncryptedTextField
from apps.core.permissions import Capability, has_capability


class Category(models.Model):
    external_id = models.CharField("ID у фіді", max_length=64, unique=True)
    name = models.CharField("назва", max_length=255)
    parent = models.ForeignKey(
        "self",
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="children",
        verbose_name="батьківська категорія",
    )
    active = models.BooleanField("активна", default=True)
    raw = models.JSONField("додаткові поля фіду", default=dict, blank=True)

    class Meta:
        verbose_name = "категорія"
        verbose_name_plural = "категорії"
        ordering = ["name"]

    def __str__(self) -> str:
        return self.name


class Brand(models.Model):
    name = models.CharField("назва", max_length=255)

    class Meta:
        verbose_name = "бренд"
        verbose_name_plural = "бренди"
        ordering = ["name"]
        constraints = [models.UniqueConstraint(Lower("name"), name="catalog_brand_name_ci")]

    def __str__(self) -> str:
        return self.name


class ProductQuerySet(AuditedQuerySet):
    def for_user(self, user):
        """Without ``view_cost`` the cost columns are not even fetched."""
        if has_capability(user, Capability.VIEW_COST):
            return self
        return self.defer("cost", "cost_updated_at")

    def with_margin(self):
        return self.annotate(margin_amount=F("price") - F("cost"))


class Product(AuditedModel):
    external_id = models.CharField("ID у фіді", max_length=64, unique=True)
    sku = models.CharField(
        "артикул", max_length=128, blank=True, db_index=True, help_text="Не унікальний."
    )
    name = models.CharField("назва", max_length=500)
    name_ua = models.CharField("назва (укр.)", max_length=500, blank=True)
    price = models.DecimalField("ціна", max_digits=12, decimal_places=2)
    old_price = models.DecimalField(
        "стара ціна", max_digits=12, decimal_places=2, null=True, blank=True
    )
    promo_price = models.DecimalField(
        "акційна ціна", max_digits=12, decimal_places=2, null=True, blank=True
    )
    currency = models.CharField("валюта", max_length=8, default="UAH")
    available = models.BooleanField("в наявності", default=True)
    stock_quantity = models.IntegerField("залишок", null=True, blank=True)
    picture_url = models.CharField("фото", max_length=1000, blank=True)
    url = models.CharField("посилання", max_length=1000, blank=True)
    category = models.ForeignKey(
        Category,
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="products",
        verbose_name="категорія",
    )
    brand = models.ForeignKey(
        Brand,
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="products",
        verbose_name="бренд",
    )
    vat_rate = models.DecimalField(
        "ставка ПДВ, %", max_digits=5, decimal_places=2, null=True, blank=True
    )
    cost = models.DecimalField(
        "собівартість", max_digits=12, decimal_places=2, null=True, blank=True
    )
    cost_updated_at = models.DateTimeField("собівартість оновлено", null=True, blank=True)
    active = models.BooleanField("активний", default=True)
    first_seen_at = models.DateTimeField("вперше у фіді", default=timezone.now)
    last_seen_at = models.DateTimeField("востаннє у фіді", default=timezone.now)
    raw = models.JSONField("додаткові поля фіду", default=dict, blank=True)

    objects = ProductQuerySet.as_manager()

    audit_fields = ("cost", "active")

    # Fields the feed import owns (never ``cost``/``cost_updated_at``/``active``).
    FEED_FIELDS = (
        "sku",
        "name",
        "name_ua",
        "price",
        "old_price",
        "promo_price",
        "currency",
        "available",
        "stock_quantity",
        "picture_url",
        "url",
        "category",
        "brand",
        "raw",
    )

    class Meta:
        verbose_name = "товар"
        verbose_name_plural = "товари"
        ordering = ["name"]
        indexes = [models.Index(fields=["active", "available"])]
        constraints = [
            models.CheckConstraint(condition=Q(price__gte=0), name="catalog_product_price_gte_0"),
            models.CheckConstraint(
                condition=Q(cost__isnull=True) | Q(cost__gte=0), name="catalog_product_cost_gte_0"
            ),
        ]

    def __str__(self) -> str:
        return self.display_name

    @property
    def display_name(self) -> str:
        return self.name_ua or self.name

    @property
    def safe_picture_url(self) -> str:
        return self.picture_url if self.picture_url.startswith(("http://", "https://")) else ""

    @property
    def safe_url(self) -> str:
        return self.url if self.url.startswith(("http://", "https://")) else ""

    @property
    def description_text(self) -> str:
        """Feed description as plain text (HTML stripped, entities decoded); never raw HTML."""
        html_text = self.raw.get("description_ua") or self.raw.get("description") or ""
        text = unescape(strip_tags(html_text))
        return re.sub(r"[ \t\u00a0]+", " ", text).strip()

    @property
    def params(self) -> list[dict]:
        return list(self.raw.get("params", []))

    @property
    def margin(self) -> Decimal | None:
        if self.cost is None:
            return None
        return self.price - self.cost

    @property
    def margin_percent(self) -> Decimal | None:
        if self.cost is None or not self.price:
            return None
        return ((self.price - self.cost) / self.price * 100).quantize(Decimal("0.1"))


class ImportStatus(models.TextChoices):
    NEVER = "never", "Ще не запускався"
    PENDING = "pending", "У черзі…"
    RUNNING = "running", "Виконується…"
    OK = "ok", "Успішно"
    WARNING = "warning", "Виконано із зауваженнями"
    ERROR = "error", "Помилка"


class ImportKind(models.TextChoices):
    FEED = "feed", "Фід товарів"
    COST = "cost", "Собівартість"


class CatalogSettingsQuerySet(AuditedQuerySet):
    def for_user(self, user):
        if not (
            has_capability(user, Capability.MANAGE_CATALOG)
            and has_capability(user, Capability.VIEW_API_KEYS)
        ):
            return self.none()
        return self


class CatalogSettings(AuditedModel):
    """Singleton (pk=1): feed URL (secret) and the state of the last feed import."""

    STALE_AFTER = timedelta(minutes=15)
    IMPORT_FIELDS = (
        "last_import_status",
        "last_import_at",
        "last_import_message",
        "last_import_stats",
    )

    feed_url = EncryptedTextField("посилання на фід", blank=True)
    feed_url_updated_at = models.DateTimeField("посилання оновлено", null=True, blank=True)
    auto_import_enabled = models.BooleanField("щоденне автооновлення", default=False)
    last_import_status = models.CharField(
        "стан імпорту", max_length=10, choices=ImportStatus.choices, default=ImportStatus.NEVER
    )
    last_import_at = models.DateTimeField("час імпорту", null=True, blank=True)
    last_import_message = models.TextField("результат імпорту", blank=True)
    last_import_stats = models.JSONField("статистика імпорту", default=dict, blank=True)

    objects = CatalogSettingsQuerySet.as_manager()

    audit_fields = ("feed_url", "auto_import_enabled")
    audit_sensitive_fields = frozenset({"feed_url"})

    class Meta:
        verbose_name = "налаштування каталогу"
        verbose_name_plural = "налаштування каталогу"
        constraints = [models.CheckConstraint(condition=Q(pk=1), name="catalog_settings_singleton")]

    def __str__(self) -> str:
        return "Налаштування каталогу"

    def __repr__(self) -> str:
        return "<CatalogSettings>"

    @classmethod
    def load(cls) -> CatalogSettings:
        # bulk_create: creating the empty singleton is not a journaled change.
        cls._base_manager.bulk_create([cls(pk=1)], ignore_conflicts=True)
        return cls._base_manager.get(pk=1)

    @property
    def has_feed_url(self) -> bool:
        return bool(self.feed_url)

    def set_feed_url(self, value: str) -> None:
        self.feed_url = value
        self.feed_url_updated_at = timezone.now()

    def clear_feed_url(self) -> None:
        self.feed_url = ""
        self.feed_url_updated_at = timezone.now()

    @property
    def import_busy(self) -> bool:
        return self.last_import_status in (ImportStatus.PENDING, ImportStatus.RUNNING)

    @property
    def import_is_stale(self) -> bool:
        return bool(
            self.import_busy
            and self.last_import_at
            and timezone.now() - self.last_import_at > self.STALE_AFTER
        )

    def record_import_state(self, status: str, message: str = "", stats: dict | None = None):
        self.last_import_status = status
        self.last_import_at = timezone.now()
        self.last_import_message = message
        if stats is not None:
            self.last_import_stats = stats
        self.save(update_fields=list(self.IMPORT_FIELDS))


class ImportRun(models.Model):
    """History of feed and cost imports. Never contains the feed URL (only its host)."""

    RUNNING_STALE_AFTER = timedelta(minutes=15)

    kind = models.CharField("вид", max_length=8, choices=ImportKind.choices)
    status = models.CharField("стан", max_length=10, choices=ImportStatus.choices)
    trigger = models.CharField("запуск", max_length=16, blank=True)
    source_name = models.CharField("джерело", max_length=255, blank=True)
    started_at = models.DateTimeField("початок", default=timezone.now)
    heartbeat_at = models.DateTimeField("остання активність", default=timezone.now)
    finished_at = models.DateTimeField("завершено", null=True, blank=True)
    created = models.PositiveIntegerField("створено", default=0)
    updated = models.PositiveIntegerField("оновлено", default=0)
    unchanged = models.PositiveIntegerField("без змін", default=0)
    deactivated = models.PositiveIntegerField("вимкнено", default=0)
    skipped = models.PositiveIntegerField("пропущено", default=0)
    errors = models.PositiveIntegerField("помилок", default=0)
    message = models.TextField("результат", blank=True)
    details = models.JSONField("деталі", default=dict, blank=True)
    triggered_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="+",
        verbose_name="хто запустив",
    )

    class Meta:
        verbose_name = "імпорт"
        verbose_name_plural = "імпорти"
        ordering = ["-started_at", "-pk"]
        constraints = [
            models.UniqueConstraint(
                fields=["kind"],
                condition=Q(kind="feed", status="running"),
                name="catalog_one_feed_import_running",
            )
        ]

    def __str__(self) -> str:
        return f"Імпорт #{self.pk or '—'} ({self.kind})"

    @property
    def is_running(self) -> bool:
        return self.status == ImportStatus.RUNNING
