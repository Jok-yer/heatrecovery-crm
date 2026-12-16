"""Cost import (.xlsx/.csv) and the single-product cost edit."""

import io
import zipfile
from decimal import Decimal

import pytest
from django.core.files.uploadedfile import SimpleUploadedFile
from django.urls import reverse
from openpyxl import Workbook

from apps.catalog.costs import (
    CostImportError,
    detect_columns,
    import_costs,
    parse_cost,
    read_rows,
)
from apps.catalog.models import ImportKind, ImportStatus, Product
from apps.core.models import AuditLog

from .conftest import make_product

pytestmark = pytest.mark.django_db


def xlsx(rows) -> bytes:
    wb = Workbook()
    ws = wb.active
    for row in rows:
        ws.append(row)
    buf = io.BytesIO()
    wb.save(buf)
    return buf.getvalue()


@pytest.fixture
def products():
    return {
        "a": make_product("1", sku="ART-1"),
        "b": make_product("2", sku="ART-2", cost="5.00"),
        "dup1": make_product("3", sku="DUP"),
        "dup2": make_product("4", sku="dup"),
        "nosku": make_product("EXT-7", sku=""),
    }


@pytest.mark.parametrize(
    ("value", "expected"),
    [
        ("1 234,56", "1234.56"),
        ("100", "100.00"),
        (12.5, "12.50"),
        (7, "7.00"),
        ("12,5 грн", "12.50"),
        (Decimal("3.1"), "3.10"),
        ("0", None),
        ("-5", None),
        ("", None),
        (None, None),
        ("abc", None),
        (True, None),
    ],
)
def test_parse_cost(value, expected):
    assert parse_cost(value) == (Decimal(expected) if expected else None)


@pytest.mark.parametrize(
    "header",
    [
        ["Артикул", "Собівартість"],
        ["SKU", "Cost"],
        ["vendorCode", "Закупівля"],
        ["Код", "Собівартість, грн"],
        ["Назва", "Артикул товару", "Закупівельна ціна"],
    ],
)
def test_header_detection(header):
    sku, cost, start = detect_columns([header, ["x"] * len(header)])
    assert start == 1 and sku != cost
    assert "арт" in header[sku].lower() or header[sku] in ("SKU", "vendorCode", "Код")


def test_headerless_file_uses_first_two_columns():
    assert detect_columns([["ART-1", "10,5"], ["ART-2", "7"]]) == (0, 1, 0)


def test_unrecognised_header_is_rejected():
    with pytest.raises(CostImportError, match="Не знайдено колонок"):
        detect_columns([["Назва", "Колір"], ["a", "b"]])


def test_xlsx_import_with_report_and_audit(products, owner):
    data = xlsx(
        [
            ["Артикул", "Собівартість"],
            ["ART-1", 80.5],
            ["ART-2", "5,00"],  # unchanged
            ["art-1x", 1],  # unmatched
            ["DUP", 10],  # ambiguous (two products, case-insensitive)
            ["EXT-7", "1 000,25"],  # fallback by external id
            ["ART-9", 0],  # invalid
            ["", 5],  # no article
            [None, None],
        ]
    )
    run = import_costs("costs.xlsx", data, user=owner)
    assert run.kind == ImportKind.COST and run.status == ImportStatus.WARNING
    assert (run.updated, run.unchanged) == (2, 1)
    assert run.details["unmatched"] == ["art-1x"]
    assert run.details["ambiguous"] == ["DUP — збігається з 2 товарами"]
    assert run.details["invalid_total"] == 2
    products["a"].refresh_from_db()
    assert products["a"].cost == Decimal("80.50") and products["a"].cost_updated_at
    assert Product.objects.get(external_id="EXT-7").cost == Decimal("1000.25")
    assert Product.objects.get(external_id="3").cost is None
    entries = AuditLog.objects.filter(field="cost", reason__contains="costs.xlsx")
    assert entries.count() == 2
    entry = entries.get(object_id=str(products["a"].pk))
    assert entry.user == owner and entry.source == "manual"
    assert "costs.xlsx" in entry.reason and entry.old_value is None


