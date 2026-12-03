"""Tests for ``validate-archive`` and ``prepare-migration``."""

from __future__ import annotations

import csv
import io
import shutil
from pathlib import Path

import pytest

from mooregpt_converter.cli import main
from mooregpt_converter.writer import make_slug
from tests.conftest import FIXTURES, read_json, tree_hash, write_json

ARCHIVE_FIXTURES = FIXTURES / "archive"
BULK = "models-export-1735600000.json"


@pytest.fixture
def archive_dir(tmp_path: Path) -> Path:
    inp = tmp_path / "exports"
    inp.mkdir()
    for path in ARCHIVE_FIXTURES.iterdir():
        if not path.name.startswith("kapot"):
            shutil.copyfile(path, inp / path.name)
    out = tmp_path / "archive"
    assert main(["archive", "--input", str(inp), "--output", str(out)]) == 0
    return out


def validate(archive: Path) -> int:
    return main(["validate-archive", "--archive", str(archive)])


def prepare(archive: Path, agent_id: str, output: Path, *extra: str) -> int:
    return main(
        ["prepare-migration", "--archive", str(archive), "--agent-id", agent_id, "--output", str(output), *extra]
    )


def folder(archive: Path, key: str) -> Path:
    return archive / make_slug(key, key)


# --- validate-archive --------------------------------------------------------------------------------
def test_valid_archive_passes_and_is_not_modified(archive_dir: Path) -> None:
    before = tree_hash(archive_dir)
    assert validate(archive_dir) == 0
    assert tree_hash(archive_dir) == before


def test_tampered_agent_file_fails(archive_dir: Path, capsys: pytest.CaptureFixture[str]) -> None:
    path = folder(archive_dir, "archief-alpha") / "normalized" / "instructions.md"
    path.write_text("gewijzigd", encoding="utf-8")
    assert validate(archive_dir) == 5
    assert "normalized/instructions.md: checksum mismatch" in capsys.readouterr().out


def test_tampered_source_export_copy_fails(archive_dir: Path) -> None:
    (archive_dir / "_source-exports" / BULK).write_bytes(b"[]")
    assert validate(archive_dir) == 5


def test_extra_and_missing_files_fail(archive_dir: Path, capsys: pytest.CaptureFixture[str]) -> None:
    (folder(archive_dir, "archief-alpha") / "extra.txt").write_text("x", encoding="utf-8")
    (folder(archive_dir, "archief-inactief") / "metadata.json").unlink()
    assert validate(archive_dir) == 5
    out = capsys.readouterr().out
    assert "extra.txt: file is not listed in checksum.json" in out
    assert "metadata.json: file is missing" in out


def test_missing_agent_folder_fails(archive_dir: Path) -> None:
    shutil.rmtree(folder(archive_dir, "archief-beta"))
    assert validate(archive_dir) == 5


def test_unlisted_agent_folder_fails(archive_dir: Path, capsys: pytest.CaptureFixture[str]) -> None:
    shutil.copytree(folder(archive_dir, "archief-alpha"), archive_dir / "kopie-agent")
    assert validate(archive_dir) == 5
    assert "kopie-agent: agent folder is not in the manifest" in capsys.readouterr().out


def test_manifest_csv_mismatch_fails(archive_dir: Path) -> None:
    path = archive_dir / "archive-manifest.csv"
    text = path.read_bytes().decode("utf-8-sig")
    rows = list(csv.DictReader(io.StringIO(text), delimiter=";"))
    buffer = io.StringIO()
    writer = csv.DictWriter(buffer, fieldnames=list(rows[0]), delimiter=";", lineterminator="\n")
    writer.writeheader()
    writer.writerows(rows[:-1])
    path.write_bytes(b"\xef\xbb\xbf" + buffer.getvalue().encode("utf-8"))
    assert validate(archive_dir) == 5


def test_count_mismatch_in_run_report_fails(archive_dir: Path, capsys: pytest.CaptureFixture[str]) -> None:
    report = read_json(archive_dir / "archive-run-report.json")
    report["expected_agents"] = 173
    write_json(archive_dir / "archive-run-report.json", report)
    assert validate(archive_dir) == 5
    assert "expected_agents (173) != archived_agents (4)" in capsys.readouterr().out


def test_archive_with_failed_source_fails_validation(tmp_path: Path) -> None:
    out = tmp_path / "archive"
    inp = tmp_path / "exports"
    shutil.copytree(ARCHIVE_FIXTURES, inp)
    assert main(["archive", "--input", str(inp), "--output", str(out)]) == 2
    assert validate(out) == 5


def test_not_an_archive_is_invalid_input(tmp_path: Path) -> None:
    assert validate(tmp_path) == 2


# --- prepare-migration -------------------------------------------------------------------------------
def test_prepare_migration_converts_original_record(archive_dir: Path, tmp_path: Path) -> None:
    before = tree_hash(archive_dir)
    out = tmp_path / "converted"
    assert prepare(archive_dir, "archief-alpha", out) == 0
    agents = [p for p in out.iterdir() if p.is_dir()]
    assert len(agents) == 1
    record = read_json(folder(archive_dir, "archief-alpha") / "original" / "record.json")
    assert (agents[0] / "instructions.md").read_text(encoding="utf-8") == record["params"]["system"]
    report = read_json(agents[0] / "migration-report.json")
    assert report["source_agent_id"] == "archief-alpha"
    assert report["source_file"] == "archief-alpha-1735600100.json[0]"
    assert tree_hash(archive_dir) == before


def test_prepare_migration_uses_primary_version(archive_dir: Path, tmp_path: Path) -> None:
    out = tmp_path / "converted"
    prepare(archive_dir, "archief-beta", out)
    agent = next(p for p in out.iterdir() if p.is_dir())
    assert (agent / "instructions.md").read_text(encoding="utf-8") == "Nieuwe versie van de instructies."


def test_prepare_migration_stops_on_checksum_mismatch(archive_dir: Path, tmp_path: Path) -> None:
    record = folder(archive_dir, "archief-alpha") / "original" / "record.json"
    record.write_bytes(record.read_bytes().replace(b"Archief Alpha", b"Archief Gamma"))
    out = tmp_path / "converted"
    assert prepare(archive_dir, "archief-alpha", out) == 5
    assert not out.exists()


def test_prepare_migration_stops_on_source_export_mismatch(archive_dir: Path, tmp_path: Path) -> None:
    (archive_dir / "_source-exports" / BULK).write_bytes(b"[]")
    out = tmp_path / "converted"
    assert prepare(archive_dir, "archief-alpha", out) == 5
    assert not out.exists()


def test_prepare_migration_unknown_agent(archive_dir: Path, tmp_path: Path) -> None:
    assert prepare(archive_dir, "bestaat-niet", tmp_path / "converted") == 2


def test_prepare_migration_refuses_output_inside_archive(archive_dir: Path) -> None:
    before = tree_hash(archive_dir)
    assert prepare(archive_dir, "archief-alpha", archive_dir / "converted") == 1
    assert tree_hash(archive_dir) == before


def test_prepare_migration_record_without_id_is_invalid(archive_dir: Path, tmp_path: Path) -> None:
    key = read_json(archive_dir / "archive-run-report.json")["missing_ids"][0]["archive_key"]
    assert prepare(archive_dir, key, tmp_path / "converted") == 2


def test_prepare_migration_dry_run_writes_nothing(archive_dir: Path, tmp_path: Path) -> None:
    out = tmp_path / "converted"
    assert prepare(archive_dir, "archief-alpha", out, "--dry-run") == 0
    assert not out.exists()
