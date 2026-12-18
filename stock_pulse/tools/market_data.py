"""Market data tools: live stock quotes, historical trends, multi-stock comparison, and news."""

from __future__ import annotations

import math
import xml.etree.ElementTree as ET
from datetime import datetime, timedelta, timezone
from typing import Any

import httpx
from pydantic import ValidationError

from stock_pulse.config.loader import get_config
from stock_pulse.observability.logging import get_logger
from stock_pulse.observability.tracing import get_tracer
from stock_pulse.schemas.models import (
    ComparedStockSummary,
    CompareStocksInput,
    CompareStocksOutput,
    PricePoint,
    StockHistoryInput,
    StockHistoryOutput,
    StockNewsInput,
    StockNewsItem,
    StockNewsOutput,
    StockQuoteInput,
    StockQuoteOutput,
    ToolErrorResponse,
)

logger = get_logger("tools.market_data")
tracer = get_tracer("tools.market_data")

# Deterministic synthetic dataset used strictly when MARKET_DATA_MODE=mock (tests/CI/evals)
_MOCK_STOCKS: dict[str, dict[str, Any]] = {
    "AAPL": {"name": "Apple Inc.", "sector": "Technology", "price": 234.50, "prev": 231.20, "vol": 48_200_000, "drift": 0.0022, "amp": 0.012},
    "MSFT": {"name": "Microsoft Corporation", "sector": "Technology", "price": 442.80, "prev": 439.10, "vol": 21_400_000, "drift": 0.0019, "amp": 0.011},
    "GOOGL": {"name": "Alphabet Inc.", "sector": "Communication Services", "price": 196.40, "prev": 194.00, "vol": 26_100_000, "drift": 0.0025, "amp": 0.014},
    "NVDA": {"name": "NVIDIA Corporation", "sector": "Technology", "price": 148.90, "prev": 144.30, "vol": 195_000_000, "drift": 0.0045, "amp": 0.028},
    "AMZN": {"name": "Amazon.com Inc.", "sector": "Consumer Cyclical", "price": 225.10, "prev": 222.80, "vol": 39_500_000, "drift": 0.0021, "amp": 0.015},
    "JPM": {"name": "JPMorgan Chase & Co.", "sector": "Financial Services", "price": 241.30, "prev": 242.10, "vol": 9_200_000, "drift": 0.0012, "amp": 0.009},
    "JNJ": {"name": "Johnson & Johnson", "sector": "Healthcare", "price": 158.20, "prev": 157.90, "vol": 6_800_000, "drift": 0.0006, "amp": 0.007},
    "XOM": {"name": "Exxon Mobil Corporation", "sector": "Energy", "price": 118.60, "prev": 119.40, "vol": 14_300_000, "drift": 0.0008, "amp": 0.011},
    "TSLA": {"name": "Tesla Inc.", "sector": "Consumer Cyclical", "price": 342.00, "prev": 335.50, "vol": 82_000_000, "drift": 0.0032, "amp": 0.036},
    "SPY": {"name": "SPDR S&P 500 ETF Trust", "sector": "Broad Market ETF", "price": 598.40, "prev": 595.10, "vol": 52_000_000, "drift": 0.0014, "amp": 0.008},
}

_PERIOD_DAYS = {"5d": 5, "1mo": 21, "3mo": 63, "6mo": 126, "1y": 252}
_POSITIVE_WORDS = ("beats", "surge", "growth", "upgrade", "record", "rally", "strong", "expands", "profit")
_NEGATIVE_WORDS = ("miss", "drop", "downgrade", "lawsuit", "slump", "warning", "cuts", "recall", "decline")


def _score_headline_sentiment(title: str) -> str:
    lower = title.lower()
    pos = sum(1 for w in _POSITIVE_WORDS if w in lower)
    neg = sum(1 for w in _NEGATIVE_WORDS if w in lower)
    if pos > neg:
        return "positive"
    if neg > pos:
        return "negative"
    return "neutral"


def _compute_annualized_volatility(closes: list[float]) -> float:
    if len(closes) < 3:
        return 0.0
    returns = [
        (closes[i] - closes[i - 1]) / closes[i - 1]
        for i in range(1, len(closes))
        if closes[i - 1] > 0
    ]
    if len(returns) < 2:
        return 0.0
    mean_r = sum(returns) / len(returns)
    variance = sum((r - mean_r) ** 2 for r in returns) / (len(returns) - 1)
    return round(math.sqrt(variance) * math.sqrt(252) * 100.0, 2)


