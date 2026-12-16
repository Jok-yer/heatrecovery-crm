"""Tolerant streaming parser of YML (``yml_catalog``) feeds (foks.biz, Prom, Rozetka).

Security: ``defusedxml`` with entities and external references forbidden (billion laughs,
XXE). A ``<!DOCTYPE yml_catalog SYSTEM "shops.dtd">`` is allowed -- the DTD is never fetched --
because real feeds carry it.

Tolerance: unknown tags go to ``raw["extra"]``; missing optional tags are fine; decimals with
comma or dot; CDATA and any encoding declared in the prolog (expat decodes); empty article.

The parser only yields plain rows; it never touches the database.
"""

from __future__ import annotations

import re
from collections.abc import Iterator
from dataclasses import dataclass, field
from decimal import ROUND_HALF_UP, Decimal, InvalidOperation
from pathlib import Path
from typing import Any
from xml.etree.ElementTree import ParseError

from defusedxml import DefusedXmlException
from defusedxml.ElementTree import iterparse

MAX_TEXT = 50_000
MAX_MONEY = Decimal("9999999999.99")


class FeedError(Exception):
    """Whole-feed failure. ``str(exc)`` is a plain-Ukrainian message, never a secret."""


@dataclass
class CategoryRow:
    external_id: str
    name: str
    parent_external_id: str = ""
    raw: dict[str, Any] = field(default_factory=dict)


@dataclass
class OfferRow:
    external_id: str
    sku: str
    name: str
    name_ua: str
    price: Decimal
    old_price: Decimal | None
    promo_price: Decimal | None
    currency: str
    available: bool
    stock_quantity: int | None
    picture_url: str
    url: str
    category_external_id: str
    brand_name: str
    raw: dict[str, Any]


@dataclass
class OfferProblem:
    external_id: str
    reason: str


@dataclass
class FeedInfo:
    root_tag: str = ""
    offers_seen: bool = False


_SPACES = re.compile(r"[\s  ]+")
_NOT_NUMBER = re.compile(r"[^0-9,.\-]")


def parse_decimal(text: str | None) -> Decimal | None:
    """'1 234,50' / '1234.5' / '1.234,50' / '1234.50 UAH' -> Decimal(2 places) or None."""
    if text is None:
        return None
    cleaned = _NOT_NUMBER.sub("", _SPACES.sub("", text))
    if not cleaned or cleaned in {"-", ",", "."}:
        return None
    if "," in cleaned and "." in cleaned:
        decimal_sep = "," if cleaned.rfind(",") > cleaned.rfind(".") else "."
        thousands = "." if decimal_sep == "," else ","
        cleaned = cleaned.replace(thousands, "").replace(decimal_sep, ".")
    else:
        cleaned = cleaned.replace(",", ".")
    try:
        value = Decimal(cleaned)
    except InvalidOperation:
        return None
    if not value.is_finite() or abs(value) > MAX_MONEY:
        return None
    return value.quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)


def _parse_int(text: str | None) -> int | None:
    value = parse_decimal(text)
    if value is None:
        return None
    return max(int(value), 0)


def _text(elem) -> str:
    return (
        _SPACES.sub(" ", "".join(elem.itertext())).strip()
        if len(elem)
        else (elem.text or "").strip()
    )


def _long_text(elem) -> str:
    return ("".join(elem.itertext())).strip()[:MAX_TEXT]


_TRUE = {"true", "1", "yes", "y", "так"}
_PRICE_OLD = {"price_old", "oldprice", "old_price"}
_PROMO = {"price_promo", "promo_price", "pricepromo"}
_STOCK = {"stock_quantity", "quantity_in_stock", "quantity", "stock"}
_KNOWN = (
    {"name", "name_ua", "price", "currencyid", "categoryid", "picture", "vendor", "vendorcode"}
    | {"article", "barcode", "description", "description_ua", "url", "param"}
    | {"typeprefix", "model"}
    | _PRICE_OLD
    | _PROMO
    | _STOCK
)


