"""Catalog screens: capability matrix (GET and POST), cost never reaches a manager, filters,
write-only feed URL and the HTMX import button."""

import re

import httpx
import pytest
from django.core.files.uploadedfile import SimpleUploadedFile
from django.urls import reverse
from django.utils import timezone

from apps.catalog.models import (
    Brand,
    CatalogSettings,
    Category,
    ImportKind,
    ImportRun,
    ImportStatus,
    Product,
)
from apps.core.models import AuditLog
from apps.core.roles import Role

from .conftest import make_product
from .test_catalog_import import FEED_URL, FIX, SECRET

pytestmark = pytest.mark.django_db

COST = "1234.57"


@pytest.fixture
def catalog():
    root = Category.objects.create(external_id="1", name="Вентиляція")
    child = Category.objects.create(external_id="2", name="Рекуператори", parent=root)
    other = Category.objects.create(external_id="3", name="ДБЖ")
    vents, aruna = Brand.objects.create(name="Vents"), Brand.objects.create(name="ARUNA")
    p1 = make_product("1", sku="V-100", name="Рекуператор Vents 100", category=child, brand=vents)
    p1.cost = COST
    p1.save()
    p2 = make_product(
        "2",
        sku="A-1",
        name="ДБЖ ARUNA",
        name_ua="ДБЖ ARUNA укр",
        category=other,
        brand=aruna,
        available=False,
        stock_quantity=0,
    )
    p3 = make_product("3", sku="", name="Вимкнений товар", active=False, category=root)
    return {
        "root": root,
        "child": child,
        "other": other,
        "p1": p1,
        "p2": p2,
        "p3": p3,
        "vents": vents,
    }


# --- capability matrix ------------------------------------------------------------------------

ALL, OWNER_ONLY, COST_USERS = (
    {Role.OWNER, Role.MANAGER, Role.ACCOUNTANT},
    {Role.OWNER},
    {Role.OWNER, Role.ACCOUNTANT},
)


def matrix_cases():
    # (method, url name, args factory key, allowed roles)
    return [
        ("get", "catalog:product_list", None, ALL),
        ("get", "catalog:product_detail", "product", ALL),
        ("post", "catalog:product_cost_edit", "product", COST_USERS),
        ("get", "catalog:settings", None, OWNER_ONLY),
        ("post", "catalog:settings", None, OWNER_ONLY),
        ("post", "catalog:import_start", None, OWNER_ONLY),
        ("get", "catalog:import_status", None, OWNER_ONLY),
        ("get", "catalog:cost_import", None, COST_USERS),
        ("post", "catalog:cost_import", None, COST_USERS),
        ("get", "catalog:run_detail", "cost_run", COST_USERS),
        ("get", "catalog:run_detail", "feed_run", OWNER_ONLY),
        ("get", "orders:customer_list", None, ALL),
        ("get", "orders:customer_create", None, {Role.OWNER, Role.MANAGER}),
        ("post", "orders:customer_create", None, {Role.OWNER, Role.MANAGER}),
    ]


@pytest.mark.parametrize("role", list(Role))
@pytest.mark.parametrize(
    ("method", "name", "arg", "allowed"),
    matrix_cases(),
    ids=lambda v: v if isinstance(v, str) else None,
)
def test_capability_matrix(client, users_by_role, catalog, role, method, name, arg, allowed):
    objs = {
        "product": catalog["p1"].pk,
        "cost_run": ImportRun.objects.create(kind=ImportKind.COST, status=ImportStatus.OK).pk,
        "feed_run": ImportRun.objects.create(kind=ImportKind.FEED, status=ImportStatus.OK).pk,
    }
    url = reverse(name, args=[objs[arg]] if arg else [])
    client.force_login(users_by_role[role])
    response = getattr(client, method)(url, {})
    if role in allowed:
        assert response.status_code not in (403, 404), (name, role)
    else:
        assert response.status_code in (403, 404), (name, role)


@pytest.mark.parametrize(
    ("name", "args"),
    [
        ("catalog:product_list", []),
        ("catalog:settings", []),
        ("catalog:cost_import", []),
        ("orders:customer_list", []),
    ],
)
def test_anonymous_is_redirected_to_login(client, name, args):
    response = client.get(reverse(name, args=args))
    assert response.status_code == 302 and "/login/" in response["Location"]


