"""System check: every AuditedModel declares real, concrete audit fields."""

from django.apps import apps
from django.core import checks
from django.core.exceptions import FieldDoesNotExist

from .audit import AuditedModel


def check_model_audit_fields(model) -> list[checks.CheckMessage]:
    errors = []
    fields = tuple(model.audit_fields)
    for name in fields:
        try:
            field = model._meta.get_field(name)
        except FieldDoesNotExist:
            errors.append(
                checks.Error(f"audit_fields: no field {name!r}", obj=model, id="core.E001")
            )
            continue
        if not field.concrete or field.many_to_many:
            errors.append(
                checks.Error(
                    f"audit_fields: {name!r} must be a concrete non-M2M field",
                    obj=model,
                    id="core.E002",
                )
            )
    extra = set(model.audit_sensitive_fields) - set(fields)
    if extra:
        errors.append(
            checks.Error(
                f"audit_sensitive_fields not in audit_fields: {sorted(extra)}",
                obj=model,
                id="core.E003",
            )
        )
    return errors


@checks.register()
def check_audit_fields(app_configs=None, **kwargs):
    errors = []
    for model in apps.get_models():
        if issubclass(model, AuditedModel):
            errors.extend(check_model_audit_fields(model))
    return errors


@checks.register(checks.Tags.security)
def check_field_encryption_keys(app_configs=None, **kwargs):
    """Second line of defence (settings already refuse to load): keys must be valid Fernet keys."""
    from django.conf import settings

    from .encryption import EncryptionKeyError, parse_fernet_keys

    keys = getattr(settings, "FIELD_ENCRYPTION_KEYS", None)
    try:
        parse_fernet_keys(",".join(keys or ()))
    except EncryptionKeyError as exc:
        return [checks.Error(str(exc), id="core.E010")]
    return []
