"""Nova Poshta API 2.0 client. Built from a legal entity's account; the key comes only from it.

Documented protocol (see docs/integrations.md): POST JSON to ``API_URL`` with
``{"apiKey", "modelName", "calledMethod", "methodProperties"}``. HTTP status is 200 even for
logical errors: the envelope's ``success``/``errors`` decide.

Only methods listed in ``ALLOWED_METHODS`` can be called; add a method there only after
checking it in the official documentation and recording it in docs/integrations.md.
"""

from __future__ import annotations

import logging
from collections.abc import Callable
from dataclasses import asdict, dataclass

import httpx

from apps.integrations.errors import ErrorKind, IntegrationError, scrub
from apps.integrations.http import DEFAULT_BACKOFF, DEFAULT_MAX_RETRIES, HttpFailure
from apps.integrations.http import post_json_with_retries as _post

logger = logging.getLogger(__name__)

API_URL = "https://api.novaposhta.ua/v2.0/json/"
TIMEOUT = httpx.Timeout(20.0, connect=10.0)

# (modelName, calledMethod) pairs verified in the official docs.
ALLOWED_METHODS = frozenset({("Counterparty", "getCounterparties")})

_AUTH_HINTS = ("api key", "apikey", "api_key", "auth")

MESSAGES = {
    ErrorKind.CONFIG: "API-ключ Нової пошти не збережено. Додайте ключ у налаштуваннях юрособи.",
    ErrorKind.TIMEOUT: "Нова пошта не відповіла вчасно. Спробуйте пізніше.",
    ErrorKind.NETWORK: (
        "Немає зв'язку з Новою поштою. Перевірте інтернет на сервері й спробуйте пізніше."
    ),
    ErrorKind.SERVICE: (
        "Сервіс Нової пошти тимчасово недоступний або відповів некоректно. Спробуйте пізніше."
    ),
}


@dataclass(frozen=True)
class Counterparty:
    ref: str
    description: str
    edrpou: str
    counterparty_type: str
    ownership_form: str
    city: str

    @classmethod
    def from_api(cls, item: dict) -> Counterparty:
        return cls(
            ref=str(item.get("Ref") or ""),
            description=str(item.get("Description") or ""),
            edrpou=str(item.get("EDRPOU") or ""),
            counterparty_type=str(item.get("CounterpartyType") or ""),
            ownership_form=str(item.get("OwnershipFormDescription") or ""),
            city=str(item.get("City") or ""),
        )

    def as_dict(self) -> dict:
        return asdict(self)


class NovaPoshtaClient:
    def __init__(
        self,
        api_key: str,
        *,
        max_retries: int = DEFAULT_MAX_RETRIES,
        backoff: float = DEFAULT_BACKOFF,
        sleep: Callable[[float], None] | None = None,
    ):
        if not api_key:
            raise IntegrationError(ErrorKind.CONFIG, MESSAGES[ErrorKind.CONFIG])
        self._api_key = api_key
        self._max_retries = max_retries
        self._backoff = backoff
        self._sleep = sleep

    @classmethod
    def from_account(cls, account, **kwargs) -> NovaPoshtaClient:
        return cls(account.api_key, **kwargs)

    @classmethod
    def from_legal_entity(cls, legal_entity, **kwargs) -> NovaPoshtaClient:
        from apps.entities.models import NovaPoshtaAccount

        try:
            account = legal_entity.novaposhta_account
        except NovaPoshtaAccount.DoesNotExist:
            raise IntegrationError(ErrorKind.CONFIG, MESSAGES[ErrorKind.CONFIG]) from None
        return cls.from_account(account, **kwargs)

    def __repr__(self) -> str:
        return "<NovaPoshtaClient>"

    def call(self, model_name: str, called_method: str, method_properties: dict) -> list:
        if (model_name, called_method) not in ALLOWED_METHODS:
            raise IntegrationError(
                ErrorKind.NOT_ALLOWED,
                f"Метод Нової пошти {model_name}.{called_method} не дозволено на цьому етапі.",
            )
        label = f"NP {model_name}.{called_method}"
        payload = {
            "apiKey": self._api_key,
            "modelName": model_name,
            "calledMethod": called_method,
            "methodProperties": method_properties,
        }
        extra = {"sleep": self._sleep} if self._sleep else {}
        try:
            response = _post(
                API_URL,
                payload=payload,
                timeout=TIMEOUT,
                label=label,
                max_retries=self._max_retries,
                backoff=self._backoff,
                **extra,
            )
        except HttpFailure as failure:
            kind = {"timeout": ErrorKind.TIMEOUT, "network": ErrorKind.NETWORK}.get(
                failure.kind, ErrorKind.SERVICE
            )
            raise IntegrationError(kind, MESSAGES[kind], code=failure.status_code) from None
        if response.status_code != 200:
            raise IntegrationError(
                ErrorKind.SERVICE,
                f"Нова пошта відповіла з кодом HTTP {response.status_code}. Спробуйте пізніше.",
                code=response.status_code,
            )
        try:
            body = response.json()
        except ValueError:
            raise IntegrationError(ErrorKind.SERVICE, MESSAGES[ErrorKind.SERVICE]) from None
        if not isinstance(body, dict):
            raise IntegrationError(ErrorKind.SERVICE, MESSAGES[ErrorKind.SERVICE])
        if not body.get("success"):
            raise self._logical_error(body)
        data = body.get("data")
        logger.info("%s: ok", label)
        return data if isinstance(data, list) else []

    def _logical_error(self, body: dict) -> IntegrationError:
        errors = body.get("errors") or []
        if isinstance(errors, dict):
            errors = list(errors.values())
        if not isinstance(errors, list):
            errors = [errors]
        text = scrub("; ".join(str(e) for e in errors), self._api_key) or "без опису"
        codes = body.get("errorCodes") or []
        code = scrub(",".join(str(c) for c in codes), self._api_key) if codes else None
        if any(hint in text.lower() for hint in _AUTH_HINTS):
            return IntegrationError(
                ErrorKind.AUTH,
                f"Нова пошта не прийняла API-ключ: {text}. Перевірте ключ у кабінеті Нової пошти.",
                code=code,
            )
        return IntegrationError(
            ErrorKind.REJECTED, f"Нова пошта відхилила запит: {text}.", code=code
        )

    def get_sender_counterparties(self) -> list[Counterparty]:
        data = self.call("Counterparty", "getCounterparties", {"CounterpartyProperty": "Sender"})
        return [Counterparty.from_api(item) for item in data if isinstance(item, dict)]
