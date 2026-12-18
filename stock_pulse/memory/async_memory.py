"""Background asynchronous memory consolidation with active PII scrubbing."""

from __future__ import annotations

import asyncio
from functools import lru_cache

from stock_pulse.config.loader import AppConfigBundle, get_config
from stock_pulse.observability.logging import get_logger
from stock_pulse.observability.pii_redactor import PiiRedactor, get_pii_redactor
from stock_pulse.observability.tracing import get_tracer
from stock_pulse.storage.repository import PortfolioRepository, get_repository

logger = get_logger("memory.async_consolidation")
tracer = get_tracer("memory.async_consolidation")


class AsyncMemoryConsolidator:
    """Consolidates turn summaries into persistent memory asynchronously to avoid UI blocking."""

    def __init__(
        self,
        config: AppConfigBundle | None = None,
        repository: PortfolioRepository | None = None,
        redactor: PiiRedactor | None = None,
    ) -> None:
        self._config = config or get_config()
        self._repo = repository or get_repository()
        self._redactor = redactor or get_pii_redactor()
        self._background_tasks: set[asyncio.Task[None]] = set()

    def schedule_consolidation(
        self,
        *,
        user_id: str,
        session_id: str,
        user_message: str,
        agent_reply: str,
    ) -> asyncio.Task[None] | None:
        """Fire-and-forget async task to scrub PII and persist a consolidated memory insight."""
        if not self._config.app.memory.async_consolidation.enabled:
            return None

        task = asyncio.create_task(
            self._consolidate(
                user_id=user_id,
                session_id=session_id,
                user_message=user_message,
                agent_reply=agent_reply,
            )
        )
        self._background_tasks.add(task)
        task.add_done_callback(self._background_tasks.discard)
        return task

    async def _consolidate(
        self,
        *,
        user_id: str,
        session_id: str,
        user_message: str,
        agent_reply: str,
    ) -> None:
        with tracer.start_as_current_span("memory.async_consolidate") as span:
            span.set_attribute("stock_pulse.user_id", user_id)
            span.set_attribute("stock_pulse.session_id", session_id)

            # Yield to the event loop so the HTTP/chat response returns immediately
            await asyncio.sleep(0)

            clean_user = self._redactor.redact_text(user_message).strip()
            clean_reply = self._redactor.redact_text(agent_reply).strip()

            insight = f"User asked: {clean_user[:220]} | Summary: {clean_reply[:280]}"
            await asyncio.to_thread(
                self._repo.save_memory_insight,
                user_id,
                session_id,
                insight,
            )
            logger.info(
                "async_memory_consolidated",
                user_id=user_id,
                session_id=session_id,
                insight_length=len(insight),
            )

    async def flush(self) -> None:
        """Await all pending background consolidation tasks (useful in tests and shutdown)."""
        if self._background_tasks:
            await asyncio.gather(*list(self._background_tasks), return_exceptions=True)


@lru_cache(maxsize=1)
def get_async_memory_consolidator() -> AsyncMemoryConsolidator:
    """Return a cached singleton AsyncMemoryConsolidator."""
    return AsyncMemoryConsolidator()
