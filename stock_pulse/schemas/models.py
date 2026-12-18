"""Strict Pydantic v2 input/output schemas and guided error recovery models."""

from __future__ import annotations

import re
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator

TICKER_PATTERN = re.compile(r"^[A-Z]{1,5}(?:[.-][A-Z]{1,2})?$")


def _normalize_ticker(value: str) -> str:
    cleaned = value.strip().upper()
    if not TICKER_PATTERN.match(cleaned):
        raise ValueError(
            f"Invalid ticker symbol '{value}'. Expected 1-5 uppercase letters (e.g., AAPL, MSFT, BRK.B)."
        )
    return cleaned


class StrictSchema(BaseModel):
    """Base schema rejecting unknown fields to tightly constrain LLM tool arguments."""

    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)


class ToolErrorResponse(StrictSchema):
    """Structured error payload returning actionable recovery instructions to the LLM."""

    status: Literal["ERROR"] = "ERROR"
    error_code: str
    message: str
    recovery_instruction: str
    details: dict[str, Any] = Field(default_factory=dict)


class HitlPendingResponse(StrictSchema):
    """Response returned when a high-stakes tool pauses for Human-in-the-Loop approval."""

    status: Literal["PENDING_CONFIRMATION"] = "PENDING_CONFIRMATION"
    confirmation_token: str
    tool_name: str
    action_summary: str
    expires_at: str
    next_step: str


# ----------------------------------------------------------------------
# Market Data Schemas
# ----------------------------------------------------------------------
class StockQuoteInput(StrictSchema):
    ticker: str = Field(..., description="US stock ticker symbol (e.g., AAPL, MSFT, NVDA).")

    @field_validator("ticker")
    @classmethod
    def validate_ticker(cls, v: str) -> str:
        return _normalize_ticker(v)


class StockQuoteOutput(StrictSchema):
    status: Literal["OK"] = "OK"
    ticker: str
    company_name: str
    sector: str
    currency: str
    current_price: float
    previous_close: float
    daily_change: float
    daily_change_pct: float
    volume: int
    market_state: str
    source: str
    as_of_utc: str


class StockHistoryInput(StrictSchema):
    ticker: str = Field(..., description="US stock ticker symbol.")
    period: Literal["5d", "1mo", "3mo", "6mo", "1y"] = Field(
        default="1mo", description="Lookback window for historical performance."
    )

    @field_validator("ticker")
    @classmethod
    def validate_ticker(cls, v: str) -> str:
        return _normalize_ticker(v)


class PricePoint(StrictSchema):
    date: str
    close: float
    normalized_return_pct: float


class StockHistoryOutput(StrictSchema):
    status: Literal["OK"] = "OK"
    ticker: str
    period: str
    start_price: float
    end_price: float
    period_return_pct: float
    period_high: float
    period_low: float
    annualized_volatility_pct: float
    points: list[PricePoint]
    source: str


class CompareStocksInput(StrictSchema):
    tickers: list[str] = Field(
        ..., min_length=2, max_length=5, description="2 to 5 stock tickers to compare."
    )
    period: Literal["5d", "1mo", "3mo", "6mo", "1y"] = Field(
        default="1mo", description="Lookback period for side-by-side comparison."
    )

    @field_validator("tickers")
    @classmethod
    def validate_tickers(cls, values: list[str]) -> list[str]:
        normalized = [_normalize_ticker(t) for t in values]
        unique = list(dict.fromkeys(normalized))
        if len(unique) < 2:
            raise ValueError("Provide at least 2 distinct stock tickers to compare.")
        return unique


class ComparedStockSummary(StrictSchema):
    ticker: str
    latest_price: float
    period_return_pct: float
    annualized_volatility_pct: float
    period_high: float
    period_low: float
    points: list[PricePoint]


class CompareStocksOutput(StrictSchema):
    status: Literal["OK"] = "OK"
    period: str
    leader_ticker: str
    laggard_ticker: str
    comparisons: list[ComparedStockSummary]


class StockNewsInput(StrictSchema):
    ticker: str = Field(..., description="US stock ticker symbol.")
    max_items: int = Field(default=5, ge=1, le=10, description="Maximum headlines to return.")

    @field_validator("ticker")
    @classmethod
    def validate_ticker(cls, v: str) -> str:
        return _normalize_ticker(v)


class StockNewsItem(StrictSchema):
    title: str
    publisher: str
    published_at: str
    link: str
    sentiment_hint: Literal["positive", "neutral", "negative"]


