"""Structured JSON logs with the 12 mandatory fields of monitoring/logging_schema.json (D6 section 4)."""
from __future__ import annotations

import json
import sys
import uuid
from datetime import datetime, timezone
from typing import Any

from sim.common.config import get_settings
from sim.common.errors import ERROR_REGISTRY

LEVELS = ("DEBUG", "INFO", "WARN", "ERROR", "FATAL")


def _ts() -> str:
    now = datetime.now(timezone.utc)
    return now.strftime("%Y-%m-%dT%H:%M:%S.") + f"{now.microsecond // 1000:03d}Z"


class JsonLogger:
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
        assert level in LEVELS, level
        record: dict[str, Any] = {
            "timestamp": _ts(),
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
            info = ERROR_REGISTRY.get(error_code)
            if info:
                record["error_category"], record["error_class"] = info
        record.update({k: v for k, v in extra.items() if v is not None})
        self.stream.write(json.dumps(record, default=str) + "\n")
        self.stream.flush()
        return record

    def info(self, event: str, message: str, **kw: Any) -> dict:
        return self.log("INFO", event, message, **kw)

    def warn(self, event: str, message: str, **kw: Any) -> dict:
        return self.log("WARN", event, message, **kw)

    def error(self, event: str, message: str, **kw: Any) -> dict:
        return self.log("ERROR", event, message, **kw)