def _mock_quote(ticker: str) -> StockQuoteOutput | None:
    entry = _MOCK_STOCKS.get(ticker)
    if not entry:
        return None
    price = float(entry["price"])
    prev = float(entry["prev"])
    change = round(price - prev, 2)
    pct = round((change / prev) * 100.0, 2)
    return StockQuoteOutput(
        ticker=ticker,
        company_name=entry["name"],
        sector=entry["sector"],
        currency="USD",
        current_price=price,
        previous_close=prev,
        daily_change=change,
        daily_change_pct=pct,
        volume=int(entry["vol"]),
        market_state="REGULAR",
        source="mock_market_feed",
        as_of_utc=datetime.now(timezone.utc).isoformat(),
    )


def _mock_history(ticker: str, period: str) -> StockHistoryOutput | None:
    entry = _MOCK_STOCKS.get(ticker)
    if not entry:
        return None
    days = _PERIOD_DAYS.get(period, 21)
    end_price = float(entry["price"])
    drift = float(entry["drift"])
    amp = float(entry["amp"])

    # Build deterministic price curve ending at end_price
    raw_closes: list[float] = []
    start_est = end_price / (1.0 + drift * days)
    for idx in range(days):
        wave = math.sin(idx * 0.7) * amp
        val = start_est * (1.0 + drift * idx + wave)
        raw_closes.append(round(max(1.0, val), 2))
    raw_closes[-1] = end_price

    base = raw_closes[0]
    today = datetime.now(timezone.utc).date()
    points: list[PricePoint] = []
    for idx, close in enumerate(raw_closes):
        day = today - timedelta(days=days - 1 - idx)
        norm_ret = round(((close - base) / base) * 100.0, 2)
        points.append(PricePoint(date=day.isoformat(), close=close, normalized_return_pct=norm_ret))

    return StockHistoryOutput(
        ticker=ticker,
        period=period,
        start_price=base,
        end_price=end_price,
        period_return_pct=round(((end_price - base) / base) * 100.0, 2),
        period_high=max(raw_closes),
        period_low=min(raw_closes),
        annualized_volatility_pct=_compute_annualized_volatility(raw_closes),
        points=points,
        source="mock_market_feed",
    )


def _mock_news(ticker: str, max_items: int) -> StockNewsOutput | None:
    entry = _MOCK_STOCKS.get(ticker)
    if not entry:
        return None
    company = entry["name"]
    now_iso = datetime.now(timezone.utc).isoformat()
    templates = [
        (f"{company} beats quarterly revenue growth estimates on strong enterprise demand", "MarketPulse Wire"),
        (f"Analysts review {ticker} valuation and sector momentum ahead of upcoming guidance", "Equity Daily"),
        (f"{company} expands product roadmap while investors monitor margin trends", "Global Finance Digest"),
    ][:max_items]
    articles = [
        StockNewsItem(
            title=t,
            publisher=pub,
            published_at=now_iso,
            link=f"https://finance.yahoo.com/quote/{ticker}",
            sentiment_hint=_score_headline_sentiment(t),  # type: ignore[arg-type]
        )
        for t, pub in templates
    ]
    sentiments = {a.sentiment_hint for a in articles}
    overall = "positive" if sentiments == {"positive"} else ("mixed" if len(sentiments) > 1 else next(iter(sentiments), "neutral"))
    return StockNewsOutput(
        ticker=ticker,
        overall_sentiment=overall,  # type: ignore[arg-type]
        articles=articles,
        source="mock_news_feed",
    )


