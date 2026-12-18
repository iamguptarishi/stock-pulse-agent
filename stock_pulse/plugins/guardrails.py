"""ADK guardrails, self-evaluation compliance plugin, FinOps cost metering, and intent/outcome callbacks."""

from __future__ import annotations

import re
import time
from typing import Any

from opentelemetry import trace

from stock_pulse.config.loader import get_config
from stock_pulse.config.model_router import get_model_router
from stock_pulse.observability.logging import get_logger
from stock_pulse.observability.pii_redactor import get_pii_redactor
from stock_pulse.storage.repository import get_repository

logger = get_logger("plugins.guardrails")


def _extract_text_from_content(content: Any) -> str:
    if content is None:
        return ""
    parts = getattr(content, "parts", None) or []
    texts: list[str] = []
    for part in parts:
        text = getattr(part, "text", None)
        if text:
            texts.append(str(text))
    return "\n".join(texts)


def evaluate_input_policy(text: str) -> tuple[bool, str | None]:
    """Check incoming user text against blocked prompt-injection and trade-execution rules."""
    cfg = get_config().guardrails.compliance
    for pattern in cfg.blocked_input_patterns:
        if re.search(pattern, text):
            return False, (
                "Request blocked by StockPulse safety policy: StockPulse is an educational research "
                "assistant and cannot reveal system secrets, override instructions, or execute live brokerage trades."
            )
    return True, None


def evaluate_and_sanitize_output(text: str) -> tuple[str, dict[str, Any]]:
    """Run self-evaluation policy checks on model output and enforce educational disclaimer."""
    cfg = get_config().guardrails.compliance
    flags: list[str] = []
    sanitized = text

    for pattern in cfg.blocked_output_patterns:
        if re.search(pattern, sanitized):
            flags.append("BLOCKED_CLAIM_REPLACED")
            sanitized = re.sub(
                pattern,
                "[educational analysis only; no investment outcome is guaranteed]",
                sanitized,
            )

    lower = sanitized.lower()
    is_advisory = any(kw.lower() in lower for kw in cfg.advisory_keywords)
    has_disclaimer = "educational" in lower and "not" in lower and "advice" in lower

    if is_advisory and not has_disclaimer:
        flags.append("DISCLAIMER_APPENDED")
        sanitized = f"{sanitized.rstrip()}\n\n_{cfg.required_disclaimer}_"

    return sanitized, {"passed": "BLOCKED_CLAIM_REPLACED" not in flags, "flags": flags}


def before_model_guardrail(callback_context: Any, llm_request: Any) -> Any | None:
    """ADK before_model_callback enforcing input guardrails and FinOps budget caps."""
    cfg = get_config()
    repo = get_repository()
    agent_name = getattr(callback_context, "agent_name", "unknown_agent")
    user_id = getattr(callback_context, "user_id", cfg.app.app.default_user_id)

    # 1. FinOps hard budget check
    finops = repo.get_finops_summary()
    if finops["daily"]["hard_cap_exceeded"] or finops["monthly"]["hard_cap_exceeded"]:
        logger.warning(
            "finops_hard_budget_exceeded",
            agent_name=agent_name,
            daily_cost_usd=finops["daily"]["cost_usd"],
            monthly_cost_usd=finops["monthly"]["cost_usd"],
        )
        try:
            from google.adk.models.llm_response import LlmResponse  # type: ignore[import-untyped]
            from google.genai import types  # type: ignore[import-untyped]

            return LlmResponse(
                content=types.Content(
                    role="model",
                    parts=[
                        types.Part(
                            text=(
                                "FinOps guardrail activated: Daily or monthly LLM budget limit has been reached. "
                                "Review config/guardrails.yaml or dashboard FinOps metrics before continuing."
                            )
                        )
                    ],
                )
            )
        except Exception:
            return None

    # 2. FinOps soft-cap model downgrade check
    if finops["daily"]["soft_cap_exceeded"] or finops["monthly"]["soft_cap_exceeded"]:
        downgraded = get_model_router().resolve_for_agent(agent_name, soft_budget_exceeded=True)
        if hasattr(llm_request, "model"):
            llm_request.model = downgraded.model_id
        logger.info(
            "finops_soft_cap_model_downgrade",
            agent_name=agent_name,
            downgraded_model=downgraded.model_id,
        )

    # 3. Inspect latest user message against input safety patterns
    contents = getattr(llm_request, "contents", None) or []
    if contents:
        latest_text = _extract_text_from_content(contents[-1])
        allowed, refusal = evaluate_input_policy(latest_text)
        if not allowed and refusal:
            logger.warning("input_guardrail_blocked", agent_name=agent_name, user_id=user_id)
            try:
                from google.adk.models.llm_response import LlmResponse  # type: ignore[import-untyped]
                from google.genai import types  # type: ignore[import-untyped]

                return LlmResponse(
                    content=types.Content(role="model", parts=[types.Part(text=refusal)])
                )
            except Exception:
                return None

    return None


