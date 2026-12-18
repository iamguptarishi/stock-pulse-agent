"""Human-in-the-Loop (HITL) confirmation hook for high-stakes portfolio and notification actions."""

from __future__ import annotations

import secrets
from datetime import datetime, timezone
from typing import Any

from stock_pulse.config.loader import get_config
from stock_pulse.observability.logging import get_logger
from stock_pulse.schemas.models import HitlPendingResponse, ToolErrorResponse
from stock_pulse.storage.repository import PortfolioRepository, get_repository

logger = get_logger("plugins.hitl")


def is_hitl_gated(tool_name: str) -> bool:
    """Return True if the tool is configured as HITL-gated in ``config/guardrails.yaml``."""
    return tool_name in set(get_config().guardrails.hitl.gated_tools)


def request_hitl_confirmation(
    *,
    user_id: str,
    tool_name: str,
    payload: dict[str, Any],
    action_summary: str,
    repository: PortfolioRepository | None = None,
) -> dict[str, Any]:
    """Pause execution, persist a pending action token, and return confirmation instructions."""
    repo = repository or get_repository()
    token = f"HITL-{secrets.token_hex(4).upper()}"
    record = repo.create_pending_action(
        token=token,
        user_id=user_id,
        tool_name=tool_name,
        payload=payload,
        summary=action_summary,
    )
    logger.info(
        "hitl_confirmation_requested",
        tool_name=tool_name,
        user_id=user_id,
        confirmation_token=token,
        action_summary=action_summary,
    )
    response = HitlPendingResponse(
        confirmation_token=token,
        tool_name=tool_name,
        action_summary=action_summary,
        expires_at=record["expires_at"],
        next_step=(
            f"Please confirm if you want to proceed by replying 'approve {token}' "
            f"or cancel with 'reject {token}'."
        ),
    )
    return response.model_dump()


def validate_pending_token(
    token: str,
    repository: PortfolioRepository | None = None,
) -> tuple[dict[str, Any] | None, dict[str, Any] | None]:
    """Validate that a HITL token exists, is still pending, and has not expired."""
    repo = repository or get_repository()
    record = repo.get_pending_action(token.strip().upper())
    if record is None:
        return None, ToolErrorResponse(
            error_code="HITL_TOKEN_NOT_FOUND",
            message=f"No pending confirmation found for token '{token}'.",
            recovery_instruction="Ask the user to verify the confirmation token or re-request the action.",
        ).model_dump()

    if record["status"] != "PENDING":
        return None, ToolErrorResponse(
            error_code="HITL_TOKEN_ALREADY_RESOLVED",
            message=f"Confirmation token '{token}' was already {record['status'].lower()}.",
            recovery_instruction="Inform the user this action is already resolved; request a new action if needed.",
        ).model_dump()

    expires_at = datetime.fromisoformat(record["expires_at"])
    if datetime.now(timezone.utc) > expires_at:
        repo.update_pending_action_status(record["token"], "EXPIRED")
        return None, ToolErrorResponse(
            error_code="HITL_TOKEN_EXPIRED",
            message=f"Confirmation token '{token}' has expired.",
            recovery_instruction="Re-initiate the requested portfolio or notification action to generate a fresh token.",
        ).model_dump()

    return record, None
