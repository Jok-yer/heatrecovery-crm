"""Feed import: upsert, deactivation guard, lock, task end-to-end, secrecy of the URL."""

import logging
import shutil
from pathlib import Path

import httpx
import pytest
from django.core.management import call_command
from django.core.management.base import CommandError
from django.utils import timezone

from apps.catalog.importer import MIN_FEED_SHARE, acquire_run, host_of, run_feed_import
from apps.catalog.models import (
    Brand,
    CatalogSettings,
    Category,
    ImportKind,
    ImportRun,
    ImportStatus,
    Product,
)
from apps.catalog.tasks import import_feed
from apps.core.models import AuditLog

pytestmark = pytest.mark.django_db

FIX = Path(__file__).parent / "fixtures" / "catalog"
FEED_URL = "https://feeds.example.invalid/s/pb/f?key=SECRET-KEY-9e2bc042&type=yml_catalog&ext=xml"
SECRET = "SECRET-KEY-9e2bc042"


def feed_xml(offer_ids, *, price="10"):
    offers = "".join(
        f'<offer id="{i}" available="true"><name>Товар {i}</name><price>{price}</price>'
        f"<article>S{i}</article></offer>"
        for i in offer_ids
    )
    return (
        '<?xml version="1.0" encoding="UTF-8"?><yml_catalog><shop><categories>'
        '<category id="1">Кат</category></categories>'
        f"<offers>{offers}</offers></shop></yml_catalog>"
    )


def write(tmp_path, text, name="f.xml"):
    path = tmp_path / name
    path.write_text(text, encoding="utf-8")
    return path


def test_first_import_and_reimport_is_idempotent():
    run = run_feed_import(file_path=FIX / "foks_shape.xml")
    assert run.status == ImportStatus.OK
    assert (run.created, run.updated, run.unchanged) == (3, 0, 0)
    assert Product.objects.count() == 3
    assert Category.objects.count() == 2 and Brand.objects.count() == 3
    first = Product.objects.get(external_id="1001")
    assert first.display_name.startswith("Джерело")
    assert first.category.raw == {"rz_id": "4640032"}
    assert Product.objects.filter(sku="037288/2").count() == 2  # sku is not unique

    again = run_feed_import(file_path=FIX / "foks_shape.xml")
    assert (again.created, again.updated, again.unchanged) == (0, 0, 3)
    assert Product.objects.count() == 3 and Category.objects.count() == 2


def test_reimport_applies_updates_without_audit_flood(tmp_path):
    run_feed_import(file_path=write(tmp_path, feed_xml(range(1, 6), price="10")))
    assert AuditLog.objects.count() == 0  # creation and price are not journaled
    run = run_feed_import(file_path=write(tmp_path, feed_xml(range(1, 6), price="12,5")))
    assert (run.created, run.updated) == (0, 5)
    assert set(Product.objects.values_list("price", flat=True)) == {12.5}
    assert AuditLog.objects.count() == 0


def test_cost_survives_reimport(tmp_path):
    run_feed_import(file_path=write(tmp_path, feed_xml([1])))
    product = Product.objects.get(external_id="1")
    product.cost = "7.00"
    product.save()
    run_feed_import(file_path=write(tmp_path, feed_xml([1], price="99")))
    product = Product.objects.get(external_id="1")
    assert str(product.cost) == "7.00" and str(product.price) == "99.00"


def test_nested_categories_and_brands_case_insensitive():
    run_feed_import(file_path=FIX / "generic.xml")
    leaf = Category.objects.get(external_id="3")
    assert leaf.parent.external_id == "2" and leaf.parent.parent.external_id == "1"
    assert Brand.objects.filter(name__iexact="vents").count() == 1  # Vents / VENTS
    assert Product.objects.get(external_id="A1").name == "Рекуператор Vents 1"  # first wins


def test_generic_feed_reports_skipped_rows():
    run = run_feed_import(file_path=FIX / "generic.xml")
    assert run.status == ImportStatus.WARNING
    assert run.skipped == 2  # no price + duplicate id
    assert any("BAD1" in p for p in run.details["problems"])
    assert not Product.objects.filter(external_id="BAD1").exists()


def test_vanished_offers_are_deactivated_and_journaled(tmp_path):
    run_feed_import(file_path=write(tmp_path, feed_xml(range(1, 11))))
    run = run_feed_import(file_path=write(tmp_path, feed_xml(range(1, 8))))
    assert run.deactivated == 3 and run.status == ImportStatus.OK
    assert Product.objects.filter(active=False).count() == 3
    entries = AuditLog.objects.filter(field="active")
    assert entries.count() == 3 and set(entries.values_list("source", flat=True)) == {"integration"}
    # comes back -> reactivated (and journaled), never duplicated
    back = run_feed_import(file_path=write(tmp_path, feed_xml(range(1, 11))))
    assert Product.objects.filter(active=True).count() == 10 and Product.objects.count() == 10
    assert back.details["reactivated"] == 3