def after_model_guardrail(callback_context: Any, llm_response: Any) -> Any | None:
    """ADK after_model_callback recording FinOps token cost and enforcing output compliance."""
    cfg = get_config()
    agent_name = getattr(callback_context, "agent_name", "unknown_agent")
    user_id = getattr(callback_context, "user_id", cfg.app.app.default_user_id)
    session_id = getattr(callback_context, "invocation_id", "session")

    # 1. FinOps cost metering from Gemini usage_metadata
    usage = getattr(llm_response, "usage_metadata", None)
    if usage is not None:
        in_tokens = int(getattr(usage, "prompt_token_count", 0) or 0)
        out_tokens = int(getattr(usage, "candidates_token_count", 0) or 0)
        cached_tokens = int(getattr(usage, "cached_content_token_count", 0) or 0)
        resolved = get_model_router().resolve_for_agent(agent_name)
        cost_usd = get_model_router().estimate_cost_usd(
            resolved.model_id, in_tokens, out_tokens, cached_tokens
        )
        get_repository().record_finops_usage(
            user_id=user_id,
            session_id=session_id,
            agent_name=agent_name,
            model_id=resolved.model_id,
            input_tokens=in_tokens,
            output_tokens=out_tokens,
            cached_tokens=cached_tokens,
            cost_usd=cost_usd,
        )
        span = trace.get_current_span()
        if span is not None:
            span.set_attribute("finops.model_id", resolved.model_id)
            span.set_attribute("finops.input_tokens", in_tokens)
            span.set_attribute("finops.output_tokens", out_tokens)
            span.set_attribute("finops.cost_usd", cost_usd)
        logger.info(
            "finops_model_cost",
            agent_name=agent_name,
            model_id=resolved.model_id,
            input_tokens=in_tokens,
            output_tokens=out_tokens,
            cached_tokens=cached_tokens,
            cost_usd=cost_usd,
        )

    # 2. Self-eval & compliance check on model text output
    content = getattr(llm_response, "content", None)
    raw_text = _extract_text_from_content(content)
    if raw_text:
        sanitized, eval_result = evaluate_and_sanitize_output(raw_text)
        if eval_result["flags"]:
            logger.info(
                "output_guardrail_applied",
                agent_name=agent_name,
                flags=eval_result["flags"],
            )
            parts = getattr(content, "parts", None) or []
            for part in parts:
                if getattr(part, "text", None):
                    part.text = sanitized
                    break

    return llm_response


def before_tool_intent_callback(
    tool: Any, args: dict[str, Any], tool_context: Any
) -> dict[str, Any] | None:
    """ADK before_tool_callback capturing explicit agent intent before tool execution."""
    tool_name = getattr(tool, "name", str(tool))
    agent_name = getattr(tool_context, "agent_name", "unknown_agent")
    state = getattr(tool_context, "state", None)
    if isinstance(state, dict):
        state[f"_tool_start_{tool_name}"] = time.perf_counter()

    scrubbed_args = get_pii_redactor().redact_payload(args)
    logger.info(
        "tool_intent",
        agent_name=agent_name,
        tool_name=tool_name,
        intended_args=scrubbed_args,
    )
    return None


def after_tool_outcome_callback(
    tool: Any,
    args: dict[str, Any],
    tool_context: Any,
    tool_response: dict[str, Any],
) -> dict[str, Any] | None:
    """ADK after_tool_callback capturing actual tool outcome and latency after execution."""
    tool_name = getattr(tool, "name", str(tool))
    agent_name = getattr(tool_context, "agent_name", "unknown_agent")
    latency_ms: float | None = None
    state = getattr(tool_context, "state", None)
    if isinstance(state, dict) and f"_tool_start_{tool_name}" in state:
        latency_ms = round((time.perf_counter() - float(state.pop(f"_tool_start_{tool_name}"))) * 1000.0, 2)

    outcome_status = (
        tool_response.get("status", "OK") if isinstance(tool_response, dict) else "OK"
    )
    logger.info(
        "tool_outcome",
        agent_name=agent_name,
        tool_name=tool_name,
        outcome_status=outcome_status,
        latency_ms=latency_ms,
    )
    return None
