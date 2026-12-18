"""Integration tests for FastAPI dashboard, portfolio upload, stock comparison, chat, and digest endpoints."""

from __future__ import annotations

from fastapi.testclient import TestClient

from stock_pulse.server import app

client = TestClient(app)


def test_health_and_dashboard_render():
    health = client.get("/health")
    assert health.status_code == 200
    assert health.json()["status"] == "ok"

    dash = client.get("/dashboard")
    assert dash.status_code == 200
    assert "StockPulse Portfolio" in dash.text


def test_compare_upload_confirm_and_chat_flow():
    # 1. Compare stocks
    cmp_resp = client.get("/api/compare?tickers=AAPL,MSFT,NVDA&period=1mo")
    assert cmp_resp.status_code == 200
    assert cmp_resp.json()["status"] == "OK"

    # 2. Upload CSV portfolio -> HITL pending
    csv_body = "ticker,shares,avg_cost\nAAPL,10,180.0\nJNJ,12,150.0"
    up_resp = client.post(
        "/portfolio/upload",
        data={"user_id": "dash_user", "file_format": "csv", "raw_content": csv_body},
    )
    assert up_resp.status_code == 200
    token = up_resp.json()["confirmation_token"]

    # 3. Approve HITL import
    conf_resp = client.post(
        "/api/hitl/confirm",
        json={"confirmation_token": token, "decision": "approve"},
    )
    assert conf_resp.status_code == 200
    assert conf_resp.json()["status"] == "EXECUTED"

    # 4. Verify portfolio overview endpoint
    port_resp = client.get("/api/portfolio/dash_user")
    assert port_resp.status_code == 200
    assert port_resp.json()["holdings_count"] == 2
    assert port_resp.json()["analysis"]["total_market_value"] > 0

    # 5. Chat against the portfolio data
    chat_resp = client.post(
        "/chat",
        json={
            "user_id": "dash_user",
            "session_id": "test_sess",
            "message": "Is NVDA a good fit for my portfolio?",
            "active_tickers": ["AAPL", "NVDA"],
            "active_period": "1mo",
        },
    )
    assert chat_resp.status_code == 200
    assert "NVDA" in chat_resp.json()["reply"]
    assert "not personalized financial" in chat_resp.json()["reply"].lower()


def test_scheduled_digest_endpoint_auth():
    unauth = client.post(
        "/jobs/daily-digest",
        json={"user_id": "dash_user", "digest_type": "pre_market"},
        headers={"X-Scheduler-Token": "wrong-token"},
    )
    assert unauth.status_code == 401

    ok = client.post(
        "/jobs/daily-digest",
        json={"user_id": "dash_user", "digest_type": "post_close"},
        headers={"X-Scheduler-Token": "test-scheduler-secret"},
    )
    assert ok.status_code == 200
    assert ok.json()["status"] == "OK"
