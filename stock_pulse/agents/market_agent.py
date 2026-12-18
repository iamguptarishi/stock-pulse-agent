"""Market data specialist ADK agent (quotes, history, multi-stock comparison, and news)."""

from __future__ import annotations

from google.adk.agents import LlmAgent
from google.genai import types

from stock_pulse.config.model_router import get_model_router
from stock_pulse.plugins.guardrails import (
    after_model_guardrail,
    after_tool_outcome_callback,
    before_model_guardrail,
    before_tool_intent_callback,
)
from stock_pulse.prompts.loader import get_agent_instruction
from stock_pulse.tools.market_data import (
    compare_stocks_performance,
    fetch_live_stock_quote,
    fetch_stock_market_news,
    fetch_stock_performance_history,
)


def build_market_data_agent() -> LlmAgent:
    """Build the fast-tier market_data_agent configured from YAML."""
    resolved = get_model_router().resolve_for_agent("market_data_agent")
    return LlmAgent(
        name="market_data_agent",
        model=resolved.model_id,
        description=(
            "Fetches live US stock quotes, historical price performance, multi-stock comparisons, "
            "and recent market news headlines."
        ),
        instruction=get_agent_instruction("market_data_agent"),
        generate_content_config=types.GenerateContentConfig(
            temperature=resolved.temperature,
            max_output_tokens=resolved.max_output_tokens,
        ),
        tools=[
            fetch_live_stock_quote,
            fetch_stock_performance_history,
            compare_stocks_performance,
            fetch_stock_market_news,
        ],
        before_model_callback=before_model_guardrail,
        after_model_callback=after_model_guardrail,
        before_tool_callback=before_tool_intent_callback,
        after_tool_callback=after_tool_outcome_callback,
    )
