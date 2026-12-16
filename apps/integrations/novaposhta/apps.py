"""Нова пошта: client (API 2.0) and Celery tasks. Stage 1: connection check; stage 4: TTN."""

from django.apps import AppConfig


class NovaPoshtaConfig(AppConfig):
    default_auto_field = "django.db.models.BigAutoField"
    name = "apps.integrations.novaposhta"
    verbose_name = "novaposhta"
