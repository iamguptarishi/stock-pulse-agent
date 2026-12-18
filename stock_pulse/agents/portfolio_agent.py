"""Portfolio and investment upload specialist ADK agent with HITL-gated mutations."""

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
from stock_pulse.tools.portfolio import (
    add_or_update_portfolio_position,
    confirm_pending_action,
    get_user_portfolio_holdings,
    import_portfolio_from_upload,
    remove_portfolio_position,
    update_user_risk_profile,
)


def build_portfolio_manager_agent() -> LlmAgent:
    """Build the fast-tier portfolio_manager_agent configured from YAML."""
    resolved = get_model_router().resolve_for_agent("portfolio_manager_agent")
    return LlmAgent(
        name="portfolio_manager_agent",
        model=resolved.model_id,
        description=(
            "Views tracked stock holdings, parses uploaded CSV/JSON portfolios, and manages "
            "HITL-confirmed portfolio additions, removals, and risk profile updates."
        ),
        instruction=get_agent_instruction("portfolio_manager_agent"),
        generate_content_config=types.GenerateContentConfig(
            temperature=resolved.temperature,
            max_output_tokens=resolved.max_output_tokens,
        ),
        tools=[
            get_user_portfolio_holdings,
            add_or_update_portfolio_position,
            remove_portfolio_position,
            update_user_risk_profile,
            import_portfolio_from_upload,
            confirm_pending_action,
        ],
        before_model_callback=before_model_guardrail,
        after_model_callback=after_model_guardrail,
        before_tool_callback=before_tool_intent_callback,
        after_tool_callback=after_tool_outcome_callback,
    )
