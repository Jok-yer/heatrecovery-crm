"""Feed import: download -> validate -> batched upsert -> (guarded) deactivation.

Conventions (see CLAUDE.md, «Каталог»):
- upsert key is ``Product.external_id``; re-import updates, never duplicates;
- one feed import at a time: a ``running`` ``ImportRun`` row guarded by a partial unique index
  (a run silent for 15 minutes is considered dead and is closed as an error);
- the file is parsed completely (cheap validation pass) BEFORE the database is touched, so a
  broken/truncated feed changes nothing;
- vanished offers become ``active=False`` (journaled, source «Інтеграція») only if the feed
  was fully read AND holds at least half of the currently active products;
- the feed URL is never logged or stored in a run: only its host.
"""

from __future__ import annotations

import logging
import tempfile
from collections.abc import Iterable
from dataclasses import dataclass, field
from pathlib import Path
from urllib.parse import urlsplit

import httpx
from django.db import IntegrityError, transaction
from django.utils import timezone

from apps.core.audit import AuditSource, audit_context
from apps.integrations.http import HttpFailure, download_to_file

from .feed import CategoryRow, FeedError, FeedInfo, OfferProblem, OfferRow, iter_feed
from .models import Brand, CatalogSettings, Category, ImportKind, ImportRun, ImportStatus, Product

logger = logging.getLogger(__name__)

BATCH_SIZE = 500
MAX_FEED_BYTES = 200 * 1024 * 1024
MIN_FEED_SHARE = 0.5
MAX_PROBLEM_SAMPLES = 30
TIMEOUT = httpx.Timeout(connect=10.0, read=60.0, write=10.0, pool=10.0)
REASON = "Імпорт каталогу"
UNEXPECTED = "Непередбачена помилка імпорту. Спробуйте ще раз або зверніться до розробника."


def host_of(url: str) -> str:
    try:
        return (urlsplit(url).hostname or "")[:255]
    except ValueError:
        return ""


def download_message(exc: HttpFailure) -> str:
    kind, status = exc.kind, exc.status_code
    if kind == "timeout":
        return "Сервер фіду не відповів вчасно. Спробуйте пізніше."
    if kind == "network":
        return (
            "Не вдалося підключитися до сервера фіду. Перевірте посилання та інтернет-з'єднання "
            "сервера."
        )
    if kind == "too_large":
        return f"Файл фіду завеликий (понад {MAX_FEED_BYTES // (1024 * 1024)} МБ)."
    if kind == "server":
        return f"Сервер фіду тимчасово недоступний (HTTP {status}). Спробуйте пізніше."
    if status in (401, 403):
        return (
            f"Сервер фіду відмовив у доступі (HTTP {status}). "
            "Перевірте, що посилання повне, а ключ у ньому дійсний."
        )
    if status == 404:
        return "Фід за цим посиланням не знайдено (HTTP 404). Перевірте посилання."
    return f"Сервер фіду відхилив запит (HTTP {status}). Перевірте посилання."


@dataclass
class Counters:
    created: int = 0
    updated: int = 0
    unchanged: int = 0
    deactivated: int = 0
    reactivated: int = 0
    skipped: int = 0
    errors: int = 0
    categories: int = 0
    brands_created: int = 0
    offers_in_feed: int = 0
    processed: int = 0
    samples: list[str] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)

    def problem(self, external_id: str, reason: str) -> None:
        self.skipped += 1
        if len(self.samples) < MAX_PROBLEM_SAMPLES:
            self.samples.append(f"{external_id or '(без id)'}: {reason}")


# --- run lifecycle --------------------------------------------------------------------------