def test_nav_links_follow_capabilities(client, users_by_role):
    client.force_login(users_by_role[Role.MANAGER])
    html = client.get(reverse("dashboard")).content.decode()
    assert "Товари" in html and "Клієнти" in html and reverse("catalog:settings") not in html
    client.force_login(users_by_role[Role.OWNER])
    assert reverse("catalog:settings") in client.get(reverse("dashboard")).content.decode()


# --- cost visibility --------------------------------------------------------------------------


@pytest.mark.parametrize(
    "query",
    [
        "",
        "?sort=margin",
        "?sort=-margin",
        "?sort=cost",
        "?sort=-cost",
        "?q=Vents&sort=-cost",
        "?has_cost=1&min_cost=1000&cost=1234.57&ordering=cost&format=csv",
    ],
)
def test_manager_never_receives_cost(client, manager, catalog, query):
    client.force_login(manager)
    response = client.get(reverse("catalog:product_list") + query)
    html = response.content.decode()
    assert response.status_code == 200 and "Рекуператор Vents 100" in html
    for leak in (COST, "1234", "234,57", "234.57", "Собівартість", "Маржа", "margin"):
        assert leak not in html, leak
    # identical row order with and without the cost sort parameters (they are ignored)
    plain = client.get(
        reverse("catalog:product_list") + "?q=Vents" * ("q=Vents" in query)
    ).content.decode()
    if "q=Vents" not in query:
        plain = client.get(reverse("catalog:product_list")).content.decode()
    rows = re.compile(r"/catalog/products/(\d+)/")
    assert rows.findall(html) == rows.findall(plain)


def test_manager_detail_has_no_cost_and_edit_is_forbidden(client, manager, catalog):
    client.force_login(manager)
    url = reverse("catalog:product_detail", args=[catalog["p1"].pk])
    html = client.get(url).content.decode()
    assert (
        COST not in html
        and "Собівартість" not in html
        and "<form" not in html.split("</header>")[1]
    )
    edit = reverse("catalog:product_cost_edit", args=[catalog["p1"].pk])
    assert client.post(edit, {"cost": "1"}).status_code == 403
    catalog["p1"].refresh_from_db()
    assert str(catalog["p1"].cost) == COST


def test_manager_queryset_does_not_fetch_cost(manager, catalog):
    product = Product.objects.for_user(manager).get(pk=catalog["p1"].pk)
    assert "cost" in product.get_deferred_fields()
    assert "cost" not in Product.objects.for_user(manager).get(pk=catalog["p1"].pk).__dict__


@pytest.mark.parametrize("role", [Role.OWNER, Role.ACCOUNTANT])
def test_cost_and_margin_for_cost_users(client, users_by_role, catalog, role):
    client.force_login(users_by_role[role])
    html = client.get(reverse("catalog:product_list") + "?sort=-margin").content.decode()
    assert "1\u00a0234,57" in html or "234,57" in html  # localised decimal
    assert "Маржа" in html
    detail = client.get(reverse("catalog:product_detail", args=[catalog["p1"].pk])).content.decode()
    assert "234,57" in detail and "Маржа" in detail
    assert Product.objects.get(pk=catalog["p1"].pk).margin_percent is not None


def test_margin_sort_orders_by_margin(client, owner, catalog):
    make_product("9", sku="M", name="Висока маржа", price="1000.00", cost="1.00")
    client.force_login(owner)
    html = client.get(reverse("catalog:product_list") + "?sort=-margin").content.decode()
    assert html.index("Висока маржа") < html.index("Рекуператор Vents 100")


# --- list: search, filters, pagination --------------------------------------------------------


def names(client, query=""):
    html = client.get(reverse("catalog:product_list") + query).content.decode()
    return [n for n in ("Рекуператор Vents 100", "ДБЖ ARUNA укр", "Вимкнений товар") if n in html]


