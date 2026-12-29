"""Structured JSON Logging & Request Tracing Utilities for AMRA."""

import json
import logging
import time
from contextvars import ContextVar
from typing import Optional

request_id_ctx: ContextVar[str] = ContextVar("request_id", default="-")
user_id_ctx: ContextVar[str] = ContextVar("user_id", default="-")


class JSONFormatter(logging.Formatter):
    """Formats log records as single-line structured JSON for production ingestion."""

    def format(self, record: logging.LogRecord) -> str:
        payload = {
            "ts": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(record.created)),
            "level": record.levelname,
            "logger": record.name,
            "request_id": request_id_ctx.get("-"),
            "user_id": user_id_ctx.get("-"),
            "message": record.getMessage(),
        }
        if record.exc_info:
            payload["exception"] = self.formatException(record.exc_info)
        return json.dumps(payload, default=str)


def configure_logging(environment: str = "development") -> None:
    """Configures root logger with structured JSON formatting in production."""
    root = logging.getLogger("amra")
    if root.handlers:
        return
    handler = logging.StreamHandler()
    if environment.lower() == "production":
        handler.setFormatter(JSONFormatter())
    else:
        handler.setFormatter(logging.Formatter("[%(levelname)s] %(name)s (req=%(message)s)"))
    root.addHandler(handler)
    root.setLevel(logging.INFO)


def get_logger(name: str) -> logging.Logger:
    return logging.getLogger(f"amra.{name}")


_PII_TELEMETRY_KEYS = {"query", "raw_query", "message", "prompt", "email", "token", "api_key"}


def log_discovery_telemetry(telemetry: dict) -> None:
    """Logs non-PII discovery metrics as structured single-line JSON for monitoring [P5.4]."""
    safe_payload = {k: v for k, v in (telemetry or {}).items() if str(k).lower() not in _PII_TELEMETRY_KEYS}
    get_logger("discovery").info("discovery_telemetry %s", json.dumps(safe_payload, default=str))