def test_csv_semicolon_cp1251_and_comma_decimals(products, accountant):
    data = "Артикул;Собівартість\nART-1;1 234,50\nART-2;99,9\n".encode("cp1251")
    run = import_costs("c.csv", data, user=accountant)
    assert run.status == ImportStatus.OK and run.updated == 2
    products["a"].refresh_from_db()
    assert products["a"].cost == Decimal("1234.50")


def test_csv_comma_delimited_utf8_bom(products, owner):
    data = "﻿sku,cost\nART-1,10.5\n".encode()
    assert import_costs("c.csv", data, user=owner).updated == 1


def test_conflicting_duplicate_rows_in_file_are_skipped(products, owner):
    data = b"sku;cost\nART-1;10\nART-1;11\nART-2;7\nART-2;7\n"
    run = import_costs("c.csv", data, user=owner)
    assert run.updated == 1  # ART-2 (same value twice is fine)
    assert any("ART-1" in line and "різні значення" in line for line in run.details["invalid"])
    products["a"].refresh_from_db()
    assert products["a"].cost is None


def test_file_validation():
    with pytest.raises(CostImportError, match="лише файли"):
        read_rows("c.xls", b"x")
    with pytest.raises(CostImportError, match="завеликий"):
        read_rows("c.csv", b"x" * (5 * 1024 * 1024 + 1))
    with pytest.raises(CostImportError, match="коректним .xlsx"):
        read_rows("c.xlsx", b"not a zip")
    with pytest.raises(CostImportError, match="Не вдалося прочитати файл Excel"):
        buf = io.BytesIO()
        with zipfile.ZipFile(buf, "w") as z:
            z.writestr("hello.txt", "hi")
        read_rows("c.xlsx", buf.getvalue())
    with pytest.raises(CostImportError, match="макрос"):
        buf = io.BytesIO()
        with zipfile.ZipFile(buf, "w") as z:
            z.writestr("xl/vbaProject.bin", "x")
        read_rows("c.xlsx", buf.getvalue())
    with pytest.raises(CostImportError, match="кодування"):
        read_rows("c.csv", b"\x98\x98;\x81\n")  # not decodable as utf-8 nor cp1251


def test_zip_bomb_rejected(monkeypatch):
    monkeypatch.setattr("apps.catalog.costs.MAX_UNCOMPRESSED_BYTES", 10)
    with pytest.raises(CostImportError, match="розпакування"):
        read_rows("c.xlsx", xlsx([["a", "b"]]))


# --- views ------------------------------------------------------------------------------------


def upload(client, name, data, url=None):
    return client.post(
        url or reverse("catalog:cost_import"), {"file": SimpleUploadedFile(name, data)}
    )


def test_cost_import_view_flow(client, owner, products):
    client.force_login(owner)
    assert client.get(reverse("catalog:cost_import")).status_code == 200
    response = upload(client, "c.csv", b"sku;cost\nART-1;10\nZZZ;1\n")
    assert response.status_code == 302
    detail = client.get(response["Location"])
    assert detail.status_code == 200 and "ZZZ" in detail.content.decode()
    assert "c.csv" in client.get(reverse("catalog:cost_import")).content.decode()


def test_cost_import_view_shows_file_errors(client, accountant, products):
    client.force_login(accountant)
    response = upload(client, "c.txt", b"x")
    assert response.status_code == 200 and "лише файли .xlsx і .csv" in response.content.decode()


def test_product_cost_edit(client, accountant, products):
    client.force_login(accountant)
    url = reverse("catalog:product_cost_edit", args=[products["a"].pk])
    assert client.post(url, {"cost": "12,5"}).status_code == 302
    products["a"].refresh_from_db()
    assert products["a"].cost == Decimal("12.50")
    entry = AuditLog.objects.filter(field="cost", user=accountant).get()
    assert entry.user == accountant and entry.source == "manual"
    client.post(url, {"cost": ""})  # clearing is allowed
    products["a"].refresh_from_db()
    assert products["a"].cost is None
    client.post(url, {"cost": "-3"})
    products["a"].refresh_from_db()
    assert products["a"].cost is None
