"""Shared helpers and fixtures. All data is synthetic."""

from __future__ import annotations

import copy
import hashlib
import json
from pathlib import Path
from typing import Any

import pytest

FIXTURES = Path(__file__).parent / "fixtures"

BASE_AGENT: dict[str, Any] = {
    "id": "synthetic-simple-agent",
    "user_id": "00000000-0000-4000-8000-000000000001",
    "base_model_id": "example.provider.model-x",
    "name": "Synthetische Testagent",
    "params": {"system": "Je bent een behulpzame assistent voor synthetische tests."},
    "meta": {
        "profile_image_url": "/static/favicon.png",
        "description": "Een synthetische agent voor tests.",
        "capabilities": {
            "vision": True,
            "file_upload": True,
            "web_search": False,
            "image_generation": True,
            "code_interpreter": False,
            "citations": True,
            "status_updates": True,
        },
        "suggestion_prompts": [
            {"content": "Vat dit document samen.", "title": ["Samenvatten", "een document"]},
        ],
        "tags": [{"name": "test"}],
    },
    "access_grants": [],
    "is_active": True,
    "updated_at": 1_700_000_000,
    "created_at": 1_690_000_000,
    "user": {
        "id": "00000000-0000-4000-8000-000000000001",
        "name": "Test Eigenaar",
        "role": "user",
        "email": "owner@example.invalid",
    },
    "write_access": True,
}


def make_agent(**overrides: Any) -> dict[str, Any]:
    """Return a deep copy of the base agent with top-level ``overrides`` applied.

    Use the key ``meta__<name>`` / ``params__<name>`` to override nested keys; a value of
    ``...`` (Ellipsis) removes the key.
    """
    agent = copy.deepcopy(BASE_AGENT)
    for key, value in overrides.items():
        target = agent
        if "__" in key:
            section, key = key.split("__", 1)
            target = agent[section]
        if value is ...:
            target.pop(key, None)
        else:
            target[key] = value
    return agent


def write_json(path: Path, data: Any) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
    return path


def read_json(path: Path) -> Any:
    return json.loads(path.read_text(encoding="utf-8"))


def tree_hash(root: Path) -> str:
    """One SHA-256 over all relative paths and file contents below ``root``."""
    digest = hashlib.sha256()
    for path in sorted(root.rglob("*")):
        if path.is_file():
            digest.update(path.relative_to(root).as_posix().encode())
            digest.update(path.read_bytes())
    return digest.hexdigest()


@pytest.fixture(autouse=True)
def _fixed_timestamp(monkeypatch: pytest.MonkeyPatch) -> None:
    """Make every run deterministic and isolate tests from the developer's environment."""
    monkeypatch.setenv("SOURCE_DATE_EPOCH", "1735689600")  # 2025-01-01T00:00:00Z
    for name in (
        "MOOREGPT_MAX_INPUT_BYTES",
        "MOOREGPT_MAX_INSTRUCTIONS_CHARS",
        "MOOREGPT_MAX_CONVERSATION_STARTERS",
        "COPILOT_DEPLOY_ADAPTER",
        "SHAREPOINT_SITE_URL",
        "SHAREPOINT_LIBRARY",
        "SHAREPOINT_FOLDER",
    ):
        monkeypatch.delenv(name, raising=False)
