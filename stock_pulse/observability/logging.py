"""Structured JSON logging with automatic PII scrubbing and OpenTelemetry trace correlation."""

from __future__ import annotations

import logging
import sys
from typing import Any

import structlog
from opentelemetry import trace

from stock_pulse.config.loader import get_config
from stock_pulse.observability.pii_redactor import get_pii_redactor

_CONFIGURED = False


def _inject_trace_context(
    _logger: Any, _method_name: str, event_dict: dict[str, Any]
) -> dict[str, Any]:
    """Attach active OpenTelemetry trace_id and span_id to every JSON log event."""
    span = trace.get_current_span()
    ctx = span.get_span_context() if span is not None else None
    if ctx is not None and ctx.is_valid:
        event_dict["trace_id"] = format(ctx.trace_id, "032x")
        event_dict["span_id"] = format(ctx.span_id, "016x")
    return event_dict


def _scrub_pii_processor(
    _logger: Any, _method_name: str, event_dict: dict[str, Any]
) -> dict[str, Any]:
    """Scrub PII from all log event fields before serialization."""
    redactor = get_pii_redactor()
    return redactor.redact_payload(event_dict)


def configure_logging() -> None:
    """Configure structlog for machine-readable JSON logging."""
    global _CONFIGURED
    if _CONFIGURED:
        return

    cfg = get_config().app.observability
    level = getattr(logging, cfg.log_level.upper(), logging.INFO)

    logging.basicConfig(
        format="%(message)s",
        stream=sys.stdout,
        level=level,
    )

    structlog.configure(
        processors=[
            structlog.contextvars.merge_contextvars,
            structlog.processors.add_log_level,
            structlog.processors.TimeStamper(fmt="iso", utc=True),
            _inject_trace_context,
            _scrub_pii_processor,
            structlog.processors.StackInfoRenderer(),
            structlog.processors.format_exc_info,
            structlog.processors.JSONRenderer(),
        ],
        wrapper_class=structlog.make_filtering_bound_logger(level),
        context_class=dict,
        logger_factory=structlog.PrintLoggerFactory(file=sys.stdout),
        cache_logger_on_first_use=True,
    )
    _CONFIGURED = True


def get_logger(name: str) -> structlog.stdlib.BoundLogger:
    """Return a structured JSON logger bound with component name."""
    configure_logging()
    return structlog.get_logger(component=name)