def test_filters(client, manager, catalog):
    client.force_login(manager)
    assert names(client) == ["Рекуператор Vents 100", "ДБЖ ARUNA укр"]  # active only by default
    assert names(client, "?active=all") == [
        "Рекуператор Vents 100",
        "ДБЖ ARUNA укр",
        "Вимкнений товар",
    ]
    assert names(client, "?active=no") == ["Вимкнений товар"]
    assert names(client, "?q=рекуператор") == ["Рекуператор Vents 100"]  # case-insensitive
    assert names(client, "?q=РЕКУПЕРАТОР") == ["Рекуператор Vents 100"]
    assert names(client, "?q=a-1") == ["ДБЖ ARUNA укр"]  # sku
    assert names(client, "?q=aruna укр") == ["ДБЖ ARUNA укр"]  # name_ua
    assert names(client, f"?brand={catalog['vents'].pk}") == ["Рекуператор Vents 100"]
    assert names(client, f"?category={catalog['root'].pk}") == [
        "Рекуператор Vents 100"
    ]  # + children
    assert names(client, f"?category={catalog['root'].pk}&active=all") == [
        "Рекуператор Vents 100",
        "Вимкнений товар",
    ]
    assert names(client, "?available=no") == ["ДБЖ ARUNA укр"]
    assert names(client, "?available=yes") == ["Рекуператор Vents 100"]
    assert names(client, "?category=abc&brand=x&available=zzz&active=zzz&sort=zzz") == names(client)


def test_unavailable_products_stay_visible_in_a_mostly_unavailable_catalogue(client, manager):
    for i in range(30):
        make_product(f"u{i}", available=False, stock_quantity=0)
    make_product("only", available=True, name="Єдиний у наявності")
    client.force_login(manager)
    html = client.get(reverse("catalog:product_list")).content.decode()
    assert "Єдиний у наявності" in html and html.count("немає</td>") >= 30 - 1  # 50 per page
    assert (
        "Єдиний у наявності"
        in client.get(reverse("catalog:product_list") + "?available=yes").content.decode()
    )


def test_pagination(client, manager):
    for i in range(120):
        make_product(f"n{i}", name=f"Позиція {i:03d}")
    client.force_login(manager)
    first = client.get(reverse("catalog:product_list") + "?sort=name&q=Позиція").content.decode()
    assert "Сторінка 1 з 3" in first and "page=2" in first and "q=" in first
    third = client.get(
        reverse("catalog:product_list") + "?sort=name&q=Позиція&page=3"
    ).content.decode()
    assert "Позиція 119" in third and "Позиція 000" not in third


def test_product_detail_renders_description_as_text(client, manager):
    product = make_product(
        "x",
        raw={
            "description": "<p>Тест&nbsp;опис</p><script>alert(1)</script>",
            "params": [{"name": "Гарантия", "value": "12 мес"}],
        },
        picture_url="javascript:alert(1)",
        url="javascript:alert(2)",
    )
    client.force_login(manager)
    html = client.get(reverse("catalog:product_detail", args=[product.pk])).content.decode()
    assert "<script>" not in html and "javascript:" not in html
    assert "Тест опис" in html and "Гарантия" in html and "12 мес" in html


def test_product_detail_404(client, manager):
    client.force_login(manager)
    assert client.get(reverse("catalog:product_detail", args=[999])).status_code == 404


# --- settings and import button ---------------------------------------------------------------


def test_feed_url_write_only(client, owner):
    client.force_login(owner)
    url = reverse("catalog:settings")
    html = client.get(url).content.decode()
    assert "Ще не збережено" in html
    response = client.post(
        url, {"secret": FEED_URL.replace("&", "&amp;"), "auto_import_enabled": ""}
    )
    assert response.status_code == 302
    conf = CatalogSettings.objects.get()
    assert conf.feed_url == FEED_URL  # &amp; from an HTML page is normalised
    for page in (client.get(url), client.get(reverse("catalog:import_status"))):
        assert SECRET not in page.content.decode() and "feeds.example" not in page.content.decode()
    assert "Збережено" in client.get(url).content.decode()
    entry = AuditLog.objects.get(field="feed_url")
    assert (
        entry.new_value == "змінено" and entry.user == owner and SECRET not in repr(entry.__dict__)
    )
    # an invalid re-post does not echo the secret either
    bad = client.post(url, {"secret": "ftp://x", "auto_import_enabled": ""})
    assert bad.status_code == 200 and "https://" in bad.content.decode()
    assert SECRET not in bad.content.decode()
    # empty secret keeps the stored one; toggling auto-import works
    client.post(url, {"secret": "", "auto_import_enabled": "on"})
    conf.refresh_from_db()
    assert conf.feed_url == FEED_URL and conf.auto_import_enabled
    # explicit clear
    client.post(url, {"secret": "", "clear_secret": "on", "auto_import_enabled": ""})
    conf.refresh_from_db()
    assert conf.feed_url == ""


