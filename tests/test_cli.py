"""End-to-end tests through the CLI entry point."""

from __future__ import annotations

import hashlib
import shutil
from pathlib import Path

import pytest

from mooregpt_converter.cli import main
from mooregpt_converter.exporters.copilot_studio.writer import AGENT_FILES
from mooregpt_converter.exporters.files import make_slug
from tests.conftest import FIXTURES, make_agent, read_json, write_json


def run_convert(*args: str | Path) -> int:
    return main(["convert", *[str(a) for a in args]])


def only_agent_dir(output: Path) -> Path:
    dirs = [p for p in output.iterdir() if p.is_dir()]
    assert len(dirs) == 1
    return dirs[0]


RUN_REPORTS = frozenset({"run.json", "REPORT.md"})


def tree_hash(root: Path, exclude: frozenset[str] = frozenset()) -> str:
    digest = hashlib.sha256()
    for path in sorted(root.rglob("*")):
        if path.is_file() and path.name not in exclude:
            digest.update(path.relative_to(root).as_posix().encode())
            digest.update(path.read_bytes())
    return digest.hexdigest()


# --- happy paths ---------------------------------------------------------------------------------
def test_single_simple_agent_exit_0(tmp_path: Path) -> None:
    out = tmp_path / "out"
    assert run_convert("--input", FIXTURES / "simple_agent.json", "--output", out) == 0
    agent_dir = only_agent_dir(out)
    assert sorted(p.name for p in agent_dir.iterdir()) == sorted(AGENT_FILES)
    report = read_json(agent_dir / "migration-report.json")
    for key in (
        "source_agent_id",
        "source_agent_name",
        "conversion_timestamp",
        "converter_version",
        "mapped_fields",
        "transformed_fields",
        "unsupported_fields",
        "missing_required_fields",
        "warnings",
        "errors",
        "manual_actions",
        "deployment_readiness",
        "complexity",
        "recommended_next_step",
    ):
        assert key in report
    assert report["deployment_readiness"] == "ready"
    assert report["complexity"] == "A_SIMPLE"
    assert report["conversion_timestamp"] == "2025-01-01T00:00:00Z"
    starters = read_json(agent_dir / "conversation-starters.json")["conversation_starters"]
    assert starters[0] == {"title": "E-mail schrijven", "text": "Schrijf een korte e-mail over de vergadering."}


def test_unicode_and_dutch_text_preserved(tmp_path: Path) -> None:
    out = tmp_path / "out"
    run_convert("--input", FIXTURES / "simple_agent.json", "--output", out)
    agent_dir = only_agent_dir(out)
    source = read_json(FIXTURES / "simple_agent.json")
    assert (agent_dir / "instructions.md").read_bytes() == source["params"]["system"].encode("utf-8")
    raw_agent = (agent_dir / "agent.json").read_text(encoding="utf-8")
    assert "Één Café-assistent — überhaupt" in raw_agent  # not \u-escaped
    assert agent_dir.name.startswith("een-cafe-assistent-uberhaupt-")
    csv_text = (out / "migration-summary.csv").read_text(encoding="utf-8-sig")
    assert "Één Café-assistent — überhaupt" in csv_text


def test_directory_with_multiple_agents_and_summary(tmp_path: Path) -> None:
    inp = tmp_path / "in"
    inp.mkdir()
    for name in ("simple_agent.json", "knowledge_agent.json", "integrations_agent.json"):
        shutil.copy(FIXTURES / name, inp / name)
    out = tmp_path / "out"
    code = run_convert("--input", inp, "--output", out)
    assert code == 3
    summary = read_json(out / "migration-summary.json")
    assert summary["totals"]["converted"] == 3
    by_id = {row["Agent ID"]: row for row in summary["agents"]}
    assert by_id["synthetic-a-001"]["Complexiteit"] == "A_SIMPLE"
    assert by_id["synthetic-b-001"]["Complexiteit"] == "B_KNOWLEDGE"
    assert by_id["synthetic-c-001"]["Complexiteit"] == "C_INTEGRATIONS"
    csv_lines = (out / "migration-summary.csv").read_text(encoding="utf-8-sig").splitlines()
    assert csv_lines[0].startswith("Agent ID;Agentnaam;Eigenaar")
    assert len(csv_lines) == 4


