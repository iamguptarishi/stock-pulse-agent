"""Educational portfolio-fit and uploaded-investment analysis specialist ADK agent (reasoning tier)."""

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
from stock_pulse.tools.portfolio import (
    analyze_portfolio_concentration,
    evaluate_stock_fit_for_portfolio,
    get_user_portfolio_holdings,
)


def build_portfolio_advisor_agent() -> LlmAgent:
    """Build the reasoning-tier portfolio_advisor_agent (gemini-4-carbon via config/models.yaml)."""
    resolved = get_model_router().resolve_for_agent("portfolio_advisor_agent")
    return LlmAgent(
        name="portfolio_advisor_agent",
        model=resolved.model_id,
        description=(
            "Performs deep educational portfolio concentration analysis, uploaded-investment reviews, "
            "and candidate stock fit assessments using price momentum, volatility, news, and risk limits."
        ),
        instruction=get_agent_instruction("portfolio_advisor_agent"),
        generate_content_config=types.GenerateContentConfig(
            temperature=resolved.temperature,
            max_output_tokens=resolved.max_output_tokens,
        ),
        tools=[
            get_user_portfolio_holdings,
            analyze_portfolio_concentration,
            evaluate_stock_fit_for_portfolio,
            compare_stocks_performance,
            fetch_live_stock_quote,
            fetch_stock_performance_history,
            fetch_stock_market_news,
        ],
        before_model_callback=before_model_guardrail,
        after_model_callback=after_model_guardrail,
        before_tool_callback=before_tool_intent_callback,
        after_tool_callback=after_tool_outcome_callback,
    )
