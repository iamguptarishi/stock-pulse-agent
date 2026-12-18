"""Pydantic-validated YAML configuration loader with environment overrides."""

from __future__ import annotations

import os
from functools import lru_cache
from pathlib import Path
from typing import Literal

import yaml
from dotenv import load_dotenv
from pydantic import BaseModel, Field

load_dotenv()


class ServerConfig(BaseModel):
    host: str
    port: int


class AppMetaConfig(BaseModel):
    name: str
    version: str
    default_env: Literal["local", "gcp"]
    default_user_id: str
    server: ServerConfig


class MarketScheduleConfig(BaseModel):
    pre_market_cron: str
    post_close_cron: str
    pre_market_label: str
    post_close_label: str


class MarketConfig(BaseModel):
    exchange: str
    timezone: str
    data_mode: Literal["live", "mock"]
    request_timeout_seconds: float
    news_max_items: int
    default_history_period: str
    supported_periods: list[str]
    google_news_rss_url_template: str
    schedule: MarketScheduleConfig


class FirestoreCollectionsConfig(BaseModel):
    portfolios: str
    digests: str
    memories: str
    finops_usage: str
    pending_actions: str


class StorageConfig(BaseModel):
    sqlite_db_path: str
    adk_session_db_url: str
    firestore_collections: FirestoreCollectionsConfig


class CompactionConfig(BaseModel):
    enabled: bool
    compaction_interval: int
    overlap_size: int
    max_history_messages: int
    max_estimated_tokens: int
    summary_max_chars: int


class AsyncConsolidationConfig(BaseModel):
    enabled: bool
    max_insights_per_user: int


class MemoryConfig(BaseModel):
    compaction: CompactionConfig
    async_consolidation: AsyncConsolidationConfig


class SmtpConfig(BaseModel):
    host: str
    port: int
    use_tls: bool
    from_address: str


class NotificationsConfig(BaseModel):
    default_channel: Literal["dry_run", "smtp", "webhook"]
    smtp: SmtpConfig


class SecretsConfig(BaseModel):
    secret_names: dict[str, str]


class ObservabilityConfig(BaseModel):
    service_name: str
    log_level: str
    enable_tracing: bool
    console_span_export: bool
    otlp_endpoint_env: str


class AppYamlConfig(BaseModel):
    app: AppMetaConfig
    market: MarketConfig
    storage: StorageConfig
    memory: MemoryConfig
    notifications: NotificationsConfig
    secrets: SecretsConfig
    observability: ObservabilityConfig


class TokenPricingConfig(BaseModel):
    input: float
    output: float
    cached_input: float


class ModelTierConfig(BaseModel):
    model_id: str
    env_override: str
    temperature: float
    max_output_tokens: int
    pricing_usd_per_1m: TokenPricingConfig


class ModelsYamlConfig(BaseModel):
    tiers: dict[str, ModelTierConfig]
    agent_routing: dict[str, str]


class ComplianceConfig(BaseModel):
    required_disclaimer: str
    advisory_keywords: list[str]
    blocked_output_patterns: list[str]
    blocked_input_patterns: list[str]


class HitlConfig(BaseModel):
    token_ttl_seconds: int
    gated_tools: list[str]


class RegexRedactionRule(BaseModel):
    name: str
    pattern: str
    replacement: str


class PiiRedactionConfig(BaseModel):
    dlp_info_types: list[str]
    regex_rules: list[RegexRedactionRule]
    blocked_upload_columns: list[str]


class RiskProfileLimits(BaseModel):
    max_single_position_pct: float
    max_sector_pct: float
    max_annualized_volatility_pct: float


class FinOpsBudgetConfig(BaseModel):
    daily_soft_budget_usd: float
    daily_hard_budget_usd: float
    monthly_soft_budget_usd: float
    monthly_hard_budget_usd: float
    downgrade_tier_on_soft_cap: str


class GuardrailsYamlConfig(BaseModel):
    compliance: ComplianceConfig
    hitl: HitlConfig
    pii_redaction: PiiRedactionConfig
    risk_profiles: dict[str, RiskProfileLimits]
    finops: FinOpsBudgetConfig


class PromptsYamlConfig(BaseModel):
    constitution: str
    agents: dict[str, str]


class AppConfigBundle(BaseModel):
    """Unified validated configuration loaded from YAML files and env overrides."""

    env: Literal["local", "gcp"]
    gcp_project_id: str | None = None
    gcp_region: str = "us-central1"
    config_dir: Path
    app: AppYamlConfig
    models: ModelsYamlConfig
    guardrails: GuardrailsYamlConfig
    prompts: PromptsYamlConfig = Field(...)


def _resolve_config_dir() -> Path:
    env_dir = os.getenv("STOCK_PULSE_CONFIG_DIR")
    if env_dir:
        candidate = Path(env_dir)
        if candidate.is_dir():
            return candidate.resolve()
    repo_root = Path(__file__).resolve().parents[2]
    return (repo_root / "config").resolve()


def _load_yaml(path: Path) -> dict:
    if not path.exists():
        raise FileNotFoundError(f"Required configuration file not found: {path}")
    with path.open("r", encoding="utf-8") as fh:
        data = yaml.safe_load(fh)
    if not isinstance(data, dict):
        raise ValueError(f"Configuration file must contain a YAML mapping: {path}")
    return data


@lru_cache(maxsize=1)
def get_config() -> AppConfigBundle:
    """Load, validate, and cache all externalized YAML configurations."""
    config_dir = _resolve_config_dir()

    app_cfg = AppYamlConfig.model_validate(_load_yaml(config_dir / "app.yaml"))
    models_cfg = ModelsYamlConfig.model_validate(_load_yaml(config_dir / "models.yaml"))
    guardrails_cfg = GuardrailsYamlConfig.model_validate(
        _load_yaml(config_dir / "guardrails.yaml")
    )
    prompts_cfg = PromptsYamlConfig.model_validate(_load_yaml(config_dir / "prompts.yaml"))

    # Apply explicit environment variable overrides cleanly without mutating YAML files
    env_mode = os.getenv("APP_ENV", app_cfg.app.default_env).strip().lower()
    if env_mode not in ("local", "gcp"):
        env_mode = app_cfg.app.default_env

    market_mode = os.getenv("MARKET_DATA_MODE")
    if market_mode and market_mode.strip().lower() in ("live", "mock"):
        app_cfg.market.data_mode = market_mode.strip().lower()  # type: ignore[assignment]

    sqlite_override = os.getenv("STOCK_PULSE_SQLITE_PATH")
    if sqlite_override:
        app_cfg.storage.sqlite_db_path = sqlite_override

    return AppConfigBundle(
        env=env_mode,  # type: ignore[arg-type]
        gcp_project_id=os.getenv("GCP_PROJECT_ID") or None,
        gcp_region=os.getenv("GCP_REGION", "us-central1"),
        config_dir=config_dir,
        app=app_cfg,
        models=models_cfg,
        guardrails=guardrails_cfg,
        prompts=prompts_cfg,
    )


def reload_config() -> AppConfigBundle:
    """Clear the cached configuration bundle and reload from disk."""
    get_config.cache_clear()
    return get_config()
