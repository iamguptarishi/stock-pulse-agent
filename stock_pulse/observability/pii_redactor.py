"""Active PII redaction pipeline backed by Google Cloud DLP with local regex fallback."""

from __future__ import annotations

import re
from functools import lru_cache
from typing import Any

from stock_pulse.config.loader import AppConfigBundle, get_config


class PiiRedactor:
    """Scrubs sensitive PII from text and structured payloads before logging or memory storage.

    All regex patterns and Google Cloud DLP infoTypes are loaded from
    ``config/guardrails.yaml`` rather than hardcoded in Python.
    """

    def __init__(self, config: AppConfigBundle | None = None) -> None:
        self._config = config or get_config()
        self._compiled_rules: list[tuple[str, re.Pattern[str], str]] = [
            (rule.name, re.compile(rule.pattern), rule.replacement)
            for rule in self._config.guardrails.pii_redaction.regex_rules
        ]
        self._dlp_client = None

    def _get_dlp_client(self):
        if self._dlp_client is None:
            from google.cloud import dlp_v2  # type: ignore[import-untyped]

            self._dlp_client = dlp_v2.DlpServiceClient()
        return self._dlp_client

    def _redact_with_dlp(self, text: str) -> str | None:
        if self._config.env != "gcp" or not self._config.gcp_project_id:
            return None
        try:
            client = self._get_dlp_client()
            parent = f"projects/{self._config.gcp_project_id}"
            info_types = [
                {"name": info_type}
                for info_type in self._config.guardrails.pii_redaction.dlp_info_types
            ]
            response = client.deidentify_content(
                request={
                    "parent": parent,
                    "deidentify_config": {
                        "info_type_transformations": {
                            "transformations": [
                                {
                                    "primitive_transformation": {
                                        "replace_with_info_type_config": {}
                                    }
                                }
                            ]
                        }
                    },
                    "inspect_config": {"info_types": info_types},
                    "item": {"value": text},
                }
            )
            return response.item.value
        except Exception:
            return None

    def redact_text(self, text: str) -> str:
        """Scrub PII from a string using Cloud DLP (in GCP mode) plus config regex rules."""
        if not text:
            return text
        dlp_result = self._redact_with_dlp(text)
        scrubbed = dlp_result if dlp_result is not None else text
        for _name, pattern, replacement in self._compiled_rules:
            scrubbed = pattern.sub(replacement, scrubbed)
        return scrubbed

    def redact_payload(self, value: Any) -> Any:
        """Recursively scrub strings inside dicts, lists, and tuples."""
        if isinstance(value, str):
            return self.redact_text(value)
        if isinstance(value, dict):
            return {k: self.redact_payload(v) for k, v in value.items()}
        if isinstance(value, list):
            return [self.redact_payload(item) for item in value]
        if isinstance(value, tuple):
            return tuple(self.redact_payload(item) for item in value)
        return value

    def contains_pii(self, text: str) -> bool:
        """Return True if any configured PII pattern matches the given text."""
        if not text:
            return False
        return any(pattern.search(text) is not None for _name, pattern, _rep in self._compiled_rules)


@lru_cache(maxsize=1)
def get_pii_redactor() -> PiiRedactor:
    """Return a cached singleton PiiRedactor."""
    return PiiRedactor(get_config())
