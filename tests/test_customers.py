"""Customers: phone normalisation, dedupe service, screens, privacy."""

import logging

import pytest
from django.core.exceptions import ValidationError
from django.db import IntegrityError, transaction
from django.urls import reverse

from apps.core.models import AuditLog
from apps.orders.models import Customer
from apps.orders.phones import normalize_phone
from apps.orders.services import get_or_create_by_phone

pytestmark = pytest.mark.django_db

UA = "+380671234567"


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("0671234567", UA),
        ("067 123 45 67", UA),
        ("067-123-45-67", UA),
        ("(067) 123-45-67", UA),
        ("+380671234567", UA),
        ("380671234567", UA),
        ("+38 (067) 123 45 67", UA),
        ("38 067 123 45 67", UA),
        ("+380 67 123 4567", UA),
        ("0038 067 123 45 67", UA),
        ("80671234567", UA),
        ("  067.123.45.67 ", UA),
        ("+48 123 456 789", "+48123456789"),
        ("0048 123 456 789", "+48123456789"),
        ("+1 (202) 555-0143", "+12025550143"),
    ],
)
def test_normalize_valid(raw, expected):
    assert normalize_phone(raw) == expected


@pytest.mark.parametrize(
    "raw",
    [
        "",
        "   ",
        None,
        "abc",
        "067123456",
        "06712345678",
        "+3806712345",
        "+38067123456789",
        "48123456789",
        "671234567",
        "+0123456789",
        "067 123 45 67 ext 5",
        "+380 12 345 67 89",
        "+12",
        "++380671234567",
        "067/123/45/67",
    ],
)
def test_normalize_invalid(raw):
    with pytest.raises(ValidationError):
        normalize_phone(raw)


def test_get_or_create_dedupes_by_normalised_phone():
    first, created = get_or_create_by_phone("067 123 45 67", full_name="Іван Петренко")
    assert created and first.phone == UA
    for variant in ("0671234567", "+38 (067) 123-45-67", "380671234567"):
        again, created = get_or_create_by_phone(variant, full_name="Інший")
        assert not created and again.pk == first.pk
    assert Customer.objects.count() == 1
    assert Customer.objects.get().full_name == "Іван Петренко"  # not overwritten


def test_fills_only_missing_fields():
    customer, _ = get_or_create_by_phone(UA)
    assert customer.full_name == "" and customer.email == ""
    customer, _ = get_or_create_by_phone(UA, full_name="Марія", email=" Maria@Example.COM ")
    assert (customer.full_name, customer.email) == ("Марія", "maria@example.com")
    customer, _ = get_or_create_by_phone(UA, full_name="Інша", email="other@example.com")
    customer.refresh_from_db()
    assert (customer.full_name, customer.email) == ("Марія", "maria@example.com")


def test_invalid_phone_raises_and_creates_nothing():
    with pytest.raises(ValidationError):
        get_or_create_by_phone("123")
    assert not Customer.objects.exists()


def test_db_rejects_duplicates_and_bad_phones():
    Customer.objects.create(phone=UA)
    with pytest.raises(IntegrityError), transaction.atomic():
        Customer.objects.create(phone=UA)
    with pytest.raises(IntegrityError), transaction.atomic():
        Customer.objects.create(phone="0671234567")


def test_customer_privacy_in_repr_and_journal(caplog):
    caplog.set_level(logging.DEBUG)
    customer, _ = get_or_create_by_phone(UA, full_name="Іван")
    assert UA not in repr(customer) and UA not in str(customer)
    assert not AuditLog.objects.exists()
    assert "671234567" not in caplog.text


# --- screens ----------------------------------------------------------------------------------


def test_list_and_search(client, manager):
    get_or_create_by_phone("0671234567", full_name="Іван Петренко", email="ivan@example.com")
    get_or_create_by_phone("0509876543", full_name="Марія Коваль")
    client.force_login(manager)
    url = reverse("orders:customer_list")
    html = client.get(url).content.decode()
    assert "Іван Петренко" in html and "Марія Коваль" in html
    assert "Марія" not in client.get(url, {"q": "петренко"}).content.decode()
    assert "Марія" in client.get(url, {"q": "050 987"}).content.decode()  # by phone digits
    assert "Іван" in client.get(url, {"q": "+38 (067)"}).content.decode()
    assert "Іван" in client.get(url, {"q": "IVAN@"}).content.decode()
    assert "Клієнтів не знайдено" in client.get(url, {"q": "нема такого"}).content.decode()


def test_accountant_is_read_only(client, accountant):
    customer, _ = get_or_create_by_phone(UA, full_name="Іван")
    client.force_login(accountant)
    html = client.get(reverse("orders:customer_list")).content.decode()
    assert "Іван" in html and "Додати клієнта" not in html
    assert reverse("orders:customer_edit", args=[customer.pk]) not in html
    assert client.get(reverse("orders:customer_edit", args=[customer.pk])).status_code == 403
    assert client.post(reverse("orders:customer_edit", args=[customer.pk]), {}).status_code == 403


def test_create_and_edit_form(client, manager):
    client.force_login(manager)
    url = reverse("orders:customer_create")
    data = {
        "full_name": "Іван",
        "phone": "067 123 45 67",
        "email": "IVAN@Example.com",
        "comment": "c",
    }
    response = client.post(url, data)
    customer = Customer.objects.get()
    assert (
        response.status_code == 302
        and customer.phone == UA
        and customer.email == "ivan@example.com"
    )
    edit = reverse("orders:customer_edit", args=[customer.pk])
    assert client.get(edit).status_code == 200
    assert client.post(edit, {**data, "full_name": "Іван П."}).status_code == 302
    customer.refresh_from_db()
    assert customer.full_name == "Іван П."


def test_form_rejects_bad_and_duplicate_phone(client, manager):
    other, _ = get_or_create_by_phone("0509876543")
    client.force_login(manager)
    url = reverse("orders:customer_create")
    assert "Некоректний номер" in client.post(url, {"phone": "12"}).content.decode()
    dup = client.post(url, {"phone": "+38 050 987 65 43"}).content.decode()
    assert "вже є" in dup or "уже є" in dup
    assert Customer.objects.count() == 1
    mine, _ = get_or_create_by_phone(UA)
    edit = reverse("orders:customer_edit", args=[mine.pk])
    assert client.post(edit, {"phone": other.phone}).status_code == 200  # clash


def test_customer_pagination(client, manager):
    for i in range(55):
        Customer.objects.create(phone=f"+3805000000{i:02d}")
    client.force_login(manager)
    html = client.get(reverse("orders:customer_list")).content.decode()
    assert "Сторінка 1 з 2" in html
