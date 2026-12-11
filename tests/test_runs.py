"""Run folders, the run config file, external validation steps and run reports."""

from __future__ import annotations

import csv
import json
import sys
from pathlib import Path
from typing import Any

import pytest

from mooregpt_converter.cli import main
from tests.conftest import read_json, write_json

# A stand-in for `wiqd plugin validate`: fails for packages whose file name contains "fail".
FAKE_VALIDATOR = [
    sys.executable,
    "-c",
    "import os, sys; path = sys.argv[1]; print('checked', path); "
    "sys.exit(3 if 'fail' in os.path.basename(path) else 0)",
    "{artifact}",
]


def _exports(directory: Path) -> Path:
    write_json(
        directory / "prompts-export.json",
        [
            {"id": "p-ok", "name": "Goede prompt", "content": "Instructions"},
            {"id": "p-bad", "name": "Will fail", "content": "Instructions"},
        ],
    )
    return directory


def _config(tmp_path: Path, **sections: Any) -> Path:
    document: dict[str, Any] = {
        "run": {
            "name": "m365-test",
            "input": str(_exports(tmp_path / "exports")),
            "output_root": str(tmp_path / "output"),
            "output_type": "m365-declarative-agent",
        },
        "selection": {"seed": 42, "limits": {"prompts": 5}, "include_inactive": True},
        "validation": {"steps": [{"name": "fake", "applies_to": "package", "command": FAKE_VALIDATOR}]},
    }
    document.update(sections)
    return write_json(tmp_path / "migration.json", document)


def _run_dirs(root: Path) -> list[Path]:
    return sorted(path for path in root.iterdir() if path.is_dir())


def test_each_run_gets_its_own_timestamped_folder_with_reports(tmp_path: Path) -> None:
    config = _config(tmp_path, validation={"steps": []})

    assert main(["convert", "--config", str(config)]) == 0
    assert main(["convert", "--config", str(config), "--run-name", "Second try!"]) == 0

    first, second = _run_dirs(tmp_path / "output")
    assert first.name.endswith("_m365-test")
    assert second.name.endswith("_second-try")
    assert first.name[:15] == second.name[:15]  # same YYYYmmdd-HHMMSS prefix (fixed clock in tests)
    for run_dir in (first, second):
        assert len(list((run_dir / "packages").glob("*.zip"))) == 2
        assert (run_dir / "reports" / "result.json").is_file()
        assert (run_dir / "REPORT.md").is_file()
        assert read_json(run_dir / "config.json")["run"]["name"] == "m365-test"
    run = read_json(first / "run.json")
    assert run["run"]["output_type"] == "m365-declarative-agent"
    assert run["conversion"]["counts"]["packages"] == 2
    assert {a["path"] for a in run["conversion"]["artifacts"]} == {
        f"packages/{p.name}" for p in (first / "packages").iterdir()
    }

    with (tmp_path / "output" / "runs.csv").open(encoding="utf-8-sig", newline="") as handle:
        rows = list(csv.DictReader(handle, delimiter=";"))
    assert [row["folder"] for row in rows] == [first.name, second.name]
    assert rows[0]["artifacts"] == "2"


def test_same_name_in_same_second_does_not_overwrite(tmp_path: Path) -> None:
    config = _config(tmp_path, validation={"steps": []})
    assert main(["convert", "--config", str(config)]) == 0
    assert main(["convert", "--config", str(config)]) == 0
    first, second = _run_dirs(tmp_path / "output")
    assert second.name == f"{first.name}-2"


