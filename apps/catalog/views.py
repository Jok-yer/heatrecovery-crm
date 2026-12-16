"""Catalog screens.

Access (CLAUDE.md, «Доступи — лише через capabilities»):
- products list/detail: any logged-in user; cost and margin only with ``view_cost`` -- the
  queryset does not even fetch them (``Product.objects.for_user``), the sort/filter parameters
  that would leak them are ignored, and templates repeat the check;
- feed settings and import: ``manage_catalog`` (+ ``view_api_keys`` for the URL);
- cost import and per-product cost edit: ``import_cost`` (+ ``view_cost``).
The feed is downloaded only in a Celery task; the button enqueues it and the page polls the
stored result via HTMX.
"""

import logging
from urllib.parse import urlencode

from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.core.paginator import Paginator
from django.db.models import F, Q
from django.http import Http404
from django.shortcuts import get_object_or_404, redirect, render
from django.utils import timezone
from django.views.decorators.http import require_GET, require_http_methods, require_POST

from apps.core.audit import AuditSource, audit_context
from apps.core.permissions import Capability, capability_required, has_capability

from .costs import CostImportError, import_costs
from .forms import CatalogSettingsForm, CostUploadForm, ProductCostForm
from .models import (
    Brand,
    CatalogSettings,
    Category,
    ImportKind,
    ImportRun,
    ImportStatus,
    Product,
)
from .tasks import import_feed

PAGE_SIZE = 50
MANAGE = Capability.MANAGE_CATALOG
KEYS = Capability.VIEW_API_KEYS
COST = Capability.IMPORT_COST
VIEW_COST = Capability.VIEW_COST

SORTS = {
    "name": "name",
    "-name": "-name",
    "price": "price",
    "-price": "-price",
    "sku": "sku",
    "stock": F("stock_quantity").desc(nulls_last=True),
}
COST_SORTS = {
    "cost": F("cost").asc(nulls_last=True),
    "-cost": F("cost").desc(nulls_last=True),
    "margin": F("margin_amount").asc(nulls_last=True),
    "-margin": F("margin_amount").desc(nulls_last=True),
}

logger = logging.getLogger(__name__)

QUEUE_DOWN_MESSAGE = (
    "Черга фонових задач недоступна. Перевірте, що запущені worker і redis, і спробуйте ще раз."
)


def _descendant_ids(category: Category) -> list[int]:
    children: dict[int | None, list[int]] = {}
    for pk, parent_id in Category.objects.values_list("pk", "parent_id"):
        children.setdefault(parent_id, []).append(pk)
    result, stack = [], [category.pk]
    while stack:
        pk = stack.pop()
        result.append(pk)
        stack.extend(children.get(pk, []))
    return result


@require_GET
@login_required
def product_list(request):
    show_cost = has_capability(request.user, VIEW_COST)
    params = request.GET
    qs = Product.objects.for_user(request.user).select_related("category", "brand")

    q = params.get("q", "").strip()[:100]
    if q:
        qs = qs.filter(
            Q(name__icontains=q) | Q(name_ua__icontains=q) | Q(sku__icontains=q) | Q(external_id=q)
        )
    category = None
    if params.get("category", "").isdigit():
        category = Category.objects.filter(pk=int(params["category"])).first()
        if category:
            qs = qs.filter(category_id__in=_descendant_ids(category))
    brand_id = int(params["brand"]) if params.get("brand", "").isdigit() else None
    if brand_id:
        qs = qs.filter(brand_id=brand_id)
    available = params.get("available", "")
    if available in ("yes", "no"):
        qs = qs.filter(available=(available == "yes"))
    active = params.get("active", "yes")
    if active not in ("yes", "no", "all"):
        active = "yes"
    if active != "all":
        qs = qs.filter(active=(active == "yes"))

    sort = params.get("sort", "name")
    if show_cost:
        qs = qs.annotate(margin_amount=F("price") - F("cost"))
        ordering = COST_SORTS.get(sort) or SORTS.get(sort) or SORTS["name"]
    else:  # cost sorts are silently ignored: they would leak the order of the costs
        ordering = SORTS.get(sort) or SORTS["name"]
    qs = qs.order_by(ordering, "pk")

    page = Paginator(qs, PAGE_SIZE).get_page(params.get("page"))
    keep = {
        k: v
        for k, v in (
            ("q", q),
            ("category", params.get("category", "")),
            ("brand", params.get("brand", "")),
            ("available", available),
            ("active", active),
            ("sort", sort),
        )
        if v
    }
    context = {
        "page": page,
        "q": q,
        "category": category,
        "categories": Category.objects.filter(active=True).order_by("name"),
        "brands": Brand.objects.order_by("name"),
        "brand_id": brand_id,
        "available": available,
        "active": active,
        "sort": sort,
        "show_cost": show_cost,
        "can_import_cost": has_capability(request.user, COST),
        "qs_without_page": urlencode(keep),
    }
    return render(request, "catalog/product_list.html", context)


