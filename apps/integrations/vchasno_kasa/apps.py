"""Вчасно.Каса: client (cloud API) and Celery tasks. Stage 1: status check; stage 5: receipts."""

from django.apps import AppConfig


class VchasnoKasaConfig(AppConfig):
    default_auto_field = "django.db.models.BigAutoField"
    name = "apps.integrations.vchasno_kasa"
    verbose_name = "vchasno_kasa"