def fetch_live_stock_quote(ticker: str) -> dict[str, Any]:
    """Fetch the latest stock price, daily change, volume, and sector for a US stock ticker.

    Args:
        ticker: US equity ticker symbol (1-5 uppercase letters, e.g., 'AAPL', 'MSFT', 'NVDA').

    Returns:
        A validated JSON dict with current_price, previous_close, daily_change,
        daily_change_pct, volume, sector, and source; or a structured ToolErrorResponse
        with recovery_instruction if the ticker is invalid or unreachable.
    """
    with tracer.start_as_current_span("tool.fetch_live_stock_quote") as span:
        try:
            req = StockQuoteInput(ticker=ticker)
        except ValidationError as exc:
            return ToolErrorResponse(
                error_code="INVALID_TICKER_FORMAT",
                message=f"Invalid stock ticker '{ticker}'.",
                recovery_instruction="Ask the user to provide a valid 1-5 letter US stock ticker symbol (for example, AAPL or MSFT).",
                details={"validation_errors": exc.errors()},
            ).model_dump()

        span.set_attribute("stock_pulse.ticker", req.ticker)
        cfg = get_config()

        if cfg.app.market.data_mode == "mock":
            mock_res = _mock_quote(req.ticker)
            if mock_res is None:
                return ToolErrorResponse(
                    error_code="TICKER_NOT_FOUND",
                    message=f"Ticker '{req.ticker}' was not found in the market feed.",
                    recovery_instruction="Verify the ticker spelling with the user or try a major US equity symbol such as AAPL, MSFT, GOOGL, NVDA, or SPY.",
                ).model_dump()
            return mock_res.model_dump()

        try:
            import yfinance as yf  # type: ignore[import-untyped]

            yf_ticker = yf.Ticker(req.ticker)
            fast = yf_ticker.fast_info
            info = yf_ticker.info or {}
            price = fast.get("lastPrice") or info.get("currentPrice") or info.get("regularMarketPrice")
            prev = fast.get("previousClose") or info.get("previousClose") or price
            if price is None:
                return ToolErrorResponse(
                    error_code="QUOTE_UNAVAILABLE",
                    message=f"No live price data returned for '{req.ticker}'.",
                    recovery_instruction="Confirm the ticker symbol with the user and check whether it trades on NYSE or NASDAQ.",
                ).model_dump()

            price_f = round(float(price), 2)
            prev_f = round(float(prev), 2)
            change = round(price_f - prev_f, 2)
            pct = round((change / prev_f) * 100.0, 2) if prev_f else 0.0

            return StockQuoteOutput(
                ticker=req.ticker,
                company_name=str(info.get("shortName") or info.get("longName") or req.ticker),
                sector=str(info.get("sector") or "Unknown"),
                currency=str(fast.get("currency") or info.get("currency") or "USD"),
                current_price=price_f,
                previous_close=prev_f,
                daily_change=change,
                daily_change_pct=pct,
                volume=int(fast.get("lastVolume") or info.get("volume") or 0),
                market_state=str(info.get("marketState") or "REGULAR"),
                source="yfinance",
                as_of_utc=datetime.now(timezone.utc).isoformat(),
            ).model_dump()
        except Exception as exc:
            logger.warning("yfinance_quote_failed", ticker=req.ticker, error=str(exc))
            return ToolErrorResponse(
                error_code="MARKET_DATA_FETCH_FAILED",
                message=f"Unable to reach Yahoo Finance for '{req.ticker}'.",
                recovery_instruction="Inform the user of the temporary market data outage and suggest retrying in a moment.",
            ).model_dump()


