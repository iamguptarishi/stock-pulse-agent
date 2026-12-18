"""Config-driven 3-tier Gemini 4 model router with FinOps budget-aware step-down."""

from __future__ import annotations

import os
from functools import lru_cache

from pydantic import BaseModel

from stock_pulse.config.loader import AppConfigBundle, TokenPricingConfig, get_config


class ResolvedModelConfig(BaseModel):
    """Resolved model settings for a specific agent and tier."""

    agent_name: str
    tier: str
    model_id: str
    temperature: float
    max_output_tokens: int
    pricing: TokenPricingConfig
    downgraded_by_budget: bool = False


class ModelRouter:
    """Routes each agent to its configured Gemini 4 model tier from ``config/models.yaml``."""

    def __init__(self, config: AppConfigBundle | None = None) -> None:
        self._config = config or get_config()

    def resolve_for_agent(
        self,
        agent_name: str,
        *,
        soft_budget_exceeded: bool = False,
    ) -> ResolvedModelConfig:
        """Resolve the Gemini model ID and generation parameters for an agent."""
        models_cfg = self._config.models
        tier_name = models_cfg.agent_routing.get(agent_name, "fast")
        downgraded = False

        if soft_budget_exceeded and tier_name != self._config.guardrails.finops.downgrade_tier_on_soft_cap:
            tier_name = self._config.guardrails.finops.downgrade_tier_on_soft_cap
            downgraded = True

        tier_cfg = models_cfg.tiers[tier_name]
        override = os.getenv(tier_cfg.env_override)
        model_id = override.strip() if override and override.strip() else tier_cfg.model_id

        return ResolvedModelConfig(
            agent_name=agent_name,
            tier=tier_name,
            model_id=model_id,
            temperature=tier_cfg.temperature,
            max_output_tokens=tier_cfg.max_output_tokens,
            pricing=tier_cfg.pricing_usd_per_1m,
            downgraded_by_budget=downgraded,
        )

    def get_pricing_for_model(self, model_id: str) -> TokenPricingConfig:
        """Look up token pricing rates by model ID, defaulting to the fast tier if unknown."""
        for tier_cfg in self._config.models.tiers.values():
            override = os.getenv(tier_cfg.env_override)
            resolved_id = override.strip() if override and override.strip() else tier_cfg.model_id
            if model_id in (tier_cfg.model_id, resolved_id):
                return tier_cfg.pricing_usd_per_1m
        return self._config.models.tiers["fast"].pricing_usd_per_1m

    def estimate_cost_usd(
        self,
        model_id: str,
        input_tokens: int,
        output_tokens: int,
        cached_input_tokens: int = 0,
    ) -> float:
        """Calculate exact USD cost from token counts using rates in ``config/models.yaml``."""
        pricing = self.get_pricing_for_model(model_id)
        billable_input = max(0, input_tokens - cached_input_tokens)
        cost = (
            (billable_input / 1_000_000.0) * pricing.input
            + (cached_input_tokens / 1_000_000.0) * pricing.cached_input
            + (output_tokens / 1_000_000.0) * pricing.output
        )
        return round(cost, 6)


@lru_cache(maxsize=1)
def get_model_router() -> ModelRouter:
    """Return a cached singleton ModelRouter."""
    return ModelRouter(get_config())
