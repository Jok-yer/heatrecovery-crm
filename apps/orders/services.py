"""Customer services."""

from django.db import IntegrityError, transaction

from .models import Customer
from .phones import normalize_phone


def get_or_create_by_phone(
    phone: str, *, full_name: str = "", email: str = "", comment: str = ""
) -> tuple[Customer, bool]:
    """Find the customer by normalised phone or create one.

    An existing customer only gets *missing* name/email filled in -- nothing is overwritten.
    Raises ``ValidationError`` for an invalid phone.
    """
    normalized = normalize_phone(phone)
    full_name, email = (full_name or "").strip(), (email or "").strip().lower()
    try:
        with transaction.atomic():
            customer, created = Customer.objects.get_or_create(
                phone=normalized,
                defaults={"full_name": full_name[:255], "email": email, "comment": comment or ""},
            )
    except IntegrityError:  # lost a race with a concurrent insert of the same phone
        customer, created = Customer.objects.get(phone=normalized), False
    if not created:
        update = []
        if full_name and not customer.full_name:
            customer.full_name = full_name[:255]
            update.append("full_name")
        if email and not customer.email:
            customer.email = email
            update.append("email")
        if update:
            customer.save(update_fields=[*update, "updated_at"])
    return customer, created
