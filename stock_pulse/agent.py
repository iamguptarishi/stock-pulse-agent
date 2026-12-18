"""ADK CLI entrypoint exporting ``root_agent`` and ``app`` for ``adk web`` / ``adk run``."""

from stock_pulse.agents.coordinator import build_adk_app, build_root_coordinator
from stock_pulse.observability.logging import configure_logging
from stock_pulse.observability.tracing import configure_tracing

configure_logging()
configure_tracing()

root_agent = build_root_coordinator()
app = build_adk_app(root_agent)
