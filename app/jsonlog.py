"""Structured JSON logging: one JSON object per line on stdout.

Every record has `event`; file operations also carry `file_id`, `sha256`
and `duration_ms`, so `docker compose logs` doubles as evidence.
"""
import json
import logging
import sys
import time
from datetime import datetime, timezone


def get_logger(service: str) -> logging.Logger:
    logger = logging.getLogger(service)
    if not logger.handlers:
        handler = logging.StreamHandler(sys.stdout)
        handler.setFormatter(logging.Formatter("%(message)s"))
        logger.addHandler(handler)
        logger.setLevel(logging.INFO)
        logger.propagate = False
    return logger


def log_event(logger: logging.Logger, event: str, level: int = logging.INFO, **fields) -> None:
    record = {
        "ts": datetime.now(timezone.utc).isoformat(timespec="milliseconds"),
        "level": logging.getLevelName(level),
        "service": logger.name,
        "event": event,
        **{key: (str(value) if not isinstance(value, (int, float, bool, type(None))) else value)
           for key, value in fields.items()},
    }
    logger.log(level, json.dumps(record))


def elapsed_ms(started: float) -> float:
    """Milliseconds since `started`, a time.perf_counter() value."""
    return round((time.perf_counter() - started) * 1000, 2)