def parse_offer(elem) -> OfferRow | OfferProblem:
    external_id = (elem.get("id") or "").strip()
    if not external_id:
        return OfferProblem("", "У товару немає атрибута id.")
    raw: dict[str, Any] = {}
    texts: dict[str, str] = {}
    pictures: list[str] = []
    barcodes: list[str] = []
    params: list[dict[str, str]] = []
    extra: dict[str, str] = {}
    for child in elem:
        if not isinstance(child.tag, str):  # comments / processing instructions
            continue
        tag = child.tag.strip().lower()
        if tag == "picture":
            if value := _text(child):
                pictures.append(value)
        elif tag == "barcode":
            if value := _text(child):
                barcodes.append(value)
        elif tag == "param":
            name = (child.get("name") or "").strip()
            value = _text(child)
            if name and value:
                param = {"name": name, "value": value}
                if unit := (child.get("unit") or "").strip():
                    param["unit"] = unit
                params.append(param)
        elif tag in ("description", "description_ua"):
            raw[tag] = _long_text(child)
        elif tag in _KNOWN:
            texts.setdefault(tag, _text(child))
        elif value := _text(child):
            extra[child.tag.strip()] = value[:2000]

    price = parse_decimal(texts.get("price"))
    if price is None or price < 0:
        return OfferProblem(external_id, "Немає коректної ціни.")
    name = texts.get("name", "")
    if not name:
        name = " ".join(
            p for p in (texts.get("typeprefix"), texts.get("vendor"), texts.get("model")) if p
        )
    if not name:
        return OfferProblem(external_id, "Немає назви.")

    sku = texts.get("vendorcode") or texts.get("article") or ""
    if texts.get("vendorcode") and texts.get("article") and texts["article"] != sku:
        raw["article"] = texts["article"]
    old_price = next((parse_decimal(texts[t]) for t in _PRICE_OLD if t in texts), None)
    promo = next((parse_decimal(texts[t]) for t in _PROMO if t in texts), None)
    stock = next((_parse_int(texts[t]) for t in _STOCK if t in texts), None)

    flag = (elem.get("available") or "").strip().lower()
    if flag:
        available = flag in _TRUE
    else:
        available = stock > 0 if stock is not None else True

    if pictures:
        raw["pictures"] = pictures
    if barcodes:
        raw["barcodes"] = barcodes
    if params:
        raw["params"] = params
    if extra:
        raw["extra"] = extra
    attrs = {k: v for k, v in elem.attrib.items() if k not in ("id", "available")}
    if attrs:
        raw["attrs"] = attrs

    return OfferRow(
        external_id=external_id[:64],
        sku=sku[:128],
        name=name[:500],
        name_ua=texts.get("name_ua", "")[:500],
        price=price,
        old_price=old_price if old_price is not None and old_price >= 0 else None,
        promo_price=promo if promo is not None and promo >= 0 else None,
        currency=(texts.get("currencyid") or "UAH")[:8],
        available=available,
        stock_quantity=stock,
        picture_url=(pictures[0] if pictures else "")[:1000],
        url=texts.get("url", "")[:1000],
        category_external_id=texts.get("categoryid", "")[:64],
        brand_name=_SPACES.sub(" ", texts.get("vendor", "")).strip()[:255],
        raw=raw,
    )


def parse_category(elem) -> CategoryRow | None:
    external_id = (elem.get("id") or "").strip()
    if not external_id:
        return None
    raw = {k: v for k, v in elem.attrib.items() if k not in ("id", "parentId", "parentid")}
    parent = (elem.get("parentId") or elem.get("parentid") or "").strip()
    return CategoryRow(
        external_id=external_id[:64],
        name=(_text(elem) or external_id)[:255],
        parent_external_id=parent[:64],
        raw=raw,
    )


def iter_feed(
    path: Path | str, info: FeedInfo | None = None
) -> Iterator[CategoryRow | OfferRow | OfferProblem]:
    """Stream rows of the feed file. Raises ``FeedError`` (Ukrainian message) on bad XML."""
    info = info if info is not None else FeedInfo()
    stack: list[str] = []
    try:
        with open(path, "rb") as fh:
            for event, elem in iterparse(fh, events=("start", "end")):
                tag = elem.tag.lower() if isinstance(elem.tag, str) else ""
                if event == "start":
                    if not stack:
                        info.root_tag = tag
                    stack.append(tag)
                    continue
                parent = stack[-2] if len(stack) > 1 else ""
                stack.pop()
                if tag == "category" and parent == "categories":
                    row = parse_category(elem)
                    elem.clear()
                    if row is not None:
                        yield row
                elif tag == "offer" and parent == "offers":
                    info.offers_seen = True
                    row = parse_offer(elem)
                    elem.clear()
                    yield row
    except DefusedXmlException:
        raise FeedError(
            "Фід містить заборонені конструкції XML (сутності або зовнішні посилання) "
            "і відхилений з міркувань безпеки."
        ) from None
    except ParseError:
        raise FeedError(
            "Відповідь не схожа на коректний XML-фід: це може бути веб-сторінка, повідомлення "
            "про помилку або обірваний файл."
        ) from None
    except (UnicodeDecodeError, LookupError):
        raise FeedError(
            "Не вдалося прочитати кодування файлу. Очікується XML у UTF-8 або windows-1251."
        ) from None
    if not info.offers_seen:
        raise FeedError(
            "XML прочитано, але в ньому немає товарів. "
            "Очікується структура <yml_catalog><shop><offers><offer>…"
        )
