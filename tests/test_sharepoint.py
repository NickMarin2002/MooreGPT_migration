"""Tests for the ``sharepoint-upload`` dry-run (no network, no credentials)."""

from __future__ import annotations

import shutil
import subprocess
from pathlib import Path

import pytest

from mooregpt_converter.cli import main
from mooregpt_converter.config import ConfigError, Settings
from mooregpt_converter.sharepoint import LIBRARY_PLACEHOLDER, name_issues, plan_upload
from tests.conftest import FIXTURES, read_json, tree_hash, write_json


@pytest.fixture
def archive_dir(tmp_path: Path) -> Path:
    inp = tmp_path / "exports"
    inp.mkdir()
    for path in (FIXTURES / "archive").iterdir():
        if not path.name.startswith("kapot"):
            shutil.copyfile(path, inp / path.name)
    out = tmp_path / "archive"
    assert main(["archive", "--input", str(inp), "--output", str(out)]) == 0
    return out


def test_plan_lists_every_file_under_library_and_folder(archive_dir: Path) -> None:
    settings = Settings(
        sharepoint_site_url="https://example.invalid/sites/archief",
        sharepoint_library="MooreGPT Archief",
        sharepoint_folder="2025-01",
    )
    plan = plan_upload(archive_dir, settings)
    files = sorted(p.relative_to(archive_dir).as_posix() for p in archive_dir.rglob("*") if p.is_file())
    assert [item.local for item in plan.items] == files
    assert all(item.remote == f"MooreGPT Archief/2025-01/{item.local}" for item in plan.items)
    assert plan.issues == []
    assert plan.archive_complete is True


def test_defaults_without_configuration(archive_dir: Path) -> None:
    plan = plan_upload(archive_dir, Settings())
    assert plan.site_url is None
    assert plan.items[0].remote.startswith(f"{LIBRARY_PLACEHOLDER}/archive/")


def test_cli_dry_run_prints_plan_and_uploads_nothing(
    archive_dir: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("SHAREPOINT_LIBRARY", "Archief")
    before = tree_hash(archive_dir)
    assert main(["sharepoint-upload", "--archive", str(archive_dir), "--dry-run"]) == 0
    out = capsys.readouterr().out
    assert "DRY RUN - nothing is uploaded." in out
    assert "archive-manifest.json -> Archief/archive/archive-manifest.json" in out
    assert tree_hash(archive_dir) == before


def test_cli_without_dry_run_is_refused(archive_dir: Path) -> None:
    assert main(["sharepoint-upload", "--archive", str(archive_dir)]) == 1


def test_incomplete_archive_gives_exit_5(archive_dir: Path) -> None:
    report = read_json(archive_dir / "archive-run-report.json")
    report["success"] = False
    write_json(archive_dir / "archive-run-report.json", report)
    assert main(["sharepoint-upload", "--archive", str(archive_dir), "--dry-run"]) == 5


def test_invalid_names_are_reported(archive_dir: Path) -> None:
    (archive_dir / "_source-exports" / "desktop.ini").write_text("x", encoding="utf-8")
    plan = plan_upload(archive_dir, Settings(sharepoint_folder="a:b"))
    assert any("reserved name" in issue for issue in plan.issues)
    assert any("invalid character" in issue for issue in plan.issues)
    assert main(["sharepoint-upload", "--archive", str(archive_dir), "--dry-run"]) == 2


@pytest.mark.parametrize(
    ("name", "ok"),
    [("record.json", True), ("a|b", False), ("trailing.", False), (" lead", False), ("~$tmp", False), ("CON", False)],
)
def test_name_issues(name: str, ok: bool) -> None:
    assert (name_issues(name) == []) is ok


def test_not_an_archive(tmp_path: Path) -> None:
    assert main(["sharepoint-upload", "--archive", str(tmp_path), "--dry-run"]) == 2


def test_site_url_must_be_https() -> None:
    with pytest.raises(ConfigError):
        Settings.from_env({"SHAREPOINT_SITE_URL": "http://example.invalid/sites/x"})


def test_plan_never_includes_tmp_or_bak_siblings(archive_dir: Path) -> None:
    for kind in ("tmp", "bak"):
        sibling = archive_dir.with_name(f"{archive_dir.name}.{kind}-20250101T000000000000Z")
        shutil.copytree(archive_dir, sibling)
    plan = plan_upload(archive_dir, Settings())
    assert plan.items
    assert not any(".tmp-" in item.remote or ".bak-" in item.remote for item in plan.items)
    files = [p for p in archive_dir.rglob("*") if p.is_file()]
    assert len(plan.items) == len(files)


@pytest.mark.parametrize(
    "path",
    [
        "archive/archive-manifest.json",
        "archive.tmp-20250101T000000000000Z/archive-manifest.json",
        "archive.bak-20250101T000000000000Z/archive-manifest.json",
        "output.bak-20250101T000000000000Z/x.json",
    ],
)
def test_archive_folders_are_git_ignored(path: str) -> None:
    git = shutil.which("git")
    root = Path(__file__).resolve().parent.parent
    if git is None or not (root / ".git").exists():
        pytest.skip("git or repository not available")
    result = subprocess.run(  # noqa: S603 - fixed arguments, no shell
        [git, "check-ignore", "--no-index", "-q", path], cwd=root, check=False
    )
    assert result.returncode == 0, f"{path} is not ignored by .gitignore"
