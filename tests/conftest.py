"""Pytest fixtures isolating SQLite state and configuring deterministic mock market data."""

from __future__ import annotations

import os
from pathlib import Path

import pytest


@pytest.fixture(autouse=True)
def isolated_env(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    db_file = tmp_path / "test_stock_pulse.db"
    monkeypatch.setenv("APP_ENV", "local")
    monkeypatch.setenv("MARKET_DATA_MODE", "mock")
    monkeypatch.setenv("STOCK_PULSE_SQLITE_PATH", str(db_file))
    monkeypatch.setenv("SCHEDULER_AUTH_TOKEN", "test-scheduler-secret")
    monkeypatch.delenv("GOOGLE_API_KEY", raising=False)

    from stock_pulse.config.loader import reload_config
    from stock_pulse.config.model_router import get_model_router
    from stock_pulse.config.secrets import get_secret_provider
    from stock_pulse.memory.async_memory import get_async_memory_consolidator
    from stock_pulse.observability.pii_redactor import get_pii_redactor
    from stock_pulse.storage.repository import get_repository

    reload_config()
    get_repository.cache_clear()
    get_model_router.cache_clear()
    get_secret_provider.cache_clear()
    get_pii_redactor.cache_clear()
    get_async_memory_consolidator.cache_clear()
    yield
    os.environ.pop("STOCK_PULSE_SQLITE_PATH", None)