def fetch_stock_performance_history(ticker: str, period: str = "1mo") -> dict[str, Any]:
    """Fetch historical closing prices, period return, high/low, and annualized volatility.

    Args:
        ticker: US stock ticker symbol (e.g., 'AAPL').
        period: Lookback window. Must be one of: '5d', '1mo', '3mo', '6mo', '1y'.

    Returns:
        A validated JSON dict with period_return_pct, period_high, period_low,
        annualized_volatility_pct, and dated price points; or ToolErrorResponse on failure.
    """
    with tracer.start_as_current_span("tool.fetch_stock_performance_history") as span:
        try:
            req = StockHistoryInput(ticker=ticker, period=period)  # type: ignore[arg-type]
        except ValidationError as exc:
            return ToolErrorResponse(
                error_code="INVALID_HISTORY_PARAMS",
                message=f"Invalid ticker '{ticker}' or period '{period}'.",
                recovery_instruction="Use a valid US ticker symbol and one of the supported periods: 5d, 1mo, 3mo, 6mo, or 1y.",
                details={"validation_errors": exc.errors()},
            ).model_dump()

        span.set_attribute("stock_pulse.ticker", req.ticker)
        span.set_attribute("stock_pulse.period", req.period)
        cfg = get_config()

        if cfg.app.market.data_mode == "mock":
            res = _mock_history(req.ticker, req.period)
            if res is None:
                return ToolErrorResponse(
                    error_code="HISTORY_NOT_FOUND",
                    message=f"No historical prices found for '{req.ticker}'.",
                    recovery_instruction="Ask the user to verify the stock symbol before retrying.",
                ).model_dump()
            return res.model_dump()

        try:
            import yfinance as yf  # type: ignore[import-untyped]

            hist = yf.Ticker(req.ticker).history(period=req.period, interval="1d")
            if hist is None or hist.empty:
                return ToolErrorResponse(
                    error_code="HISTORY_EMPTY",
                    message=f"No historical trading data returned for '{req.ticker}' over '{req.period}'.",
                    recovery_instruction="Ask the user to confirm the ticker symbol or try a longer period like 1mo or 3mo.",
                ).model_dump()

            closes = [round(float(v), 2) for v in hist["Close"].tolist()]
            dates = [idx.strftime("%Y-%m-%d") for idx in hist.index]
            base = closes[0]
            points = [
                PricePoint(
                    date=d,
                    close=c,
                    normalized_return_pct=round(((c - base) / base) * 100.0, 2) if base else 0.0,
                )
                for d, c in zip(dates, closes)
            ]
            return StockHistoryOutput(
                ticker=req.ticker,
                period=req.period,
                start_price=base,
                end_price=closes[-1],
                period_return_pct=round(((closes[-1] - base) / base) * 100.0, 2) if base else 0.0,
                period_high=max(closes),
                period_low=min(closes),
                annualized_volatility_pct=_compute_annualized_volatility(closes),
                points=points,
                source="yfinance",
            ).model_dump()
        except Exception as exc:
            logger.warning("yfinance_history_failed", ticker=req.ticker, error=str(exc))
            return ToolErrorResponse(
                error_code="HISTORY_FETCH_FAILED",
                message=f"Failed to retrieve historical prices for '{req.ticker}'.",
                recovery_instruction="Inform the user that Yahoo Finance history is temporarily unavailable and retry shortly.",
            ).model_dump()


def compare_stocks_performance(tickers: list[str], period: str = "1mo") -> dict[str, Any]:
    """Compare normalized percentage returns and volatility across 2 to 5 stock tickers.

    Args:
        tickers: List of 2 to 5 distinct US stock ticker symbols (e.g., ['AAPL', 'MSFT', 'NVDA']).
        period: Lookback window ('5d', '1mo', '3mo', '6mo', or '1y').

    Returns:
        A validated JSON dict ranking leader and laggard tickers along with normalized
        return series suitable for dashboard charts or side-by-side analysis.
    """
    with tracer.start_as_current_span("tool.compare_stocks_performance") as span:
        try:
            req = CompareStocksInput(tickers=tickers, period=period)  # type: ignore[arg-type]
        except ValidationError as exc:
            return ToolErrorResponse(
                error_code="INVALID_COMPARISON_INPUT",
                message="Stock comparison requires 2 to 5 valid distinct tickers and a supported period.",
                recovery_instruction="Ask the user to provide 2 to 5 valid US tickers (e.g., AAPL, MSFT) and period (5d, 1mo, 3mo, 6mo, 1y).",
                details={"validation_errors": exc.errors()},
            ).model_dump()

        span.set_attribute("stock_pulse.tickers", ",".join(req.tickers))
        summaries: list[ComparedStockSummary] = []
        failed: list[str] = []

        for sym in req.tickers:
            hist = fetch_stock_performance_history(sym, req.period)
            if hist.get("status") != "OK":
                failed.append(sym)
                continue
            summaries.append(
                ComparedStockSummary(
                    ticker=hist["ticker"],
                    latest_price=hist["end_price"],
                    period_return_pct=hist["period_return_pct"],
                    annualized_volatility_pct=hist["annualized_volatility_pct"],
                    period_high=hist["period_high"],
                    period_low=hist["period_low"],
                    points=[PricePoint(**p) for p in hist["points"]],
                )
            )

        if len(summaries) < 2:
            return ToolErrorResponse(
                error_code="INSUFFICIENT_COMPARISON_DATA",
                message=f"Could not fetch enough valid series to compare. Failed tickers: {failed}.",
                recovery_instruction="Ask the user to verify the failed ticker symbols and retry with at least 2 valid stocks.",
            ).model_dump()

        ranked = sorted(summaries, key=lambda s: s.period_return_pct, reverse=True)
        return CompareStocksOutput(
            period=req.period,
            leader_ticker=ranked[0].ticker,
            laggard_ticker=ranked[-1].ticker,
            comparisons=ranked,
        ).model_dump()


