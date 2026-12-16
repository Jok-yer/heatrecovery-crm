from django.conf import settings
from django.contrib.auth.models import AbstractUser
from django.contrib.auth.models import UserManager as DjangoUserManager
from django.contrib.contenttypes.models import ContentType
from django.core.exceptions import FieldDoesNotExist, ValidationError
from django.core.serializers.json import DjangoJSONEncoder
from django.db import models, transaction
from django.db.models import Q
from django.utils import timezone

from .audit import AuditedModel, AuditedQuerySet, AuditLogImmutableError, AuditSource
from .roles import Role

LAST_OWNER_ERROR = "Не можна прибрати роль або деактивувати останнього активного власника."


class UserManager(DjangoUserManager.from_queryset(AuditedQuerySet)):
    def create_superuser(self, username, email=None, password=None, **extra_fields):
        # Superuser == owner (flags are derived from the role, see User.save).
        role = extra_fields.setdefault("role", Role.OWNER)
        if role != Role.OWNER:
            raise ValueError("Superuser must have role=owner.")
        return super().create_superuser(username, email, password, **extra_fields)


class User(AuditedModel, AbstractUser):
    """CRM user. ``role`` is the single source of truth for access.

    ``is_staff`` and ``is_superuser`` are derived from the role on every save (owner -> both
    True, anyone else -> both False) and a DB check constraint guarantees it, so a manager can
    never get into the admin by flipping a flag.
    """

    Role = Role

    role = models.CharField("роль", max_length=20, choices=Role.choices, default=Role.MANAGER)

    objects = UserManager()

    audit_fields = ("username", "role", "is_active", "password")
    audit_sensitive_fields = frozenset({"password"})

    class Meta(AbstractUser.Meta):
        swappable = "AUTH_USER_MODEL"
        verbose_name = "користувач"
        verbose_name_plural = "користувачі"
        constraints = [
            models.CheckConstraint(
                condition=(
                    Q(role=Role.OWNER, is_staff=True, is_superuser=True)
                    | (~Q(role=Role.OWNER) & Q(is_staff=False, is_superuser=False))
                ),
                name="core_user_admin_flags_follow_role",
            ),
        ]

    @property
    def is_owner(self) -> bool:
        return self.role == Role.OWNER

    @property
    def is_manager(self) -> bool:
        return self.role == Role.MANAGER

    @property
    def is_accountant(self) -> bool:
        return self.role == Role.ACCOUNTANT

    def has_capability(self, name: str) -> bool:
        # Imported lazily: permissions pulls in django.contrib.auth views (needs the User model).
        from .permissions import has_capability

        return has_capability(self, name)

    def _removes_last_owner(self) -> bool:
        if self.pk is None or (self.is_owner and self.is_active):
            return False
        was_active_owner = (
            type(self)._base_manager.filter(pk=self.pk, role=Role.OWNER, is_active=True).exists()
        )
        if not was_active_owner:
            return False
        others = type(self)._base_manager.filter(role=Role.OWNER, is_active=True)
        return not others.exclude(pk=self.pk).exists()

    def clean(self):
        super().clean()
        if self._removes_last_owner():
            raise ValidationError(LAST_OWNER_ERROR)

    def save(self, *args, **kwargs):
        self.is_staff = self.is_superuser = self.is_owner
        update_fields = kwargs.get("update_fields")
        if update_fields is not None and "role" in update_fields:
            kwargs["update_fields"] = {*update_fields, "is_staff", "is_superuser"}
        with transaction.atomic():
            if self._removes_last_owner():
                raise ValidationError(LAST_OWNER_ERROR)
            return super().save(*args, **kwargs)

    def delete(self, *args, **kwargs):
        with transaction.atomic():
            if (
                self.is_owner
                and not type(self)
                ._base_manager.filter(role=Role.OWNER, is_active=True)
                .exclude(pk=self.pk)
                .exists()
            ):
                raise ValidationError(LAST_OWNER_ERROR)
            return super().delete(*args, **kwargs)


class AuditLogQuerySet(models.QuerySet):
    def update(self, **kwargs):
        raise AuditLogImmutableError("AuditLog is append-only")

    def bulk_update(self, objs, fields, batch_size=None):
        raise AuditLogImmutableError("AuditLog is append-only")

    def delete(self):
        raise AuditLogImmutableError("AuditLog is append-only")

    def for_object(self, obj):
        return self.filter(
            content_type=ContentType.objects.get_for_model(obj), object_id=str(obj.pk)
        )


class AuditLog(models.Model):
    """Append-only journal of field changes (spec: object, field, old, new, user, reason, at).

    Append-only is enforced three times: ``save``/``delete`` here, the queryset, and a
    PostgreSQL trigger (migration 0002) that rejects UPDATE/DELETE on the table.

    ``user`` is PROTECT: a user who appears in the journal cannot be deleted (deactivate them
    instead), so "who did it" is never lost. It is nullable because rules, integrations and
    system actions have no user.
    """

    Source = AuditSource

    content_type = models.ForeignKey(
        ContentType, on_delete=models.PROTECT, verbose_name="тип об'єкта"
    )
    object_id = models.CharField("ID об'єкта", max_length=64)
    object_repr = models.CharField("об'єкт", max_length=255)
    field = models.CharField("поле", max_length=100)
    old_value = models.JSONField("було", null=True, blank=True, encoder=DjangoJSONEncoder)
    new_value = models.JSONField("стало", null=True, blank=True, encoder=DjangoJSONEncoder)
    user = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.PROTECT,
        null=True,
        blank=True,
        related_name="audit_entries",
        verbose_name="хто",
    )
    source = models.CharField("джерело", max_length=20, choices=AuditSource.choices)
    reason = models.TextField("причина", blank=True)
    at = models.DateTimeField("коли", default=timezone.now, editable=False)

    objects = AuditLogQuerySet.as_manager()

    class Meta:
        verbose_name = "запис журналу змін"
        verbose_name_plural = "журнал змін"
        ordering = ["-at", "-id"]
        indexes = [
            models.Index(fields=["content_type", "object_id", "-at"], name="core_audit_object_idx"),
            models.Index(fields=["-at"], name="core_audit_at_idx"),
            models.Index(fields=["user", "-at"], name="core_audit_user_idx"),
        ]

    def __str__(self) -> str:
        return f"{self.object_repr}.{self.field} @ {self.at:%Y-%m-%d %H:%M}"

    def save(self, *args, **kwargs):
        if not self._state.adding:
            raise AuditLogImmutableError("AuditLog is append-only")
        kwargs["force_insert"] = True
        return super().save(*args, **kwargs)

    def delete(self, *args, **kwargs):
        raise AuditLogImmutableError("AuditLog is append-only")

    # --- display helpers (UI) -------------------------------------------------
    def _model_field(self):
        model = self.content_type.model_class()
        if model is None:
            return None
        try:
            return model._meta.get_field(self.field)
        except FieldDoesNotExist:  # field removed from the model later
            return None

    @property
    def field_label(self) -> str:
        model_field = self._model_field()
        return str(getattr(model_field, "verbose_name", "") or self.field)

    def _display(self, value) -> str:
        if value is None:
            return "—"
        if isinstance(value, dict) and "repr" in value:
            return value["repr"] or f"#{value.get('pk')}"
        if isinstance(value, bool):
            return "так" if value else "ні"
        model_field = self._model_field()
        choices = dict(getattr(model_field, "flatchoices", None) or ())
        return str(choices.get(value, value))

    @property
    def old_display(self) -> str:
        return self._display(self.old_value)

    @property
    def new_display(self) -> str:
        return self._display(self.new_value)
