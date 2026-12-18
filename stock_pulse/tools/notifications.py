"""Notification delivery tool for pre-market and post-close portfolio summaries."""

from __future__ import annotations

import smtplib
from email.message import EmailMessage
from typing import Any

import httpx
from pydantic import ValidationError

from stock_pulse.config.loader import get_config
from stock_pulse.config.secrets import get_secret_provider
from stock_pulse.observability.logging import get_logger
from stock_pulse.observability.tracing import get_tracer
from stock_pulse.plugins.hitl import is_hitl_gated, request_hitl_confirmation
from stock_pulse.schemas.models import (
    DigestNotificationInput,
    DigestNotificationOutput,
    ToolErrorResponse,
)
from stock_pulse.storage.repository import PortfolioRepository, get_repository

logger = get_logger("tools.notifications")
tracer = get_tracer("tools.notifications")


def execute_digest_delivery(
    *,
    user_id: str,
    digest_type: str,
    summary_markdown: str,
    channel: str | None = None,
    repository: PortfolioRepository | None = None,
) -> dict[str, Any]:
    """Persist and deliver a portfolio digest via dry_run, SMTP email, or webhook."""
    cfg = get_config()
    repo = repository or get_repository()
    secrets = get_secret_provider()
    profile = repo.get_profile(user_id)

    resolved_channel = channel or profile.get("notification_channel") or cfg.app.notifications.default_channel
    target = profile.get("notification_target") or ""
    delivery_status = "RECORDED_DRY_RUN"

    if resolved_channel == "smtp":
        smtp_user = secrets.get_secret("smtp_username")
        smtp_pass = secrets.get_secret("smtp_password")
        if not smtp_user or not smtp_pass or not target:
            delivery_status = "FALLBACK_DRY_RUN_MISSING_SMTP_CONFIG"
            logger.warning("smtp_missing_credentials_falling_back_dry_run", user_id=user_id)
        else:
            msg = EmailMessage()
            msg["Subject"] = f"StockPulse {digest_type.replace('_', ' ').title()} Portfolio Summary"
            msg["From"] = cfg.app.notifications.smtp.from_address
            msg["To"] = target
            msg.set_content(summary_markdown)
            try:
                with smtplib.SMTP(
                    cfg.app.notifications.smtp.host,
                    cfg.app.notifications.smtp.port,
                    timeout=cfg.app.market.request_timeout_seconds,
                ) as server:
                    if cfg.app.notifications.smtp.use_tls:
                        server.starttls()
                    server.login(smtp_user, smtp_pass)
                    server.send_message(msg)
                delivery_status = "SENT_SMTP"
            except Exception as exc:
                logger.error("smtp_delivery_failed", user_id=user_id, error=str(exc))
                delivery_status = "SMTP_FAILED_SAVED_IN_DB"

    elif resolved_channel == "webhook":
        webhook_url = target or secrets.get_secret("digest_webhook_url") or ""
        if not webhook_url:
            delivery_status = "FALLBACK_DRY_RUN_MISSING_WEBHOOK_URL"
        else:
            try:
                resp = httpx.post(
                    webhook_url,
                    json={
                        "user_id": user_id,
                        "digest_type": digest_type,
                        "summary_markdown": summary_markdown,
                    },
                    timeout=cfg.app.market.request_timeout_seconds,
                )
                resp.raise_for_status()
                delivery_status = "SENT_WEBHOOK"
            except Exception as exc:
                logger.error("webhook_delivery_failed", user_id=user_id, error=str(exc))
                delivery_status = "WEBHOOK_FAILED_SAVED_IN_DB"

    saved = repo.save_digest(
        user_id=user_id,
        digest_type=digest_type,
        channel=resolved_channel,
        status=delivery_status,
        summary_markdown=summary_markdown,
    )
    logger.info(
        "portfolio_digest_dispatched",
        user_id=user_id,
        digest_type=digest_type,
        channel=resolved_channel,
        delivery_status=delivery_status,
        digest_id=saved["id"],
    )
    return DigestNotificationOutput(
        digest_id=int(saved["id"]),
        user_id=user_id,
        digest_type=digest_type,
        channel=resolved_channel,
        delivery_status=delivery_status,
        created_at=saved["created_at"],
    ).model_dump()


def send_portfolio_summary_notification(
    user_id: str,
    digest_type: str,
    summary_markdown: str,
    channel: str | None = None,
    scheduler_token: str | None = None,
) -> dict[str, Any]:
    """Send a pre-market or post-close portfolio summary via email, webhook, or dry-run.

    Interactive calls pause for Human-in-the-Loop confirmation. Automated Cloud Scheduler
    invocations bypass interactive HITL when a valid ``scheduler_token`` matching Secret
    Manager is supplied.

    Args:
        user_id: Unique investor identifier.
        digest_type: Either 'pre_market' or 'post_close'.
        summary_markdown: Complete formatted portfolio summary text.
        channel: Optional delivery channel override ('dry_run', 'smtp', or 'webhook').
        scheduler_token: Optional verified token provided by Cloud Scheduler cron jobs.

    Returns:
        A HitlPendingResponse for interactive confirmation, DigestNotificationOutput on
        verified scheduled execution, or ToolErrorResponse on invalid inputs.
    """
    with tracer.start_as_current_span("tool.send_portfolio_summary_notification") as span:
        try:
            req = DigestNotificationInput(
                user_id=user_id,
                digest_type=digest_type,  # type: ignore[arg-type]
                summary_markdown=summary_markdown,
                channel=channel,  # type: ignore[arg-type]
                scheduler_token=scheduler_token,
            )
        except ValidationError as exc:
            return ToolErrorResponse(
                error_code="INVALID_DIGEST_NOTIFICATION_INPUT",
                message="Invalid parameters for sending portfolio summary notification.",
                recovery_instruction="Provide a valid user_id, digest_type ('pre_market' or 'post_close'), and non-empty summary_markdown.",
                details={"validation_errors": exc.errors()},
            ).model_dump()

        span.set_attribute("stock_pulse.user_id", req.user_id)
        span.set_attribute("stock_pulse.digest_type", req.digest_type)

        expected_token = get_secret_provider().get_secret("scheduler_auth_token")
        is_verified_scheduler = bool(
            req.scheduler_token and expected_token and req.scheduler_token == expected_token
        )

        if is_hitl_gated("send_portfolio_summary_notification") and not is_verified_scheduler:
            return request_hitl_confirmation(
                user_id=req.user_id,
                tool_name="send_portfolio_summary_notification",
                payload={
                    "user_id": req.user_id,
                    "digest_type": req.digest_type,
                    "summary_markdown": req.summary_markdown,
                    "channel": req.channel,
                },
                action_summary=(
                    f"Send {req.digest_type.replace('_', ' ')} portfolio summary for user "
                    f"'{req.user_id}' via channel '{req.channel or 'profile default'}'."
                ),
            )

        return execute_digest_delivery(
            user_id=req.user_id,
            digest_type=req.digest_type,
            summary_markdown=req.summary_markdown,
            channel=req.channel,
        )
