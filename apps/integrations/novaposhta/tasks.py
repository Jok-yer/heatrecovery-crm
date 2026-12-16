"""Celery tasks for Нова пошта. Arguments are primary keys only -- never API keys."""

import logging

from celery import shared_task

from apps.entities.connection_check import CheckResult, CheckStatus
from apps.entities.models import NovaPoshtaAccount
from apps.integrations.errors import IntegrationError

from .client import Counterparty, NovaPoshtaClient

logger = logging.getLogger(__name__)

UNEXPECTED = (
    "Непередбачена помилка під час перевірки. Спробуйте ще раз або зверніться до розробника."
)


def evaluate_senders(account: NovaPoshtaAccount, senders: list[Counterparty]) -> CheckResult:
    code = account.legal_entity.edrpou_or_rnokpp
    rows = [{**s.as_dict(), "code_matches": bool(s.edrpou) and s.edrpou == code} for s in senders]
    warnings: list[str] = []
    if not senders:
        warnings.append("У кабінеті немає жодного відправника.")
    elif not any(row["code_matches"] for row in rows):
        warnings.append(
            f"Код ЄДРПОУ/РНОКПП відправників у кабінеті не збігається з кодом юрособи ({code}). "
            "Можливо, це ключ кабінету іншої юрособи."
        )
    if account.sender_ref and account.sender_ref not in {s.ref for s in senders}:
        warnings.append("Збереженого відправника немає серед відправників цього кабінету.")

    details = {"senders": rows, "warnings": warnings}
    message = f"Підключення працює. Відправників у кабінеті: {len(senders)}."
    if warnings:
        return CheckResult(CheckStatus.WARNING, message, details)
    return CheckResult(CheckStatus.OK, message, details)


@shared_task(name="integrations.novaposhta.check_connection")
def check_novaposhta_connection(account_id: int) -> str:
    """Call Counterparty.getCounterparties (Sender) with the account's key; store the result."""
    account = NovaPoshtaAccount.objects.select_related("legal_entity").filter(pk=account_id).first()
    if account is None:
        return "missing"
    try:
        senders = NovaPoshtaClient.from_account(account).get_sender_counterparties()
        result = evaluate_senders(account, senders)
    except IntegrationError as exc:
        logger.info("NP check for account %s failed: %s", account_id, exc.kind.value)
        result = CheckResult.error(exc.message, kind=exc.kind.value)
    except Exception as exc:  # noqa: BLE001 - shown to the owner as a generic error
        logger.error("NP check for account %s crashed: %s", account_id, type(exc).__name__)
        result = CheckResult.error(UNEXPECTED, kind="unexpected")
    account.record_check(result)
    return str(result.status)
