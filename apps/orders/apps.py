"""Placeholder app: filled in at Етап 3 (замовлення, статуси, оплати, клієнти)."""

from django.apps import AppConfig


class OrdersConfig(AppConfig):
    default_auto_field = "django.db.models.BigAutoField"
    name = "apps.orders"
    verbose_name = "orders"
