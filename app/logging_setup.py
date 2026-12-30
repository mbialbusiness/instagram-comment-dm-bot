"""Console and daily log files, redacted, deleted after the retention period."""

from __future__ import annotations

import logging
from logging.handlers import TimedRotatingFileHandler
from pathlib import Path

from app.redact import AccessLogFilter, RedactingFormatter

_ACCESS_FILTER = AccessLogFilter()


def setup_logging(log_dir: Path, level: str = "INFO", retention_days: int = 30) -> None:
    log_dir.mkdir(parents=True, exist_ok=True)
    root = logging.getLogger()
    root.setLevel(getattr(logging, level, logging.INFO))
    for noisy in ("httpx", "httpcore"):  # they log full URLs
        logging.getLogger(noisy).setLevel(logging.WARNING)
    logging.getLogger("uvicorn.access").addFilter(_ACCESS_FILTER)
    if any(isinstance(h, TimedRotatingFileHandler) for h in root.handlers):
        return
    formatter = RedactingFormatter("%(asctime)s | %(levelname)-7s | %(name)s | %(message)s")
    for handler in (TimedRotatingFileHandler(log_dir / "bot.log", when="midnight", backupCount=retention_days,
                                             encoding="utf-8", utc=True), logging.StreamHandler()):
        handler.setFormatter(formatter)
        root.addHandler(handler)