def acquire_run(*, trigger: str, user, source_name: str) -> ImportRun | None:
    """Create the single ``running`` feed run, or return None if another import is running."""
    now = timezone.now()
    ImportRun.objects.filter(
        kind=ImportKind.FEED,
        status=ImportStatus.RUNNING,
        heartbeat_at__lt=now - ImportRun.RUNNING_STALE_AFTER,
    ).update(
        status=ImportStatus.ERROR,
        finished_at=now,
        message="Імпорт перервано: обробник перестав відповідати.",
    )
    try:
        with transaction.atomic():
            return ImportRun.objects.create(
                kind=ImportKind.FEED,
                status=ImportStatus.RUNNING,
                trigger=trigger,
                source_name=source_name,
                triggered_by=user,
            )
    except IntegrityError:
        return None


def _heartbeat(run: ImportRun, counters: Counters, total: int) -> None:
    run.heartbeat_at = timezone.now()
    run.created, run.updated, run.unchanged = counters.created, counters.updated, counters.unchanged
    run.skipped, run.errors = counters.skipped, counters.errors
    run.save(update_fields=["heartbeat_at", "created", "updated", "unchanged", "skipped", "errors"])
    CatalogSettings.load().record_import_state(
        ImportStatus.RUNNING, f"Оброблено {counters.processed} із {total} товарів…"
    )


def finish_run(run: ImportRun, status: str, message: str, counters: Counters | None = None) -> None:
    run.status = status
    run.message = message
    run.finished_at = timezone.now()
    stats: dict = {}
    if counters is not None:
        run.created, run.updated, run.unchanged = (
            counters.created,
            counters.updated,
            counters.unchanged,
        )
        run.deactivated, run.skipped, run.errors = (
            counters.deactivated,
            counters.skipped,
            counters.errors,
        )
        stats = {
            "created": counters.created,
            "updated": counters.updated,
            "unchanged": counters.unchanged,
            "reactivated": counters.reactivated,
            "deactivated": counters.deactivated,
            "skipped": counters.skipped,
            "categories": counters.categories,
            "offers_in_feed": counters.offers_in_feed,
        }
        run.details = {"problems": counters.samples, "warnings": counters.warnings, **stats}
    run.save()
    CatalogSettings.load().record_import_state(status, message, stats or None)


# --- upsert ---------------------------------------------------------------------------------


class CategorySync:
    """Collects categories and upserts them (parents are linked once all are known)."""

    def __init__(self) -> None:
        self.rows: dict[str, CategoryRow] = {}
        self.ids: dict[str, int] = {}
        self._dirty = False

    def add(self, row: CategoryRow) -> None:
        self.rows[row.external_id] = row
        self._dirty = True

    def flush(self) -> None:
        if not self._dirty:
            return
        existing = {c.external_id: c for c in Category.objects.filter(external_id__in=self.rows)}
        new, changed = [], []
        for ext, row in self.rows.items():
            cat = existing.get(ext)
            if cat is None:
                new.append(Category(external_id=ext, name=row.name, raw=row.raw, active=True))
            elif (cat.name, cat.raw, cat.active) != (row.name, row.raw, True):
                cat.name, cat.raw, cat.active = row.name, row.raw, True
                changed.append(cat)
        with transaction.atomic():
            Category.objects.bulk_create(new)
            Category.objects.bulk_update(changed, ["name", "raw", "active"])
            by_ext = {c.external_id: c for c in Category.objects.filter(external_id__in=self.rows)}
            to_link = []
            for ext, row in self.rows.items():
                cat = by_ext[ext]
                parent = by_ext.get(row.parent_external_id) if row.parent_external_id else None
                parent_id = parent.pk if parent and parent.pk != cat.pk else None
                if cat.parent_id != parent_id:
                    cat.parent_id = parent_id
                    to_link.append(cat)
            Category.objects.bulk_update(to_link, ["parent"])
        self.ids = {ext: c.pk for ext, c in by_ext.items()}
        self._dirty = False


