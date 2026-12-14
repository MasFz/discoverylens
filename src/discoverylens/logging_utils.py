"""Structured (JSON lines) logging and stage timing using the standard library only."""

from __future__ import annotations

import json
import logging
import sys
import time
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import UTC, datetime
from typing import IO

from discoverylens.models import Diagnostics, StageTiming

LOGGER_NAME = "discoverylens"


class JsonFormatter(logging.Formatter):
    def format(self, record: logging.LogRecord) -> str:
        payload = {
            "ts": datetime.fromtimestamp(record.created, UTC).isoformat(),
            "level": record.levelname,
            "event": record.getMessage(),
            **getattr(record, "fields", {}),
        }
        return json.dumps(payload, default=str)


def configure_logging(level: int = logging.INFO, stream: IO[str] | None = None) -> logging.Logger:
    logger = logging.getLogger(LOGGER_NAME)
    logger.handlers.clear()
    handler = logging.StreamHandler(stream or sys.stderr)
    handler.setFormatter(JsonFormatter())
    logger.addHandler(handler)
    logger.setLevel(level)
    logger.propagate = False
    return logger


def get_logger() -> logging.Logger:
    return logging.getLogger(LOGGER_NAME)


def log_event(event: str, level: int = logging.INFO, **fields: object) -> None:
    get_logger().log(level, event, extra={"fields": fields})


@contextmanager
def stage(name: str, diagnostics: Diagnostics | None = None, **fields: object) -> Iterator[None]:
    """Time a pipeline stage, log start/end, and record the duration in diagnostics."""
    start = time.perf_counter()
    log_event("stage_started", stage=name, **fields)
    ok = False
    try:
        yield
        ok = True
    finally:
        duration_ms = (time.perf_counter() - start) * 1000
        if diagnostics is not None:
            diagnostics.stage_timings.append(StageTiming(stage=name, duration_ms=duration_ms))
        log_event("stage_finished", level=logging.INFO if ok else logging.ERROR,
                  stage=name, duration_ms=round(duration_ms, 2), success=ok, **fields)
