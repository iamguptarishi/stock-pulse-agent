"""Unit tests for market data tools, CSV/JSON upload parsing, HITL workflow, and fit evaluation."""

from __future__ import annotations

from stock_pulse.tools.market_data import (
    compare_stocks_performance,
    fetch_live_stock_quote,
    fetch_stock_market_news,
    fetch_stock_performance_history,
)
from stock_pulse.tools.notifications import send_portfolio_summary_notification
from stock_pulse.tools.portfolio import (
    add_or_update_portfolio_position,
    analyze_portfolio_concentration,
    confirm_pending_action,
    evaluate_stock_fit_for_portfolio,
    get_user_portfolio_holdings,
    import_portfolio_from_upload,
    remove_portfolio_position,
)


def test_fetch_live_quote_valid_and_invalid():
    ok = fetch_live_stock_quote("AAPL")
    assert ok["status"] == "OK"
    assert ok["ticker"] == "AAPL"
    assert ok["current_price"] > 0

    err = fetch_live_stock_quote("BAD$TICKER123")
    assert err["status"] == "ERROR"
    assert err["error_code"] == "INVALID_TICKER_FORMAT"
    assert "recovery_instruction" in err and err["recovery_instruction"]


def test_history_compare_and_news():
    hist = fetch_stock_performance_history("MSFT", "1mo")
    assert hist["status"] == "OK"
    assert len(hist["points"]) >= 10

    cmp_res = compare_stocks_performance(["AAPL", "MSFT", "NVDA"], "1mo")
    assert cmp_res["status"] == "OK"
    assert len(cmp_res["comparisons"]) == 3
    assert cmp_res["leader_ticker"] in {"AAPL", "MSFT", "NVDA"}

    news = fetch_stock_market_news("NVDA", max_items=3)
    assert news["status"] == "OK"
    assert len(news["articles"]) == 3


def test_hitl_portfolio_mutation_and_removal():
    pending = add_or_update_portfolio_position("u1", "AAPL", 10, 190.0, "Technology")
    assert pending["status"] == "PENDING_CONFIRMATION"
    token = pending["confirmation_token"]

    # Nothing written before approval
    assert get_user_portfolio_holdings("u1")["holdings_count"] == 0

    executed = confirm_pending_action(token, "approve")
    assert executed["status"] == "EXECUTED"
    assert get_user_portfolio_holdings("u1")["holdings_count"] == 1

    # Removal also requires HITL
    rem_pending = remove_portfolio_position("u1", "AAPL")
    assert rem_pending["status"] == "PENDING_CONFIRMATION"
    rem_reject = confirm_pending_action(rem_pending["confirmation_token"], "reject")
    assert rem_reject["status"] == "REJECTED"
    assert get_user_portfolio_holdings("u1")["holdings_count"] == 1


def test_csv_upload_strips_pii_and_runs_analysis():
    csv_data = (
        "ticker,shares,avg_cost,account_number,email\n"
        "AAPL,15,190.00,ACCT-12345678,user@example.com\n"
        "MSFT,10,390.00,ACCT-12345678,user@example.com\n"
        "JPM,10,210.00,ACCT-12345678,user@example.com\n"
    )
    pending = import_portfolio_from_upload("u2", csv_data, "csv")
    assert pending["status"] == "PENDING_CONFIRMATION"
    assert pending["stripped_pii_columns"] == ["account_number", "email"]

    executed = confirm_pending_action(pending["confirmation_token"], "approve")
    assert executed["status"] == "EXECUTED"
    assert executed["imported_count"] == 3
    assert executed["portfolio_analysis"]["total_market_value"] > 0

    concentration = analyze_portfolio_concentration("u2")
    assert concentration["status"] == "OK"
    assert "Technology" in concentration["sector_weights_pct"]
    assert "not personalized financial" in concentration["disclaimer"].lower()

    fit = evaluate_stock_fit_for_portfolio("u2", "JNJ", proposed_investment_usd=1500.0)
    assert fit["status"] == "OK"
    assert fit["fit_verdict"] in {"Strong Fit", "Moderate Fit", "Caution / High Concentration"}


def test_digest_notification_hitl_vs_scheduler_token():
    interactive = send_portfolio_summary_notification("u3", "pre_market", "Portfolio summary body here.")
    assert interactive["status"] == "PENDING_CONFIRMATION"

    scheduled = send_portfolio_summary_notification(
        "u3",
        "pre_market",
        "Scheduled pre-market summary body.",
        scheduler_token="test-scheduler-secret",
    )
    assert scheduled["status"] == "OK"
    assert scheduled["delivery_status"] == "RECORDED_DRY_RUN"