def test_knowledge_output_has_manifest_without_file_contents(tmp_path: Path) -> None:
    out = tmp_path / "out"
    assert run_convert("--input", FIXTURES / "knowledge_agent.json", "--output", out) == 3
    agent_dir = only_agent_dir(out)
    knowledge = read_json(agent_dir / "knowledge.json")
    assert [s["kind"] for s in knowledge["sources"]] == ["file", "collection"]
    assert [f["name"] for f in knowledge["sources"][1]["files"]] == ["a.txt", "b.docx"]
    everything = "".join(p.read_text(encoding="utf-8") for p in agent_dir.iterdir())
    assert "GEHEIME-INHOUD-MAG-NIET-IN-OUTPUT" not in everything
    assert "/srv/uploads" not in everything
    assert "owner-b@example.invalid" not in everything


def test_integrations_output(tmp_path: Path) -> None:
    out = tmp_path / "out"
    assert run_convert("--input", FIXTURES / "integrations_agent.json", "--output", out) == 3
    agent_dir = only_agent_dir(out)
    tools = read_json(agent_dir / "tools.json")["tools"]
    ids = {(t["kind"], t["source_id"]) for t in tools}
    assert ("tool", "synthetic_weather_api") in ids
    assert ("action", "synthetic_export_action") in ids
    report = read_json(agent_dir / "migration-report.json")
    assert report["complexity"] == "C_INTEGRATIONS"
    assert report["deployment_readiness"] == "needs_manual_review"
    assert "meta.toolIds[0]" in report["requires_manual_review_fields"]
    agent = read_json(agent_dir / "agent.json")
    assert agent["source"]["updated_at"] == "2023-11-14T22:13:20Z"  # milliseconds handled
    assert "not-copied" not in (agent_dir / "agent.json").read_text(encoding="utf-8")


# --- exit codes ----------------------------------------------------------------------------------
@pytest.mark.parametrize(
    ("fixture", "expected"),
    [
        ("simple_agent.json", 0),
        ("knowledge_agent.json", 3),
        ("integrations_agent.json", 3),
        ("missing_name.json", 4),
        ("missing_instructions.json", 4),
        ("unknown_fields.json", 0),
        ("corrupt.json", 2),
    ],
)
def test_exit_codes(tmp_path: Path, fixture: str, expected: int) -> None:
    assert run_convert("--input", FIXTURES / fixture, "--output", tmp_path / "out") == expected


def test_missing_name_still_writes_report(tmp_path: Path) -> None:
    out = tmp_path / "out"
    assert run_convert("--input", FIXTURES / "missing_name.json", "--output", out) == 4
    agent_dir = only_agent_dir(out)
    assert agent_dir.name.startswith("agent-")
    report = read_json(agent_dir / "migration-report.json")
    assert report["deployment_readiness"] == "blocked"
    assert "name" in report["missing_required_fields"]


def test_unknown_fields_strict_mode_blocks(tmp_path: Path) -> None:
    assert run_convert("--input", FIXTURES / "unknown_fields.json", "--output", tmp_path / "o", "--strict") == 4
    report = read_json(only_agent_dir(tmp_path / "o") / "migration-report.json")
    assert {"workspace_flow", "meta.futureFeature", "params.mystery_param"} <= set(report["unsupported_fields"])


def test_mixed_valid_and_corrupt_files(tmp_path: Path) -> None:
    inp = tmp_path / "in"
    inp.mkdir()
    shutil.copy(FIXTURES / "simple_agent.json", inp)
    shutil.copy(FIXTURES / "corrupt.json", inp)
    out = tmp_path / "out"
    assert run_convert("--input", inp, "--output", out) == 2
    summary = read_json(out / "migration-summary.json")
    assert summary["totals"]["converted"] == 1
    assert summary["invalid_inputs"][0]["source"] == "corrupt.json"


def test_strict_mode_with_corrupt_file_writes_nothing(tmp_path: Path) -> None:
    inp = tmp_path / "in"
    inp.mkdir()
    shutil.copy(FIXTURES / "simple_agent.json", inp)
    shutil.copy(FIXTURES / "corrupt.json", inp)
    out = tmp_path / "out"
    assert run_convert("--input", inp, "--output", out, "--strict") == 2
    assert not out.exists()


def test_record_without_id_is_invalid_input(tmp_path: Path) -> None:
    path = write_json(tmp_path / "x.json", [make_agent(), {"name": "zonder id"}])
    assert run_convert("--input", path, "--output", tmp_path / "out") == 2


def test_missing_input_path(tmp_path: Path) -> None:
    assert run_convert("--input", tmp_path / "nope.json", "--output", tmp_path / "out") == 2


def test_invalid_cli_usage_returns_2(tmp_path: Path) -> None:
    assert run_convert("--input", FIXTURES / "simple_agent.json", "--output", tmp_path, "--format", "xlsx") == 2


