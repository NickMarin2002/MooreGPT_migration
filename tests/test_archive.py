"""Tests for the ``archive`` command. All data is synthetic (tests/fixtures/archive)."""

from __future__ import annotations

import csv
import hashlib
import io
import shutil
from pathlib import Path
from typing import Any

import pytest

from mooregpt_converter import archive as archive_module
from mooregpt_converter.archive import canonical_record_bytes
from mooregpt_converter.checksums import verify_checksum_file
from mooregpt_converter.cli import main
from mooregpt_converter.mapping import epoch_to_iso
from mooregpt_converter.writer import make_slug
from tests.conftest import FIXTURES, make_agent, read_json, tree_hash, write_json

ARCHIVE_FIXTURES = FIXTURES / "archive"
BROKEN = "kapot-1735600300.json"
BULK = "models-export-1735600000.json"


def copy_exports(tmp_path: Path, include_broken: bool = True) -> Path:
    inp = tmp_path / "exports"
    inp.mkdir()
    for path in ARCHIVE_FIXTURES.iterdir():
        if include_broken or path.name != BROKEN:
            shutil.copyfile(path, inp / path.name)
    return inp


def run_archive(*args: str | Path) -> int:
    return main(["archive", *[str(a) for a in args]])


def agent_dir(out: Path, key: str) -> Path:
    return out / make_slug(key, key)


def noid_key(out: Path) -> str:
    report = read_json(out / "archive-run-report.json")
    assert len(report["missing_ids"]) == 1
    key: str = report["missing_ids"][0]["archive_key"]
    return key


@pytest.fixture
def archived(tmp_path: Path) -> tuple[Path, Path]:
    """A successful archive run without the broken file: (input dir, archive dir)."""
    inp = copy_exports(tmp_path, include_broken=False)
    out = tmp_path / "archive"
    assert run_archive("--input", inp, "--output", out) == 0
    return inp, out


# --- counting --------------------------------------------------------------------------------------
def test_counts_unique_agents_not_records(archived: tuple[Path, Path]) -> None:
    _, out = archived
    report = read_json(out / "archive-run-report.json")
    # bulk: alpha, beta(old), noid, inactive; singles: alpha (identical), beta (different)
    assert report["total_records"] == 6
    assert report["unique_agents"] == 4
    assert report["expected_agents"] == 4
    assert report["archived_agents"] == 4
    assert report["variants"] == 1
    assert report["identical_duplicate_records"] == 1
    assert report["total_records"] == report["unique_agents"] + report["variants"] + 1
    assert report["failed"] == 0
    assert report["success"] is True
    assert report["archived_at"] == "2025-01-01T00:00:00Z"
    assert report["converter_version"]
    assert [d["agent_id"] for d in report["duplicate_ids"]] == ["archief-beta"]
    assert [d["archive_key"] for d in report["identical_duplicates"]] == ["archief-alpha"]


def test_broken_file_is_failed_but_copied(tmp_path: Path) -> None:
    inp = copy_exports(tmp_path)
    out = tmp_path / "archive"
    assert run_archive("--input", inp, "--output", out) == 2
    report = read_json(out / "archive-run-report.json")
    assert report["success"] is False
    assert report["failed"] == 1
    assert report["failures"][0]["kind"] == "source_export"
    assert report["failures"][0]["name"] == BROKEN
    assert report["archived_agents"] == report["expected_agents"] == 4
    assert (out / "_source-exports" / BROKEN).read_bytes() == (inp / BROKEN).read_bytes()
    statuses = {e["filename"]: e["status"] for e in report["source_exports"]}
    assert statuses[BROKEN] == "failed"


