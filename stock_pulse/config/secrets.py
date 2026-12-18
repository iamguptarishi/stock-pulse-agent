"""Secure secret injection backed by Google Cloud Secret Manager with local env fallback."""

from __future__ import annotations

import os
from functools import lru_cache

from stock_pulse.config.loader import AppConfigBundle, get_config


class SecretProvider:
    """Resolves secret values without ever hardcoding credentials in source code.

    In ``gcp`` mode, secrets are fetched from Google Cloud Secret Manager using
    the secret names configured in ``config/app.yaml``. In ``local`` mode (or
    when GCP Secret Manager is unavailable), secrets are read from environment
    variables populated via ``.env`` or the runtime shell.
    """

    def __init__(self, config: AppConfigBundle | None = None) -> None:
        self._config = config or get_config()
        self._cache: dict[str, str | None] = {}
        self._gcp_client = None

    def _get_gcp_client(self):
        if self._gcp_client is None:
            from google.cloud import secretmanager  # type: ignore[import-untyped]

            self._gcp_client = secretmanager.SecretManagerServiceClient()
        return self._gcp_client

    def get_secret(self, logical_key: str, *, required: bool = False) -> str | None:
        """Retrieve a secret by its logical key defined in ``config/app.yaml``."""
        if logical_key in self._cache:
            val = self._cache[logical_key]
            if required and not val:
                raise RuntimeError(f"Required secret '{logical_key}' is not configured.")
            return val

        secret_name = self._config.app.secrets.secret_names.get(logical_key, logical_key.upper())
        value: str | None = None

        if self._config.env == "gcp" and self._config.gcp_project_id:
            try:
                client = self._get_gcp_client()
                resource = (
                    f"projects/{self._config.gcp_project_id}/secrets/{secret_name}/versions/latest"
                )
                response = client.access_secret_version(request={"name": resource})
                value = response.payload.data.decode("utf-8").strip()
            except Exception:
                # Fall back to environment injection (e.g., Cloud Run secret env mounts)
                value = None

        if not value:
            value = os.getenv(secret_name) or os.getenv(logical_key.upper())

        self._cache[logical_key] = value
        if required and not value:
            raise RuntimeError(
                f"Required secret '{logical_key}' (Secret Manager name '{secret_name}') is missing."
            )
        return value

    def clear_cache(self) -> None:
        """Clear cached secrets (useful for testing or secret rotation)."""
        self._cache.clear()


@lru_cache(maxsize=1)
def get_secret_provider() -> SecretProvider:
    """Return a cached singleton SecretProvider."""
    return SecretProvider(get_config())
