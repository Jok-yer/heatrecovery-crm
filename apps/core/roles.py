"""User roles. Kept in a tiny module so models and permissions can both import it."""

from django.db import models


class Role(models.TextChoices):
    OWNER = "owner", "Власник"
    MANAGER = "manager", "Менеджер"
    ACCOUNTANT = "accountant", "Бухгалтер"