class BrandCache:
    def __init__(self) -> None:
        self.by_lower: dict[str, Brand] = {}
        self.created = 0

    def get(self, name: str) -> Brand | None:
        if not name:
            return None
        key = name.casefold()
        brand = self.by_lower.get(key)
        if brand is None:
            brand = Brand.objects.filter(name__iexact=name).first()
            if brand is None:
                brand = Brand.objects.create(name=name)
                self.created += 1
            self.by_lower[key] = brand
        return brand


def _flush_offers(
    rows: list[OfferRow],
    cats: CategorySync,
    brands: BrandCache,
    counters: Counters,
    started,
    touch_ids: list[str],
) -> None:
    cats.flush()
    ids = [r.external_id for r in rows]
    with transaction.atomic():
        existing = {p.external_id: p for p in Product.objects.filter(external_id__in=ids)}
        new, changed, unchanged_ids, reactivate = [], [], [], []
        for row in rows:
            brand = brands.get(row.brand_name)
            values = {
                "sku": row.sku,
                "name": row.name,
                "name_ua": row.name_ua,
                "price": row.price,
                "old_price": row.old_price,
                "promo_price": row.promo_price,
                "currency": row.currency,
                "available": row.available,
                "stock_quantity": row.stock_quantity,
                "picture_url": row.picture_url,
                "url": row.url,
                "category_id": cats.ids.get(row.category_external_id),
                "brand_id": brand.pk if brand else None,
                "raw": row.raw,
            }
            product = existing.get(row.external_id)
            if product is None:
                new.append(
                    Product(
                        external_id=row.external_id,
                        first_seen_at=started,
                        last_seen_at=started,
                        **values,
                    )
                )
                continue
            diff = [k for k, v in values.items() if getattr(product, k) != v]
            if diff:
                for k in diff:
                    setattr(product, k, values[k])
                product.last_seen_at = started
                changed.append(product)
            else:
                unchanged_ids.append(product.pk)
            if not product.active:
                reactivate.append(product)
        Product.objects.bulk_create(new)
        if changed:
            Product.objects.bulk_update(changed, [*Product.FEED_FIELDS, "last_seen_at"])
        if unchanged_ids:
            Product.objects.filter(pk__in=unchanged_ids).update(last_seen_at=started)
        if touch_ids:
            Product.objects.filter(external_id__in=touch_ids).update(last_seen_at=started)
        with audit_context(source=AuditSource.INTEGRATION, reason=REASON + ": товар знову у фіді"):
            for product in reactivate:
                product.active = True
                product.save(update_fields=["active"])
    counters.created += len(new)
    counters.updated += len(changed)
    counters.unchanged += len(unchanged_ids)
    counters.reactivated += len(reactivate)


def import_rows(
    rows: Iterable[CategoryRow | OfferRow | OfferProblem],
    *,
    total: int,
    run: ImportRun,
    started,
    counters: Counters,
) -> tuple[set[str], int]:
    """Upsert everything from ``rows``. Returns (seen external ids, number of valid offers)."""
    cats, brands = CategorySync(), BrandCache()
    seen: set[str] = set()
    batch: list[OfferRow] = []
    touch: list[str] = []

    def flush() -> None:
        if batch or touch:
            _flush_offers(batch, cats, brands, counters, started, touch)
            batch.clear()
            touch.clear()
            _heartbeat(run, counters, total)

    for row in rows:
        if isinstance(row, CategoryRow):
            cats.add(row)
            continue
        counters.processed += 1
        if isinstance(row, OfferProblem):
            counters.problem(row.external_id, row.reason)
            if row.external_id:
                touch.append(row.external_id)  # keep an existing product alive
        elif row.external_id in seen:
            counters.problem(row.external_id, "Повторний id товару у фіді.")
        else:
            seen.add(row.external_id)
            batch.append(row)
        if len(batch) >= BATCH_SIZE:
            flush()
    flush()
    cats.flush()
    counters.categories = len(cats.rows)
    counters.offers_in_feed = len(seen)
    counters.brands_created = brands.created
    # categories that vanished from the feed (only when we have seen some)
    if cats.rows:
        Category.objects.filter(active=True).exclude(external_id__in=list(cats.rows)).update(
            active=False
        )
    return seen, len(seen)


