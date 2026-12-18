"""Portfolio management, CSV/JSON upload import, concentration analysis, fit scoring, and HITL resolver tools."""

from __future__ import annotations

import csv
import io
import json
from typing import Any

from pydantic import ValidationError

from stock_pulse.config.loader import get_config
from stock_pulse.observability.logging import get_logger
from stock_pulse.observability.tracing import get_tracer
from stock_pulse.plugins.hitl import (
    is_hitl_gated,
    request_hitl_confirmation,
    validate_pending_token,
)
from stock_pulse.schemas.models import (
    ConfirmActionInput,
    PortfolioConcentrationOutput,
    PortfolioHoldingItem,
    PortfolioUploadInput,
    PortfolioUploadRow,
    PositionMutationInput,
    RemovePositionInput,
    RiskProfileUpdateInput,
    StockFitInput,
    StockFitOutput,
    ToolErrorResponse,
)
from stock_pulse.storage.repository import get_repository
from stock_pulse.tools.market_data import (
    fetch_live_stock_quote,
    fetch_stock_market_news,
    fetch_stock_performance_history,
)
from stock_pulse.tools.notifications import execute_digest_delivery

logger = get_logger("tools.portfolio")
tracer = get_tracer("tools.portfolio")


def get_user_portfolio_holdings(user_id: str) -> dict[str, Any]:
    """Retrieve a user's saved stock portfolio holdings, risk profile, and recent digests.

    Args:
        user_id: Unique investor identifier (e.g., 'demo_investor').

    Returns:
        A JSON dict containing holdings list, risk profile settings, and recent digest metadata.
    """
    with tracer.start_as_current_span("tool.get_user_portfolio_holdings") as span:
        cleaned_user = user_id.strip()
        if not cleaned_user:
            return ToolErrorResponse(
                error_code="INVALID_USER_ID",
                message="user_id must be a non-empty string.",
                recovery_instruction="Ask the user for their portfolio user ID or use the default user ID from configuration.",
            ).model_dump()

        span.set_attribute("stock_pulse.user_id", cleaned_user)
        repo = get_repository()
        holdings = repo.get_holdings(cleaned_user)
        profile = repo.get_profile(cleaned_user)
        # Never expose raw notification_target email in LLM tool output to prevent PII leakage
        safe_profile = {
            "risk_tolerance": profile["risk_tolerance"],
            "max_sector_pct": profile["max_sector_pct"],
            "notification_channel": profile["notification_channel"],
            "notification_target_configured": bool(profile.get("notification_target")),
        }
        return {
            "status": "OK",
            "user_id": cleaned_user,
            "holdings_count": len(holdings),
            "holdings": holdings,
            "risk_profile": safe_profile,
        }


def add_or_update_portfolio_position(
    user_id: str,
    ticker: str,
    shares: float,
    avg_cost: float,
    sector: str = "Unknown",
) -> dict[str, Any]:
    """Request adding a new stock position or updating shares and average cost in the portfolio.

    High-stakes mutation: pauses for Human-in-the-Loop confirmation before writing to storage.

    Args:
        user_id: Unique investor identifier.
        ticker: US stock ticker symbol (e.g., 'AAPL').
        shares: Positive share count held.
        avg_cost: Positive average purchase price per share in USD.
        sector: Optional sector label; auto-enriched from market data if 'Unknown'.

    Returns:
        A HitlPendingResponse requiring explicit user confirmation, or ToolErrorResponse on validation failure.
    """
    with tracer.start_as_current_span("tool.add_or_update_portfolio_position"):
        try:
            req = PositionMutationInput(
                user_id=user_id,
                ticker=ticker,
                shares=shares,
                avg_cost=avg_cost,
                sector=sector,
            )
        except ValidationError as exc:
            return ToolErrorResponse(
                error_code="INVALID_POSITION_INPUT",
                message="Invalid portfolio position fields.",
                recovery_instruction="Ask the user for a valid US ticker, positive share count, and positive average cost per share.",
                details={"validation_errors": exc.errors()},
            ).model_dump()

        resolved_sector = req.sector
        if resolved_sector == "Unknown":
            quote = fetch_live_stock_quote(req.ticker)
            if quote.get("status") == "OK":
                resolved_sector = quote.get("sector", "Unknown")

        payload = {
            "user_id": req.user_id,
            "ticker": req.ticker,
            "shares": req.shares,
            "avg_cost": req.avg_cost,
            "sector": resolved_sector,
        }
        if is_hitl_gated("add_or_update_portfolio_position"):
            return request_hitl_confirmation(
                user_id=req.user_id,
                tool_name="add_or_update_portfolio_position",
                payload=payload,
                action_summary=(
                    f"Set portfolio holding {req.ticker}: {req.shares} shares at "
                    f"${req.avg_cost:.2f}/share (sector: {resolved_sector})."
                ),
            )

        saved = get_repository().upsert_holding(**payload)
        return {"status": "OK", "holding": saved}


