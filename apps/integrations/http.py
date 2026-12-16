"""POST with retries for integration clients (httpx).

Retries (with exponential backoff) only what can be transient: transport errors (connection,
DNS, timeouts) and HTTP 5xx. Logical API errors are returned to the caller and never retried
here. Only read-only/idempotent calls may use this helper with retries > 0; document-creating
calls (receipts, TTN) need an idempotency key first (CLAUDE.md, «Ідемпотентність»).

Logs contain the label, attempt number and failure kind -- never URLs with query strings,
headers or bodies.
"""

from __future__ import annotations

import logging
import time
from collections.abc import Callable
from typing import BinaryIO

import httpx

logger = logging.getLogger(__name__)

DEFAULT_MAX_RETRIES = 3
DEFAULT_BACKOFF = 1.0  # seconds; delays 1, 2, 4


def _sleep(seconds: float) -> None:  # patched in tests
    time.sleep(seconds)


class HttpFailure(Exception):
    """Transport-level failure after all retries. ``kind``: timeout | network | server."""

    def __init__(self, kind: str, status_code: int | None = None, attempts: int = 1):
        super().__init__(kind)
        self.kind = kind
        self.status_code = status_code
        self.attempts = attempts

    def __str__(self) -> str:
        return f"{self.kind} (status={self.status_code}, attempts={self.attempts})"


def post_json_with_retries(
    url: str,
    *,
    payload: dict,
    headers: dict | None = None,
    timeout: httpx.Timeout,
    label: str,
    max_retries: int = DEFAULT_MAX_RETRIES,
    backoff: float = DEFAULT_BACKOFF,
    sleep: Callable[[float], None] | None = None,
) -> httpx.Response:
    attempt = 0
    with httpx.Client(timeout=timeout, follow_redirects=False) as client:
        while True:
            attempt += 1
            status_code = None
            try:
                response = client.post(url, json=payload, headers=headers)
            except httpx.TimeoutException:
                kind = "timeout"
            except httpx.TransportError:
                kind = "network"
            else:
                if response.status_code < 500:
                    return response
                kind, status_code = "server", response.status_code
            if attempt > max_retries:
                logger.warning("%s: failed after %d attempts (%s)", label, attempt, kind)
                raise HttpFailure(kind, status_code, attempt) from None
            delay = backoff * 2 ** (attempt - 1)
            logger.info(
                "%s: attempt %d failed (%s), retrying in %.1fs", label, attempt, kind, delay
            )
            (sleep or _sleep)(delay)


DOWNLOAD_MAX_REDIRECTS = 3


def download_to_file(
    url: str,
    out: BinaryIO,
    *,
    max_bytes: int,
    timeout: httpx.Timeout,
    label: str,
    deadline: float = 900.0,
    max_retries: int = DEFAULT_MAX_RETRIES,
    backoff: float = DEFAULT_BACKOFF,
    sleep: Callable[[float], None] | None = None,
) -> int:
    """GET ``url`` as a stream into ``out`` (binary, seekable); return the size in bytes.

    Same retry policy as ``post_json_with_retries`` (transport errors and 5xx). Raises
    ``HttpFailure`` with ``kind``: ``timeout`` | ``network`` | ``server`` (after retries),
    ``client`` (4xx, ``status_code`` set, not retried) or ``too_large`` (more than ``max_bytes``
    after decompression, or longer than ``deadline`` seconds in total -> ``timeout``).
    The URL may hold an access key: it is never logged (only ``label``).
    """
    attempt = 0
    started = time.monotonic()
    with httpx.Client(
        timeout=timeout, follow_redirects=True, max_redirects=DOWNLOAD_MAX_REDIRECTS
    ) as client:
        while True:
            attempt += 1
            status_code = None
            out.seek(0)
            out.truncate()
            try:
                with client.stream("GET", url) as response:
                    if 400 <= response.status_code < 500:
                        raise HttpFailure("client", response.status_code, attempt)
                    if response.status_code >= 500:
                        kind, status_code = "server", response.status_code
                    else:
                        declared = response.headers.get("content-length", "")
                        if declared.isdigit() and int(declared) > max_bytes > 0:
                            raise HttpFailure("too_large", response.status_code, attempt)
                        size = 0
                        for chunk in response.iter_bytes(64 * 1024):
                            size += len(chunk)
                            if size > max_bytes:
                                raise HttpFailure("too_large", response.status_code, attempt)
                            if time.monotonic() - started > deadline:
                                raise HttpFailure("timeout", None, attempt)
                            out.write(chunk)
                        out.flush()
                        return size
            except httpx.TimeoutException:
                kind = "timeout"
            except httpx.TooManyRedirects:
                raise HttpFailure("client", 310, attempt) from None
            except httpx.TransportError:
                kind = "network"
            if attempt > max_retries:
                logger.warning("%s: failed after %d attempts (%s)", label, attempt, kind)
                raise HttpFailure(kind, status_code, attempt) from None
            delay = backoff * 2 ** (attempt - 1)
            logger.info(
                "%s: attempt %d failed (%s), retrying in %.1fs", label, attempt, kind, delay
            )
            (sleep or _sleep)(delay)
