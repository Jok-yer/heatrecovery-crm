"""Errors raised by integration clients.

``str(exc)`` is always the plain-Ukrainian message for the manager/owner and never contains a
key, token, request body or header. Exceptions are raised ``from None`` so that httpx internals
(which know the request) are not chained into tracebacks.
"""

from enum import StrEnum


class ErrorKind(StrEnum):
    CONFIG = "config"  # no key/token saved, no account
    AUTH = "auth"  # key/token rejected
    NETWORK = "network"  # DNS/connection failure
    TIMEOUT = "timeout"
    SERVICE = "service"  # 5xx / unexpected answer from the service
    REJECTED = "rejected"  # logical error returned by the API (HTTP 200, success=false / res>0)
    NOT_ALLOWED = "not_allowed"  # call forbidden by our own policy (e.g. fiscal task at stage 1)


class IntegrationError(Exception):
    def __init__(self, kind: ErrorKind, message: str, *, code: str | int | None = None):
        super().__init__(message)
        self.kind = ErrorKind(kind)
        self.message = message
        self.code = code

    def __repr__(self) -> str:
        return f"{type(self).__name__}(kind={self.kind.value!r}, code={self.code!r})"


def scrub(text, secret: str, *, limit: int = 300) -> str:
    """Make an API-provided text safe to show/store: drop the secret, cap the length."""
    text = "" if text is None else str(text)
    if secret:
        text = text.replace(secret, "***")
    text = " ".join(text.split())
    return text[:limit]
