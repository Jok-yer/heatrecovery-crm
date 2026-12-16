"""Change journal (AuditLog): the one way to write audit entries.

Writers:
- ``record_change(obj, field, old, new, *, user, source, reason)`` -- the single function that
  creates ``AuditLog`` rows. Everything else goes through it.
- ``audit_changes(instance, old_values, *, user, source, reason)`` -- logs every tracked field
  whose value differs from ``old_values``.
- ``AuditedModel`` -- abstract model mixin: ``save()`` reads the old values of ``audit_fields``
  from the DB (row locked), saves, and calls ``audit_changes`` in the same transaction.
  Who/why comes from ``audit_context(...)``; without a context the change is logged as
  ``source=system`` with no user.

Rules:
- Only fields listed in the model's ``audit_fields`` are ever logged (allowlist), so customer
  phones/addresses never reach the journal unless explicitly tracked.
- Fields in ``audit_sensitive_fields`` (and any field whose name looks like a secret) are logged
  as the marker "змінено" -- the value itself is never stored.
- Writes must happen inside ``transaction.atomic()`` together with the change they describe.
"""

from __future__ import annotations

import contextvars
import re
from collections.abc import Iterator, Mapping
from contextlib import contextmanager
from dataclasses import dataclass
from typing import Any, ClassVar

from django.contrib.contenttypes.models import ContentType
from django.core.exceptions import FieldDoesNotExist
from django.db import models, router, transaction

SENSITIVE_MARKER = "змінено"
_SECRET_NAME_RE = re.compile(r"password|token|api_?key|secret", re.IGNORECASE)


class AuditSource(models.TextChoices):
    MANUAL = "manual", "Вручну"
    RULE = "rule", "Правило"
    SYSTEM = "system", "Система"
    INTEGRATION = "integration", "Інтеграція"


class AuditError(Exception):
    """Misuse of the audit API (untracked field, no transaction, manual change without user)."""


class AuditLogImmutableError(AuditError):
    """AuditLog is append-only: update/delete are forbidden."""


@dataclass(frozen=True)
class AuditContext:
    user: Any
    source: AuditSource
    reason: str


_SYSTEM_CONTEXT = AuditContext(user=None, source=AuditSource.SYSTEM, reason="")
_current_context: contextvars.ContextVar[AuditContext] = contextvars.ContextVar(
    "audit_context", default=_SYSTEM_CONTEXT
)


def _actor(user):
    """Return a real user or None (anonymous/None both mean "no user")."""
    if user is None or not getattr(user, "is_authenticated", False):
        return None
    return user


def _make_context(user, source, reason) -> AuditContext:
    source = AuditSource(source)
    user = _actor(user)
    if source == AuditSource.MANUAL and user is None:
        raise AuditError("A manual change must have a user")
    return AuditContext(user=user, source=source, reason=reason or "")


@contextmanager
def audit_context(*, source: str, user=None, reason: str = "") -> Iterator[AuditContext]:
    """Say who/why for every ``AuditedModel.save()`` inside the block.

    with audit_context(user=request.user, source=AuditSource.MANUAL, reason=reason):
        order.save()
    """
    token = _current_context.set(_make_context(user, source, reason))
    try:
        yield _current_context.get()
    finally:
        _current_context.reset(token)


def current_audit_context() -> AuditContext:
    return _current_context.get()


def tracked_fields(model_or_obj) -> tuple[str, ...]:
    return tuple(getattr(model_or_obj, "audit_fields", ()) or ())


def is_sensitive(model_or_obj, field: str) -> bool:
    declared = getattr(model_or_obj, "audit_sensitive_fields", ()) or ()
    return field in declared or bool(_SECRET_NAME_RE.search(field))


def _normalize(obj, field: str, value):
    """Make a JSON-friendly value; FKs become {"pk", "repr"} so history survives deletions."""
    if isinstance(value, models.Model):
        return {"pk": value.pk, "repr": str(value)}
    try:
        model_field = obj._meta.get_field(field)
    except FieldDoesNotExist:
        return value
    if model_field.many_to_one or model_field.one_to_one:
        if value is None:
            return None
        related = model_field.related_model._base_manager.filter(pk=value).first()
        return {"pk": value, "repr": str(related) if related is not None else None}
    return value


def _require_transaction(using: str) -> None:
    if not transaction.get_connection(using).in_atomic_block:
        raise AuditError("Audit entries must be written inside transaction.atomic()")