def test_validation_steps_run_per_package_and_fail_the_run(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    config = _config(tmp_path)
    monkeypatch.chdir(tmp_path)

    assert main(["convert", "--config", str(config)]) == 5

    (run_dir,) = _run_dirs(tmp_path / "output")
    validation = read_json(run_dir / "run.json")["validation"]
    assert validation["counts"] == {"passed": 1, "failed": 1, "error": 0, "timeout": 0}
    failed = next(r for r in validation["results"] if r["status"] == "failed")
    assert failed["returncode"] == 3
    assert failed["artifact"].startswith("packages/will-fail-")
    log = (run_dir / failed["log"]).read_text(encoding="utf-8")
    assert "returncode: 3" in log
    assert f"checked {Path('output', run_dir.name, 'packages', 'will-fail-')}" in log  # relative to the cwd
    report = (run_dir / "REPORT.md").read_text(encoding="utf-8")
    assert "Validation failed" in report
    assert "### Problems (1)" in report
    assert read_json(run_dir / "run.json")["run"]["exit_status"] == "VALIDATION_FAILED"


def test_validation_failure_can_be_reported_without_failing_the_run(tmp_path: Path) -> None:
    config = _config(
        tmp_path,
        validation={"fail_on_error": False, "steps": [{"name": "fake", "command": FAKE_VALIDATOR}]},
    )
    assert main(["convert", "--config", str(config)]) == 0
    (run_dir,) = _run_dirs(tmp_path / "output")
    assert read_json(run_dir / "run.json")["validation"]["counts"]["failed"] == 1


def test_missing_validator_is_reported_as_error(tmp_path: Path) -> None:
    config = _config(
        tmp_path,
        validation={"steps": [{"name": "wiqd", "command": "no-such-validator-xyz validate {artifact}"}]},
    )
    assert main(["convert", "--config", str(config)]) == 5
    (run_dir,) = _run_dirs(tmp_path / "output")
    results = read_json(run_dir / "run.json")["validation"]["results"]
    assert {r["status"] for r in results} == {"error"}
    assert "Command not found" in results[0]["summary"]


def test_no_validate_flag_skips_validation(tmp_path: Path) -> None:
    config = _config(tmp_path)
    assert main(["convert", "--config", str(config), "--no-validate"]) == 0
    (run_dir,) = _run_dirs(tmp_path / "output")
    assert not (run_dir / "validation").exists()
    assert read_json(run_dir / "run.json")["validation"]["enabled"] is False


def test_validate_command_reruns_on_an_existing_run(tmp_path: Path) -> None:
    config = _config(tmp_path)
    assert main(["convert", "--config", str(config), "--no-validate"]) == 0
    (run_dir,) = _run_dirs(tmp_path / "output")

    assert main(["validate", "--run", str(run_dir)]) == 5  # uses the run's config.json snapshot

    run = read_json(run_dir / "run.json")
    assert run["validation"]["counts"]["failed"] == 1
    assert run["run"]["exit_status"] == "VALIDATION_FAILED"
    assert "### Problems (1)" in (run_dir / "REPORT.md").read_text(encoding="utf-8")
    assert main(["validate", "--run", str(run_dir), "--step", "unknown"]) == 2
    assert main(["validate", "--run", str(tmp_path)]) == 2


def test_validation_applies_only_to_matching_output_types(tmp_path: Path) -> None:
    config = _config(
        tmp_path,
        validation={
            "steps": [
                {"name": "m365-only", "command": FAKE_VALIDATOR, "output_types": ["m365-declarative-agent"]},
                {"name": "agents", "applies_to": "agent", "command": [sys.executable, "-c", "pass"]},
            ]
        },
    )
    assert main(["convert", "--config", str(config), "--output-type", "copilot-studio"]) == 0
    (run_dir,) = _run_dirs(tmp_path / "output")
    results = read_json(run_dir / "run.json")["validation"]["results"]
    assert {r["step"] for r in results} == {"agents"}
    assert len(results) == 2


def test_dry_run_creates_nothing(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    config = _config(tmp_path)
    assert main(["convert", "--config", str(config), "--dry-run"]) == 0
    assert not (tmp_path / "output").exists()
    out = capsys.readouterr().out
    assert "Run folder would be:" in out
    assert "Would validate each package with 'fake'" in out


def test_exact_output_folder_has_reports_but_no_run_index(tmp_path: Path) -> None:
    config = _config(tmp_path, validation={"steps": []})
    target = tmp_path / "exact"
    assert main(["convert", "--config", str(config), "--output", str(target)]) == 0
    assert (target / "run.json").is_file()
    assert (target / "packages").is_dir()
    assert not (tmp_path / "output").exists()


def test_legacy_flat_config_is_still_accepted(tmp_path: Path) -> None:
    legacy = write_json(
        tmp_path / "legacy.json",
        {"seed": 1, "limits": {"prompts": 1}, "include_inactive": True, "manifest_version": "1.20"},
    )
    exports = _exports(tmp_path / "exports")
    code = main(
        [
            "convert",
            "--config",
            str(legacy),
            "--input",
            str(exports),
            "--output-root",
            str(tmp_path / "output"),
            "--output-type",
            "m365-declarative-agent",
        ]
    )
    assert code == 0
    (run_dir,) = _run_dirs(tmp_path / "output")
    assert run_dir.name.endswith("_m365-declarative-agent")
    assert read_json(run_dir / "reports" / "result.json")["manifest_version"] == "1.20"


@pytest.mark.parametrize(
    ("sections", "message"),
    [
        ({"extra": {}}, "Unknown config section"),
        ({"run": {"nmae": "x"}}, "Unknown key"),
        ({"run": {"output_type": "pdf"}}, "run.output_type"),
        ({"run": {"folder_name": "{when}"}}, "Unknown placeholder"),
        ({"validation": {"steps": [{"command": ["x", "{file}"]}]}}, "Unknown placeholder"),
        ({"validation": {"steps": [{"command": ["x"], "applies_to": "zip"}]}}, "applies_to"),
        ({"validation": {"steps": [{"command": []}]}}, "must not be empty"),
        ({"validation": {"steps": [{"command": ["x"], "timeout_seconds": 0}]}}, "timeout_seconds"),
        ({"validation": {"steps": [{"name": "a", "command": ["x"]}, {"name": "a", "command": ["y"]}]}}, "unique"),
        ({"selection": {"seed": 1, "limits": {}, "include_inactive": True, "manifest_version": "1.2"}}, "Unknown"),
    ],
)
def test_invalid_config_is_rejected(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], sections: dict[str, Any], message: str
) -> None:
    path = tmp_path / "bad.json"
    path.write_text(json.dumps(sections), encoding="utf-8")
    assert main(["convert", "--config", str(path), "--input", str(tmp_path)]) == 2
    assert message in capsys.readouterr().err


def test_input_is_required_without_config(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    assert main(["convert", "--output-root", str(tmp_path)]) == 2
    assert "No input" in capsys.readouterr().err