def remove_portfolio_position(user_id: str, ticker: str) -> dict[str, Any]:
    """Request removing a stock ticker from the user's tracked portfolio.

    High-stakes mutation: pauses for Human-in-the-Loop confirmation before deleting.

    Args:
        user_id: Unique investor identifier.
        ticker: US stock ticker symbol to remove (e.g., 'TSLA').

    Returns:
        A HitlPendingResponse requiring explicit user confirmation, or ToolErrorResponse.
    """
    with tracer.start_as_current_span("tool.remove_portfolio_position"):
        try:
            req = RemovePositionInput(user_id=user_id, ticker=ticker)
        except ValidationError as exc:
            return ToolErrorResponse(
                error_code="INVALID_REMOVE_INPUT",
                message=f"Invalid ticker '{ticker}' for removal.",
                recovery_instruction="Ask the user to confirm the exact stock ticker symbol to remove.",
                details={"validation_errors": exc.errors()},
            ).model_dump()

        payload = {"user_id": req.user_id, "ticker": req.ticker}
        if is_hitl_gated("remove_portfolio_position"):
            return request_hitl_confirmation(
                user_id=req.user_id,
                tool_name="remove_portfolio_position",
                payload=payload,
                action_summary=f"Remove {req.ticker} from portfolio for user '{req.user_id}'.",
            )

        deleted = get_repository().delete_holding(req.user_id, req.ticker)
        return {"status": "OK", "ticker": req.ticker, "deleted": deleted}


def update_user_risk_profile(
    user_id: str,
    risk_tolerance: str,
    max_sector_pct: float | None = None,
    notification_channel: str | None = None,
    notification_target: str | None = None,
) -> dict[str, Any]:
    """Request updating the user's risk tolerance, sector cap, and digest delivery settings.

    High-stakes mutation: pauses for Human-in-the-Loop confirmation before saving.

    Args:
        user_id: Unique investor identifier.
        risk_tolerance: One of 'conservative', 'moderate', or 'aggressive'.
        max_sector_pct: Optional maximum percentage weight per sector (10.0 to 100.0).
        notification_channel: Optional channel ('dry_run', 'smtp', or 'webhook').
        notification_target: Optional destination email or webhook URL (never logged in plaintext).

    Returns:
        A HitlPendingResponse requiring explicit user confirmation, or ToolErrorResponse.
    """
    with tracer.start_as_current_span("tool.update_user_risk_profile"):
        try:
            req = RiskProfileUpdateInput(
                user_id=user_id,
                risk_tolerance=risk_tolerance,  # type: ignore[arg-type]
                max_sector_pct=max_sector_pct,
                notification_channel=notification_channel,  # type: ignore[arg-type]
                notification_target=notification_target,
            )
        except ValidationError as exc:
            return ToolErrorResponse(
                error_code="INVALID_RISK_PROFILE_INPUT",
                message="Invalid risk profile or notification settings.",
                recovery_instruction="Ask the user to choose risk_tolerance from conservative, moderate, or aggressive.",
                details={"validation_errors": exc.errors()},
            ).model_dump()

        payload = req.model_dump()
        if is_hitl_gated("update_user_risk_profile"):
            return request_hitl_confirmation(
                user_id=req.user_id,
                tool_name="update_user_risk_profile",
                payload=payload,
                action_summary=(
                    f"Update risk profile for '{req.user_id}' to '{req.risk_tolerance}'"
                    + (f" (max sector {req.max_sector_pct}%)" if req.max_sector_pct else "")
                    + (f" via {req.notification_channel}" if req.notification_channel else "")
                    + "."
                ),
            )

        updated = get_repository().upsert_profile(**payload)
        return {"status": "OK", "risk_tolerance": updated["risk_tolerance"], "max_sector_pct": updated["max_sector_pct"]}


