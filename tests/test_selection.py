"""Tests for usage metadata (CSV export of the master table) and agent selection."""

from __future__ import annotations

from pathlib import Path

import pytest

from mooregpt_converter.cli import main
from mooregpt_converter.inputs.parser import InputError
from mooregpt_converter.migration.selection.usage import load_usage_csv
from tests.conftest import make_agent, read_json, write_json

USAGE_CSV = (
    "Agent ID;Agentnaam;Eigenaar;Laatst gebruikt;Runs 30d;Unieke gebruikers 30d;Dagen sinds gebruik;"
    "Actief laatste 30d?;Prioriteit\n"
    "agent-p1;Een;X;2025-01-01;12;3;2;Ja;P1 - Hoog\n"
    "agent-p2;Twee;X;2024-06-01;0;0;200;Nee;P2\n"
    "agent-p3;Drie;X;;;;45;;P3\n"
)


@pytest.fixture
def exports(tmp_path: Path) -> Path:
    agents = [make_agent(id=i, name=f"Agent {i}") for i in ("agent-p1", "agent-p2", "agent-p3", "agent-unknown")]
    agents.append(make_agent(id="agent-tools", name="Tools", meta__toolIds=["t1"]))
    return write_json(tmp_path / "exports" / "all.json", agents)


@pytest.fixture
def usage_file(tmp_path: Path) -> Path:
    path = tmp_path / "usage.csv"
    path.write_text(USAGE_CSV, encoding="utf-8-sig")
    return path


def converted_ids(out: Path) -> dict[str, str]:
    summary = read_json(out / "migration-summary.json")
    return {row["Agent ID"]: row["usage_filter_status"] for row in summary["agents"]}


def test_load_usage_csv(usage_file: Path) -> None:
    usage = load_usage_csv(usage_file, 10_000)
    assert usage["agent-p1"].active_30d is True
    assert usage["agent-p1"].priority == "P1"
    assert usage["agent-p1"].runs_30d == 12
    assert usage["agent-p2"].active_30d is False
    assert usage["agent-p3"].active_30d is False  # derived from 45 days since use


def test_usage_csv_with_comma_and_title_rows(tmp_path: Path) -> None:
    path = tmp_path / "u.csv"
    path.write_text("Migratie Master\n\nAgent ID,Prioriteit,Actief laatste 30d?\na,P2,ja\n", encoding="cp1252")
    usage = load_usage_csv(path, 10_000)
    assert usage["a"].priority == "P2"
    assert usage["a"].active_30d is True


def test_usage_csv_without_header(tmp_path: Path) -> None:
    path = tmp_path / "u.csv"
    path.write_text("foo;bar\n1;2\n", encoding="utf-8")
    with pytest.raises(InputError, match="Agent ID"):
        load_usage_csv(path, 10_000)


def test_filter_by_agent_id(exports: Path, tmp_path: Path) -> None:
    out = tmp_path / "out"
    main(["convert", "--input", str(exports), "--output", str(out), "--agent-id", "agent-p2"])
    assert converted_ids(out) == {"agent-p2": "not_applied"}


def test_filter_by_complexity(exports: Path, tmp_path: Path) -> None:
    out = tmp_path / "out"
    main(["convert", "--input", str(exports), "--output", str(out), "--complexity", "C_INTEGRATIONS"])
    assert list(converted_ids(out)) == ["agent-tools"]
    summary = read_json(out / "migration-summary.json")
    assert summary["totals"]["excluded"] == 4


def test_active_only_keeps_unknown_usage(exports: Path, usage_file: Path, tmp_path: Path) -> None:
    out = tmp_path / "out"
    main(["convert", "--input", str(exports), "--output", str(out), "--usage-file", str(usage_file), "--active-only"])
    ids = converted_ids(out)
    assert ids["agent-p1"] == "matched"
    assert ids["agent-unknown"] == "unknown"
    assert ids["agent-tools"] == "unknown"
    assert "agent-p2" not in ids
    assert "agent-p3" not in ids


def test_priority_filter(exports: Path, usage_file: Path, tmp_path: Path) -> None:
    out = tmp_path / "out"
    args = ["convert", "--input", str(exports), "--output", str(out), "--usage-file", str(usage_file)]
    main([*args, "--priority", "P1", "--priority", "P3"])
    ids = converted_ids(out)
    assert ids["agent-p1"] == "matched"
    assert ids["agent-p3"] == "matched"
    assert "agent-p2" not in ids
    summary = read_json(out / "migration-summary.json")
    row = next(r for r in summary["agents"] if r["Agent ID"] == "agent-p1")
    assert row["Prioriteit"] == "P1"
    assert row["Actief laatste 30d?"] == "Ja"


def test_active_only_without_usage_file_marks_unknown(exports: Path, tmp_path: Path) -> None:
    out = tmp_path / "out"
    main(["convert", "--input", str(exports), "--output", str(out), "--active-only"])
    assert set(converted_ids(out).values()) == {"unknown"}
    assert len(converted_ids(out)) == 5


def test_missing_usage_file_is_invalid_input(exports: Path, tmp_path: Path) -> None:
    code = main(["convert", "--input", str(exports), "--output", str(tmp_path / "o"), "--usage-file", "nope.csv"])
    assert code == 2
