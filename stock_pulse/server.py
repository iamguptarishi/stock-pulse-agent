"""FastAPI server exposing the StockPulse dashboard, portfolio upload, stock comparison, chat, and scheduler endpoints."""

from __future__ import annotations

import argparse
import asyncio
import os
import re
from pathlib import Path
from typing import Any

from fastapi import FastAPI, File, Form, Header, HTTPException, Query, UploadFile
from fastapi.responses import HTMLResponse
from opentelemetry.instrumentation.fastapi import FastAPIInstrumentor
from pydantic import BaseModel, Field

from stock_pulse.config.loader import get_config
from stock_pulse.config.secrets import get_secret_provider
from stock_pulse.memory.async_memory import get_async_memory_consolidator
from stock_pulse.memory.compaction import HistoryCompactor
from stock_pulse.observability.logging import configure_logging, get_logger
from stock_pulse.observability.tracing import configure_tracing, get_tracer
from stock_pulse.plugins.guardrails import evaluate_and_sanitize_output, evaluate_input_policy
from stock_pulse.storage.repository import get_repository
from stock_pulse.tools.market_data import (
    compare_stocks_performance,
    fetch_live_stock_quote,
    fetch_stock_market_news,
)
from stock_pulse.tools.notifications import send_portfolio_summary_notification
from stock_pulse.tools.portfolio import (
    analyze_portfolio_concentration,
    confirm_pending_action,
    evaluate_stock_fit_for_portfolio,
    get_user_portfolio_holdings,
    import_portfolio_from_upload,
)

configure_logging()
configure_tracing()

logger = get_logger("server")
tracer = get_tracer("server")

app = FastAPI(
    title="StockPulse ADK Agent API",
    version=get_config().app.app.version,
    description="Multi-agent US stock tracker, portfolio upload analyzer, comparison dashboard, and scheduled digest runner.",
)
FastAPIInstrumentor.instrument_app(app)

_DASHBOARD_PATH = Path(__file__).resolve().parent / "web" / "dashboard.html"
_SESSION_HISTORY: dict[str, list[dict[str, str]]] = {}
_ADK_RUNNER: Any = None


class ChatRequest(BaseModel):
    user_id: str | None = None
    session_id: str = Field(default="dashboard_session", min_length=1, max_length=128)
    message: str = Field(..., min_length=1, max_length=4000)
    active_tickers: list[str] = Field(default_factory=list)
    active_period: str = Field(default="1mo")


class HitlConfirmRequest(BaseModel):
    confirmation_token: str = Field(..., min_length=6, max_length=64)
    decision: str = Field(..., pattern="^(approve|reject)$")


class DigestJobRequest(BaseModel):
    user_id: str | None = None
    digest_type: str = Field(default="pre_market", pattern="^(pre_market|post_close)$")
    channel: str | None = None


def _get_or_init_runner():
    """Lazily initialize the ADK Runner with persistent SQLite DatabaseSessionService."""
    global _ADK_RUNNER
    if _ADK_RUNNER is not None:
        return _ADK_RUNNER

    cfg = get_config()
    api_key = get_secret_provider().get_secret("google_api_key")
    if api_key and not os.getenv("GOOGLE_API_KEY"):
        os.environ["GOOGLE_API_KEY"] = api_key

    if not os.getenv("GOOGLE_API_KEY") and cfg.env != "gcp":
        return None

    try:
        from google.adk.runners import Runner
        from google.adk.sessions import DatabaseSessionService, InMemorySessionService

        from stock_pulse.agents.coordinator import build_root_coordinator

        db_path = Path(cfg.app.storage.sqlite_db_path)
        db_path.parent.mkdir(parents=True, exist_ok=True)
        try:
            session_service = DatabaseSessionService(db_url=cfg.app.storage.adk_session_db_url)
        except Exception:
            session_service = InMemorySessionService()

        _ADK_RUNNER = Runner(
            agent=build_root_coordinator(),
            app_name=cfg.app.app.name,
            session_service=session_service,
        )
        return _ADK_RUNNER
    except Exception as exc:
        logger.warning("adk_runner_init_fallback", error=str(exc))
        return None


