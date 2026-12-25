"""Structured JSON logging. Every line is one JSON object with the mandatory fields defined in
monitoring/logging_schema.json, so logs from all services can be searched the same way."""
from __future__ import annotations

import json
import sys
import uuid
from datetime import datetime, timezone
from typing import Any

from sim.common.config import get_settings
from sim.common.errors import ERROR_REGISTRY

LEVELS = ("DEBUG", "INFO", "WARN", "ERROR", "FATAL")


def _utc_timestamp() -> str:
    """Current UTC time with millisecond precision, for example 2025-01-31T09:15:02.123Z."""
    now = datetime.now(timezone.utc)
    return now.strftime("%Y-%m-%dT%H:%M:%S.") + f"{now.microsecond // 1000:03d}Z"


class JsonLogger:
    """Writes one JSON log line per call to `stream` (stdout by default)."""

    def __init__(self, service: str, stream=None) -> None:
        self.service = service
        self.stream = stream or sys.stdout

    def log(
        self,
        level: str,
        event: str,
        message: str,
        *,
        correlation_id: str | None = None,
        batch_id: str | None = None,
        domain: str | None = "gl",
        company_code: str | None = None,
        record_count: int | None = None,
        duration_ms: int | None = None,
        error_code: str | None = None,
        **extra: Any,
    ) -> dict:
        """Write one log line and return it as a dict.

        A new correlation id is generated when none is given. When `error_code` is known, its
        category and class are added. Extra keyword arguments become extra fields unless None.
        """
        assert level in LEVELS, level
        record: dict[str, Any] = {
            "timestamp": _utc_timestamp(),
            "level": level,
            "service": self.service,
            "environment": get_settings().environment,
            "correlation_id": correlation_id or str(uuid.uuid4()),
            "batch_id": batch_id,
            "domain": domain,
            "company_code": company_code,
            "event": event,
            "message": message[:4000],
            "record_count": record_count,
            "duration_ms": duration_ms,
        }
        if error_code:
            record["error_code"] = error_code
            registry_entry = ERROR_REGISTRY.get(error_code)
            if registry_entry:
                record["error_category"], record["error_class"] = registry_entry
        record.update({key: value for key, value in extra.items() if value is not None})
        self.stream.write(json.dumps(record, default=str) + "\n")
        self.stream.flush()
        return record

    def info(self, event: str, message: str, **fields: Any) -> dict:
        return self.log("INFO", event, message, **fields)

    def warn(self, event: str, message: str, **fields: Any) -> dict:
        return self.log("WARN", event, message, **fields)

    def error(self, event: str, message: str, **fields: Any) -> dict:
        return self.log("ERROR", event, message, **fields)
