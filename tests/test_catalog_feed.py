"""YML parser: tolerant to real-world feeds, strict about hostile XML."""

from decimal import Decimal
from pathlib import Path

import pytest

from apps.catalog.feed import (
    CategoryRow,
    FeedError,
    FeedInfo,
    OfferProblem,
    OfferRow,
    iter_feed,
    parse_decimal,
)

FIX = Path(__file__).parent / "fixtures" / "catalog"


def parse(name):
    rows = list(iter_feed(FIX / name))
    cats = [r for r in rows if isinstance(r, CategoryRow)]
    offers = {}
    for r in rows:
        if isinstance(r, OfferRow):
            offers.setdefault(r.external_id, r)
    problems = [r for r in rows if isinstance(r, OfferProblem)]
    return cats, offers, problems


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("1234.5", "1234.50"),
        ("1 234,56", "1234.56"),
        ("1 234,56", "1234.56"),
        ("1.234,56", "1234.56"),
        ("1,234.56", "1234.56"),
        ("99,9", "99.90"),
        ("1500 UAH", "1500.00"),
        ("0", "0.00"),
        ("", None),
        ("abc", None),
        (None, None),
        ("-", None),
    ],
)
def test_parse_decimal(text, expected):
    assert parse_decimal(text) == (Decimal(expected) if expected else None)


def test_real_feed_shape():
    info = FeedInfo()
    rows = list(iter_feed(FIX / "foks_shape.xml", info))
    assert info.root_tag == "yml_catalog"
    cats = [r for r in rows if isinstance(r, CategoryRow)]
    offers = {r.external_id: r for r in rows if isinstance(r, OfferRow)}
    assert [c.external_id for c in cats] == ["4640032", "4640033"]
    assert all(c.parent_external_id == "" for c in cats)
    assert cats[0].raw == {"rz_id": "4640032"}
    assert cats[0].name == "Автономные системы резервного питания"

    first = offers["1001"]
    assert first.sku == "037288/2"
    assert first.price == Decimal("12500.50")
    assert first.old_price == Decimal("14000.00")
    assert first.promo_price == Decimal("11900.00")
    assert first.name_ua.startswith("Джерело")
    assert first.available is True and first.stock_quantity == 5
    assert first.picture_url.endswith("/1.jpg") and len(first.raw["pictures"]) == 2
    assert "&nbsp;" in first.raw["description"] and "<p>" in first.raw["description"]
    assert first.raw["params"][1] == {"name": "Вес", "value": "8.5", "unit": "кг"}
    assert first.raw["extra"] == {"keywords": "ДБЖ, ups"}
    assert first.brand_name == "ARUNA"

    second = offers["1002"]  # same article as the first one: allowed
    assert second.sku == first.sku
    assert second.available is False and second.stock_quantity == 0
    assert "&nbsp;" in second.raw["description"]  # escaped text decodes to HTML, stored as is
    assert second.old_price is None and second.promo_price is None


def test_generic_feed_tolerance():
    cats, offers, problems = parse("generic.xml")
    assert {c.external_id: c.parent_external_id for c in cats} == {"1": "", "2": "1", "3": "2"}
    a1 = offers["A1"]
    assert a1.price == Decimal("1234.56") and a1.old_price == Decimal("1500.50")
    assert a1.sku == "V-1" and a1.stock_quantity == 7
    assert a1.raw["barcodes"] == ["4820000000011"]
    assert a1.raw["attrs"] == {"group_id": "G1"}
    assert a1.raw["extra"] == {"weird_tag": "x"}
    assert "<b>товару</b> & більше" in a1.raw["description"]
    assert a1.raw["params"][0] == {"name": "Потужність", "value": "120", "unit": "Вт"}
    a2 = offers["A2"]  # no article, no <available>, no currency
    assert a2.sku == "" and a2.available is True and a2.currency == "UAH"
    assert a2.price == Decimal("99.90")
    assert offers["A3"].name == "Вентилятор Blauberg Iso 100"
    assert [p.external_id for p in problems] == [
        "BAD1"
    ]  # no price; duplicate id is the importer's job


def test_windows_1251_declared_in_prolog():
    cats, offers, _ = parse("cp1251.xml")
    assert offers["A1"].name_ua == "Рекуператор Vents 1 (укр.)"
    assert cats[0].name == "Вентиляція"


def test_doctype_with_external_dtd_is_not_fetched_and_not_fatal(tmp_path):
    path = tmp_path / "f.xml"
    path.write_text(
        '<?xml version="1.0" encoding="UTF-8"?><!DOCTYPE yml_catalog SYSTEM "shops.dtd">\n'
        '<yml_catalog date="2026-12-15 00:25"><shop><offers>'
        '<offer id="1" available="true"><name>X</name><price>5</price></offer>'
        "</offers></shop></yml_catalog>",
        encoding="utf-8",
    )
    assert [r.external_id for r in iter_feed(path) if isinstance(r, OfferRow)] == ["1"]


@pytest.mark.parametrize("name", ["billion_laughs.xml", "xxe.xml"])
def test_malicious_xml_rejected(name):
    with pytest.raises(FeedError, match="заборонені конструкції"):
        list(iter_feed(FIX / name))


@pytest.mark.parametrize(
    ("name", "fragment"),
    [("html_page.html", "не схожа на коректний XML"), ("no_offers.xml", "немає товарів")],
)
def test_not_a_feed(name, fragment):
    with pytest.raises(FeedError, match=fragment):
        list(iter_feed(FIX / name))


def test_truncated_file_is_an_error(tmp_path):
    path = tmp_path / "t.xml"
    path.write_bytes((FIX / "generic.xml").read_bytes()[:600])
    with pytest.raises(FeedError, match="обірваний"):
        list(iter_feed(path))


def test_wrong_encoding_bytes(tmp_path):
    path = tmp_path / "bad.xml"
    path.write_bytes(b'<?xml version="1.0" encoding="utf-8"?><yml_catalog>\xff\xfe</yml_catalog>')
    with pytest.raises(FeedError):
        list(iter_feed(path))


def test_offer_without_id_and_name(tmp_path):
    path = tmp_path / "x.xml"
    path.write_text(
        "<yml_catalog><shop><offers><offer><name>a</name><price>1</price></offer>"
        '<offer id="2"><price>1</price></offer>'
        '<offer id="3"><name>ok</name><price>2</price></offer>'
        "</offers></shop></yml_catalog>",
        encoding="utf-8",
    )
    rows = list(iter_feed(path))
    assert [type(r).__name__ for r in rows] == ["OfferProblem", "OfferProblem", "OfferRow"]