def _offline_tool_dispatch(req: ChatRequest, user_id: str) -> tuple[str, dict[str, Any] | None]:
    """Deterministic tool-backed fallback when running locally without a Gemini API key."""
    msg = req.message.strip()
    lower = msg.lower()

    token_match = re.search(r"\b(HITL-[A-F0-9]{8})\b", msg.upper())
    if token_match and any(w in lower for w in ("approve", "confirm", "reject", "cancel")):
        decision = "reject" if any(w in lower for w in ("reject", "cancel")) else "approve"
        res = confirm_pending_action(token_match.group(1), decision)
        return f"HITL action {res.get('status')}: {res}", res

    tickers_found = re.findall(r"\b[A-Z]{2,5}\b", msg)
    stop_words = {"USD", "CSV", "JSON", "HITL", "PII", "AI", "ETF", "VS", "MY", "IS", "IN", "FOR", "THE", "AND", "OR"}
    tickers = [t for t in dict.fromkeys(tickers_found) if t not in stop_words]

    if "compare" in lower:
        targets = tickers if len(tickers) >= 2 else req.active_tickers[:5]
        if len(targets) >= 2:
            res = compare_stocks_performance(targets, req.active_period)
            if res.get("status") == "OK":
                lines = [
                    f"**Comparison ({res['period']}):** Leader is **{res['leader_ticker']}**, laggard is **{res['laggard_ticker']}**."
                ]
                for item in res["comparisons"]:
                    lines.append(
                        f"- {item['ticker']}: ${item['latest_price']:.2f} | Return: {item['period_return_pct']:+.2f}% | Volatility: {item['annualized_volatility_pct']:.1f}%"
                    )
                return "\n".join(lines), res
            return res.get("message", "Comparison failed."), res

    if any(k in lower for k in ("fit", "recommend", "buy", "good fit")) and tickers:
        res = evaluate_stock_fit_for_portfolio(user_id, tickers[0])
        if res.get("status") == "OK":
            bullets = "\n".join(f"- {r}" for r in res["rationale"])
            reply = (
                f"**{res['ticker']} ({res['company_name']}) — {res['fit_verdict']} ({res['fit_score_out_of_100']}/100)**\n"
                f"Price: ${res['current_price']:.2f} | 1M Return: {res['one_month_return_pct']:+.2f}% | News: {res['news_sentiment']}\n"
                f"{bullets}\n\n_{res['disclaimer']}_"
            )
            return reply, res
        return res.get("message", "Could not evaluate stock fit."), res

    if any(k in lower for k in ("summary", "digest", "pre-market", "post-close")):
        dtype = "post_close" if "close" in lower else "pre_market"
        summary_md = build_deterministic_digest(user_id, dtype)
        hitl = send_portfolio_summary_notification(user_id=user_id, digest_type=dtype, summary_markdown=summary_md)
        return f"{summary_md}\n\n{hitl.get('next_step', '')}", hitl

    if any(k in lower for k in ("portfolio", "holdings", "risk", "concentration", "analyze")):
        res = analyze_portfolio_concentration(user_id)
        if res.get("status") == "OK":
            warn_text = "\n".join(f"- {w}" for w in res["concentration_warnings"]) or "- No concentration limits breached."
            reply = (
                f"**Portfolio Value:** ${res['total_market_value']:,.2f} "
                f"(Unrealized P&L: ${res['total_unrealized_pnl']:+,.2f} / {res['total_unrealized_pnl_pct']:+.2f}%)\n"
                f"**Risk Profile:** {res['risk_tolerance'].title()}\n"
                f"**Concentration Checks:**\n{warn_text}\n\n_{res['disclaimer']}_"
            )
            return reply, res
        return f"{res.get('message')} {res.get('recovery_instruction', '')}", res

    if any(k in lower for k in ("news", "headline")) and tickers:
        res = fetch_stock_market_news(tickers[0])
        if res.get("status") == "OK":
            lines = [f"**Recent News for {res['ticker']} (Sentiment: {res['overall_sentiment']}):**"]
            for art in res["articles"]:
                lines.append(f"- [{art['sentiment_hint']}] {art['title']} ({art['publisher']})")
            return "\n".join(lines), res

    if tickers:
        res = fetch_live_stock_quote(tickers[0])
        if res.get("status") == "OK":
            reply = (
                f"**{res['ticker']} ({res['company_name']})**: ${res['current_price']:.2f} {res['currency']} "
                f"({res['daily_change']:+.2f} / {res['daily_change_pct']:+.2f}% today, sector: {res['sector']}, source: {res['source']})."
            )
            return reply, res
        return f"{res.get('message')} {res.get('recovery_instruction', '')}", res

    return (
        "Ask me for a live stock price (e.g., 'Price of AAPL'), compare tickers ('Compare AAPL vs NVDA'), "
        "analyze your portfolio risk, evaluate stock fit ('Is JNJ a good fit?'), or generate a pre-market/post-close digest.",
        None,
    )