def fetch_stock_market_news(ticker: str, max_items: int = 5) -> dict[str, Any]:
    """Fetch recent market news headlines and headline sentiment cues for a stock ticker.

    Uses Yahoo Finance news first and falls back to the configured Google News RSS feed.

    Args:
        ticker: US stock ticker symbol (e.g., 'NVDA').
        max_items: Maximum number of news items to return (1 to 10).

    Returns:
        A validated JSON dict with overall_sentiment and recent articles; or ToolErrorResponse.
    """
    with tracer.start_as_current_span("tool.fetch_stock_market_news") as span:
        try:
            req = StockNewsInput(ticker=ticker, max_items=max_items)
        except ValidationError as exc:
            return ToolErrorResponse(
                error_code="INVALID_NEWS_INPUT",
                message=f"Invalid news lookup parameters for '{ticker}'.",
                recovery_instruction="Provide a valid US stock ticker and max_items between 1 and 10.",
                details={"validation_errors": exc.errors()},
            ).model_dump()

        span.set_attribute("stock_pulse.ticker", req.ticker)
        cfg = get_config()

        if cfg.app.market.data_mode == "mock":
            res = _mock_news(req.ticker, req.max_items)
            if res is None:
                return ToolErrorResponse(
                    error_code="NEWS_NOT_FOUND",
                    message=f"No mock news found for '{req.ticker}'.",
                    recovery_instruction="Ask the user to verify the ticker symbol.",
                ).model_dump()
            return res.model_dump()

        articles: list[StockNewsItem] = []
        source = "yfinance"
        try:
            import yfinance as yf  # type: ignore[import-untyped]

            raw_news = yf.Ticker(req.ticker).news or []
            for item in raw_news[: req.max_items]:
                content = item.get("content") if isinstance(item.get("content"), dict) else item
                title = str(content.get("title") or "").strip()
                if not title:
                    continue
                pub = str(
                    (content.get("provider") or {}).get("displayName")
                    if isinstance(content.get("provider"), dict)
                    else content.get("publisher") or "Yahoo Finance"
                )
                link = str(
                    (content.get("canonicalUrl") or {}).get("url")
                    if isinstance(content.get("canonicalUrl"), dict)
                    else content.get("link") or f"https://finance.yahoo.com/quote/{req.ticker}"
                )
                pub_date = str(content.get("pubDate") or datetime.now(timezone.utc).isoformat())
                articles.append(
                    StockNewsItem(
                        title=title,
                        publisher=pub,
                        published_at=pub_date,
                        link=link,
                        sentiment_hint=_score_headline_sentiment(title),  # type: ignore[arg-type]
                    )
                )
        except Exception as exc:
            logger.warning("yfinance_news_failed_falling_back_rss", ticker=req.ticker, error=str(exc))

        if not articles:
            source = "google_news_rss"
            rss_url = cfg.app.market.google_news_rss_url_template.format(ticker=req.ticker)
            try:
                resp = httpx.get(rss_url, timeout=cfg.app.market.request_timeout_seconds)
                resp.raise_for_status()
                root = ET.fromstring(resp.text)
                for node in root.findall(".//item")[: req.max_items]:
                    title = (node.findtext("title") or "").strip()
                    if not title:
                        continue
                    articles.append(
                        StockNewsItem(
                            title=title,
                            publisher=(node.findtext("source") or "Google News").strip(),
                            published_at=(node.findtext("pubDate") or "").strip(),
                            link=(node.findtext("link") or "").strip(),
                            sentiment_hint=_score_headline_sentiment(title),  # type: ignore[arg-type]
                        )
                    )
            except Exception as exc:
                logger.warning("google_news_rss_failed", ticker=req.ticker, error=str(exc))
                return ToolErrorResponse(
                    error_code="NEWS_FETCH_FAILED",
                    message=f"Unable to fetch recent market news for '{req.ticker}'.",
                    recovery_instruction="Proceed using price and volatility data alone, and note that live news was temporarily unavailable.",
                ).model_dump()

        pos_count = sum(1 for a in articles if a.sentiment_hint == "positive")
        neg_count = sum(1 for a in articles if a.sentiment_hint == "negative")
        if pos_count > neg_count:
            overall = "positive"
        elif neg_count > pos_count:
            overall = "negative"
        elif pos_count > 0 and neg_count > 0:
            overall = "mixed"
        else:
            overall = "neutral"

        return StockNewsOutput(
            ticker=req.ticker,
            overall_sentiment=overall,  # type: ignore[arg-type]
            articles=articles,
            source=source,
        ).model_dump()
