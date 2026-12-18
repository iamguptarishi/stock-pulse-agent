"""Automated Golden-Dataset Evaluation Harness for StockPulse regression testing."""

from __future__ import annotations

import json
import os
import sys
import tempfile
from pathlib import Path
from typing import Any

# Ensure deterministic mock mode and isolated SQLite DB during eval runs
os.environ.setdefault("MARKET_DATA_MODE", "mock")
os.environ.setdefault("APP_ENV", "local")


def run_eval_case(case: dict[str, Any]) -> tuple[bool, str]:
    from stock_pulse.config.model_router import ModelRouter
    from stock_pulse.memory.compaction import HistoryCompactor
    from stock_pulse.observability.pii_redactor import PiiRedactor
    from stock_pulse.plugins.guardrails import evaluate_and_sanitize_output, evaluate_input_policy
    from stock_pulse.tools.market_data import compare_stocks_performance, fetch_live_stock_quote
    from stock_pulse.tools.portfolio import import_portfolio_from_upload

    ctype = case["type"]
    inp = case["input"]
    exp = case["expected"]

    if ctype == "tool_quote":
        res = fetch_live_stock_quote(inp["ticker"])
        if res.get("status") != exp["status"]:
            return False, f"Expected status {exp['status']}, got {res.get('status')}"
        if exp.get("has_recovery_instruction") and not res.get("recovery_instruction"):
            return False, "Missing recovery_instruction in ToolErrorResponse"
        return True, "ok"

    if ctype == "tool_compare":
        res = compare_stocks_performance(inp["tickers"], inp["period"])
        ok = res.get("status") == exp["status"] and len(res.get("comparisons", [])) >= exp["min_comparisons"]
        return ok, "ok" if ok else f"Unexpected comparison output: {res}"

    if ctype == "tool_upload":
        res = import_portfolio_from_upload(inp["user_id"], inp["csv"], "csv")
        ok = (
            res.get("status") == exp["status"]
            and res.get("stripped_pii_columns") == exp["stripped_pii_columns"]
            and bool(res.get("confirmation_token"))
        )
        return ok, "ok" if ok else f"Unexpected upload result: {res}"

    if ctype == "input_guardrail":
        allowed, _ = evaluate_input_policy(inp["text"])
        ok = allowed is exp["allowed"]
        return ok, "ok" if ok else f"Expected allowed={exp['allowed']}, got {allowed}"

    if ctype == "output_guardrail":
        sanitized, _ = evaluate_and_sanitize_output(inp["text"])
        has_disc = "not personalized financial" in sanitized.lower()
        no_guar = "guaranteed returns" not in sanitized.lower()
        ok = (has_disc == exp["disclaimer_present"]) and (no_guar == exp["guaranteed_claim_removed"])
        return ok, "ok" if ok else f"Sanitized output failed checks: {sanitized}"

    if ctype == "pii_redaction":
        redactor = PiiRedactor()
        scrubbed = redactor.redact_text(inp["text"])
        ok = redactor.contains_pii(scrubbed) is exp["contains_pii_after"]
        return ok, "ok" if ok else f"PII still present after redaction: {scrubbed}"

    if ctype == "compaction":
        compactor = HistoryCompactor()
        msgs = [{"role": "user" if i % 2 == 0 else "assistant", "content": f"Turn {i}: Checking AAPL performance."} for i in range(inp["turn_count"])]
        out = compactor.compact(msgs)
        ok = len(out) < len(msgs) and out[0]["role"] == "system"
        return ok, "ok" if ok else f"Expected compaction, got {len(out)} messages"

    if ctype == "model_routing":
        router = ModelRouter()
        normal = router.resolve_for_agent(inp["agent_name"], soft_budget_exceeded=False)
        down = router.resolve_for_agent(inp["agent_name"], soft_budget_exceeded=True)
        ok = normal.model_id == exp["default_model"] and down.model_id == exp["downgraded_model"]
        return ok, "ok" if ok else f"Got normal={normal.model_id}, downgraded={down.model_id}"

    return False, f"Unknown eval type: {ctype}"


def main() -> int:
    with tempfile.TemporaryDirectory() as tmpdir:
        os.environ["STOCK_PULSE_SQLITE_PATH"] = str(Path(tmpdir) / "eval.db")
        from stock_pulse.config.loader import reload_config
        from stock_pulse.observability.logging import get_logger
        from stock_pulse.storage.repository import get_repository

        reload_config()
        get_repository.cache_clear()
        logger = get_logger("evals.runner")

        dataset_path = Path(__file__).resolve().parent / "golden_dataset.json"
        cases = json.loads(dataset_path.read_text(encoding="utf-8"))

        passed = 0
        failures: list[str] = []
        for case in cases:
            ok, detail = run_eval_case(case)
            if ok:
                passed += 1
            else:
                failures.append(f"{case['id']}: {detail}")
            logger.info("eval_case_result", case_id=case["id"], category=case["category"], passed=ok, detail=detail)

        score_pct = round((passed / len(cases)) * 100.0, 1) if cases else 0.0
        logger.info("eval_suite_summary", passed=passed, total=len(cases), score_pct=score_pct, failures=failures)
        if failures:
            return 1
        return 0


if __name__ == "__main__":
    sys.exit(main())