def deactivate_vanished(started, counters: Counters) -> None:
    qs = Product.objects.filter(active=True, last_seen_at__lt=started)
    with audit_context(source=AuditSource.INTEGRATION, reason=REASON + ": товару немає у фіді"):
        for product in qs.iterator(chunk_size=500):
            with transaction.atomic():
                product.active = False
                product.save(update_fields=["active"])
            counters.deactivated += 1


# --- entry point ----------------------------------------------------------------------------


def run_feed_import(
    *,
    url: str | None = None,
    file_path: str | Path | None = None,
    user=None,
    trigger: str = "manual",
    deactivate: bool = True,
) -> ImportRun | None:
    """Import the feed from ``file_path`` (a local file) or else from ``url``.

    Returns the finished ``ImportRun`` or None when another import is already running.
    """
    source_name = Path(file_path).name if file_path else host_of(url or "")
    run = acquire_run(trigger=trigger, user=user, source_name=source_name)
    if run is None:
        return None
    started = run.started_at
    counters = Counters()
    tmp = None
    try:
        if file_path:
            path = Path(file_path)
            if not path.is_file():
                raise FeedError("Файл фіду не знайдено.")
        else:
            if not url:
                raise FeedError("Посилання на фід не налаштовано.")
            tmp = tempfile.NamedTemporaryFile(prefix="feed-", suffix=".xml")  # noqa: SIM115
            try:
                download_to_file(
                    url,
                    tmp,
                    max_bytes=MAX_FEED_BYTES,
                    timeout=TIMEOUT,
                    label=f"catalog feed ({source_name})",
                )
            except HttpFailure as exc:
                raise FeedError(download_message(exc)) from None
            except (httpx.InvalidURL, httpx.UnsupportedProtocol):
                raise FeedError("Посилання на фід некоректне.") from None
            path = Path(tmp.name)

        # Pass 1: the whole file must be valid XML before the database is touched.
        info = FeedInfo()
        total = sum(1 for r in iter_feed(path, info) if not isinstance(r, CategoryRow))
        if total == 0:
            raise FeedError("У фіді немає жодного товару.")

        active_before = Product.objects.filter(active=True).count()
        seen, valid = import_rows(
            iter_feed(path), total=total, run=run, started=started, counters=counters
        )
        status, notes = ImportStatus.OK, []
        if not valid:
            raise FeedError("У фіді немає жодного коректного товару.")
        if not deactivate:
            notes.append("Вимкнення товарів, яких немає у фіді, пропущено за вказівкою.")
        elif active_before and valid < active_before * MIN_FEED_SHARE:
            msg = (
                f"У фіді {valid} товарів, а активних у каталозі {active_before}: це менш як "
                "половина, тому товари, яких немає у фіді, НЕ вимкнено. Перевірте фід."
            )
            counters.warnings.append(msg)
            notes.append(msg)
            status = ImportStatus.WARNING
        else:
            deactivate_vanished(started, counters)
        if counters.skipped:
            status = ImportStatus.WARNING
            notes.append(f"Пропущено товарів із помилками: {counters.skipped}.")
        message = (
            f"Створено {counters.created}, оновлено {counters.updated}, без змін "
            f"{counters.unchanged}, вимкнено {counters.deactivated}."
        )
        finish_run(run, status, " ".join([message, *notes]), counters)
    except FeedError as exc:
        counters.errors += 1
        finish_run(run, ImportStatus.ERROR, str(exc), counters)
    except Exception as exc:  # noqa: BLE001 - shown as a generic message, details never logged
        logger.error("Catalog import crashed: %s", type(exc).__name__)
        counters.errors += 1
        finish_run(run, ImportStatus.ERROR, UNEXPECTED, counters)
    finally:
        if tmp is not None:
            tmp.close()
    return run