def test_output_equal_to_input_rejected(tmp_path: Path) -> None:
    write_json(tmp_path / "a.json", [make_agent()])
    assert run_convert("--input", tmp_path, "--output", tmp_path) == 1


# --- dry-run, overwrite, determinism, immutability --------------------------------------------------
def test_dry_run_writes_nothing(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    out = tmp_path / "out"
    assert run_convert("--input", FIXTURES / "knowledge_agent.json", "--output", out, "--dry-run") == 3
    assert not out.exists()
    assert "DRY RUN" in capsys.readouterr().out


def test_dry_run_reports_conflicts(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    out = tmp_path / "out"
    run_convert("--input", FIXTURES / "simple_agent.json", "--output", out)
    before = tree_hash(out)
    capsys.readouterr()
    assert run_convert("--input", FIXTURES / "simple_agent.json", "--output", out, "--dry-run") == 0
    assert "require --force" in capsys.readouterr().out
    assert tree_hash(out) == before


def test_existing_output_not_overwritten_without_force(tmp_path: Path) -> None:
    out = tmp_path / "out"
    assert run_convert("--input", FIXTURES / "simple_agent.json", "--output", out) == 0
    marker = only_agent_dir(out) / "instructions.md"
    marker.write_text("handmatig aangepast", encoding="utf-8")
    assert run_convert("--input", FIXTURES / "simple_agent.json", "--output", out) == 1
    assert marker.read_text(encoding="utf-8") == "handmatig aangepast"
    assert run_convert("--input", FIXTURES / "simple_agent.json", "--output", out, "--force") == 0
    assert marker.read_text(encoding="utf-8") != "handmatig aangepast"


def test_force_refuses_to_delete_foreign_directory(tmp_path: Path) -> None:
    out = tmp_path / "out"
    slug = make_slug("Één Café-assistent — überhaupt", "synthetic-a-001")
    foreign = out / slug
    foreign.mkdir(parents=True)
    (foreign / "belangrijk.txt").write_text("niet van de converter", encoding="utf-8")
    assert run_convert("--input", FIXTURES / "simple_agent.json", "--output", out, "--force") == 1
    assert (foreign / "belangrijk.txt").exists()


def test_output_is_deterministic(tmp_path: Path) -> None:
    run_convert("--input", FIXTURES, "--output", tmp_path / "one")
    run_convert("--input", FIXTURES, "--output", tmp_path / "two")
    # run.json/REPORT.md record the run itself (folder, duration); the conversion output must be identical.
    assert tree_hash(tmp_path / "one", RUN_REPORTS) == tree_hash(tmp_path / "two", RUN_REPORTS)


def test_input_files_never_modified(tmp_path: Path) -> None:
    inp = tmp_path / "in"
    shutil.copytree(FIXTURES, inp)
    before = tree_hash(inp)
    run_convert("--input", inp, "--output", tmp_path / "out")
    run_convert("--input", inp, "--output", tmp_path / "out", "--force")
    assert tree_hash(inp) == before


# --- slugs and paths -----------------------------------------------------------------------------
@pytest.mark.parametrize("name", ["../../etc/passwd", "..\\..\\Windows", "CON", "a/b\\c:d*e?f", "😀😀", "  "])
def test_hostile_names_stay_inside_output(tmp_path: Path, name: str) -> None:
    path = write_json(tmp_path / "in.json", [make_agent(name=name)])
    out = tmp_path / "out"
    run_convert("--input", path, "--output", out)
    agent_dir = only_agent_dir(out)
    assert agent_dir.parent == out
    assert all(ch.isalnum() or ch == "-" for ch in agent_dir.name)
    assert agent_dir.name.split("-")[-1] == make_slug(None, "synthetic-simple-agent").split("-")[-1]


def test_same_name_different_ids_get_distinct_slugs(tmp_path: Path) -> None:
    path = write_json(tmp_path / "in.json", [make_agent(id="one"), make_agent(id="two")])
    out = tmp_path / "out"
    run_convert("--input", path, "--output", out)
    assert len([p for p in out.iterdir() if p.is_dir()]) == 2


def test_slug_is_stable() -> None:
    assert make_slug("Mijn Agent!", "id-1") == make_slug("Mijn Agent!", "id-1")
    assert make_slug("x" * 200, "id-1").startswith("x" * 60 + "-")


def test_csv_formula_injection_neutralised(tmp_path: Path) -> None:
    path = write_json(tmp_path / "in.json", [make_agent(name="=HYPERLINK(1)")])
    out = tmp_path / "out"
    run_convert("--input", path, "--output", out)
    assert ";'=HYPERLINK(1);" in (out / "migration-summary.csv").read_text(encoding="utf-8-sig")