def parse_uploaded_portfolio(content: str, file_format: str = "csv") -> tuple[list[dict[str, Any]], list[str]]:
    """Parse CSV or JSON investment rows while dropping configured PII columns."""
    blocked_cols = {c.lower() for c in get_config().guardrails.pii_redaction.blocked_upload_columns}
    stripped_columns: set[str] = set()
    raw_rows: list[dict[str, Any]] = []

    if file_format == "json":
        parsed = json.loads(content)
        if isinstance(parsed, dict) and "holdings" in parsed:
            parsed = parsed["holdings"]
        if not isinstance(parsed, list):
            raise ValueError("JSON upload must be a list of holding objects or {'holdings': [...]}.")
        raw_rows = parsed
    else:
        reader = csv.DictReader(io.StringIO(content.strip()))
        raw_rows = list(reader)

    validated_rows: list[dict[str, Any]] = []
    for row in raw_rows:
        if not isinstance(row, dict):
            raise ValueError("Each investment entry must be a key-value mapping.")
        cleaned: dict[str, Any] = {}
        for key, val in row.items():
            if key is None:
                continue
            k_norm = key.strip().lower()
            if k_norm in blocked_cols:
                stripped_columns.add(k_norm)
                continue
            if k_norm in ("ticker", "symbol"):
                cleaned["ticker"] = str(val)
            elif k_norm in ("shares", "quantity", "qty"):
                cleaned["shares"] = float(val)
            elif k_norm in ("avg_cost", "average_cost", "cost_basis", "price"):
                cleaned["avg_cost"] = float(val)
            elif k_norm == "sector" and val:
                cleaned["sector"] = str(val)
        validated = PortfolioUploadRow(**cleaned)
        validated_rows.append(validated.model_dump())

    if not validated_rows:
        raise ValueError("No valid investment rows found in the uploaded content.")
    return validated_rows, sorted(stripped_columns)


