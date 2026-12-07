"""Integration tests for shared OpenWebUI inputs and selectable output adapters."""

from __future__ import annotations

import json
import zipfile
from pathlib import Path

import pytest

from mooregpt_converter.cli import main
from mooregpt_converter.inputs.parser import discover_input_files, parse_inputs
from mooregpt_converter.models import ComponentKind
from tests.conftest import read_json, write_json


def _write_exports(directory: Path) -> Path:
    directory.mkdir()
    write_json(
        directory / "models-export.json",
        [
            {
                "id": "model-1",
                "name": "Model assistant",
                "params": {"system": "Model instructions"},
                "meta": {"description": "Model description", "toolIds": ["tool-1"]},
            }
        ],
    )
    write_json(
        directory / "prompts-export.json",
        [{"id": "prompt-1", "name": "Prompt assistant", "content": "Prompt instructions"}],
    )
    write_json(
        directory / "tools-export.json",
        [{"id": "tool-1", "name": "Do not execute", "content": "raise RuntimeError('not executed')"}],
    )
    return directory


def test_shared_parser_normalizes_export_kinds_and_dependencies(tmp_path: Path) -> None:
    input_dir = _write_exports(tmp_path / "exports")

    parsed = parse_inputs(discover_input_files(input_dir), "auto", 100_000)

    assert [component.kind for component in parsed.components] == [
        ComponentKind.MODEL,
        ComponentKind.PROMPT,
        ComponentKind.TOOL,
    ]
    model, prompt, tool = parsed.components
    assert model.instructions == "Model instructions"
    assert model.dependencies == ("tool-1",)
    assert prompt.instructions == "Prompt instructions"
    assert tool.source_id == "tool-1"


def test_copilot_studio_adapter_converts_prompts_and_reviews_tools(tmp_path: Path) -> None:
    input_dir = _write_exports(tmp_path / "exports")
    output_dir = tmp_path / "copilot"

    code = main(["convert", "--input", str(input_dir), "--output", str(output_dir)])

    assert code == 3
    summary = read_json(output_dir / "migration-summary.json")
    assert {row["Agent ID"] for row in summary["agents"]} == {"model-1", "prompt-1"}
    prompt = next(row for row in summary["agents"] if row["Agent ID"] == "prompt-1")
    prompt_dir = output_dir / prompt["output_folder"]
    assert (prompt_dir / "instructions.md").read_text(encoding="utf-8") == "Prompt instructions"
    assert read_json(prompt_dir / "agent.json")["source"]["type"] == "prompts"
    assert summary["excluded"][0]["agent_id"] == "tool-1"


def test_m365_adapter_packages_candidates_without_exporting_tool_code(tmp_path: Path) -> None:
    input_dir = _write_exports(tmp_path / "exports")
    output_dir = tmp_path / "m365"

    code = main(
        [
            "convert",
            "--input",
            str(input_dir),
            "--output",
            str(output_dir),
            "--output-type",
            "m365-declarative-agent",
        ]
    )

    assert code == 3
    adapter_dir = output_dir / "m365-declarative-agent"
    result = read_json(adapter_dir / "reports" / "result.json")
    assert len(result["packages"]) == 2
    assert result["manual_review"][0]["key"] == "tools:tool-1"
    package_path = adapter_dir / "packages" / result["packages"][0]["file"]
    with zipfile.ZipFile(package_path) as archive:
        assert {"manifest.json", "declarativeAgent.json", "migration-provenance.json"} <= set(archive.namelist())
        agent = json.loads(archive.read("declarativeAgent.json"))
        assert agent["instructions"] in {"Model instructions", "Prompt instructions"}
        package_text = b"".join(archive.read(name) for name in archive.namelist())
        assert b"RuntimeError" not in package_text