def test_guard_blocks_deactivation_when_feed_is_suspiciously_small(tmp_path):
    run_feed_import(file_path=write(tmp_path, feed_xml(range(1, 11))))
    run = run_feed_import(file_path=write(tmp_path, feed_xml(range(1, 5))))  # 4 < 50% of 10
    assert run.status == ImportStatus.WARNING and run.deactivated == 0
    assert "НЕ вимкнено" in run.message
    assert Product.objects.filter(active=True).count() == 10
    assert MIN_FEED_SHARE == 0.5
    exactly_half = run_feed_import(file_path=write(tmp_path, feed_xml(range(1, 6))))
    assert exactly_half.deactivated == 5


def test_no_deactivate_flag(tmp_path):
    run_feed_import(file_path=write(tmp_path, feed_xml(range(1, 5))))
    run = run_feed_import(file_path=write(tmp_path, feed_xml(range(1, 4))), deactivate=False)
    assert run.deactivated == 0 and "пропущено за вказівкою" in run.message


def test_broken_feed_changes_nothing(tmp_path):
    run_feed_import(file_path=write(tmp_path, feed_xml(range(1, 6))))
    broken = feed_xml(range(1, 3), price="1")[:-40]  # truncated
    run = run_feed_import(file_path=write(tmp_path, broken))
    assert run.status == ImportStatus.ERROR and "XML" in run.message
    assert Product.objects.filter(active=True).count() == 5
    assert set(Product.objects.values_list("price", flat=True)) == {10}


@pytest.mark.parametrize("name", ["billion_laughs.xml", "xxe.xml"])
def test_malicious_feed_rejected(name):
    run = run_feed_import(file_path=FIX / name)
    assert run.status == ImportStatus.ERROR and "заборонені" in run.message
    assert Product.objects.count() == 0


def test_missing_file_and_no_url():
    assert "не знайдено" in run_feed_import(file_path="/nonexistent.xml").message
    assert "не налаштовано" in run_feed_import(url=None).message


# --- lock -----------------------------------------------------------------------------------


def test_only_one_import_at_a_time(tmp_path):
    first = acquire_run(trigger="manual", user=None, source_name="x")
    assert first is not None
    assert acquire_run(trigger="manual", user=None, source_name="x") is None
    assert run_feed_import(file_path=write(tmp_path, feed_xml([1]))) is None
    assert Product.objects.count() == 0


def test_stale_running_import_is_taken_over():
    stale = acquire_run(trigger="manual", user=None, source_name="x")
    ImportRun.objects.filter(pk=stale.pk).update(
        heartbeat_at=timezone.now() - ImportRun.RUNNING_STALE_AFTER * 2
    )
    fresh = acquire_run(trigger="manual", user=None, source_name="x")
    assert fresh is not None and fresh.pk != stale.pk
    stale.refresh_from_db()
    assert stale.status == ImportStatus.ERROR


def test_cost_runs_do_not_block_feed_runs():
    ImportRun.objects.create(kind=ImportKind.COST, status=ImportStatus.RUNNING)
    assert acquire_run(trigger="manual", user=None, source_name="x") is not None


# --- task end to end (eager celery, mocked download) ------------------------------------------


@pytest.fixture
def feed_conf():
    conf = CatalogSettings.load()
    conf.set_feed_url(FEED_URL)
    conf.save()
    return conf


def test_task_success(feed_conf, respx_mock, celery_eager, caplog):
    caplog.set_level(logging.DEBUG)
    body = (FIX / "foks_shape.xml").read_bytes()
    route = respx_mock.get(FEED_URL).mock(return_value=httpx.Response(200, content=body))
    assert import_feed.delay().get() == "ok"
    assert route.called and Product.objects.count() == 3
    conf = CatalogSettings.objects.get()
    assert conf.last_import_status == ImportStatus.OK and "Створено 3" in conf.last_import_message
    run = ImportRun.objects.get()
    assert run.source_name == "feeds.example.invalid"
    assert SECRET not in caplog.text


@pytest.mark.parametrize(
    ("response", "fragment"),
    [
        (httpx.Response(403), "відмовив у доступі (HTTP 403)"),
        (httpx.Response(404), "не знайдено (HTTP 404)"),
        (httpx.Response(200, content=b"<html><body><br></body></html>"), "не схожа на коректний"),
        (httpx.Response(200, content=b"plain text"), "не схожа на коректний"),
        (httpx.Response(200, content=b""), "не схожа на коректний"),
        (httpx.ReadTimeout("slow"), "не відповів вчасно"),
        (httpx.ConnectError("down"), "Не вдалося підключитися"),
        (httpx.Response(503), "тимчасово недоступний"),
    ],
)
def test_task_failures_have_human_messages(
    feed_conf, respx_mock, celery_eager, no_sleep, caplog, response, fragment
):
    caplog.set_level(logging.DEBUG)
    Product.objects.create(external_id="keep", name="Keep", price=1)
    if isinstance(response, Exception):
        respx_mock.get(FEED_URL).mock(side_effect=[response] * 5)
    else:
        respx_mock.get(FEED_URL).mock(return_value=response)
    assert import_feed.delay().get() == "error"
    conf = CatalogSettings.objects.get()
    assert conf.last_import_status == ImportStatus.ERROR and fragment in conf.last_import_message
    assert SECRET not in conf.last_import_message + ImportRun.objects.get().message
    assert SECRET not in caplog.text
    assert Product.objects.get(external_id="keep").active is True