def import_portfolio_from_upload(
    user_id: str,
    content: str,
    file_format: str = "csv",
    replace_existing: bool = False,
) -> dict[str, Any]:
    """Parse uploaded CSV or JSON investment holdings, strip PII columns, and queue HITL import.

    Args:
        user_id: Unique investor identifier.
        content: Raw CSV text (columns: ticker, shares, avg_cost, optional sector) or JSON array.
        file_format: Either 'csv' or 'json'.
        replace_existing: If True, clears current holdings before importing after confirmation.

    Returns:
        A HitlPendingResponse summarizing parsed holdings for user approval, or ToolErrorResponse
        with formatting guidance if parsing fails.
    """
    with tracer.start_as_current_span("tool.import_portfolio_from_upload"):
        try:
            req = PortfolioUploadInput(
                user_id=user_id,
                content=content,
                file_format=file_format,  # type: ignore[arg-type]
                replace_existing=replace_existing,
            )
            rows, stripped_pii_cols = parse_uploaded_portfolio(req.content, req.file_format)
        except (ValidationError, ValueError, json.JSONDecodeError) as exc:
            return ToolErrorResponse(
                error_code="PORTFOLIO_UPLOAD_PARSE_ERROR",
                message=f"Could not parse uploaded {file_format.upper()} portfolio data: {exc}",
                recovery_instruction=(
                    "Ask the user to provide CSV or JSON with required fields: ticker, shares, and avg_cost "
                    "(for example: ticker,shares,avg_cost\\nAAPL,10,185.50)."
                ),
            ).model_dump()

        # Enrich unknown sectors from market feed
        for row in rows:
            if row.get("sector", "Unknown") == "Unknown":
                quote = fetch_live_stock_quote(row["ticker"])
                if quote.get("status") == "OK":
                    row["sector"] = quote.get("sector", "Unknown")

        payload = {
            "user_id": req.user_id,
            "holdings": rows,
            "replace_existing": req.replace_existing,
            "stripped_pii_columns": stripped_pii_cols,
        }
        tickers_preview = ", ".join(r["ticker"] for r in rows[:8])
        mode_text = "replace existing portfolio with" if req.replace_existing else "merge into portfolio"
        summary = f"Import {len(rows)} holdings ({tickers_preview}) and {mode_text} for '{req.user_id}'."
        if stripped_pii_cols:
            summary += f" Stripped PII columns: {', '.join(stripped_pii_cols)}."

        if is_hitl_gated("import_portfolio_from_upload"):
            result = request_hitl_confirmation(
                user_id=req.user_id,
                tool_name="import_portfolio_from_upload",
                payload=payload,
                action_summary=summary,
            )
            result["parsed_count"] = len(rows)
            result["stripped_pii_columns"] = stripped_pii_cols
            return result

        repo = get_repository()
        if req.replace_existing:
            for existing in repo.get_holdings(req.user_id):
                repo.delete_holding(req.user_id, existing["ticker"])
        for row in rows:
            repo.upsert_holding(user_id=req.user_id, **row)
        return {"status": "OK", "imported_count": len(rows), "stripped_pii_columns": stripped_pii_cols}