def test_write_failure_counts_as_failed_exit_5(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    inp = copy_exports(tmp_path, include_broken=False)
    out = tmp_path / "archive"
    original = archive_module.write_agent_folder

    def flaky(root: Path, agent: Any, timestamp: str, exports: Any) -> Path:
        if agent.key == "archief-alpha":
            raise OSError("disk full (simulated)")
        return original(root, agent, timestamp, exports)

    monkeypatch.setattr(archive_module, "write_agent_folder", flaky)
    assert run_archive("--input", inp, "--output", out) == 5
    report = read_json(out / "archive-run-report.json")
    assert report["expected_agents"] == 4
    assert report["archived_agents"] == 3
    assert report["failed"] == 1
    assert report["failures"][0] == {"kind": "agent", "name": "archief-alpha", "reason": "disk full (simulated)"}
    assert report["success"] is False


# --- per-agent content -----------------------------------------------------------------------------
def test_agent_folder_layout_and_checksums(archived: tuple[Path, Path]) -> None:
    inp, out = archived
    folder = agent_dir(out, "archief-alpha")
    names = sorted(p.relative_to(folder).as_posix() for p in folder.rglob("*") if p.is_file())
    assert names == [
        "checksum.json",
        "metadata.json",
        "migration-report.json",
        "normalized/agent.json",
        "normalized/conversation-starters.json",
        "normalized/instructions.md",
        "normalized/knowledge.json",
        "normalized/tools.json",
        "original/record.json",
        "original/source.json",
    ]
    assert verify_checksum_file(folder) == []
    checksums = read_json(folder / "checksum.json")
    sources = {s["filename"]: s["sha256"] for s in checksums["source_exports"]}
    for name, digest in sources.items():
        assert hashlib.sha256((inp / name).read_bytes()).hexdigest() == digest
    assert set(sources) == {BULK, "archief-alpha-1735600100.json"}


def test_original_record_is_canonical_and_complete(archived: tuple[Path, Path]) -> None:
    inp, out = archived
    bulk = read_json(inp / BULK)
    folder = agent_dir(out, "archief-alpha")
    assert (folder / "original" / "record.json").read_bytes() == canonical_record_bytes(bulk[0])
    refs = read_json(folder / "original" / "source.json")["primary"]["sources"]
    assert {(r["filename"], r["index"]) for r in refs} == {(BULK, 0), ("archief-alpha-1735600100.json", 0)}


def test_duplicate_id_keeps_all_versions_newest_primary(archived: tuple[Path, Path]) -> None:
    inp, out = archived
    folder = agent_dir(out, "archief-beta")
    primary = read_json(folder / "original" / "record.json")
    assert primary["params"]["system"] == "Nieuwe versie van de instructies."
    variants = list((folder / "original" / "variants").iterdir())
    assert len(variants) == 1
    assert read_json(variants[0])["params"]["system"] == "Oude versie van de instructies."
    source = read_json(folder / "original" / "source.json")
    assert source["primary"]["sources"][0]["filename"] == "archief-beta-1735600200.json"
    assert source["variants"][0]["sources"][0] == {
        "filename": BULK,
        "index": 1,
        "file_sha256": hashlib.sha256((inp / BULK).read_bytes()).hexdigest(),
    }
    assert read_json(folder / "metadata.json")["variants"] == 1
    assert verify_checksum_file(folder) == []


def test_identical_duplicate_not_stored_as_variant(archived: tuple[Path, Path]) -> None:
    _, out = archived
    assert not (agent_dir(out, "archief-alpha") / "original" / "variants").exists()


def test_record_without_id_is_archived_under_generated_key(archived: tuple[Path, Path]) -> None:
    inp, out = archived
    key = noid_key(out)
    assert key.startswith("noid-")
    assert len(key) == len("noid-") + 8
    folder = agent_dir(out, key)
    metadata = read_json(folder / "metadata.json")
    assert metadata["archive_key"] == key
    assert metadata["source_agent_id"] is None
    assert metadata["source_agent_name"] == "Agent zonder ID"
    record = read_json(folder / "original" / "record.json")
    assert "id" not in record  # original stays exactly as exported
    assert record == read_json(inp / BULK)[2]
    report = read_json(folder / "migration-report.json")
    assert "missing_id" in {w["code"] for w in report["warnings"]}


def test_blocked_agent_is_archived_successfully(archived: tuple[Path, Path]) -> None:
    _, out = archived
    metadata = read_json(agent_dir(out, "archief-inactief") / "metadata.json")
    assert metadata["deployment_readiness"] == "blocked"
    assert metadata["migration_status"] == "blocked"
    assert metadata["is_active"] is False
    assert read_json(out / "archive-run-report.json")["archived_agents"] == 4


def test_metadata_fields(archived: tuple[Path, Path]) -> None:
    _, out = archived
    metadata = read_json(agent_dir(out, "archief-alpha") / "metadata.json")
    assert metadata["archive_schema_version"] == "1.0"
    assert metadata["source_system"] == "MooreGPT"
    assert metadata["source_agent_id"] == "archief-alpha"
    assert metadata["owner"] == "Test Eigenaar"
    assert metadata["exported_at"] == "2024-12-30T23:08:20Z"  # first source: archief-alpha-1735600100.json
    assert metadata["archived_at"] == "2025-01-01T00:00:00Z"
    assert metadata["source_format"] == "open-webui-models-export (json-array)"
    assert metadata["complexity"] == "A_SIMPLE"
    assert metadata["migration_status"] == "converted_ready_for_deployment"
    assert metadata["last_used"] is None


def test_no_email_outside_original_records(archived: tuple[Path, Path]) -> None:
    _, out = archived
    for path in out.rglob("*"):
        if path.is_file() and "original" not in path.parts and "_source-exports" not in path.parts:
            assert "owner@example.invalid" not in path.read_text(encoding="utf-8-sig"), path


# --- manifest ----------------------------------------------------------------------------------------
def manifest_csv_rows(out: Path) -> list[dict[str, str]]:
    raw = (out / "archive-manifest.csv").read_bytes()
    assert raw.startswith(b"\xef\xbb\xbf")
    return list(csv.DictReader(io.StringIO(raw.decode("utf-8-sig")), delimiter=";"))


def test_manifest_json_and_csv(archived: tuple[Path, Path]) -> None:
    _, out = archived
    manifest = read_json(out / "archive-manifest.json")
    rows = manifest_csv_rows(out)
    assert manifest["agent_count"] == len(manifest["agents"]) == len(rows) == 4
    alpha = next(r for r in rows if r["agent_id"] == "archief-alpha")
    folder = agent_dir(out, "archief-alpha")
    assert alpha["archive_path"] == folder.name
    assert alpha["sha256"] == hashlib.sha256((folder / "original" / "record.json").read_bytes()).hexdigest()
    assert alpha["runs_30d"] == alpha["unique_users_30d"] == alpha["last_used"] == ""
    for column in (
        "agent_id",
        "agent_name",
        "owner",
        "archive_path",
        "source_filename",
        "sha256",
        "complexity",
        "archived_at",
        "migration_status",
        "last_used",
        "runs_30d",
        "unique_users_30d",
    ):
        assert column in alpha
    noid_row = next(r for r in rows if r["archive_key"].startswith("noid-"))
    assert noid_row["agent_id"] == ""


def test_usage_file_fills_manifest(tmp_path: Path) -> None:
    inp = copy_exports(tmp_path, include_broken=False)
    usage = tmp_path / "usage.csv"
    usage.write_text(
        "Agent ID;Laatst gebruikt;Runs 30d;Unieke gebruikers 30d\narchief-alpha;2024-12-20;42;7\n", encoding="utf-8"
    )
    out = tmp_path / "archive"
    assert run_archive("--input", inp, "--output", out, "--usage-file", usage) == 0
    alpha = next(r for r in manifest_csv_rows(out) if r["agent_id"] == "archief-alpha")
    assert (alpha["last_used"], alpha["runs_30d"], alpha["unique_users_30d"]) == ("2024-12-20", "42", "7")
    metadata = read_json(agent_dir(out, "archief-alpha") / "metadata.json")
    assert (metadata["last_used"], metadata["runs_30d"], metadata["unique_users_30d"]) == ("2024-12-20", 42, 7)


# --- safety ------------------------------------------------------------------------------------------
def test_source_exports_never_modified_and_copied_byte_identical(tmp_path: Path) -> None:
    inp = copy_exports(tmp_path)
    before = tree_hash(inp)
    out = tmp_path / "archive"
    run_archive("--input", inp, "--output", out)
    assert tree_hash(inp) == before
    copies = out / "_source-exports"
    for path in inp.iterdir():
        assert (copies / path.name).read_bytes() == path.read_bytes()
    assert verify_checksum_file(copies) == []


def test_refuses_output_inside_input(tmp_path: Path) -> None:
    inp = copy_exports(tmp_path, include_broken=False)
    before = tree_hash(inp)
    assert run_archive("--input", inp, "--output", inp / "archive") == 1
    assert run_archive("--input", inp / BULK, "--output", inp / "archive") == 1
    assert tree_hash(inp) == before


def test_refuses_input_inside_output(tmp_path: Path) -> None:
    inp = copy_exports(tmp_path, include_broken=False)
    assert run_archive("--input", inp, "--output", tmp_path) == 1


def test_refuses_existing_archive_without_force(archived: tuple[Path, Path]) -> None:
    inp, out = archived
    before = tree_hash(out)
    assert run_archive("--input", inp, "--output", out) == 1
    assert tree_hash(out) == before


def test_force_replaces_previous_archive_deterministically(archived: tuple[Path, Path]) -> None:
    inp, out = archived
    before = tree_hash(out)
    assert run_archive("--input", inp, "--output", out, "--force") == 0
    assert tree_hash(out) == before


def test_force_refuses_directory_that_is_not_an_archive(tmp_path: Path) -> None:
    inp = copy_exports(tmp_path, include_broken=False)
    out = tmp_path / "other"
    out.mkdir()
    (out / "important.txt").write_text("keep me", encoding="utf-8")
    assert run_archive("--input", inp, "--output", out, "--force") == 1
    assert (out / "important.txt").read_text(encoding="utf-8") == "keep me"


def test_force_refuses_archive_with_foreign_files(archived: tuple[Path, Path]) -> None:
    inp, out = archived
    (out / "notes.txt").write_text("keep me", encoding="utf-8")
    assert run_archive("--input", inp, "--output", out, "--force") == 1
    assert (out / "notes.txt").exists()


def test_missing_input_is_invalid(tmp_path: Path) -> None:
    assert run_archive("--input", tmp_path / "nope", "--output", tmp_path / "archive") == 2


# --- atomic --force ----------------------------------------------------------------------------------
def siblings(out: Path, kind: str) -> list[Path]:
    return sorted(out.parent.glob(f"{out.name}.{kind}-*"))


def test_first_run_leaves_no_temporary_folder(archived: tuple[Path, Path]) -> None:
    _, out = archived
    assert siblings(out, "tmp") == []
    assert siblings(out, "bak") == []


def test_force_keeps_previous_archive_as_backup(archived: tuple[Path, Path]) -> None:
    inp, out = archived
    before = tree_hash(out)
    (inp / "extra-1735700000.json").write_text(
        '[{"id": "archief-extra", "name": "Extra", "params": {"system": "x"}}]', encoding="utf-8"
    )
    assert run_archive("--input", inp, "--output", out, "--force") == 0
    backups = siblings(out, "bak")
    assert len(backups) == 1
    assert tree_hash(backups[0]) == before
    assert read_json(out / "archive-run-report.json")["archived_agents"] == 5
    assert siblings(out, "tmp") == []
    assert main(["validate-archive", "--archive", str(out)]) == 0


def test_force_run_failing_halfway_leaves_old_archive_unchanged(
    archived: tuple[Path, Path], monkeypatch: pytest.MonkeyPatch
) -> None:
    inp, out = archived
    before = tree_hash(out)
    original = archive_module.write_agent_folder

    def flaky(root: Path, agent: Any, timestamp: str, exports: Any) -> Path:
        if agent.key == "archief-beta":
            raise OSError("disk full (simulated)")
        return original(root, agent, timestamp, exports)

    monkeypatch.setattr(archive_module, "write_agent_folder", flaky)
    assert run_archive("--input", inp, "--output", out, "--force") == 5
    assert tree_hash(out) == before
    assert siblings(out, "bak") == []
    staged = siblings(out, "tmp")
    assert len(staged) == 1  # kept for inspection, not promoted
    assert read_json(staged[0] / "archive-run-report.json")["success"] is False


def test_force_run_crashing_leaves_old_archive_unchanged(
    archived: tuple[Path, Path], monkeypatch: pytest.MonkeyPatch
) -> None:
    inp, out = archived
    before = tree_hash(out)
    calls = {"n": 0}
    original = archive_module.write_agent_folder

    def crash(root: Path, agent: Any, timestamp: str, exports: Any) -> Path:
        calls["n"] += 1
        if calls["n"] == 2:
            raise RuntimeError("unexpected crash (simulated)")
        return original(root, agent, timestamp, exports)

    monkeypatch.setattr(archive_module, "write_agent_folder", crash)
    assert run_archive("--input", inp, "--output", out, "--force") == 1
    assert tree_hash(out) == before
    assert siblings(out, "bak") == []


def test_force_with_unreadable_source_is_not_promoted(archived: tuple[Path, Path]) -> None:
    inp, out = archived
    before = tree_hash(out)
    shutil.copyfile(ARCHIVE_FIXTURES / BROKEN, inp / BROKEN)
    assert run_archive("--input", inp, "--output", out, "--force") == 2
    assert tree_hash(out) == before
    assert siblings(out, "bak") == []


# --- exported_at -------------------------------------------------------------------------------------
def test_exported_at_comes_from_primary_records_newest_export(tmp_path: Path) -> None:
    agent = make_agent(id="tijd-agent")
    inp = tmp_path / "exports"
    older = write_json(inp / "a-tijd-agent-1735600000000.json", [agent])  # alphabetically first, older
    newer = write_json(inp / "models-export-1735700000000.json", [agent])
    out = tmp_path / "archive"
    assert run_archive("--input", inp, "--output", out) == 0
    metadata = read_json(agent_dir(out, "tijd-agent") / "metadata.json")
    assert metadata["exported_at"] == epoch_to_iso(1735700000000)
    assert metadata["exported_at_source"] == "filename"
    assert metadata["primary_source"]["filename"] == newer.name
    assert {s["filename"] for s in metadata["source_files"]} == {older.name, newer.name}
    row = read_json(out / "archive-manifest.json")["agents"][0]
    assert row["source_filename"] == newer.name


def test_exported_at_follows_primary_version_not_newest_file(tmp_path: Path) -> None:
    inp = tmp_path / "exports"
    # The older export holds the newer version (higher updated_at), so it is primary.
    write_json(inp / "models-export-1735600000000.json", [make_agent(id="tijd-agent", updated_at=1_700_009_000)])
    write_json(inp / "tijd-agent-1735700000000.json", [make_agent(id="tijd-agent", updated_at=1_700_000_000)])
    out = tmp_path / "archive"
    assert run_archive("--input", inp, "--output", out) == 0
    metadata = read_json(agent_dir(out, "tijd-agent") / "metadata.json")
    assert metadata["exported_at"] == epoch_to_iso(1735600000000)
    assert metadata["primary_source"]["filename"] == "models-export-1735600000000.json"
    assert metadata["variants"] == 1


def test_exported_at_null_without_timestamp_in_name(tmp_path: Path) -> None:
    inp = tmp_path / "exports"
    write_json(inp / "handmatige-export.json", [make_agent(id="tijd-agent")])
    out = tmp_path / "archive"
    assert run_archive("--input", inp, "--output", out) == 0
    metadata = read_json(agent_dir(out, "tijd-agent") / "metadata.json")
    assert metadata["exported_at"] is None
    assert metadata["exported_at_source"] is None


def test_promotion_failure_restores_previous_archive(
    archived: tuple[Path, Path], monkeypatch: pytest.MonkeyPatch
) -> None:
    inp, out = archived
    before = tree_hash(out)
    real_rename = Path.rename

    def refuse_staging(self: Path, target: Any) -> Any:
        if ".tmp-" in self.name:
            raise PermissionError("access denied (simulated)")
        return real_rename(self, target)

    monkeypatch.setattr(Path, "rename", refuse_staging)
    monkeypatch.setattr(archive_module, "RENAME_FIRST_DELAY_SECONDS", 0.0)
    assert run_archive("--input", inp, "--output", out, "--force") == 1
    assert tree_hash(out) == before
    assert siblings(out, "bak") == []
    assert len(siblings(out, "tmp")) == 1


def test_rename_retries_transient_permission_error(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    source = tmp_path / "a"
    source.mkdir()
    real_rename = Path.rename
    calls = {"n": 0}

    def flaky(self: Path, target: Any) -> Any:
        calls["n"] += 1
        if calls["n"] < 3:
            raise PermissionError("busy (simulated)")
        return real_rename(self, target)

    monkeypatch.setattr(Path, "rename", flaky)
    monkeypatch.setattr(archive_module, "RENAME_FIRST_DELAY_SECONDS", 0.0)
    archive_module.rename_with_retry(source, tmp_path / "b")
    assert (tmp_path / "b").is_dir()
    assert calls["n"] == 3
