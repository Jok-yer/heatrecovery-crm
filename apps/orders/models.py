"""Замовлення: поки що лише клієнти (решта — Етап 3).

Phones are personal data: stored normalised (E.164), unique, never logged and never written to
the change journal (``Customer`` is intentionally not an ``AuditedModel``); ``__str__`` and
``__repr__`` do not contain them.
"""

from django.db import models
from django.db.models import Q


class Customer(models.Model):
    full_name = models.CharField("ПІБ", max_length=255, blank=True)
    phone = models.CharField("телефон", max_length=16, unique=True)
    email = models.EmailField("email", max_length=254, blank=True)
    comment = models.TextField("коментар", blank=True)
    created_at = models.DateTimeField("створено", auto_now_add=True)
    updated_at = models.DateTimeField("оновлено", auto_now=True)

    class Meta:
        verbose_name = "клієнт"
        verbose_name_plural = "клієнти"
        ordering = ["-created_at", "-pk"]
        constraints = [
            models.CheckConstraint(
                condition=Q(phone__regex=r"^\+[1-9][0-9]{7,14}$"), name="orders_customer_phone_e164"
            )
        ]

    def __str__(self) -> str:
        return self.full_name or f"Клієнт #{self.pk or '—'}"

    def __repr__(self) -> str:
        return f"<Customer #{self.pk}>"
