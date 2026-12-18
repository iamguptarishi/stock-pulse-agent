"""Hybrid persistent storage layer (SQLite locally, Firestore in GCP mode)."""

from stock_pulse.storage.repository import PortfolioRepository, get_repository

__all__ = ["PortfolioRepository", "get_repository"]
