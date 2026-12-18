"""Persistent state repository for portfolios, profiles, digests, memories, HITL tokens, and FinOps usage."""

from __future__ import annotations

import json
import sqlite3
from datetime import datetime, timedelta, timezone
from functools import lru_cache
from pathlib import Path
from typing import Any

from stock_pulse.config.loader import AppConfigBundle, get_config
from stock_pulse.observability.logging import get_logger

logger = get_logger("storage.repository")


def _utc_now() -> datetime:
    return datetime.now(timezone.utc)


def _utc_now_iso() -> str:
    return _utc_now().isoformat()


class PortfolioRepository:
    """Hybrid persistent store using SQLite locally and optional Firestore mirroring in GCP mode."""

    def __init__(self, config: AppConfigBundle | None = None, db_path: str | None = None) -> None:
        self._config = config or get_config()
        resolved_path = db_path or self._config.app.storage.sqlite_db_path
        self._db_path = Path(resolved_path)
        self._db_path.parent.mkdir(parents=True, exist_ok=True)
        self._firestore_client = None
        self._init_sqlite()

    def _connect(self) -> sqlite3.Connection:
        conn = sqlite3.connect(str(self._db_path))
        conn.row_factory = sqlite3.Row
        return conn

    def _get_firestore(self):
        if self._config.env != "gcp" or not self._config.gcp_project_id:
            return None
        if self._firestore_client is None:
            try:
                from google.cloud import firestore  # type: ignore[import-untyped]

                self._firestore_client = firestore.Client(project=self._config.gcp_project_id)
            except Exception as exc:
                logger.warning("firestore_init_fallback_sqlite", error=str(exc))
                return None
        return self._firestore_client

    def _init_sqlite(self) -> None:
        with self._connect() as conn:
            conn.executescript(
                """
                CREATE TABLE IF NOT EXISTS portfolio_holdings (
                    user_id TEXT NOT NULL,
                    ticker TEXT NOT NULL,
                    shares REAL NOT NULL,
                    avg_cost REAL NOT NULL,
                    sector TEXT NOT NULL DEFAULT 'Unknown',
                    updated_at TEXT NOT NULL,
                    PRIMARY KEY (user_id, ticker)
                );

                CREATE TABLE IF NOT EXISTS user_profiles (
                    user_id TEXT PRIMARY KEY,
                    risk_tolerance TEXT NOT NULL DEFAULT 'moderate',
                    max_sector_pct REAL NOT NULL DEFAULT 40.0,
                    notification_channel TEXT NOT NULL DEFAULT 'dry_run',
                    notification_target TEXT NOT NULL DEFAULT '',
                    updated_at TEXT NOT NULL
                );

                CREATE TABLE IF NOT EXISTS daily_digests (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    user_id TEXT NOT NULL,
                    digest_type TEXT NOT NULL,
                    channel TEXT NOT NULL,
                    status TEXT NOT NULL,
                    summary_markdown TEXT NOT NULL,
                    created_at TEXT NOT NULL
                );

                CREATE TABLE IF NOT EXISTS user_memories (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    user_id TEXT NOT NULL,
                    session_id TEXT NOT NULL,
                    insight TEXT NOT NULL,
                    created_at TEXT NOT NULL
                );

                CREATE TABLE IF NOT EXISTS pending_hitl_actions (
                    token TEXT PRIMARY KEY,
                    user_id TEXT NOT NULL,
                    tool_name TEXT NOT NULL,
                    payload_json TEXT NOT NULL,
                    summary TEXT NOT NULL,
                    status TEXT NOT NULL,
                    created_at TEXT NOT NULL,
                    expires_at TEXT NOT NULL
                );

                CREATE TABLE IF NOT EXISTS finops_usage (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    user_id TEXT NOT NULL,
                    session_id TEXT NOT NULL,
                    agent_name TEXT NOT NULL,
                    model_id TEXT NOT NULL,
                    input_tokens INTEGER NOT NULL,
                    output_tokens INTEGER NOT NULL,
                    cached_tokens INTEGER NOT NULL DEFAULT 0,
                    cost_usd REAL NOT NULL,
                    created_at TEXT NOT NULL
                );
                """
            )

    # ------------------------------------------------------------------
    # Portfolio & Risk Profile
    # ------------------------------------------------------------------
    def get_holdings(self, user_id: str) -> list[dict[str, Any]]:
        with self._connect() as conn:
            rows = conn.execute(
                "SELECT ticker, shares, avg_cost, sector, updated_at "
                "FROM portfolio_holdings WHERE user_id = ? ORDER BY ticker ASC",
                (user_id,),
            ).fetchall()
        return [dict(r) for r in rows]

    def upsert_holding(
        self,
        user_id: str,
        ticker: str,
        shares: float,
        avg_cost: float,
        sector: str = "Unknown",
    ) -> dict[str, Any]:
        now = _utc_now_iso()
        symbol = ticker.upper().strip()
        with self._connect() as conn:
            conn.execute(
                """
                INSERT INTO portfolio_holdings (user_id, ticker, shares, avg_cost, sector, updated_at)
                VALUES (?, ?, ?, ?, ?, ?)
                ON CONFLICT(user_id, ticker) DO UPDATE SET
                    shares = excluded.shares,
                    avg_cost = excluded.avg_cost,
                    sector = CASE WHEN excluded.sector != 'Unknown' THEN excluded.sector ELSE portfolio_holdings.sector END,
                    updated_at = excluded.updated_at
                """,
                (user_id, symbol, shares, avg_cost, sector, now),
            )
        record = {
            "user_id": user_id,
            "ticker": symbol,
            "shares": shares,
            "avg_cost": avg_cost,
            "sector": sector,
            "updated_at": now,
        }
        fs = self._get_firestore()
        if fs is not None:
            col = self._config.app.storage.firestore_collections.portfolios
            fs.collection(col).document(f"{user_id}_{symbol}").set(record)
        return record

    def delete_holding(self, user_id: str, ticker: str) -> bool:
        symbol = ticker.upper().strip()
        with self._connect() as conn:
            cur = conn.execute(
                "DELETE FROM portfolio_holdings WHERE user_id = ? AND ticker = ?",
                (user_id, symbol),
            )
            deleted = cur.rowcount > 0
        fs = self._get_firestore()
        if fs is not None and deleted:
            col = self._config.app.storage.firestore_collections.portfolios
            fs.collection(col).document(f"{user_id}_{symbol}").delete()
        return deleted

    def get_profile(self, user_id: str) -> dict[str, Any]:
        with self._connect() as conn:
            row = conn.execute(
                "SELECT user_id, risk_tolerance, max_sector_pct, notification_channel, "
                "notification_target, updated_at FROM user_profiles WHERE user_id = ?",
                (user_id,),
            ).fetchone()
        if row:
            return dict(row)
        default_limits = self._config.guardrails.risk_profiles["moderate"]
        return {
            "user_id": user_id,
            "risk_tolerance": "moderate",
            "max_sector_pct": default_limits.max_sector_pct,
            "notification_channel": self._config.app.notifications.default_channel,
            "notification_target": "",
            "updated_at": _utc_now_iso(),
        }

    def upsert_profile(
        self,
        user_id: str,
        risk_tolerance: str,
        max_sector_pct: float | None = None,
        notification_channel: str | None = None,
        notification_target: str | None = None,
    ) -> dict[str, Any]:
        existing = self.get_profile(user_id)
        risk_key = risk_tolerance.lower().strip()
        limits = self._config.guardrails.risk_profiles.get(
            risk_key, self._config.guardrails.risk_profiles["moderate"]
        )
        sector_cap = max_sector_pct if max_sector_pct is not None else limits.max_sector_pct
        channel = notification_channel or existing["notification_channel"]
        target = notification_target if notification_target is not None else existing["notification_target"]
        now = _utc_now_iso()
        with self._connect() as conn:
            conn.execute(
                """
                INSERT INTO user_profiles (
                    user_id, risk_tolerance, max_sector_pct,
                    notification_channel, notification_target, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?)
                ON CONFLICT(user_id) DO UPDATE SET
                    risk_tolerance = excluded.risk_tolerance,
                    max_sector_pct = excluded.max_sector_pct,
                    notification_channel = excluded.notification_channel,
                    notification_target = excluded.notification_target,
                    updated_at = excluded.updated_at
                """,
                (user_id, risk_key, sector_cap, channel, target, now),
            )
        return self.get_profile(user_id)

    # ------------------------------------------------------------------
    # Daily Digests
    # ------------------------------------------------------------------
    def save_digest(
        self,
        user_id: str,
        digest_type: str,
        channel: str,
        status: str,
        summary_markdown: str,
    ) -> dict[str, Any]:
        now = _utc_now_iso()
        with self._connect() as conn:
            cur = conn.execute(
                """
                INSERT INTO daily_digests (user_id, digest_type, channel, status, summary_markdown, created_at)
                VALUES (?, ?, ?, ?, ?, ?)
                """,
                (user_id, digest_type, channel, status, summary_markdown, now),
            )
            digest_id = cur.lastrowid
        return {
            "id": digest_id,
            "user_id": user_id,
            "digest_type": digest_type,
            "channel": channel,
            "status": status,
            "summary_markdown": summary_markdown,
            "created_at": now,
        }

    def list_recent_digests(self, user_id: str, limit: int = 5) -> list[dict[str, Any]]:
        with self._connect() as conn:
            rows = conn.execute(
                "SELECT id, user_id, digest_type, channel, status, summary_markdown, created_at "
                "FROM daily_digests WHERE user_id = ? ORDER BY id DESC LIMIT ?",
                (user_id, limit),
            ).fetchall()
        return [dict(r) for r in rows]

    # ------------------------------------------------------------------
    # Consolidated Long-Term Memories (PII-Scrubbed)
    # ------------------------------------------------------------------
    def save_memory_insight(self, user_id: str, session_id: str, insight: str) -> None:
        now = _utc_now_iso()
        max_items = self._config.app.memory.async_consolidation.max_insights_per_user
        with self._connect() as conn:
            conn.execute(
                "INSERT INTO user_memories (user_id, session_id, insight, created_at) VALUES (?, ?, ?, ?)",
                (user_id, session_id, insight, now),
            )
            conn.execute(
                """
                DELETE FROM user_memories
                WHERE user_id = ? AND id NOT IN (
                    SELECT id FROM user_memories WHERE user_id = ? ORDER BY id DESC LIMIT ?
                )
                """,
                (user_id, user_id, max_items),
            )

    def list_memory_insights(self, user_id: str, limit: int = 10) -> list[dict[str, Any]]:
        with self._connect() as conn:
            rows = conn.execute(
                "SELECT id, session_id, insight, created_at FROM user_memories "
                "WHERE user_id = ? ORDER BY id DESC LIMIT ?",
                (user_id, limit),
            ).fetchall()
        return [dict(r) for r in rows]

    # ------------------------------------------------------------------
    # Human-in-the-Loop (HITL) Pending Actions
    # ------------------------------------------------------------------
    def create_pending_action(
        self,
        token: str,
        user_id: str,
        tool_name: str,
        payload: dict[str, Any],
        summary: str,
    ) -> dict[str, Any]:
        now = _utc_now()
        ttl = self._config.guardrails.hitl.token_ttl_seconds
        expires = now + timedelta(seconds=ttl)
        with self._connect() as conn:
            conn.execute(
                """
                INSERT INTO pending_hitl_actions (
                    token, user_id, tool_name, payload_json, summary, status, created_at, expires_at
                ) VALUES (?, ?, ?, ?, ?, 'PENDING', ?, ?)
                """,
                (
                    token,
                    user_id,
                    tool_name,
                    json.dumps(payload),
                    summary,
                    now.isoformat(),
                    expires.isoformat(),
                ),
            )
        return {
            "token": token,
            "user_id": user_id,
            "tool_name": tool_name,
            "payload": payload,
            "summary": summary,
            "status": "PENDING",
            "expires_at": expires.isoformat(),
        }

    def get_pending_action(self, token: str) -> dict[str, Any] | None:
        with self._connect() as conn:
            row = conn.execute(
                "SELECT * FROM pending_hitl_actions WHERE token = ?",
                (token,),
            ).fetchone()
        if not row:
            return None
        item = dict(row)
        item["payload"] = json.loads(item.pop("payload_json"))
        return item

    def update_pending_action_status(self, token: str, status: str) -> None:
        with self._connect() as conn:
            conn.execute(
                "UPDATE pending_hitl_actions SET status = ? WHERE token = ?",
                (status, token),
            )

    # ------------------------------------------------------------------
    # FinOps Token & Cost Metering
    # ------------------------------------------------------------------
    def record_finops_usage(
        self,
        user_id: str,
        session_id: str,
        agent_name: str,
        model_id: str,
        input_tokens: int,
        output_tokens: int,
        cached_tokens: int,
        cost_usd: float,
    ) -> None:
        with self._connect() as conn:
            conn.execute(
                """
                INSERT INTO finops_usage (
                    user_id, session_id, agent_name, model_id,
                    input_tokens, output_tokens, cached_tokens, cost_usd, created_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    user_id,
                    session_id,
                    agent_name,
                    model_id,
                    input_tokens,
                    output_tokens,
                    cached_tokens,
                    cost_usd,
                    _utc_now_iso(),
                ),
            )

    def get_finops_summary(self, user_id: str | None = None) -> dict[str, Any]:
        now = _utc_now()
        day_start = now.replace(hour=0, minute=0, second=0, microsecond=0).isoformat()
        month_start = now.replace(day=1, hour=0, minute=0, second=0, microsecond=0).isoformat()

        where_user = " AND user_id = ?" if user_id else ""
        params_day: tuple[Any, ...] = (day_start, user_id) if user_id else (day_start,)
        params_month: tuple[Any, ...] = (month_start, user_id) if user_id else (month_start,)

        with self._connect() as conn:
            day_row = conn.execute(
                f"SELECT COALESCE(SUM(input_tokens), 0) AS inp, COALESCE(SUM(output_tokens), 0) AS outp, "
                f"COALESCE(SUM(cost_usd), 0.0) AS cost, COUNT(*) AS calls "
                f"FROM finops_usage WHERE created_at >= ?{where_user}",
                params_day,
            ).fetchone()
            month_row = conn.execute(
                f"SELECT COALESCE(SUM(input_tokens), 0) AS inp, COALESCE(SUM(output_tokens), 0) AS outp, "
                f"COALESCE(SUM(cost_usd), 0.0) AS cost, COUNT(*) AS calls "
                f"FROM finops_usage WHERE created_at >= ?{where_user}",
                params_month,
            ).fetchone()

        budgets = self._config.guardrails.finops
        daily_cost = round(float(day_row["cost"]), 6)
        monthly_cost = round(float(month_row["cost"]), 6)
        return {
            "daily": {
                "input_tokens": int(day_row["inp"]),
                "output_tokens": int(day_row["outp"]),
                "cost_usd": daily_cost,
                "calls": int(day_row["calls"]),
                "soft_budget_usd": budgets.daily_soft_budget_usd,
                "hard_budget_usd": budgets.daily_hard_budget_usd,
                "soft_cap_exceeded": daily_cost >= budgets.daily_soft_budget_usd,
                "hard_cap_exceeded": daily_cost >= budgets.daily_hard_budget_usd,
            },
            "monthly": {
                "input_tokens": int(month_row["inp"]),
                "output_tokens": int(month_row["outp"]),
                "cost_usd": monthly_cost,
                "calls": int(month_row["calls"]),
                "soft_budget_usd": budgets.monthly_soft_budget_usd,
                "hard_budget_usd": budgets.monthly_hard_budget_usd,
                "soft_cap_exceeded": monthly_cost >= budgets.monthly_soft_budget_usd,
                "hard_cap_exceeded": monthly_cost >= budgets.monthly_hard_budget_usd,
            },
        }


@lru_cache(maxsize=1)
def get_repository() -> PortfolioRepository:
    """Return a cached singleton PortfolioRepository."""
    return PortfolioRepository(get_config())
