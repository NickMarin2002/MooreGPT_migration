"""Tests for source-compatible reproducible component sampling."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

from mooregpt_converter.config import ConfigError
from mooregpt_converter.inputs.components import component_from_record
from mooregpt_converter.migration.selection.sampling import load_sampling_config, select_components
from mooregpt_converter.models import ComponentKind, SourceComponent, SourceRecord


def _component(kind: str, index: int, active: bool = True) -> SourceComponent:
    source = Path(f"{kind}-export.json")
    data: dict[str, Any] = {"id": f"{kind}-{index}", "name": f"{kind} {index}", "is_active": active}
    if kind == "models":
        data["params"] = {"system": "instructions"}
    elif kind == "prompts":
        data["content"] = "instructions"
    return component_from_record(SourceRecord(data, source, index))


def test_source_config_loads_and_samples_deterministically(tmp_path: Path) -> None:
    config_path = tmp_path / "migration.json"
    config_path.write_text(
        json.dumps(
            {
                "seed": 42,
                "limits": {"models": 2, "prompts": 1, "functions": 1, "tools": 0, "skills": 0},
                "include_inactive": False,
                "manifest_version": "1.20",
            }
        ),
        encoding="utf-8",
    )
    config = load_sampling_config(config_path, 10_000)
    assert config is not None
    assert config.manifest_version == "1.20"
    components = [_component("models", index, active=index != 0) for index in range(5)] + [
        _component("prompts", index) for index in range(3)
    ]

    selected, excluded = select_components(components, config)
    selected_again, excluded_again = select_components(list(reversed(components)), config)

    assert [item.key for item in selected] == [item.key for item in selected_again]
    assert [(item.key, reason) for item, reason in excluded] == [(item.key, reason) for item, reason in excluded_again]
    assert sum(item.kind is ComponentKind.MODEL for item in selected) == 2
    assert sum(item.kind is ComponentKind.PROMPT for item in selected) == 1
    assert any(item.active is False for item, _ in excluded)


@pytest.mark.parametrize(
    ("document", "message"),
    [
        ({"seed": True, "limits": {}, "include_inactive": True}, "seed"),
        ({"seed": 1, "limits": {"models": -1}, "include_inactive": True}, "non-negative"),
        ({"seed": 1, "limits": {"unknown": 1}, "include_inactive": True}, "Unknown component type"),
        ({"seed": 1, "limits": {}, "include_inactive": "false"}, "include_inactive"),
    ],
)
def test_invalid_sampling_config_reports_configuration_error(
    tmp_path: Path, document: dict[str, object], message: str
) -> None:
    path = tmp_path / "migration.json"
    path.write_text(json.dumps(document), encoding="utf-8")

    with pytest.raises(ConfigError, match=message):
        load_sampling_config(path, 10_000)
