"""Environment-driven settings. No secrets or tenant-specific values are hard-coded."""

from __future__ import annotations

import os
from collections.abc import Mapping
from dataclasses import dataclass

DEFAULT_MAX_INPUT_BYTES = 25 * 1024 * 1024
DEFAULT_MAX_INSTRUCTIONS_CHARS = 8000
DEFAULT_MAX_CONVERSATION_STARTERS = 6


class ConfigError(ValueError):
    """Raised when an environment variable has an invalid value."""


def _positive_int(env: Mapping[str, str], name: str, default: int) -> int:
    raw = env.get(name, "").strip()
    if not raw:
        return default
    try:
        value = int(raw)
    except ValueError as exc:
        raise ConfigError(f"{name} must be a positive integer, got {raw!r}") from exc
    if value <= 0:
        raise ConfigError(f"{name} must be a positive integer, got {raw!r}")
    return value


@dataclass(frozen=True)
class Settings:
    """Runtime limits and deployment defaults."""

    max_input_bytes: int = DEFAULT_MAX_INPUT_BYTES
    max_instructions_chars: int = DEFAULT_MAX_INSTRUCTIONS_CHARS
    max_conversation_starters: int = DEFAULT_MAX_CONVERSATION_STARTERS
    deploy_adapter: str = "noop"

    @classmethod
    def from_env(cls, env: Mapping[str, str] | None = None) -> Settings:
        """Build settings from environment variables (``os.environ`` by default)."""
        source = os.environ if env is None else env
        return cls(
            max_input_bytes=_positive_int(source, "MOOREGPT_MAX_INPUT_BYTES", DEFAULT_MAX_INPUT_BYTES),
            max_instructions_chars=_positive_int(
                source, "MOOREGPT_MAX_INSTRUCTIONS_CHARS", DEFAULT_MAX_INSTRUCTIONS_CHARS
            ),
            max_conversation_starters=_positive_int(
                source, "MOOREGPT_MAX_CONVERSATION_STARTERS", DEFAULT_MAX_CONVERSATION_STARTERS
            ),
            deploy_adapter=source.get("COPILOT_DEPLOY_ADAPTER", "").strip() or "noop",
        )
