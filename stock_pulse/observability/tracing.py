"""OpenTelemetry distributed tracing setup (Google Cloud Trace in GCP mode, local SDK otherwise)."""

from __future__ import annotations

from opentelemetry import trace
from opentelemetry.sdk.resources import SERVICE_NAME, Resource
from opentelemetry.sdk.trace import TracerProvider
from opentelemetry.sdk.trace.export import BatchSpanProcessor, ConsoleSpanExporter

from stock_pulse.config.loader import get_config

_TRACING_CONFIGURED = False


def configure_tracing() -> TracerProvider:
    """Initialize OpenTelemetry TracerProvider with GCP Cloud Trace or local exporter."""
    global _TRACING_CONFIGURED
    if _TRACING_CONFIGURED:
        provider = trace.get_tracer_provider()
        if isinstance(provider, TracerProvider):
            return provider

    cfg = get_config()
    obs_cfg = cfg.app.observability
    resource = Resource.create(
        {
            SERVICE_NAME: obs_cfg.service_name,
            "service.version": cfg.app.app.version,
            "deployment.environment": cfg.env,
        }
    )
    provider = TracerProvider(resource=resource)

    if obs_cfg.enable_tracing:
        if cfg.env == "gcp" and cfg.gcp_project_id:
            try:
                from opentelemetry.exporter.cloud_trace import (  # type: ignore[import-untyped]
                    CloudTraceSpanExporter,
                )

                provider.add_span_processor(
                    BatchSpanProcessor(CloudTraceSpanExporter(project_id=cfg.gcp_project_id))
                )
            except Exception:
                if obs_cfg.console_span_export:
                    provider.add_span_processor(BatchSpanProcessor(ConsoleSpanExporter()))
        elif obs_cfg.console_span_export:
            provider.add_span_processor(BatchSpanProcessor(ConsoleSpanExporter()))

    trace.set_tracer_provider(provider)
    _TRACING_CONFIGURED = True
    return provider


def get_tracer(name: str) -> trace.Tracer:
    """Return an OpenTelemetry tracer for instrumenting agents, tools, and API routes."""
    configure_tracing()
    return trace.get_tracer(name)