def build_deterministic_digest(user_id: str, digest_type: str) -> str:
    """Build a structured pre-market or post-close markdown summary from live tools."""
    cfg = get_config()
    analysis = analyze_portfolio_concentration(user_id)
    title = "Pre-Market" if digest_type == "pre_market" else "Post-Close"
    if analysis.get("status") != "OK":
        return (
            f"### StockPulse {title} Summary\n"
            f"No holdings are currently tracked for `{user_id}`. Add stocks or upload a CSV/JSON portfolio to begin daily digests.\n\n"
            f"_{cfg.guardrails.compliance.required_disclaimer}_"
        )

    lines = [
        f"### StockPulse {title} Portfolio Summary ({cfg.app.market.exchange})",
        f"- **Total Value:** ${analysis['total_market_value']:,.2f} (Cost Basis: ${analysis['total_cost_basis']:,.2f})",
        f"- **Unrealized P&L:** ${analysis['total_unrealized_pnl']:+,.2f} ({analysis['total_unrealized_pnl_pct']:+.2f}%)",
        "",
        "**Holdings & Headlines:**",
    ]
    for h in analysis["holdings"]:
        news = fetch_stock_market_news(h["ticker"], max_items=1)
        headline = (
            news["articles"][0]["title"]
            if news.get("status") == "OK" and news.get("articles")
            else "No recent headline available."
        )
        lines.append(
            f"- **{h['ticker']}**: ${h['current_price']:.2f} ({h['unrealized_pnl_pct']:+.2f}% P&L, {h['weight_pct']:.1f}% weight) | News: {headline}"
        )

    if analysis["concentration_warnings"]:
        lines.append("")
        lines.append("**Concentration Alerts:**")
        for w in analysis["concentration_warnings"]:
            lines.append(f"- {w}")

    lines.append("")
    lines.append(f"_{analysis['disclaimer']}_")
    return "\n".join(lines)


@app.get("/health")
def health_check() -> dict[str, Any]:
    cfg = get_config()
    return {
        "status": "ok",
        "service": cfg.app.app.name,
        "version": cfg.app.app.version,
        "env": cfg.env,
        "market_data_mode": cfg.app.market.data_mode,
    }


@app.get("/dashboard", response_class=HTMLResponse)
def serve_dashboard() -> HTMLResponse:
    if not _DASHBOARD_PATH.exists():
        raise HTTPException(status_code=404, detail="Dashboard HTML not found.")
    return HTMLResponse(content=_DASHBOARD_PATH.read_text(encoding="utf-8"))


@app.get("/api/quote/{ticker}")
def api_live_quote(ticker: str) -> dict[str, Any]:
    return fetch_live_stock_quote(ticker)


@app.get("/api/compare")
def api_compare_stocks(
    tickers: str = Query(..., description="Comma-separated list of 2-5 stock tickers"),
    period: str = Query(default="1mo"),
) -> dict[str, Any]:
    symbols = [t.strip() for t in tickers.split(",") if t.strip()]
    return compare_stocks_performance(symbols, period)


@app.get("/api/portfolio/{user_id}")
def api_portfolio_overview(user_id: str) -> dict[str, Any]:
    repo = get_repository()
    raw = get_user_portfolio_holdings(user_id)
    analysis = analyze_portfolio_concentration(user_id)
    digests = repo.list_recent_digests(user_id, limit=5)
    finops = repo.get_finops_summary(user_id)
    return {
        "user_id": user_id,
        "risk_profile": raw.get("risk_profile", {}),
        "analysis": analysis if analysis.get("status") == "OK" else None,
        "holdings_count": raw.get("holdings_count", 0),
        "recent_digests": digests,
        "finops": finops,
    }


@app.get("/api/finops")
def api_finops_summary(user_id: str | None = None) -> dict[str, Any]:
    return get_repository().get_finops_summary(user_id)


@app.post("/portfolio/upload")
async def api_upload_portfolio(
    user_id: str = Form(...),
    file_format: str = Form(default="csv"),
    replace_existing: bool = Form(default=False),
    file: UploadFile | None = File(default=None),
    raw_content: str | None = Form(default=None),
) -> dict[str, Any]:
    with tracer.start_as_current_span("api.portfolio_upload"):
        content = raw_content or ""
        resolved_format = file_format.lower().strip()
        if file is not None:
            raw_bytes = await file.read()
            content = raw_bytes.decode("utf-8", errors="replace")
            if file.filename and file.filename.lower().endswith(".json"):
                resolved_format = "json"
        if not content.strip():
            raise HTTPException(status_code=400, detail="Provide either an uploaded file or raw_content.")
        return import_portfolio_from_upload(
            user_id=user_id,
            content=content,
            file_format=resolved_format,
            replace_existing=replace_existing,
        )


@app.post("/api/hitl/confirm")
def api_confirm_hitl(req: HitlConfirmRequest) -> dict[str, Any]:
    return confirm_pending_action(req.confirmation_token, req.decision)