class StockNewsOutput(StrictSchema):
    status: Literal["OK"] = "OK"
    ticker: str
    overall_sentiment: Literal["positive", "mixed", "neutral", "negative"]
    articles: list[StockNewsItem]
    source: str


# ----------------------------------------------------------------------
# Portfolio, Upload & Advisory Schemas
# ----------------------------------------------------------------------
class PortfolioHoldingItem(StrictSchema):
    ticker: str
    shares: float = Field(..., gt=0)
    avg_cost: float = Field(..., gt=0)
    sector: str = "Unknown"
    current_price: float | None = None
    market_value: float | None = None
    unrealized_pnl: float | None = None
    unrealized_pnl_pct: float | None = None
    weight_pct: float | None = None


class PositionMutationInput(StrictSchema):
    user_id: str = Field(..., min_length=1, max_length=64)
    ticker: str
    shares: float = Field(..., gt=0, description="Number of shares held (must be > 0).")
    avg_cost: float = Field(..., gt=0, description="Average cost basis per share in USD.")
    sector: str = Field(default="Unknown", max_length=64)

    @field_validator("ticker")
    @classmethod
    def validate_ticker(cls, v: str) -> str:
        return _normalize_ticker(v)


class RemovePositionInput(StrictSchema):
    user_id: str = Field(..., min_length=1, max_length=64)
    ticker: str

    @field_validator("ticker")
    @classmethod
    def validate_ticker(cls, v: str) -> str:
        return _normalize_ticker(v)


class RiskProfileUpdateInput(StrictSchema):
    user_id: str = Field(..., min_length=1, max_length=64)
    risk_tolerance: Literal["conservative", "moderate", "aggressive"]
    max_sector_pct: float | None = Field(default=None, ge=10.0, le=100.0)
    notification_channel: Literal["dry_run", "smtp", "webhook"] | None = None
    notification_target: str | None = Field(default=None, max_length=256)


class PortfolioUploadRow(StrictSchema):
    ticker: str
    shares: float = Field(..., gt=0)
    avg_cost: float = Field(..., gt=0)
    sector: str = "Unknown"

    @field_validator("ticker")
    @classmethod
    def validate_ticker(cls, v: str) -> str:
        return _normalize_ticker(v)


class PortfolioUploadInput(StrictSchema):
    user_id: str = Field(..., min_length=1, max_length=64)
    content: str = Field(..., min_length=5, description="Raw CSV or JSON portfolio content.")
    file_format: Literal["csv", "json"] = Field(default="csv")
    replace_existing: bool = Field(
        default=False,
        description="If true, replace existing holdings after confirmation; otherwise merge.",
    )


class PortfolioConcentrationOutput(StrictSchema):
    status: Literal["OK"] = "OK"
    user_id: str
    risk_tolerance: str
    total_cost_basis: float
    total_market_value: float
    total_unrealized_pnl: float
    total_unrealized_pnl_pct: float
    sector_weights_pct: dict[str, float]
    concentration_warnings: list[str]
    holdings: list[PortfolioHoldingItem]
    disclaimer: str


class StockFitInput(StrictSchema):
    user_id: str = Field(..., min_length=1, max_length=64)
    ticker: str
    proposed_investment_usd: float = Field(default=1000.0, gt=0)

    @field_validator("ticker")
    @classmethod
    def validate_ticker(cls, v: str) -> str:
        return _normalize_ticker(v)


class StockFitOutput(StrictSchema):
    status: Literal["OK"] = "OK"
    ticker: str
    company_name: str
    sector: str
    fit_verdict: Literal["Strong Fit", "Moderate Fit", "Caution / High Concentration"]
    fit_score_out_of_100: int
    current_price: float
    one_month_return_pct: float
    annualized_volatility_pct: float
    news_sentiment: str
    projected_sector_weight_pct: float
    max_allowed_sector_pct: float
    rationale: list[str]
    disclaimer: str


class DigestNotificationInput(StrictSchema):
    user_id: str = Field(..., min_length=1, max_length=64)
    digest_type: Literal["pre_market", "post_close"]
    summary_markdown: str = Field(..., min_length=10)
    channel: Literal["dry_run", "smtp", "webhook"] | None = None
    scheduler_token: str | None = None


class DigestNotificationOutput(StrictSchema):
    status: Literal["OK"] = "OK"
    digest_id: int
    user_id: str
    digest_type: str
    channel: str
    delivery_status: str
    created_at: str


class ConfirmActionInput(StrictSchema):
    confirmation_token: str = Field(..., min_length=6, max_length=64)
    decision: Literal["approve", "reject"]
