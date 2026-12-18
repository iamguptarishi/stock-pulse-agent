"""Root ADK coordinator agent and App assembly with context compaction."""

from __future__ import annotations

from typing import Any

from google.adk.agents import LlmAgent
from google.genai import types

from stock_pulse.agents.advisor_agent import build_portfolio_advisor_agent
from stock_pulse.agents.digest_pipeline import build_daily_digest_pipeline
from stock_pulse.agents.market_agent import build_market_data_agent
from stock_pulse.agents.portfolio_agent import build_portfolio_manager_agent
from stock_pulse.config.loader import get_config
from stock_pulse.config.model_router import get_model_router
from stock_pulse.memory.compaction import build_adk_compaction_config
from stock_pulse.plugins.guardrails import (
    after_model_guardrail,
    after_tool_outcome_callback,
    before_model_guardrail,
    before_tool_intent_callback,
)
from stock_pulse.prompts.loader import get_agent_instruction
from stock_pulse.tools.portfolio import confirm_pending_action


def build_root_coordinator() -> LlmAgent:
    """Assemble the root portfolio_coordinator with all specialist sub-agents and callbacks."""
    resolved = get_model_router().resolve_for_agent("portfolio_coordinator")
    return LlmAgent(
        name="portfolio_coordinator",
        model=resolved.model_id,
        description=(
            "Root coordinator for StockPulse: routes live stock lookups, portfolio management, "
            "CSV/JSON upload analysis, multi-stock comparisons, and scheduled market digests."
        ),
        instruction=get_agent_instruction("portfolio_coordinator"),
        generate_content_config=types.GenerateContentConfig(
            temperature=resolved.temperature,
            max_output_tokens=resolved.max_output_tokens,
        ),
        tools=[confirm_pending_action],
        sub_agents=[
            build_market_data_agent(),
            build_portfolio_manager_agent(),
            build_portfolio_advisor_agent(),
            build_daily_digest_pipeline(),
        ],
        before_model_callback=before_model_guardrail,
        after_model_callback=after_model_guardrail,
        before_tool_callback=before_tool_intent_callback,
        after_tool_callback=after_tool_outcome_callback,
    )


def build_adk_app(root_agent: LlmAgent | None = None) -> Any:
    """Wrap the root coordinator in an ADK App configured with EventsCompactionConfig."""
    cfg = get_config()
    agent = root_agent or build_root_coordinator()
    compaction_cfg = build_adk_compaction_config(cfg)
    try:
        from google.adk.apps.app import App  # type: ignore[import-untyped]

        kwargs: dict[str, Any] = {"name": cfg.app.app.name, "root_agent": agent}
        if compaction_cfg is not None:
            kwargs["events_compaction_config"] = compaction_cfg
        return App(**kwargs)
    except Exception:
        return agent