def test_task_retries_5xx_then_succeeds(feed_conf, respx_mock, celery_eager, no_sleep):
    body = (FIX / "foks_shape.xml").read_bytes()
    respx_mock.get(FEED_URL).mock(
        side_effect=[httpx.Response(502), httpx.Response(200, content=body)]
    )
    assert import_feed.delay().get() == "ok"
    assert no_sleep == [1.0]


def test_download_size_limit(feed_conf, respx_mock, celery_eager, monkeypatch):
    monkeypatch.setattr("apps.catalog.importer.MAX_FEED_BYTES", 100)
    respx_mock.get(FEED_URL).mock(return_value=httpx.Response(200, content=b"x" * 500))
    assert import_feed.delay().get() == "error"
    assert "завеликий" in CatalogSettings.objects.get().last_import_message


def test_task_auto_does_nothing_unless_enabled(feed_conf, respx_mock, celery_eager):
    route = respx_mock.get(FEED_URL)
    assert import_feed.delay(auto=True).get() == "disabled"
    assert not route.called and not ImportRun.objects.exists()
    feed_conf.auto_import_enabled = True
    feed_conf.save()
    route.mock(return_value=httpx.Response(200, content=(FIX / "foks_shape.xml").read_bytes()))
    assert import_feed.delay(auto=True).get() == "ok"
    assert ImportRun.objects.get().trigger == "auto"


def test_task_busy(feed_conf, celery_eager):
    acquire_run(trigger="manual", user=None, source_name="x")
    assert import_feed.delay().get() == "busy"


def test_task_args_carry_no_url(feed_conf, owner):
    signature = import_feed.s(owner.pk)
    assert signature.args == (owner.pk,) and FEED_URL not in repr(signature)


def test_beat_schedule_runs_daily_at_night_with_auto_flag(settings):
    entry = settings.CELERY_BEAT_SCHEDULE["catalog-feed-import"]
    assert entry["task"] == "catalog.import_feed" and entry["kwargs"] == {"auto": True}
    assert entry["schedule"].hour == {3}


def test_feed_url_is_encrypted_and_journaled_as_marker(feed_conf):
    from django.db import connection

    with connection.cursor() as cursor:
        cursor.execute("select feed_url from catalog_catalogsettings")
        stored = cursor.fetchone()[0]
    assert SECRET not in stored and stored.startswith("gAAAA")
    entry = AuditLog.objects.get(field="feed_url")
    assert entry.new_value == "змінено" and entry.old_value is None
    assert SECRET not in repr(CatalogSettings.objects.get()) + str(CatalogSettings.objects.get())


def test_host_of():
    assert host_of(FEED_URL) == "feeds.example.invalid"
    assert host_of("not a url") == ""


# --- management command ----------------------------------------------------------------------


def test_command_with_file(tmp_path, capsys):
    shutil.copy(FIX / "generic.xml", tmp_path / "g.xml")
    call_command("import_feed", "--file", str(tmp_path / "g.xml"))
    out = capsys.readouterr().out
    assert "Створено" in out and Product.objects.count() == 3


def test_command_errors(tmp_path):
    with pytest.raises(CommandError, match="не збережено"):
        call_command("import_feed")
    with pytest.raises(CommandError, match="не вдався"):
        call_command("import_feed", "--file", str(FIX / "xxe.xml"))
    acquire_run(trigger="manual", user=None, source_name="x")
    with pytest.raises(CommandError, match="уже виконується"):
        call_command("import_feed", "--file", str(FIX / "generic.xml"))


def test_import_in_several_batches(tmp_path, monkeypatch):
    monkeypatch.setattr("apps.catalog.importer.BATCH_SIZE", 100)
    path = write(tmp_path, feed_xml(range(1, 351)))
    run = run_feed_import(file_path=path)
    assert run.created == 350 and Product.objects.count() == 350
    assert CatalogSettings.objects.get().last_import_status == ImportStatus.OK
    again = run_feed_import(file_path=path)
    assert again.unchanged == 350 and Product.objects.count() == 350


def test_unexpected_crash_is_a_generic_message(tmp_path, monkeypatch, caplog):
    def boom(*args, **kwargs):
        raise RuntimeError(f"db exploded {SECRET}")

    monkeypatch.setattr("apps.catalog.importer.import_rows", boom)
    run = run_feed_import(file_path=write(tmp_path, feed_xml([1])))
    assert run.status == ImportStatus.ERROR and "Непередбачена помилка" in run.message
    assert SECRET not in caplog.text and SECRET not in run.message


def test_task_crash_outside_the_run_is_reported(feed_conf, celery_eager, monkeypatch):
    def boom(**kwargs):
        raise RuntimeError("db down")

    monkeypatch.setattr("apps.catalog.tasks.run_feed_import", boom)
    assert import_feed.delay().get() == "error"
    conf = CatalogSettings.objects.get()
    assert (
        conf.last_import_status == ImportStatus.ERROR
        and "Непередбачена" in conf.last_import_message
    )
