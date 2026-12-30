"""Keep tokens, secrets and email addresses out of the logs."""

from __future__ import annotations

import logging
import re

REDACTED = "***REDACTED***"
_PARAM = re.compile(
    r"((?:access_token|input_token|fb_exchange_token|client_secret|appsecret_proof|hub\.verify_token)=)[^&\s\"']+",
    re.IGNORECASE)
_TOKEN = re.compile(r"\b(?:EAA|IGAA|IGQ)[A-Za-z0-9_\-]{20,}|\b\d{8,}\|[A-Za-z0-9_\-]{20,}")
_EMAIL = re.compile(r"\b([A-Za-z0-9._%+\-])[A-Za-z0-9._%+\-]*@([A-Za-z0-9.\-]+\.[A-Za-z]{2,})")


def redact_text(text: str) -> str:
    text = _PARAM.sub(lambda m: m.group(1) + REDACTED, text)
    text = _TOKEN.sub(REDACTED, text)
    return _EMAIL.sub(lambda m: f"{m.group(1)}***@{m.group(2)}", text)


class RedactingFormatter(logging.Formatter):
    """Redacts the finished line, tracebacks included."""

    def format(self, record: logging.LogRecord) -> str:
        return redact_text(super().format(record))


class AccessLogFilter(logging.Filter):
    """The web server logs request lines, which carry hub.verify_token during verification."""

    def filter(self, record: logging.LogRecord) -> bool:
        if isinstance(record.args, tuple):
            record.args = tuple(redact_text(a) if isinstance(a, str) else a for a in record.args)
        return True
