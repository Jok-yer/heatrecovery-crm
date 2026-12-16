"""Settings screens: legal entities, their Вчасно.Каса and Нова пошта accounts.

Access (CLAUDE.md, «Доступи — лише через capabilities»):
- every view needs ``manage_legal_entities``;
- views touching secret-bearing accounts also need ``view_api_keys``;
- the same checks are repeated in querysets (``for_user``), so a view that forgot its
  decorator still finds nothing.

Every write runs inside ``audit_context(user=request.user, source=MANUAL, ...)``.
External APIs are called only from Celery tasks: the «Перевірити підключення» button enqueues a
task with the account's primary key and the page polls the stored result via HTMX.
"""

import logging

from django.contrib import messages
from django.http import HttpResponseBadRequest
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.views.decorators.http import require_GET, require_http_methods, require_POST

from apps.core.audit import AuditSource, audit_context
from apps.core.permissions import Capability, capability_required, has_capability
from apps.integrations.novaposhta.tasks import check_novaposhta_connection
from apps.integrations.vchasno_kasa.tasks import check_kasa_connection

from .connection_check import CheckResult
from .forms import KasaAccountForm, LegalEntityForm, NovaPoshtaAccountForm
from .models import KasaAccount, LegalEntity, NovaPoshtaAccount

MANAGE = Capability.MANAGE_LEGAL_ENTITIES
KEYS = Capability.VIEW_API_KEYS

REASON_ENTITY = "Налаштування юрособи"
REASON_KASA = "Налаштування Вчасно.Каса"
REASON_NP = "Налаштування Нової пошти"
REASON_SENDER = "Обрано відправника після перевірки підключення"

ACCOUNT_KINDS = {
    "kasa": {
        "model": KasaAccount,
        "form": KasaAccountForm,
        "task": check_kasa_connection,
        "reason": REASON_KASA,
        "template": "entities/kasa.html",
        "missing_secret": "Спершу збережіть токен каси.",
    },
    "novaposhta": {
        "model": NovaPoshtaAccount,
        "form": NovaPoshtaAccountForm,
        "task": check_novaposhta_connection,
        "reason": REASON_NP,
        "template": "entities/novaposhta.html",
        "missing_secret": "Спершу збережіть API-ключ Нової пошти.",
    },
}

logger = logging.getLogger(__name__)

QUEUE_DOWN_MESSAGE = (
    "Черга фонових задач недоступна. Перевірте, що запущені worker і redis, і спробуйте ще раз."
)


def _entity(request, pk) -> LegalEntity:
    return get_object_or_404(LegalEntity.objects.for_user(request.user), pk=pk)


def _account(request, kind: str, entity: LegalEntity):
    model = ACCOUNT_KINDS[kind]["model"]
    return model.objects.for_user(request.user).filter(legal_entity=entity).first()


def _check_urls(entity, kind) -> dict:
    return {
        "check_url": reverse(f"entities:{kind}_check", args=[entity.pk]),
        "status_url": reverse(f"entities:{kind}_check_status", args=[entity.pk]),
    }


def _manual(request, reason: str):
    return audit_context(user=request.user, source=AuditSource.MANUAL, reason=reason)


@require_GET
@capability_required(MANAGE)
def entity_list(request):
    entities = LegalEntity.objects.for_user(request.user)
    show_accounts = has_capability(request.user, KEYS)
    rows = []
    kasa_by_entity, np_by_entity = {}, {}
    if show_accounts:
        kasa_by_entity = {a.legal_entity_id: a for a in KasaAccount.objects.for_user(request.user)}
        np_by_entity = {
            a.legal_entity_id: a for a in NovaPoshtaAccount.objects.for_user(request.user)
        }
    for entity in entities:
        rows.append(
            {
                "entity": entity,
                "kasa": kasa_by_entity.get(entity.pk),
                "np": np_by_entity.get(entity.pk),
            }
        )
    return render(request, "entities/list.html", {"rows": rows, "show_accounts": show_accounts})