@app.post("/chat")
async def api_chat(req: ChatRequest) -> dict[str, Any]:
    """Context-aware chat against live market data, user portfolio, and active dashboard charts."""
    with tracer.start_as_current_span("api.chat") as span:
        cfg = get_config()
        user_id = req.user_id or cfg.app.app.default_user_id
        span.set_attribute("stock_pulse.user_id", user_id)
        span.set_attribute("stock_pulse.session_id", req.session_id)

        allowed, refusal = evaluate_input_policy(req.message)
        if not allowed and refusal:
            return {"status": "BLOCKED", "reply": refusal, "tool_payload": None}

        history = _SESSION_HISTORY.setdefault(req.session_id, [])
        history.append({"role": "user", "content": req.message})
        compacted_history = HistoryCompactor(cfg).compact(history)
        _SESSION_HISTORY[req.session_id] = compacted_history

        reply_text = ""
        tool_payload: dict[str, Any] | None = None
        runner = _get_or_init_runner()

        if runner is not None:
            try:
                from google.genai import types

                context_prefix = (
                    f"[Active User: {user_id} | Active Dashboard Comparison Tickers: "
                    f"{', '.join(req.active_tickers) or 'None'} | Period: {req.active_period}]\n"
                )
                session = await runner.session_service.get_session(
                    app_name=cfg.app.app.name, user_id=user_id, session_id=req.session_id
                )
                if session is None:
                    await runner.session_service.create_session(
                        app_name=cfg.app.app.name, user_id=user_id, session_id=req.session_id
                    )
                user_msg = types.Content(
                    role="user", parts=[types.Part(text=context_prefix + req.message)]
                )
                chunks: list[str] = []
                async for event in runner.run_async(
                    user_id=user_id, session_id=req.session_id, new_message=user_msg
                ):
                    if event.content and event.content.parts:
                        for part in event.content.parts:
                            if getattr(part, "text", None):
                                chunks.append(part.text)
                reply_text = "\n".join(chunks).strip()
            except Exception as exc:
                logger.warning("adk_runner_turn_failed_using_offline_dispatch", error=str(exc))

        if not reply_text:
            reply_text, tool_payload = _offline_tool_dispatch(req, user_id)

        reply_text, _eval_meta = evaluate_and_sanitize_output(reply_text)
        _SESSION_HISTORY[req.session_id].append({"role": "assistant", "content": reply_text})

        # Non-blocking async memory consolidation with PII scrubbing
        get_async_memory_consolidator().schedule_consolidation(
            user_id=user_id,
            session_id=req.session_id,
            user_message=req.message,
            agent_reply=reply_text,
        )

        return {
            "status": "OK",
            "user_id": user_id,
            "session_id": req.session_id,
            "reply": reply_text,
            "tool_payload": tool_payload,
            "finops": get_repository().get_finops_summary(user_id),
        }


@app.post("/jobs/daily-digest")
def api_run_scheduled_digest(
    req: DigestJobRequest,
    x_scheduler_token: str | None = Header(default=None),
) -> dict[str, Any]:
    """Cloud Scheduler webhook for pre-market (8:30 AM ET) and post-close (4:15 PM ET) summaries."""
    with tracer.start_as_current_span("api.scheduled_digest"):
        expected = get_secret_provider().get_secret("scheduler_auth_token")
        if expected and x_scheduler_token != expected:
            raise HTTPException(status_code=401, detail="Invalid X-Scheduler-Token.")

        user_id = req.user_id or get_config().app.app.default_user_id
        summary_md = build_deterministic_digest(user_id, req.digest_type)
        return send_portfolio_summary_notification(
            user_id=user_id,
            digest_type=req.digest_type,
            summary_markdown=summary_md,
            channel=req.channel,
            scheduler_token=x_scheduler_token,
        )


def _cli_main() -> None:
    parser = argparse.ArgumentParser(description="StockPulse server and scheduled digest runner.")
    parser.add_argument(
        "--run-digest",
        choices=["pre_market", "post_close"],
        help="Run a one-shot local dry-run digest and exit.",
    )
    parser.add_argument("--user-id", default=get_config().app.app.default_user_id)
    args = parser.parse_args()

    if args.run_digest:
        token = get_secret_provider().get_secret("scheduler_auth_token")
        summary = build_deterministic_digest(args.user_id, args.run_digest)
        res = send_portfolio_summary_notification(
            user_id=args.user_id,
            digest_type=args.run_digest,
            summary_markdown=summary,
            channel="dry_run",
            scheduler_token=token,
        )
        logger.info("cli_digest_completed", result=res)
        return

    import uvicorn

    srv = get_config().app.app.server
    uvicorn.run(app, host=srv.host, port=srv.port)


if __name__ == "__main__":
    _cli_main()
