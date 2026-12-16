"""Logging helpers. RedactFilter keeps phones and secrets out of log output."""

import logging
import re

MASK = "***"

# Ukrainian phone numbers: +380XXXXXXXXX, 380..., 0XXXXXXXXX, with optional separators.
PHONE_RE = re.compile(
    r"(?<![\w.])(?:\+?38[\s\-]?)?\(?0\d{2}\)?[\s\-]?\d{3}[\s\-]?\d{2}[\s\-]?\d{2}(?!\d)"
)

# key=value / key: value / "key": "value" for sensitive key names.
SECRET_RE = re.compile(
    r"""(?P<key>["']?[\w-]*(?:token|api[_-]?key|password|secret|authorization)[\w-]*["']?"""
    r"""\s*[:=]\s*)"""
    r"""(?:"[^"]*"|'[^']*'|(?:Bearer\s+|Basic\s+|Token\s+)?[^\s,;&}\]]+)""",
    re.IGNORECASE,
)


def redact(text: str) -> str:
    """Mask secret values and phone numbers in a string."""
    text = SECRET_RE.sub(lambda m: m.group("key") + MASK, text)
    return PHONE_RE.sub(MASK, text)


_formatter = logging.Formatter()


class RedactFilter(logging.Filter):
    """Render the record message, mask sensitive data in it, and let the record pass.

    Tracebacks and stack info are rendered and masked too: exception messages from HTTP
    clients often contain URLs/headers with keys or customer phones.
    """

    def filter(self, record: logging.LogRecord) -> bool:
        record.msg = redact(record.getMessage())
        record.args = None
        if record.exc_info and not record.exc_text:
            record.exc_text = _formatter.formatException(record.exc_info)
        if record.exc_text:
            record.exc_text = redact(record.exc_text)
        if record.stack_info:
            record.stack_info = redact(record.stack_info)
        return True