def _product_for(request, pk):
    return get_object_or_404(
        Product.objects.for_user(request.user).select_related("category", "brand"), pk=pk
    )


@require_GET
@login_required
def product_detail(request, pk):
    product = _product_for(request, pk)
    show_cost = has_capability(request.user, VIEW_COST)
    can_edit_cost = show_cost and has_capability(request.user, COST)
    form = ProductCostForm(instance=product) if can_edit_cost else None
    return render(
        request,
        "catalog/product_detail.html",
        {"product": product, "show_cost": show_cost, "form": form, "can_edit_cost": can_edit_cost},
    )


@require_POST
@capability_required(COST)
@capability_required(VIEW_COST)
def product_cost_edit(request, pk):
    product = _product_for(request, pk)
    form = ProductCostForm(request.POST, instance=product)
    if form.is_valid():
        form.instance.cost_updated_at = timezone.now()
        with audit_context(
            user=request.user, source=AuditSource.MANUAL, reason="Правка собівартості товару"
        ):
            form.instance.save(update_fields=["cost", "cost_updated_at"])
        messages.success(request, "Собівартість збережено.")
    else:
        messages.error(request, "Некоректна собівартість.")
    return redirect("catalog:product_detail", pk=product.pk)


# --- feed settings and import -----------------------------------------------------------------


def _import_context(request, conf) -> dict:
    return {
        "conf": conf,
        "runs": ImportRun.objects.filter(kind=ImportKind.FEED).select_related("triggered_by")[:15],
    }


@require_http_methods(["GET", "POST"])
@capability_required(MANAGE)
@capability_required(KEYS)
def catalog_settings(request):
    conf = CatalogSettings.objects.for_user(request.user).first() or CatalogSettings.load()
    form = CatalogSettingsForm(request.POST or None, instance=conf)
    if request.method == "POST" and form.is_valid():
        with audit_context(
            user=request.user, source=AuditSource.MANUAL, reason="Налаштування каталогу"
        ):
            form.save()
        messages.success(request, "Налаштування збережено.")
        return redirect("catalog:settings")
    return render(
        request,
        "catalog/settings.html",
        {"form": form, "saved": conf.has_feed_url, **_import_context(request, conf)},
    )


@require_POST
@capability_required(MANAGE)
@capability_required(KEYS)
def import_start(request):
    conf = CatalogSettings.load()
    if not conf.has_feed_url:
        conf.record_import_state(ImportStatus.ERROR, "Спершу збережіть посилання на фід.")
    elif conf.import_busy and not conf.import_is_stale:
        pass  # already queued/running: just show the progress
    else:
        conf.record_import_state(ImportStatus.PENDING, "")
        # Only the user's primary key goes to the broker; the task reads the URL from the DB.
        try:
            import_feed.delay(request.user.pk)
        except Exception:  # broker down or misconfigured: tell the owner instead of a silent 500
            logger.exception("Could not enqueue the catalog import task")
            conf.record_import_state(ImportStatus.ERROR, QUEUE_DOWN_MESSAGE)
    if request.headers.get("HX-Request"):
        conf.refresh_from_db()
        return render(request, "catalog/partials/import_panel.html", _import_context(request, conf))
    return redirect("catalog:settings")


@require_GET
@capability_required(MANAGE)
@capability_required(KEYS)
def import_status(request):
    return render(
        request,
        "catalog/partials/import_panel.html",
        _import_context(request, CatalogSettings.load()),
    )


# --- cost import ------------------------------------------------------------------------------


@require_http_methods(["GET", "POST"])
@capability_required(COST)
@capability_required(VIEW_COST)
def cost_import(request):
    form = (
        CostUploadForm(request.POST, request.FILES)
        if request.method == "POST"
        else CostUploadForm()
    )
    if request.method == "POST" and form.is_valid():
        upload = form.cleaned_data["file"]
        try:
            data = upload.read(5 * 1024 * 1024 + 1)
            run = import_costs(upload.name, data, user=request.user)
        except CostImportError as exc:
            form.add_error("file", str(exc))
        else:
            return redirect("catalog:run_detail", pk=run.pk)
    runs = ImportRun.objects.filter(kind=ImportKind.COST).select_related("triggered_by")[:15]
    return render(request, "catalog/cost_import.html", {"form": form, "runs": runs})


@require_GET
@login_required
def run_detail(request, pk):
    run = get_object_or_404(ImportRun.objects.select_related("triggered_by"), pk=pk)
    needed = COST if run.kind == ImportKind.COST else MANAGE
    if not has_capability(request.user, needed):
        raise Http404
    return render(request, "catalog/run_detail.html", {"run": run})