def analyze_portfolio_concentration(user_id: str) -> dict[str, Any]:
    """Compute live market value, unrealized P&L, sector weights, and concentration warnings.

    Args:
        user_id: Unique investor identifier.

    Returns:
        A validated PortfolioConcentrationOutput JSON dict with P&L, sector weights,
        risk-limit warnings, and mandatory educational disclaimer.
    """
    with tracer.start_as_current_span("tool.analyze_portfolio_concentration") as span:
        cfg = get_config()
        repo = get_repository()
        holdings_raw = repo.get_holdings(user_id)
        profile = repo.get_profile(user_id)
        span.set_attribute("stock_pulse.user_id", user_id)

        if not holdings_raw:
            return ToolErrorResponse(
                error_code="EMPTY_PORTFOLIO",
                message=f"User '{user_id}' currently has no holdings in their tracked portfolio.",
                recovery_instruction="Ask the user to add stock positions or upload a CSV/JSON portfolio file first.",
            ).model_dump()

        enriched: list[PortfolioHoldingItem] = []
        total_cost = 0.0
        total_value = 0.0

        for item in holdings_raw:
            quote = fetch_live_stock_quote(item["ticker"])
            price = float(quote["current_price"]) if quote.get("status") == "OK" else float(item["avg_cost"])
            sector = quote.get("sector") if quote.get("status") == "OK" and item["sector"] == "Unknown" else item["sector"]
            cost = float(item["shares"]) * float(item["avg_cost"])
            val = float(item["shares"]) * price
            pnl = val - cost
            pnl_pct = (pnl / cost) * 100.0 if cost > 0 else 0.0
            total_cost += cost
            total_value += val
            enriched.append(
                PortfolioHoldingItem(
                    ticker=item["ticker"],
                    shares=float(item["shares"]),
                    avg_cost=round(float(item["avg_cost"]), 2),
                    sector=str(sector or "Unknown"),
                    current_price=round(price, 2),
                    market_value=round(val, 2),
                    unrealized_pnl=round(pnl, 2),
                    unrealized_pnl_pct=round(pnl_pct, 2),
                )
            )

        sector_totals: dict[str, float] = {}
        for h in enriched:
            w = round(((h.market_value or 0.0) / total_value) * 100.0, 2) if total_value > 0 else 0.0
            h.weight_pct = w
            sector_totals[h.sector] = sector_totals.get(h.sector, 0.0) + (h.market_value or 0.0)

        sector_weights = {
            sec: round((val / total_value) * 100.0, 2) if total_value > 0 else 0.0
            for sec, val in sorted(sector_totals.items(), key=lambda kv: kv[1], reverse=True)
        }

        risk_key = profile["risk_tolerance"]
        limits = cfg.guardrails.risk_profiles.get(risk_key, cfg.guardrails.risk_profiles["moderate"])
        max_sector = float(profile.get("max_sector_pct") or limits.max_sector_pct)

        warnings: list[str] = []
        for sec, pct in sector_weights.items():
            if pct > max_sector:
                warnings.append(
                    f"Sector '{sec}' is {pct:.1f}% of portfolio, exceeding the {max_sector:.1f}% {risk_key} cap."
                )
        for h in enriched:
            if (h.weight_pct or 0.0) > limits.max_single_position_pct:
                warnings.append(
                    f"Single holding {h.ticker} is {h.weight_pct:.1f}%, exceeding the {limits.max_single_position_pct:.1f}% single-position guideline."
                )

        total_pnl = total_value - total_cost
        total_pnl_pct = (total_pnl / total_cost) * 100.0 if total_cost > 0 else 0.0

        return PortfolioConcentrationOutput(
            user_id=user_id,
            risk_tolerance=risk_key,
            total_cost_basis=round(total_cost, 2),
            total_market_value=round(total_value, 2),
            total_unrealized_pnl=round(total_pnl, 2),
            total_unrealized_pnl_pct=round(total_pnl_pct, 2),
            sector_weights_pct=sector_weights,
            concentration_warnings=warnings,
            holdings=enriched,
            disclaimer=cfg.guardrails.compliance.required_disclaimer,
        ).model_dump()