def test_m365_adapter_enforces_manifest_instruction_limit(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    input_dir = tmp_path / "exports"
    input_dir.mkdir()
    write_json(
        input_dir / "prompts-export.json",
        [{"id": "long-prompt", "name": "Long prompt", "content": "x" * 8001}],
    )
    monkeypatch.setenv("MOOREGPT_MAX_INSTRUCTIONS_CHARS", "10000")

    code = main(
        [
            "convert",
            "--input",
            str(input_dir),
            "--output",
            str(tmp_path / "m365"),
            "--output-type",
            "m365-declarative-agent",
        ]
    )

    assert code == 3
    result = read_json(tmp_path / "m365" / "m365-declarative-agent" / "reports" / "result.json")
    assert not result["packages"]
    assert "8000-character limit" in result["manual_review"][0]["reason"][-1]


def test_m365_adapter_dry_run_writes_nothing(tmp_path: Path) -> None:
    input_dir = tmp_path / "exports"
    input_dir.mkdir()
    write_json(input_dir / "prompts-export.json", [{"id": "p1", "name": "Prompt", "content": "Instructions"}])
    output_dir = tmp_path / "m365"

    code = main(
        [
            "convert",
            "--input",
            str(input_dir),
            "--output",
            str(output_dir),
            "--output-type",
            "m365-declarative-agent",
            "--dry-run",
        ]
    )

    assert code == 0
    assert not output_dir.exists()


def test_source_selection_config_limits_copilot_output(tmp_path: Path) -> None:
    input_dir = tmp_path / "exports"
    input_dir.mkdir()
    write_json(
        input_dir / "models-export.json",
        [
            {
                "id": f"model-{index}",
                "name": f"Model {index}",
                "params": {"system": "Instructions"},
                "meta": {"description": "Description"},
                "is_active": index != 0,
            }
            for index in range(5)
        ],
    )
    write_json(
        input_dir / "prompts-export.json",
        [{"id": f"prompt-{index}", "name": f"Prompt {index}", "content": "Instructions"} for index in range(3)],
    )
    write_json(input_dir / "tools-export.json", [{"id": "tool-1", "name": "Tool", "content": "untrusted code"}])
    selection_config = tmp_path / "migration.json"
    selection_config.write_text(
        json.dumps(
            {
                "seed": 42,
                "limits": {"models": 2, "prompts": 1, "functions": 0, "tools": 0, "skills": 0},
                "include_inactive": False,
                "manifest_version": "1.20",
            }
        ),
        encoding="utf-8",
    )

    output_dir = tmp_path / "copilot"
    code = main(
        [
            "convert",
            "--input",
            str(input_dir),
            "--output",
            str(output_dir),
            "--selection-config",
            str(selection_config),
        ]
    )

    assert code == 0
    summary = read_json(output_dir / "migration-summary.json")
    assert len(summary["agents"]) == 3
    assert summary["selection_config"]["seed"] == 42
    assert summary["selection_config"]["limits"]["models"] == 2
    assert summary["totals"]["excluded"] == 6
    assert any("inactive component" in row["reason"] for row in summary["excluded"])


def test_source_selection_config_is_used_by_m365_adapter(tmp_path: Path) -> None:
    input_dir = _write_exports(tmp_path / "exports")
    selection_config = tmp_path / "migration.json"
    selection_config.write_text(
        json.dumps(
            {
                "seed": 42,
                "limits": {"models": 0, "prompts": 1, "functions": 0, "tools": 0, "skills": 0},
                "include_inactive": True,
                "manifest_version": "1.20",
            }
        ),
        encoding="utf-8",
    )
    output_dir = tmp_path / "m365"

    code = main(
        [
            "convert",
            "--input",
            str(input_dir),
            "--output",
            str(output_dir),
            "--output-type",
            "m365-declarative-agent",
            "--selection-config",
            str(selection_config),
        ]
    )

    assert code == 0
    adapter_dir = output_dir / "m365-declarative-agent"
    result = read_json(adapter_dir / "reports" / "result.json")
    assert len(result["packages"]) == 1
    assert not result["manual_review"]
    package_path = adapter_dir / "packages" / result["packages"][0]["file"]
    with zipfile.ZipFile(package_path) as archive:
        manifest = json.loads(archive.read("manifest.json"))
    assert manifest["manifestVersion"] == "1.20"
