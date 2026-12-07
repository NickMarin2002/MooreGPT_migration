"""Tests for the deployment adapter layer (no real deployment takes place)."""

from __future__ import annotations

from pathlib import Path

import pytest

from mooregpt_converter.cli import main
from mooregpt_converter.config import ConfigError, Settings
from mooregpt_converter.outputs.deployment import load_bundles
from tests.conftest import FIXTURES, read_json


@pytest.fixture
def converted(tmp_path: Path) -> Path:
    out = tmp_path / "converted"
    main(["convert", "--input", str(FIXTURES), "--output", str(out)])
    return out


def test_load_bundles(converted: Path) -> None:
    bundles = load_bundles(converted)
    assert {b.agent_id for b in bundles} >= {"synthetic-a-001", "synthetic-b-001"}


def test_noop_adapter_skips_non_ready(converted: Path, capsys: pytest.CaptureFixture[str]) -> None:
    code = main(["deploy", "--input", str(converted), "--adapter", "noop"])
    output = capsys.readouterr().out
    assert code == 4  # blocked agents present
    assert "not_deployed" in output
    assert "skipped" in output


def test_file_adapter_stages_only_ready(converted: Path, tmp_path: Path) -> None:
    staging = tmp_path / "staging"
    main(["deploy", "--input", str(converted), "--adapter", "file", "--target", str(staging)])
    manifest = read_json(staging / "deployment-manifest.json")
    assert {a["readiness"] for a in manifest["agents"]} == {"ready"}
    staged = [p for p in staging.iterdir() if p.is_dir()]
    assert all((p / "agent.json").is_file() for p in staged)


def test_file_adapter_include_manual_review(converted: Path, tmp_path: Path) -> None:
    staging = tmp_path / "staging"
    args = ["deploy", "--input", str(converted), "--adapter", "file", "--target", str(staging)]
    main([*args, "--include-manual-review"])
    readiness = {a["readiness"] for a in read_json(staging / "deployment-manifest.json")["agents"]}
    assert readiness == {"ready", "needs_manual_review"}


def test_file_adapter_dry_run_and_no_overwrite(converted: Path, tmp_path: Path) -> None:
    staging = tmp_path / "staging"
    args = ["deploy", "--input", str(converted), "--adapter", "file", "--target", str(staging)]
    main([*args, "--dry-run"])
    assert not staging.exists()
    main(args)
    assert main(args) == 1
    assert main([*args, "--force"]) in (0, 3, 4)


def test_file_adapter_requires_target(converted: Path) -> None:
    assert main(["deploy", "--input", str(converted), "--adapter", "file"]) == 1


def test_adapter_from_environment(converted: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("COPILOT_DEPLOY_ADAPTER", "bogus")
    assert main(["deploy", "--input", str(converted)]) == 1


def test_deploy_missing_input(tmp_path: Path) -> None:
    assert main(["deploy", "--input", str(tmp_path / "nope")]) == 1


def test_settings_from_env() -> None:
    settings = Settings.from_env({"MOOREGPT_MAX_INPUT_BYTES": "100", "COPILOT_DEPLOY_ADAPTER": "file"})
    assert settings.max_input_bytes == 100
    assert settings.deploy_adapter == "file"
    with pytest.raises(ConfigError):
        Settings.from_env({"MOOREGPT_MAX_INPUT_BYTES": "-1"})
    with pytest.raises(ConfigError):
        Settings.from_env({"MOOREGPT_MAX_INSTRUCTIONS_CHARS": "abc"})


def test_invalid_env_setting_returns_2(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.setenv("MOOREGPT_MAX_INPUT_BYTES", "zero")
    assert main(["convert", "--input", str(FIXTURES), "--output", str(tmp_path / "o")]) == 2