def test_feed_url_required_and_auto_import_needs_it(client, owner):
    client.force_login(owner)
    url = reverse("catalog:settings")
    assert "Вставте посилання" in client.post(url, {"secret": ""}).content.decode()
    response = client.post(url, {"secret": "not-a-url"})
    assert "https://" in response.content.decode()
    assert not CatalogSettings.objects.filter(feed_url__isnull=False).exclude(feed_url="").exists()


def test_import_button_runs_task_and_shows_result(client, owner, respx_mock, celery_eager):
    conf = CatalogSettings.load()
    conf.set_feed_url(FEED_URL)
    conf.save()
    respx_mock.get(FEED_URL).mock(
        return_value=httpx.Response(200, content=(FIX / "foks_shape.xml").read_bytes())
    )
    client.force_login(owner)
    response = client.post(reverse("catalog:import_start"), HTTP_HX_REQUEST="true")
    html = response.content.decode()
    assert response.status_code == 200 and "Створено 3" in html and "hx-trigger" not in html
    assert SECRET not in html and Product.objects.count() == 3
    assert ImportRun.objects.get().triggered_by == owner
    # non-HTMX: redirect
    assert client.post(reverse("catalog:import_start")).status_code == 302


def test_import_button_without_url(client, owner):
    client.force_login(owner)
    html = client.post(reverse("catalog:import_start"), HTTP_HX_REQUEST="true").content.decode()
    assert "Спершу збережіть посилання" in html


def test_import_panel_polls_while_busy_and_stops_when_stale(client, owner):
    conf = CatalogSettings.load()
    conf.record_import_state(ImportStatus.RUNNING, "Оброблено 10 із 500 товарів…")
    client.force_login(owner)
    html = client.get(reverse("catalog:import_status")).content.decode()
    assert 'hx-trigger="every 2s"' in html and "Оброблено 10 із 500" in html
    CatalogSettings.objects.update(last_import_at=timezone.now() - conf.STALE_AFTER * 2)
    html = client.get(reverse("catalog:import_status")).content.decode()
    assert "hx-trigger" not in html and "worker" in html


def test_import_button_does_not_enqueue_twice(client, owner, monkeypatch):
    conf = CatalogSettings.load()
    conf.set_feed_url(FEED_URL)
    conf.save()
    conf.record_import_state(ImportStatus.PENDING, "")
    calls = []
    monkeypatch.setattr("apps.catalog.views.import_feed.delay", lambda *a: calls.append(a))
    client.force_login(owner)
    client.post(reverse("catalog:import_start"), HTTP_HX_REQUEST="true")
    assert calls == []
    CatalogSettings.objects.update(last_import_at=timezone.now() - conf.STALE_AFTER * 2)
    client.post(reverse("catalog:import_start"), HTTP_HX_REQUEST="true")
    assert calls == [(owner.pk,)]  # only the user's pk goes to the broker


def test_run_detail_pages(client, owner):
    feed = ImportRun.objects.create(
        kind=ImportKind.FEED,
        status=ImportStatus.WARNING,
        message="m",
        details={"problems": ["X1: Немає коректної ціни."], "warnings": ["Мало товарів"]},
    )
    client.force_login(owner)
    html = client.get(reverse("catalog:run_detail", args=[feed.pk])).content.decode()
    assert "X1: Немає коректної ціни." in html and "Мало товарів" in html
    assert client.get(reverse("catalog:run_detail", args=[9999])).status_code == 404


def test_upload_without_file(client, owner):
    client.force_login(owner)
    response = client.post(reverse("catalog:cost_import"), {})
    assert response.status_code == 200 and "обов" in response.content.decode().lower()
    upload = SimpleUploadedFile("x.csv", b"name;color\na;b\n")
    html = client.post(reverse("catalog:cost_import"), {"file": upload}).content.decode()
    assert "Не знайдено колонок" in html


def test_import_start_reports_unavailable_queue(client, owner, monkeypatch):
    from apps.catalog import views
    from apps.catalog.models import CatalogSettings

    conf = CatalogSettings.load()
    conf.set_feed_url("https://feeds.example.test/f?key=k")
    conf.save()

    def boom(*args, **kwargs):
        raise ConnectionError("broker is down")

    monkeypatch.setattr(views.import_feed, "delay", boom)
    client.force_login(owner)
    response = client.post("/catalog/settings/import/", HTTP_HX_REQUEST="true")
    assert response.status_code == 200
    assert "Черга фонових задач недоступна" in response.content.decode()
    conf.refresh_from_db()
    assert not conf.import_busy
