"""Celery tasks for Вчасно.Каса. Arguments are primary keys only -- never tokens."""

import logging

from celery import shared_task

from apps.entities.connection_check import CheckResult, CheckStatus
from apps.entities.models import KasaAccount
from apps.integrations.errors import IntegrationError

from .client import PrroStatus, VchasnoKasaClient

logger = logging.getLogger(__name__)

UNEXPECTED = (
    "Непередбачена помилка під час перевірки. Спробуйте ще раз або зверніться до розробника."
)


def evaluate_prro_status(account: KasaAccount, status: PrroStatus) -> CheckResult:
    entity = account.legal_entity
    warnings: list[str] = []
    if status.fisid and status.fisid != account.cash_register_id:
        warnings.append(
            f"Фіскальний номер у Вчасно.Каса ({status.fisid}) не збігається з указаним "
            f"у налаштуваннях ({account.cash_register_id})."
        )
    if status.edrpou and status.edrpou != entity.edrpou_or_rnokpp:
        warnings.append(
            f"Код власника каси у Вчасно.Каса ({status.edrpou}) не збігається з кодом юрособи "
            f"({entity.edrpou_or_rnokpp}). Можливо, це токен каси іншої юрособи."
        )
    if status.is_fiscal is False and not account.test_mode:
        warnings.append(
            "Вчасно.Каса повідомляє, що це тестова (нефіскальна) каса, а в налаштуваннях "
            "позначку «тестова каса» знято."
        )
    if status.is_fiscal is True and account.test_mode:
        warnings.append(
            "Це фіскальна (бойова) каса, а в налаштуваннях стоїть позначка «тестова каса»."
        )
    warnings.extend(f"Попередження Вчасно.Каса: {w}" for w in status.warnings)

    kind = {True: "фіскальна", False: "тестова"}.get(status.is_fiscal, "тип невідомий")
    summary = (
        f"Каса ФН {status.fisid or '—'} ({kind}), код власника {status.edrpou or '—'}, "
        f"зміна {status.shift_label}, зв'язок {status.online_label}."
    )
    details = {**status.as_dict(), "warnings": warnings}
    if warnings:
        return CheckResult(CheckStatus.WARNING, f"Підключення працює. {summary}", details)
    return CheckResult(CheckStatus.OK, f"Підключення працює. {summary}", details)


@shared_task(name="integrations.vchasno_kasa.check_connection")
def check_kasa_connection(account_id: int) -> str:
    """Send task 18 («статус пРРО») with the account's token and store a readable result."""
    account = KasaAccount.objects.select_related("legal_entity").filter(pk=account_id).first()
    if account is None:
        return "missing"
    try:
        status = VchasnoKasaClient.from_account(account).get_prro_status()
        result = evaluate_prro_status(account, status)
    except IntegrationError as exc:
        logger.info("Kasa check for account %s failed: %s", account_id, exc.kind.value)
        result = CheckResult.error(exc.message, kind=exc.kind.value)
    except Exception as exc:  # noqa: BLE001 - shown to the owner as a generic error
        logger.error("Kasa check for account %s crashed: %s", account_id, type(exc).__name__)
        result = CheckResult.error(UNEXPECTED, kind="unexpected")
    account.record_check(result)
    return str(result.status)
