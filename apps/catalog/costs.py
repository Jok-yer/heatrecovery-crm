"""Cost (собівартість) import from .xlsx / .csv with two columns: article and cost.

Safety: size limit, only .xlsx/.csv, macros (vbaProject) and zip bombs rejected, ``openpyxl``
in read-only mode (no formulas evaluated, no external links followed), row cap.
Matching: by ``sku`` (case-insensitive); fallback by ``external_id``. A sku shared by several
products is ambiguous -> the row is skipped and listed. Nothing is guessed.
"""

from __future__ import annotations

import csv
import io
import re
import zipfile
from dataclasses import dataclass, field
from decimal import Decimal

from django.db import transaction
from django.db.models.functions import Lower
from django.utils import timezone

from apps.core.audit import AuditSource, audit_context

from .feed import parse_decimal
from .models import ImportKind, ImportRun, ImportStatus, Product

MAX_UPLOAD_BYTES = 5 * 1024 * 1024
MAX_UNCOMPRESSED_BYTES = 100 * 1024 * 1024
MAX_ROWS = 100_000
MAX_LISTED = 200
HEADER_SCAN_ROWS = 10

SKU_HEADERS = {
    "артикул",
    "sku",
    "vendorcode",
    "vendor code",
    "код",
    "код товару",
    "артикул товару",
    "article",
    "арт",
    "арт.",
    "код товара",
    "артикул товара",
    "id",
}
COST_WORDS = ("собів", "себесто", "закуп", "cost", "вартість закуп")


class CostImportError(Exception):
    """Unusable file. ``str(exc)`` is a plain-Ukrainian message."""


@dataclass
class CostReport:
    filename: str = ""
    rows: int = 0
    matched: int = 0
    updated: int = 0
    unchanged: int = 0
    invalid: list[str] = field(default_factory=list)
    unmatched: list[str] = field(default_factory=list)
    ambiguous: list[str] = field(default_factory=list)
    conflicts: list[str] = field(default_factory=list)

    @property
    def has_problems(self) -> bool:
        return bool(self.invalid or self.unmatched or self.ambiguous or self.conflicts)


def _norm_header(value) -> str:
    return re.sub(r"\s+", " ", str(value or "").strip().lower()).strip(" ,:")


def _is_sku_header(h: str) -> bool:
    base = h.split(",")[0].strip()
    return h in SKU_HEADERS or base in SKU_HEADERS or h.startswith("артикул")


def _is_cost_header(h: str) -> bool:
    return any(w in h for w in COST_WORDS)


def _cell_text(value) -> str:
    if value is None:
        return ""
    if isinstance(value, float) and value.is_integer():
        return str(int(value))
    return str(value).strip()


def parse_cost(value) -> Decimal | None:
    if value is None or value == "":
        return None
    if isinstance(value, bool):
        return None
    if isinstance(value, int | float | Decimal):
        text = format(Decimal(str(value)), "f")
    else:
        text = str(value)
    cost = parse_decimal(text)
    return cost if cost is not None and cost > 0 else None


# --- reading files --------------------------------------------------------------------------


def _read_csv(data: bytes) -> list[list[str]]:
    for encoding in ("utf-8-sig", "cp1251"):
        try:
            text = data.decode(encoding)
            break
        except UnicodeDecodeError:
            continue
    else:
        raise CostImportError("Не вдалося прочитати кодування CSV. Збережіть файл у UTF-8.")
    first = text.split("\n", 1)[0]
    delimiter = max((";", "\t", ","), key=first.count) if any(d in first for d in ";\t,") else ";"
    reader = csv.reader(io.StringIO(text), delimiter=delimiter)
    rows = []
    for i, row in enumerate(reader):
        if i >= MAX_ROWS:
            raise CostImportError(f"У файлі понад {MAX_ROWS} рядків.")
        rows.append(row)
    return rows


def _read_xlsx(data: bytes) -> list[list]:
    from openpyxl import load_workbook

    if not zipfile.is_zipfile(io.BytesIO(data)):
        raise CostImportError("Файл не є коректним .xlsx (очікується книга Excel).")
    with zipfile.ZipFile(io.BytesIO(data)) as archive:
        infos = archive.infolist()
        if any(i.filename.lower().endswith("vbaproject.bin") for i in infos):
            raise CostImportError("Файли з макросами не приймаються. Збережіть звичайний .xlsx.")
        if sum(i.file_size for i in infos) > MAX_UNCOMPRESSED_BYTES:
            raise CostImportError("Файл надто великий після розпакування.")
    try:
        workbook = load_workbook(io.BytesIO(data), read_only=True, data_only=True)
        sheet = workbook.worksheets[0]
        rows = []
        for i, row in enumerate(sheet.iter_rows(values_only=True)):
            if i >= MAX_ROWS:
                raise CostImportError(f"У файлі понад {MAX_ROWS} рядків.")
            rows.append(list(row))
        workbook.close()
    except CostImportError:
        raise
    except Exception:  # noqa: BLE001 - any openpyxl/zip failure means an unusable file
        raise CostImportError(
            "Не вдалося прочитати файл Excel. Перевірте, що він не пошкоджений."
        ) from None
    return rows