def record_change(obj, field: str, old, new, *, user, source: str, reason: str = ""):
    """Write one AuditLog row for ``obj.field`` changing from ``old`` to ``new``."""
    from .models import AuditLog

    if obj.pk is None:
        raise AuditError("Cannot audit an unsaved object")
    if field not in tracked_fields(obj):
        raise AuditError(f"{type(obj).__name__}.{field} is not in audit_fields")
    ctx = _make_context(user, source, reason)
    _require_transaction(router.db_for_write(AuditLog))

    if is_sensitive(obj, field):
        old_value, new_value = None, SENSITIVE_MARKER
    else:
        old_value, new_value = _normalize(obj, field, old), _normalize(obj, field, new)

    return AuditLog.objects.create(
        content_type=ContentType.objects.get_for_model(obj),
        object_id=str(obj.pk),
        object_repr=str(obj)[:255],
        field=field,
        old_value=old_value,
        new_value=new_value,
        user=ctx.user,
        source=ctx.source,
        reason=ctx.reason,
    )


def _field_value(instance, field: str):
    return getattr(instance, instance._meta.get_field(field).attname)


def audit_changes(
    instance,
    old_values: Mapping[str, Any],
    *,
    user,
    source: str,
    reason: str = "",
    created: bool = False,
) -> list:
    """Log every tracked field that changed.

    ``old_values`` maps field name -> value before the change; only fields present there are
    compared. With ``created=True`` every tracked field with a non-empty value is logged with
    ``old=None``.
    """
    entries = []
    for field in tracked_fields(instance):
        new = _field_value(instance, field)
        if created:
            if new in (None, ""):
                continue
            old = None
        else:
            if field not in old_values:
                continue
            old = old_values[field]
            if old == new:
                continue
        entries.append(
            record_change(instance, field, old, new, user=user, source=source, reason=reason)
        )
    return entries


class AuditedQuerySet(models.QuerySet):
    """Blocks bulk writes of tracked fields: they would bypass the journal."""

    def _guard(self, names) -> None:
        tracked = set()
        for field in tracked_fields(self.model):
            tracked |= {field, self.model._meta.get_field(field).attname}
        blocked = tracked & set(names)
        if blocked:
            raise AuditError(
                f"Bulk write of audited fields {sorted(blocked)} on {self.model.__name__} is not "
                "allowed; change them through save() so the change is journaled."
            )

    def update(self, **kwargs):
        self._guard(kwargs)
        return super().update(**kwargs)

    def bulk_update(self, objs, fields, batch_size=None):
        self._guard(fields)
        return super().bulk_update(objs, fields, batch_size=batch_size)


class AuditedModel(models.Model):
    """Abstract mixin: journal changes of ``audit_fields`` on every ``save()``.

    Subclasses declare::

        audit_fields = ("legal_entity", "status")      # allowlist
        audit_sensitive_fields = frozenset({"token"})  # logged as "змінено"

    and use ``objects = AuditedQuerySet.as_manager()`` (or a manager built from it).
    """

    audit_fields: ClassVar[tuple[str, ...]] = ()
    audit_sensitive_fields: ClassVar[frozenset[str]] = frozenset()

    class Meta:
        abstract = True

    def save(self, *args, **kwargs):
        fields = self._audit_fields_to_check(kwargs.get("update_fields"))
        if not fields:
            return super().save(*args, **kwargs)
        using = kwargs.get("using") or router.db_for_write(type(self), instance=self)
        ctx = current_audit_context()
        with transaction.atomic(using=using):
            old_values = self._load_audit_values(fields, using)
            result = super().save(*args, **kwargs)
            audit_changes(
                self,
                old_values or {},
                user=ctx.user,
                source=ctx.source,
                reason=ctx.reason,
                created=old_values is None,
            )
        return result

    def _audit_fields_to_check(self, update_fields) -> tuple[str, ...]:
        fields = tracked_fields(self)
        if update_fields is None:
            return fields
        update_fields = set(update_fields)
        return tuple(
            f
            for f in fields
            if f in update_fields or self._meta.get_field(f).attname in update_fields
        )

    def _load_audit_values(self, fields, using) -> dict[str, Any] | None:
        """Current DB values of ``fields`` (row locked), or None if the row does not exist."""
        if self.pk is None:
            return None
        attnames = {f: self._meta.get_field(f).attname for f in fields}
        row = (
            type(self)
            ._base_manager.using(using)
            .select_for_update()
            .filter(pk=self.pk)
            .values(*attnames.values())
            .first()
        )
        if row is None:
            return None
        return {f: row[attname] for f, attname in attnames.items()}