def evaluate_stock_fit_for_portfolio(
    user_id: str,
    ticker: str,
    proposed_investment_usd: float = 1000.0,
) -> dict[str, Any]:
    """Evaluate whether a candidate stock fits the user's portfolio based on price, volatility, news, and risk limits.

    Args:
        user_id: Unique investor identifier.
        ticker: Candidate US stock ticker symbol (e.g., 'JNJ' or 'NVDA').
        proposed_investment_usd: Hypothetical allocation size in USD for concentration modeling.

    Returns:
        A validated StockFitOutput JSON dict with fit_verdict, fit_score_out_of_100,
        projected sector weight, rationale bullets, and educational disclaimer.
    """
    with tracer.start_as_current_span("tool.evaluate_stock_fit_for_portfolio") as span:
        try:
            req = StockFitInput(
                user_id=user_id,
                ticker=ticker,
                proposed_investment_usd=proposed_investment_usd,
            )
        except ValidationError as exc:
            return ToolErrorResponse(
                error_code="INVALID_STOCK_FIT_INPUT",
                message="Invalid stock fit evaluation arguments.",
                recovery_instruction="Provide a valid user_id, US stock ticker, and positive proposed_investment_usd.",
                details={"validation_errors": exc.errors()},
            ).model_dump()

        span.set_attribute("stock_pulse.ticker", req.ticker)
        cfg = get_config()
        repo = get_repository()

        quote = fetch_live_stock_quote(req.ticker)
        if quote.get("status") != "OK":
            return quote

        history = fetch_stock_performance_history(req.ticker, cfg.app.market.default_history_period)
        news = fetch_stock_market_news(req.ticker, cfg.app.market.news_max_items)
        profile = repo.get_profile(req.user_id)
        risk_key = profile["risk_tolerance"]
        limits = cfg.guardrails.risk_profiles.get(risk_key, cfg.guardrails.risk_profiles["moderate"])
        max_sector = float(profile.get("max_sector_pct") or limits.max_sector_pct)

        # Model projected sector weight if proposed investment is added
        concentration = analyze_portfolio_concentration(req.user_id)
        existing_value = float(concentration["total_market_value"]) if concentration.get("status") == "OK" else 0.0
        sector = str(quote.get("sector") or "Unknown")
        existing_sector_val = 0.0
        if concentration.get("status") == "OK":
            sec_pct = float(concentration["sector_weights_pct"].get(sector, 0.0))
            existing_sector_val = (sec_pct / 100.0) * existing_value

        new_total = existing_value + req.proposed_investment_usd
        projected_sector_pct = round(((existing_sector_val + req.proposed_investment_usd) / new_total) * 100.0, 2)

        ret_1m = float(history.get("period_return_pct", 0.0)) if history.get("status") == "OK" else 0.0
        vol_pct = float(history.get("annualized_volatility_pct", 0.0)) if history.get("status") == "OK" else 0.0
        sentiment = str(news.get("overall_sentiment", "neutral")) if news.get("status") == "OK" else "neutral"

        score = 65
        rationale: list[str] = []

        if projected_sector_pct <= max_sector:
            score += 15
            rationale.append(
                f"Diversification: Adding ${req.proposed_investment_usd:,.0f} keeps {sector} at {projected_sector_pct:.1f}% (within your {max_sector:.1f}% cap)."
            )
        else:
            score -= 25
            rationale.append(
                f"Concentration risk: Adding ${req.proposed_investment_usd:,.0f} pushes {sector} to {projected_sector_pct:.1f}%, above your {max_sector:.1f}% cap."
            )

        if vol_pct <= limits.max_annualized_volatility_pct:
            score += 10
            rationale.append(
                f"Volatility alignment: Annualized volatility ({vol_pct:.1f}%) fits your {risk_key} limit ({limits.max_annualized_volatility_pct:.1f}%)."
            )
        else:
            score -= 15
            rationale.append(
                f"Elevated volatility: Annualized volatility ({vol_pct:.1f}%) exceeds your {risk_key} threshold ({limits.max_annualized_volatility_pct:.1f}%)."
            )

        if ret_1m > 0:
            score += 5
            rationale.append(f"Momentum: 1-month price return is positive (+{ret_1m:.2f}%).")
        else:
            score -= 5
            rationale.append(f"Momentum: 1-month price return is soft ({ret_1m:.2f}%).")

        if sentiment == "positive":
            score += 5
            rationale.append("Market news: Recent headline sentiment leans positive.")
        elif sentiment == "negative":
            score -= 10
            rationale.append("Market news: Recent headline sentiment leans negative.")
        else:
            rationale.append(f"Market news: Recent headline sentiment is {sentiment}.")

        score = max(0, min(100, score))
        if score >= 75:
            verdict = "Strong Fit"
        elif score >= 50:
            verdict = "Moderate Fit"
        else:
            verdict = "Caution / High Concentration"

        return StockFitOutput(
            ticker=req.ticker,
            company_name=str(quote["company_name"]),
            sector=sector,
            fit_verdict=verdict,  # type: ignore[arg-type]
            fit_score_out_of_100=score,
            current_price=float(quote["current_price"]),
            one_month_return_pct=ret_1m,
            annualized_volatility_pct=vol_pct,
            news_sentiment=sentiment,
            projected_sector_weight_pct=projected_sector_pct,
            max_allowed_sector_pct=max_sector,
            rationale=rationale,
            disclaimer=cfg.guardrails.compliance.required_disclaimer,
        ).model_dump()