def read_rows(filename: str, data: bytes) -> list[list]:
    if len(data) > MAX_UPLOAD_BYTES:
        raise CostImportError(f"Файл завеликий (максимум {MAX_UPLOAD_BYTES // (1024 * 1024)} МБ).")
    name = filename.lower()
    if name.endswith(".xlsx"):
        return _read_xlsx(data)
    if name.endswith(".csv"):
        return _read_csv(data)
    raise CostImportError("Підтримуються лише файли .xlsx і .csv.")


def detect_columns(rows: list[list]) -> tuple[int, int, int]:
    """Return (sku column, cost column, first data row index)."""
    for index, row in enumerate(rows[:HEADER_SCAN_ROWS]):
        headers = [_norm_header(c) for c in row]
        sku_col = next((i for i, h in enumerate(headers) if h and _is_sku_header(h)), None)
        cost_col = next((i for i, h in enumerate(headers) if h and _is_cost_header(h)), None)
        if sku_col is not None and cost_col is not None and sku_col != cost_col:
            return sku_col, cost_col, index + 1
    if rows and len(rows[0]) >= 2 and _cell_text(rows[0][0]) and parse_cost(rows[0][1]) is not None:
        return 0, 1, 0  # no header: column A = article, column B = cost
    raise CostImportError(
        "Не знайдено колонок «Артикул» і «Собівартість». Додайте рядок заголовків, напр. "
        "«Артикул» і «Собівартість»."
    )


# --- matching and applying ------------------------------------------------------------------


def import_costs(filename: str, data: bytes, *, user) -> ImportRun:
    rows = read_rows(filename, data)
    sku_col, cost_col, start = detect_columns(rows)
    report = CostReport(filename=filename[:255])

    wanted: dict[str, set[Decimal]] = {}
    labels: dict[str, str] = {}
    for line, row in enumerate(rows[start:], start=start + 1):
        sku = _cell_text(row[sku_col]) if sku_col < len(row) else ""
        raw_cost = row[cost_col] if cost_col < len(row) else None
        if not sku and raw_cost in (None, ""):
            continue  # empty line
        report.rows += 1
        cost = parse_cost(raw_cost)
        if not sku:
            report.invalid.append(f"рядок {line}: немає артикула")
        elif cost is None:
            report.invalid.append(
                f"рядок {line}: {sku} — порожня, нульова або некоректна собівартість"
            )
        else:
            key = sku.casefold()
            wanted.setdefault(key, set()).add(cost)
            labels.setdefault(key, sku)

    conflicts = {k for k, costs in wanted.items() if len(costs) > 1}
    for key in sorted(conflicts):
        report.conflicts.append(
            f"{labels[key]} — у файлі різні значення: "
            + ", ".join(str(c) for c in sorted(wanted[key]))
        )
    keys = [k for k in wanted if k not in conflicts]

    by_sku: dict[str, list[Product]] = {}
    for product in (
        Product.objects.annotate(sku_l=Lower("sku")).filter(sku_l__in=keys).exclude(sku="")
    ):
        by_sku.setdefault(product.sku.casefold(), []).append(product)
    by_ext = {}
    missing = [labels[k] for k in keys if k not in by_sku]
    if missing:
        by_ext = {
            p.external_id.casefold(): p for p in Product.objects.filter(external_id__in=missing)
        }

    to_update: list[tuple[Product, Decimal]] = []
    for key in keys:
        cost = next(iter(wanted[key]))
        found = by_sku.get(key)
        if found is None:
            product = by_ext.get(key)
            found = [product] if product else []
        if not found:
            report.unmatched.append(labels[key])
        elif len(found) > 1:
            report.ambiguous.append(f"{labels[key]} — збігається з {len(found)} товарами")
        else:
            report.matched += 1
            to_update.append((found[0], cost))

    now = timezone.now()
    reason = f"Імпорт собівартості: {report.filename}"
    with transaction.atomic(), audit_context(user=user, source=AuditSource.MANUAL, reason=reason):
        for product, cost in to_update:
            if product.cost == cost:
                report.unchanged += 1
                continue
            product.cost = cost
            product.cost_updated_at = now
            product.save(update_fields=["cost", "cost_updated_at"])
            report.updated += 1

    return _record(report, user)


def _record(report: CostReport, user) -> ImportRun:
    problems = (
        len(report.invalid) + len(report.unmatched) + len(report.ambiguous) + len(report.conflicts)
    )
    status = ImportStatus.WARNING if problems else ImportStatus.OK
    message = (
        f"Рядків у файлі: {report.rows}. Знайдено товарів: {report.matched}, "
        f"оновлено: {report.updated}, без змін: {report.unchanged}. "
        f"Не знайдено: {len(report.unmatched)}, неоднозначних: {len(report.ambiguous)}, "
        f"некоректних: {len(report.invalid) + len(report.conflicts)}."
    )
    now = timezone.now()
    return ImportRun.objects.create(
        kind=ImportKind.COST,
        status=status,
        trigger="manual",
        source_name=report.filename,
        finished_at=now,
        updated=report.updated,
        unchanged=report.unchanged,
        skipped=problems,
        message=message,
        triggered_by=user if getattr(user, "is_authenticated", False) else None,
        details={
            "rows": report.rows,
            "matched": report.matched,
            "unmatched": report.unmatched[:MAX_LISTED],
            "ambiguous": report.ambiguous[:MAX_LISTED],
            "invalid": (report.invalid + report.conflicts)[:MAX_LISTED],
            "unmatched_total": len(report.unmatched),
            "ambiguous_total": len(report.ambiguous),
            "invalid_total": len(report.invalid) + len(report.conflicts),
        },
    )
