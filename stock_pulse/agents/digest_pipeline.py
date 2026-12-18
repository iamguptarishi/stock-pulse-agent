"""SequentialAgent pipeline for pre-market and post-close daily portfolio summaries."""

from __future__ import annotations

from google.adk.agents import LlmAgent, SequentialAgent
from google.genai import types

from stock_pulse.config.model_router import get_model_router
from stock_pulse.plugins.guardrails import (
    after_model_guardrail,
    after_tool_outcome_callback,
    before_model_guardrail,
    before_tool_intent_callback,
)
from stock_pulse.prompts.loader import get_agent_instruction
from stock_pulse.tools.market_data import fetch_live_stock_quote, fetch_stock_market_news
from stock_pulse.tools.notifications import send_portfolio_summary_notification
from stock_pulse.tools.portfolio import analyze_portfolio_concentration, get_user_portfolio_holdings


def build_daily_digest_pipeline() -> SequentialAgent:
    """Build a 3-stage ADK SequentialAgent: collect -> synthesize -> dispatch."""
    router = get_model_router()

    collector_cfg = router.resolve_for_agent("digest_data_collector")
    collector = LlmAgent(
        name="digest_data_collector",
        model=collector_cfg.model_id,
        description="Collects portfolio holdings, live quotes, P&L, and top market headlines.",
        instruction=get_agent_instruction("digest_data_collector"),
        generate_content_config=types.GenerateContentConfig(
            temperature=collector_cfg.temperature,
            max_output_tokens=collector_cfg.max_output_tokens,
        ),
        tools=[
            get_user_portfolio_holdings,
            analyze_portfolio_concentration,
            fetch_live_stock_quote,
            fetch_stock_market_news,
        ],
        output_key="collected_digest_data",
        before_model_callback=before_model_guardrail,
        after_model_callback=after_model_guardrail,
        before_tool_callback=before_tool_intent_callback,
        after_tool_callback=after_tool_outcome_callback,
    )

    synth_cfg = router.resolve_for_agent("digest_synthesizer")
    synthesizer = LlmAgent(
        name="digest_synthesizer",
        model=synth_cfg.model_id,
        description="Synthesizes collected portfolio metrics and news into an executive briefing.",
        instruction=(
            get_agent_instruction("digest_synthesizer")
            + "\n\nCollected portfolio data:\n{collected_digest_data}"
        ),
        generate_content_config=types.GenerateContentConfig(
            temperature=synth_cfg.temperature,
            max_output_tokens=synth_cfg.max_output_tokens,
        ),
        output_key="synthesized_digest_markdown",
        before_model_callback=before_model_guardrail,
        after_model_callback=after_model_guardrail,
    )

    dispatch_cfg = router.resolve_for_agent("digest_dispatcher")
    dispatcher = LlmAgent(
        name="digest_dispatcher",
        model=dispatch_cfg.model_id,
        description="Dispatches the synthesized pre-market or post-close digest notification.",
        instruction=(
            get_agent_instruction("digest_dispatcher")
            + "\n\nBriefing to dispatch:\n{synthesized_digest_markdown}"
        ),
        generate_content_config=types.GenerateContentConfig(
            temperature=dispatch_cfg.temperature,
            max_output_tokens=dispatch_cfg.max_output_tokens,
        ),
        tools=[send_portfolio_summary_notification],
        before_model_callback=before_model_guardrail,
        after_model_callback=after_model_guardrail,
        before_tool_callback=before_tool_intent_callback,
        after_tool_callback=after_tool_outcome_callback,
    )

    return SequentialAgent(
        name="daily_digest_pipeline",
        description=(
            "Runs the 3-step pre-market or post-close portfolio summary workflow: "
            "data collection, executive synthesis, and notification dispatch."
        ),
        sub_agents=[collector, synthesizer, dispatcher],
    )
