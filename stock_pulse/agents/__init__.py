"""StockPulse multi-agent ADK architecture."""

from stock_pulse.agents.advisor_agent import build_portfolio_advisor_agent
from stock_pulse.agents.coordinator import build_adk_app, build_root_coordinator
from stock_pulse.agents.digest_pipeline import build_daily_digest_pipeline
from stock_pulse.agents.market_agent import build_market_data_agent
from stock_pulse.agents.portfolio_agent import build_portfolio_manager_agent

__all__ = [
    "build_adk_app",
    "build_daily_digest_pipeline",
    "build_market_data_agent",
    "build_portfolio_advisor_agent",
    "build_portfolio_manager_agent",
    "build_root_coordinator",
]
