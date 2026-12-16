"""Вчасно.Каса cloud API client. Built from a legal entity's KasaAccount; token only from it.

Documented protocol (see docs/integrations.md): ``POST {BASE_URL}/api/v3/fiscal/execute`` with
``Authorization: <cash register token>`` (no "Bearer") and a JSON body ``{"fiscal": {"task": N}}``.
HTTP 200 even for logical errors: ``res`` (0 = OK) and ``res_action`` decide; HTTP 401 means the
token was rejected; 5xx -- service error.

STAGE 1 POLICY: only task 18 («статус пРРО») may be sent. It does not contact the tax service
and creates no fiscal document. Any other task is refused before a request is built.
Fiscal tasks arrive at stage 5 together with idempotency keys.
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

BASE_URL = "https://kasa.vchasno.ua"
EXECUTE_URL = f"{BASE_URL}/api/v3/fiscal/execute"
TIMEOUT = httpx.Timeout(25.0, connect=10.0)  # docs recommend 25 s

TASK_PRRO_STATUS = 18
ALLOWED_TASKS = frozenset({TASK_PRRO_STATUS})

# res codes from the docs («Перелік значень поля res») that deserve a specific message.
RES_MESSAGES = {
    500: "непередбачена помилка сервісу Вчасно.Каса",
    502: "тайм-аут на стороні Вчасно.Каса",
    1016: "тайм-аут на стороні Вчасно.Каса",
    1017: "дію заборонено",
    1019: "ключ КЕП не зареєстрований у ДПС",
    1020: "каса не активна (скасована) в ДПС",
    1150: "касою зараз керує інший сервіс (наприклад, офлайн-режим клієнта)",
    1170: "технічні роботи, спробуйте пізніше",
}
RES_ACTION_HINTS = {
    1: "Спробуйте ще раз.",
    2: "Спробуйте ще раз.",
    3: "Потрібне ручне виправлення в кабінеті Вчасно.Каса.",
}

MESSAGES = {
    ErrorKind.CONFIG: "Токен каси не збережено. Додайте токен у налаштуваннях юрособи.",
    ErrorKind.AUTH: (
        "Вчасно.Каса не прийняла токен (HTTP 401). Перевірте токен каси в кабінеті Вчасно.Каса."
    ),
    ErrorKind.TIMEOUT: "Вчасно.Каса не відповіла за 25 секунд. Спробуйте пізніше.",
    ErrorKind.NETWORK: (
        "Немає зв'язку з Вчасно.Каса. Перевірте інтернет на сервері й спробуйте пізніше."
    ),
    ErrorKind.SERVICE: (
        "Сервіс Вчасно.Каса тимчасово недоступний або відповів некоректно. Спробуйте пізніше."
    ),
}

SHIFT_STATUS_LABELS = {-1: "невідомо", 0: "закрита", 1: "відкрита"}
ONLINE_STATUS_LABELS = {0: "онлайн", 1: "офлайн"}


class TaskNotAllowedError(IntegrationError):
    def __init__(self, task):
        super().__init__(
            ErrorKind.NOT_ALLOWED,
            f"Задачу Вчасно.Каса {task!r} заборонено на цьому етапі (дозволено лише статус пРРО).",
            code=task,
        )


def _as_int(value) -> int | None:
    try:
        return int(value)
    except (TypeError, ValueError):
        return None


@dataclass(frozen=True)
class PrroStatus:
    """``info`` of task 18. ``is_fiscal``: isFis 1 = fiscal, 0 = test (non-fiscal) register."""

    fisid: str
    edrpou: str
    is_fiscal: bool | None
    shift_status: int | None
    shift_dt: str
    shift_id: str
    online_status: int | None
    warnings: list[str]

    @classmethod
    def from_api(cls, body: dict, token: str) -> PrroStatus:
        info = body.get("info") if isinstance(body.get("info"), dict) else {}
        is_fis = _as_int(info.get("isFis"))
        raw_warnings = body.get("warnings") or []
        if not isinstance(raw_warnings, list):
            raw_warnings = [raw_warnings]
        return cls(
            fisid=str(info.get("fisid") or ""),
            edrpou=str(info.get("edrpou") or ""),
            is_fiscal=None if is_fis is None else is_fis == 1,
            shift_status=_as_int(info.get("shift_status")),
            shift_dt=str(info.get("shift_dt") or ""),
            shift_id=str(info.get("shift_id") or ""),
            online_status=_as_int(info.get("online_status")),
            warnings=[scrub(w, token) for w in raw_warnings if w],
        )

    @property
    def shift_label(self) -> str:
        return SHIFT_STATUS_LABELS.get(self.shift_status, "невідомо")

    @property
    def online_label(self) -> str:
        return ONLINE_STATUS_LABELS.get(self.online_status, "невідомо")

    def as_dict(self) -> dict:
        return asdict(self)


class VchasnoKasaClient:
    def __init__(
        self,
        token: str,
        *,
        max_retries: int = DEFAULT_MAX_RETRIES,
        backoff: float = DEFAULT_BACKOFF,
        sleep: Callable[[float], None] | None = None,
    ):
        if not token:
            raise IntegrationError(ErrorKind.CONFIG, MESSAGES[ErrorKind.CONFIG])
        self._token = token
        self._max_retries = max_retries
        self._backoff = backoff
        self._sleep = sleep

    @classmethod
    def from_account(cls, account, **kwargs) -> VchasnoKasaClient:
        return cls(account.token, **kwargs)

    @classmethod
    def from_legal_entity(cls, legal_entity, **kwargs) -> VchasnoKasaClient:
        from apps.entities.models import KasaAccount

        try:
            account = legal_entity.kasa_account
        except KasaAccount.DoesNotExist:
            raise IntegrationError(ErrorKind.CONFIG, MESSAGES[ErrorKind.CONFIG]) from None
        return cls.from_account(account, **kwargs)

    def __repr__(self) -> str:
        return "<VchasnoKasaClient>"

    def execute(self, task: int) -> dict:
        if type(task) is not int or task not in ALLOWED_TASKS:
            raise TaskNotAllowedError(task)
        label = f"Vchasno.Kasa task {task}"
        extra = {"sleep": self._sleep} if self._sleep else {}
        try:
            response = _post(
                EXECUTE_URL,
                payload={"fiscal": {"task": task}},
                headers={"Authorization": self._token},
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
        if response.status_code == 401:
            raise IntegrationError(ErrorKind.AUTH, MESSAGES[ErrorKind.AUTH], code=401)
        if response.status_code != 200:
            raise IntegrationError(
                ErrorKind.SERVICE,
                f"Вчасно.Каса відповіла з кодом HTTP {response.status_code}. Спробуйте пізніше.",
                code=response.status_code,
            )
        try:
            body = response.json()
        except ValueError:
            raise IntegrationError(ErrorKind.SERVICE, MESSAGES[ErrorKind.SERVICE]) from None
        if not isinstance(body, dict) or _as_int(body.get("res")) is None:
            raise IntegrationError(ErrorKind.SERVICE, MESSAGES[ErrorKind.SERVICE])
        res = _as_int(body.get("res"))
        if res != 0:
            raise self._logical_error(res, body)
        logger.info("%s: ok", label)
        return body

    def _logical_error(self, res: int, body: dict) -> IntegrationError:
        description = RES_MESSAGES.get(res) or scrub(body.get("errortxt"), self._token)
        extra = scrub(body.get("error_extra"), self._token, limit=200)
        hint = RES_ACTION_HINTS.get(_as_int(body.get("res_action")), "")
        parts = [f"Вчасно.Каса повернула помилку {res}: {description or 'без опису'}."]
        if extra and extra != description:
            parts.append(f"Деталі: {extra}.")
        if hint:
            parts.append(hint)
        return IntegrationError(ErrorKind.REJECTED, " ".join(parts), code=res)

    def get_prro_status(self) -> PrroStatus:
        return PrroStatus.from_api(self.execute(TASK_PRRO_STATUS), self._token)
