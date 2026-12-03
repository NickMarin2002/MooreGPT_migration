"""Verify an archive afterwards (checksums and counts) and read agents back from it.

These functions only read the archive; they never modify it.
"""

from __future__ import annotations

import csv
import io
import json
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from mooregpt_converter.archive import (
    MANIFEST_CSV,
    MANIFEST_JSON,
    METADATA_FILE,
    ORIGINAL_DIR,
    RECORD_FILE,
    RUN_REPORT_FILE,
    SOURCE_EXPORTS_DIR,
    SOURCE_REF_FILE,
)
from mooregpt_converter.checksums import load_checksum_file, sha256_file, verify_checksum_file
from mooregpt_converter.models import SourceRecord
from mooregpt_converter.parsing import InputError
from mooregpt_converter.writer import OutputError, safe_child


@dataclass
class ArchiveCheck:
    """Outcome of ``validate-archive``. ``ok`` only when there are no problems."""

    agents_checked: int = 0
    problems: list[str] = field(default_factory=list)

    @property
    def ok(self) -> bool:
        return not self.problems


def _read_json(path: Path) -> Any:
    return json.loads(path.read_text(encoding="utf-8"))


def load_manifest(archive_dir: Path) -> list[dict[str, Any]]:
    """Rows of ``archive-manifest.json``. Raises InputError when this is not an archive."""
    path = archive_dir / MANIFEST_JSON
    if not archive_dir.is_dir() or not path.is_file():
        raise InputError(f"Not an archive (no {MANIFEST_JSON}): {archive_dir}")
    try:
        rows = _read_json(path).get("agents")
    except (ValueError, AttributeError) as exc:
        raise InputError(f"{MANIFEST_JSON} is not valid: {exc}") from exc
    if not isinstance(rows, list):
        raise InputError(f"{MANIFEST_JSON} has no 'agents' list")
    return [row for row in rows if isinstance(row, dict)]


def find_agent(rows: list[dict[str, Any]], agent_id: str) -> dict[str, Any]:
    """Manifest row for an agent ID or generated archive key (``noid-...``)."""
    for row in rows:
        if agent_id in (row.get("agent_id"), row.get("archive_key")):
            return row
    raise InputError(f"Agent {agent_id!r} is not in the archive manifest")


def _agent_folder(archive_dir: Path, row: dict[str, Any]) -> Path:
    try:
        return safe_child(archive_dir, str(row.get("archive_path", "")))
    except OutputError as exc:
        raise InputError(f"Manifest contains an unsafe archive_path: {exc}") from exc


def verify_agent(archive_dir: Path, row: dict[str, Any]) -> list[str]:
    """Checksums of one agent folder, the manifest hash and the referenced source exports."""
    folder = _agent_folder(archive_dir, row)
    problems = verify_checksum_file(folder)
    if problems:
        return problems
    checksums = load_checksum_file(folder)
    record_hash = checksums["files"].get(f"{ORIGINAL_DIR}/{RECORD_FILE}")
    if record_hash != row.get("sha256"):
        problems.append(f"{folder.name}: manifest sha256 differs from {ORIGINAL_DIR}/{RECORD_FILE}")
    sources = safe_child(archive_dir, SOURCE_EXPORTS_DIR)
    for source in checksums.get("source_exports", []):
        name = str(source.get("filename", ""))
        try:
            copy = safe_child(sources, name)
        except OutputError:
            problems.append(f"{folder.name}: unsafe source export name {name!r}")
            continue
        if not copy.is_file():
            problems.append(f"{folder.name}: source export {name} is missing from {SOURCE_EXPORTS_DIR}/")
        elif sha256_file(copy) != source.get("sha256"):
            problems.append(f"{folder.name}: source export {name} checksum mismatch")
    return problems


def _csv_keys(path: Path) -> list[str]:
    text = path.read_bytes().decode("utf-8-sig")
    return [row.get("archive_key", "") for row in csv.DictReader(io.StringIO(text), delimiter=";")]


def validate_archive(archive_dir: Path) -> ArchiveCheck:
    """Verify every checksum and the counts in the run report, manifest JSON/CSV and on disk."""
    rows = load_manifest(archive_dir)
    check = ArchiveCheck()
    check.problems += verify_checksum_file(archive_dir / SOURCE_EXPORTS_DIR)
    for row in rows:
        check.problems += verify_agent(archive_dir, row)
        check.agents_checked += 1

    keys = [str(row.get("archive_key")) for row in rows]
    if len(set(keys)) != len(keys):
        check.problems.append("Manifest contains duplicate archive keys")
    paths = {str(row.get("archive_path")) for row in rows}
    on_disk = {p.name for p in archive_dir.iterdir() if p.is_dir() and (p / METADATA_FILE).is_file()}
    check.problems += [f"{name}: agent folder is not in the manifest" for name in sorted(on_disk - paths)]

    csv_path = archive_dir / MANIFEST_CSV
    if not csv_path.is_file():
        check.problems.append(f"{MANIFEST_CSV} is missing")
    elif sorted(_csv_keys(csv_path)) != sorted(keys):
        check.problems.append(f"{MANIFEST_CSV} does not list the same agents as {MANIFEST_JSON}")

    report_path = archive_dir / RUN_REPORT_FILE
    if not report_path.is_file():
        check.problems.append(f"{RUN_REPORT_FILE} is missing")
        return check
    report = _read_json(report_path)
    expected, archived = report.get("expected_agents"), report.get("archived_agents")
    if archived != len(rows):
        check.problems.append(f"Run report says {archived} archived agent(s), manifest lists {len(rows)}")
    if expected != archived:
        check.problems.append(f"Run report: expected_agents ({expected}) != archived_agents ({archived})")
    if report.get("failed") != 0:
        check.problems.append(f"Run report lists {report.get('failed')} failure(s)")
    return check


def load_original_record(archive_dir: Path, row: dict[str, Any]) -> SourceRecord:
    """The primary original record of an agent, with its first source location."""
    original = safe_child(_agent_folder(archive_dir, row), ORIGINAL_DIR)
    data = json.loads((original / RECORD_FILE).read_bytes().decode("utf-8"))
    first = _read_json(original / SOURCE_REF_FILE)["primary_source"]
    return SourceRecord(data, Path(str(first["filename"])), int(first["index"]))
