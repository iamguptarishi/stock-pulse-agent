"""Context bloat management via ADK EventsCompactionConfig and sliding-window summarization."""

from __future__ import annotations

from typing import Any

from stock_pulse.config.loader import AppConfigBundle, get_config
from stock_pulse.observability.logging import get_logger

logger = get_logger("memory.compaction")


def build_adk_compaction_config(config: AppConfigBundle | None = None) -> Any | None:
    """Create a native ADK ``EventsCompactionConfig`` from ``config/app.yaml`` when enabled."""
    cfg = config or get_config()
    comp_cfg = cfg.app.memory.compaction
    if not comp_cfg.enabled:
        return None
    try:
        from google.adk.apps.app import EventsCompactionConfig  # type: ignore[import-untyped]

        return EventsCompactionConfig(
            compaction_interval=comp_cfg.compaction_interval,
            overlap_size=comp_cfg.overlap_size,
        )
    except Exception as exc:
        logger.info("adk_events_compaction_unavailable_using_local_compactor", reason=str(exc))
        return None


class HistoryCompactor:
    """Sliding-window + extractive summary compactor to prevent context window bloat."""

    def __init__(self, config: AppConfigBundle | None = None) -> None:
        self._config = config or get_config()

    @staticmethod
    def estimate_tokens(messages: list[dict[str, str]]) -> int:
        """Estimate token count (~4 chars/token) for a list of chat messages."""
        total_chars = sum(len(m.get("content", "")) + len(m.get("role", "")) for m in messages)
        return max(1, total_chars // 4) if total_chars > 0 else 0

    def compact(self, messages: list[dict[str, str]]) -> list[dict[str, str]]:
        """Compact older turns into a concise system summary while preserving recent turns."""
        comp_cfg = self._config.app.memory.compaction
        if not comp_cfg.enabled:
            return messages

        max_msgs = comp_cfg.max_history_messages
        max_tokens = comp_cfg.max_estimated_tokens
        if len(messages) <= max_msgs and self.estimate_tokens(messages) <= max_tokens:
            return messages

        keep_recent = max(2, min(max_msgs - 1, comp_cfg.overlap_size * 2))
        older = messages[:-keep_recent]
        recent = messages[-keep_recent:]

        bullets: list[str] = []
        for msg in older:
            role = msg.get("role", "user")
            text = " ".join(msg.get("content", "").split())
            if not text:
                continue
            bullets.append(f"- {role}: {text[:160]}")

        summary_body = "\n".join(bullets)
        if len(summary_body) > comp_cfg.summary_max_chars:
            summary_body = summary_body[: comp_cfg.summary_max_chars - 3] + "..."

        compacted = [
            {
                "role": "system",
                "content": f"Compacted earlier conversation context ({len(older)} turns):\n{summary_body}",
            },
            *recent,
        ]
        logger.info(
            "history_compacted",
            original_turns=len(messages),
            compacted_turns=len(compacted),
            estimated_tokens_before=self.estimate_tokens(messages),
            estimated_tokens_after=self.estimate_tokens(compacted),
        )
        return compacted