@require_http_methods(["GET", "POST"])
@capability_required(MANAGE)
def entity_edit(request, pk=None):
    entity = _entity(request, pk) if pk is not None else None
    form = LegalEntityForm(request.POST or None, instance=entity)
    if request.method == "POST" and form.is_valid():
        with _manual(request, REASON_ENTITY):
            entity = form.save()
        messages.success(request, "Юрособу збережено.")
        return redirect("entities:edit", pk=entity.pk)
    context = {
        "form": form,
        "entity": entity,
        "show_accounts": has_capability(request.user, KEYS),
    }
    return render(request, "entities/form.html", context)


def _account_view(request, pk, kind):
    conf = ACCOUNT_KINDS[kind]
    entity = _entity(request, pk)
    account = _account(request, kind, entity) or conf["model"](legal_entity=entity)
    form = conf["form"](request.POST or None, instance=account)
    if request.method == "POST" and form.is_valid():
        with _manual(request, conf["reason"]):
            form.save()
        messages.success(request, "Налаштування збережено.")
        return redirect(f"entities:{kind}", pk=entity.pk)
    return render(
        request,
        conf["template"],
        {
            "entity": entity,
            "account": account,
            "form": form,
            "kind": kind,
            **_check_urls(entity, kind),
        },
    )


@require_http_methods(["GET", "POST"])
@capability_required(MANAGE)
@capability_required(KEYS)
def kasa_settings(request, pk):
    return _account_view(request, pk, "kasa")


@require_http_methods(["GET", "POST"])
@capability_required(MANAGE)
@capability_required(KEYS)
def novaposhta_settings(request, pk):
    return _account_view(request, pk, "novaposhta")


def _render_check(request, entity, account, kind):
    return render(
        request,
        "entities/partials/check.html",
        {"entity": entity, "account": account, "kind": kind, **_check_urls(entity, kind)},
    )


@require_POST
@capability_required(MANAGE)
@capability_required(KEYS)
def check_connection(request, pk, kind):
    conf = ACCOUNT_KINDS[kind]
    entity = _entity(request, pk)
    account = _account(request, kind, entity)
    if account is None:
        return HttpResponseBadRequest("Спершу збережіть налаштування.")
    secret = account.token if kind == "kasa" else account.api_key
    if not secret:
        account.record_check(CheckResult.error(conf["missing_secret"], kind="config"))
    else:
        account.mark_check_pending()
        # Only the primary key goes to the broker; the task reads the key from the DB.
        try:
            conf["task"].delay(account.pk)
        except Exception:  # broker down or misconfigured: show it instead of a silent 500
            logger.exception("Could not enqueue the connection check task")
            account.record_check(CheckResult.error(QUEUE_DOWN_MESSAGE, kind="config"))
    if request.headers.get("HX-Request"):
        account.refresh_from_db()
        return _render_check(request, entity, account, kind)
    return redirect(f"entities:{kind}", pk=entity.pk)


@require_GET
@capability_required(MANAGE)
@capability_required(KEYS)
def check_status(request, pk, kind):
    entity = _entity(request, pk)
    account = _account(request, kind, entity)
    if account is None:
        return HttpResponseBadRequest("Налаштування ще не збережено.")
    return _render_check(request, entity, account, kind)


@require_POST
@capability_required(MANAGE)
@capability_required(KEYS)
def select_sender(request, pk):
    entity = _entity(request, pk)
    account = _account(request, "novaposhta", entity)
    if account is None:
        return HttpResponseBadRequest("Налаштування ще не збережено.")
    ref = request.POST.get("ref", "")
    sender = next((s for s in account.senders_from_check if s.get("ref") == ref), None)
    if sender is None:
        messages.error(request, "Такого відправника немає в результатах останньої перевірки.")
    else:
        account.sender_ref = sender["ref"]
        account.sender_description = str(sender.get("description", ""))[:255]
        with _manual(request, REASON_SENDER):
            account.save()
        messages.success(request, "Відправника збережено.")
    return redirect("entities:novaposhta", pk=entity.pk)