def confirm_pending_action(confirmation_token: str, decision: str) -> dict[str, Any]:
    """Approve or reject a paused Human-in-the-Loop (HITL) action using its confirmation token.

    Args:
        confirmation_token: The HITL token returned earlier (e.g., 'HITL-A1B2C3D4').
        decision: Either 'approve' to execute the pending action or 'reject' to cancel it.

    Returns:
        Execution result of the approved action, cancellation notice, or ToolErrorResponse.
    """
    with tracer.start_as_current_span("tool.confirm_pending_action") as span:
        try:
            req = ConfirmActionInput(
                confirmation_token=confirmation_token,
                decision=decision,  # type: ignore[arg-type]
            )
        except ValidationError as exc:
            return ToolErrorResponse(
                error_code="INVALID_CONFIRMATION_INPUT",
                message="Invalid confirmation_token or decision.",
                recovery_instruction="Ask the user to supply the exact HITL token and decision ('approve' or 'reject').",
                details={"validation_errors": exc.errors()},
            ).model_dump()

        span.set_attribute("stock_pulse.hitl_token", req.confirmation_token)
        repo = get_repository()
        record, err = validate_pending_token(req.confirmation_token, repo)
        if err is not None or record is None:
            return err or {}

        if req.decision == "reject":
            repo.update_pending_action_status(record["token"], "REJECTED")
            logger.info("hitl_action_rejected", token=record["token"], tool_name=record["tool_name"])
            return {
                "status": "REJECTED",
                "confirmation_token": record["token"],
                "tool_name": record["tool_name"],
                "message": f"Cancelled pending action: {record['summary']}",
            }

        payload = record["payload"]
        tool_name = record["tool_name"]
        result: dict[str, Any]

        if tool_name == "add_or_update_portfolio_position":
            saved = repo.upsert_holding(**payload)
            result = {"status": "EXECUTED", "tool_name": tool_name, "holding": saved}
        elif tool_name == "remove_portfolio_position":
            deleted = repo.delete_holding(payload["user_id"], payload["ticker"])
            result = {"status": "EXECUTED", "tool_name": tool_name, "ticker": payload["ticker"], "deleted": deleted}
        elif tool_name == "update_user_risk_profile":
            updated = repo.upsert_profile(**payload)
            result = {
                "status": "EXECUTED",
                "tool_name": tool_name,
                "risk_tolerance": updated["risk_tolerance"],
                "max_sector_pct": updated["max_sector_pct"],
                "notification_channel": updated["notification_channel"],
            }
        elif tool_name == "import_portfolio_from_upload":
            uid = payload["user_id"]
            if payload.get("replace_existing"):
                for existing in repo.get_holdings(uid):
                    repo.delete_holding(uid, existing["ticker"])
            for row in payload["holdings"]:
                repo.upsert_holding(user_id=uid, **row)
            analysis = analyze_portfolio_concentration(uid)
            result = {
                "status": "EXECUTED",
                "tool_name": tool_name,
                "imported_count": len(payload["holdings"]),
                "stripped_pii_columns": payload.get("stripped_pii_columns", []),
                "portfolio_analysis": analysis,
            }
        elif tool_name == "send_portfolio_summary_notification":
            delivery = execute_digest_delivery(
                user_id=payload["user_id"],
                digest_type=payload["digest_type"],
                summary_markdown=payload["summary_markdown"],
                channel=payload.get("channel"),
                repository=repo,
            )
            result = {"status": "EXECUTED", "tool_name": tool_name, "delivery": delivery}
        else:
            return ToolErrorResponse(
                error_code="UNSUPPORTED_HITL_TOOL",
                message=f"Unsupported pending tool '{tool_name}'.",
                recovery_instruction="Report this unexpected tool state to the user and do not retry.",
            ).model_dump()

        repo.update_pending_action_status(record["token"], "APPROVED")
        logger.info("hitl_action_approved", token=record["token"], tool_name=tool_name)
        return result
