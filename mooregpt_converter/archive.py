"""Archive ALL MooreGPT agents into a restorable, checksummed folder structure.

Unlike ``convert``, the archive never drops anything:

* every export file is copied byte-identically to ``_source-exports/``, including unreadable ones;
* the same agent ID with *different* content is kept as variants (newest ``updated_at`` primary);
* the same agent with *identical* content (e.g. bulk and single export) is archived once and
  recorded as an identical duplicate;
* a record without an ID is archived under a generated key ``noid-<8 hex of the record hash>``.

Archiving and migration status are separate: a ``blocked`` agent is still archived successfully.
Only an unreadable export file or a write/checksum failure counts as ``failed``.
"""

from __future__ import annotations

import json
import logging
import re
import shutil
import time
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from mooregpt_converter import __version__, reporting
from mooregpt_converter.checksums import (
    CHECKSUM_FILE,
    checksum_document,
    sha256_bytes,
    sha256_file,
    verify_checksum_file,
)
from mooregpt_converter.classification import finalize
from mooregpt_converter.config import Settings
from mooregpt_converter.exit_codes import ExitCode, most_severe
from mooregpt_converter.mapping import epoch_to_iso
from mooregpt_converter.models import ConvertedAgent, SourceRecord, UsageInfo
from mooregpt_converter.parsing import InputError, discover_input_files, parse_json_bytes, records_from_document
from mooregpt_converter.pipeline import conversion_timestamp, convert_records, updated_at_of
from mooregpt_converter.usage import SelectionCriteria, apply_selection, load_usage_csv
from mooregpt_converter.writer import AGENT_FILES, OutputError, agent_files, dump_json, make_slug, safe_child

logger = logging.getLogger(__name__)

ARCHIVE_SCHEMA_VERSION = "1.0"
SOURCE_SYSTEM = "MooreGPT"
SOURCE_FORMAT = "open-webui-models-export"

SOURCE_EXPORTS_DIR = "_source-exports"
RUN_REPORT_FILE = "archive-run-report.json"
MANIFEST_JSON = "archive-manifest.json"
MANIFEST_CSV = "archive-manifest.csv"
METADATA_FILE = "metadata.json"
REPORT_FILE = "migration-report.json"
ORIGINAL_DIR = "original"
NORMALIZED_DIR = "normalized"
VARIANTS_DIR = "variants"
RECORD_FILE = "record.json"
SOURCE_REF_FILE = "source.json"
NORMALIZED_FILES: tuple[str, ...] = tuple(name for name in AGENT_FILES if name != REPORT_FILE)
TOP_LEVEL_FILES: frozenset[str] = frozenset({RUN_REPORT_FILE, MANIFEST_JSON, MANIFEST_CSV})

MANIFEST_COLUMNS: tuple[str, ...] = (
    "agent_id",
    "archive_key",
    "agent_name",
    "owner",
    "archive_path",
    "source_filename",
    "source_sha256",
    "sha256",
    "complexity",
    "deployment_readiness",
    "migration_status",
    "is_active",
    "variants",
    "archived_at",
    "last_used",
    "runs_30d",
    "unique_users_30d",
)

_EXPORT_TIMESTAMP_RE = re.compile(r"-(\d{10,19})\.json$", re.IGNORECASE)


def export_timestamp(filename: str) -> str | None:
    """Export time from an Open WebUI file name (``models-export-<ms>.json``, ``<id>-<ms>.json``)."""
    match = _EXPORT_TIMESTAMP_RE.search(filename)
    return epoch_to_iso(int(match.group(1))) if match else None


# --- data structures -----------------------------------------------------------------------------
@dataclass(frozen=True)
class SourceRef:
    """Where a record was found: export file, array index and the file's SHA-256."""

    filename: str
    index: int
    file_sha256: str

    def to_dict(self) -> dict[str, Any]:
        return {"filename": self.filename, "index": self.index, "file_sha256": self.file_sha256}


@dataclass(frozen=True)
class SourceExport:
    """One export file. ``records`` is None when the file could not be read or parsed."""

    path: Path
    raw: bytes | None
    sha256: str
    size: int
    records: tuple[Any, ...] | None
    error: str | None
    shape: str | None  # json-array | json-object

    @property
    def name(self) -> str:
        return self.path.name

    @property
    def exported_at(self) -> str | None:
        return export_timestamp(self.name)

    def to_dict(self) -> dict[str, Any]:
        return {
            "filename": self.name,
            "sha256": self.sha256,
            "size_bytes": self.size,
            "status": "failed" if self.records is None else "ok",
            "records": None if self.records is None else len(self.records),
            "format": self.shape,
            "exported_at": self.exported_at,
            "error": self.error,
        }


@dataclass
class RecordVersion:
    """One distinct content version of an agent, with every place it was found."""

    data: Any
    content: bytes  # canonical serialisation, written as-is to original/
    sha256: str
    refs: list[SourceRef] = field(default_factory=list)


@dataclass
class ArchivedAgent:
    """All versions of one agent key. ``versions[0]`` is the primary version."""

    key: str
    agent_id: str | None  # None when the record had no usable ID
    versions: list[RecordVersion]
    converted: ConvertedAgent | None = None

    @property
    def slug(self) -> str:
        return make_slug(self.key, self.key)

    @property
    def normalized(self) -> ConvertedAgent:
        """The converter result for the primary record (set by :func:`normalize`)."""
        if self.converted is None:
            raise RuntimeError(f"Agent {self.key} has not been normalised")
        return self.converted

    @property
    def primary(self) -> RecordVersion:
        return self.versions[0]

    @property
    def variants(self) -> list[RecordVersion]:
        return self.versions[1:]

    @property
    def primary_source(self) -> SourceRef:
        """Export file the primary record comes from.

        When the identical primary record occurs in several exports (bulk and single), the newest
        export by file-name timestamp wins; files without a timestamp rank last, ties keep the first.
        """
        return max(self.primary.refs, key=lambda ref: export_timestamp(ref.filename) or "")


@dataclass
class ArchiveResult:
    """Outcome of one archive run.

    ``location`` is where the new archive ended up: the target when it was promoted, otherwise the
    temporary folder next to it. ``backup`` is the renamed previous archive, if one was replaced.
    """

    report: dict[str, Any]
    exit_code: ExitCode
    archived: list[ArchivedAgent]
    promoted: bool
    location: Path
    backup: Path | None = None
    validation_problems: list[str] = field(default_factory=list)


# --- reading ---------------------------------------------------------------------------------------
def canonical_record_bytes(data: Any) -> bytes:
    """Deterministic serialisation of one record (sorted keys, UTF-8, no escaping)."""
    return (json.dumps(data, ensure_ascii=False, sort_keys=True, indent=2) + "\n").encode("utf-8")


def load_source_export(path: Path, max_bytes: int) -> SourceExport:
    """Read one export file (read-only). Problems are recorded, never raised."""
    size = path.stat().st_size
    if size > max_bytes:
        return SourceExport(
            path, None, sha256_file(path), size, None, f"file is {size} bytes, limit is {max_bytes} bytes", None
        )
    raw = path.read_bytes()
    try:
        document = parse_json_bytes(raw, path.name)
        records = records_from_document(document, path)
    except InputError as exc:
        return SourceExport(path, raw, sha256_bytes(raw), size, None, str(exc), None)
    shape = "json-array" if isinstance(document, list) else "json-object"
    return SourceExport(path, raw, sha256_bytes(raw), size, tuple(r.data for r in records), None, shape)


def record_key(data: Any, content_sha256: str) -> tuple[str, str | None]:
    """(archive key, agent ID). Records without a usable ID get ``noid-<8 hex>``."""
    agent_id = data.get("id") if isinstance(data, dict) else None
    if isinstance(agent_id, str) and agent_id.strip():
        return agent_id, agent_id
    return f"noid-{content_sha256[:8]}", None


def group_records(exports: list[SourceExport]) -> list[ArchivedAgent]:
    """Group all records by key; identical content is merged, different content becomes a variant."""
    agents: dict[str, ArchivedAgent] = {}
    for export in exports:
        for index, data in enumerate(export.records or ()):
            content = canonical_record_bytes(data)
            digest = sha256_bytes(content)
            key, agent_id = record_key(data, digest)
            ref = SourceRef(export.name, index, export.sha256)
            agent = agents.setdefault(key, ArchivedAgent(key, agent_id, []))
            version = next((v for v in agent.versions if v.sha256 == digest), None)
            if version is None:
                version = RecordVersion(data, content, digest)
                agent.versions.append(version)
            version.refs.append(ref)
    for agent in agents.values():
        primary = max(agent.versions, key=lambda v: updated_at_of(v.data))  # first of equal maxima
        agent.versions.remove(primary)
        agent.versions.insert(0, primary)
    return [agents[key] for key in sorted(agents)]


# --- normalisation (reuses the converter) ------------------------------------------------------
def _mapping_data(agent: ArchivedAgent) -> dict[str, Any]:
    data = agent.primary.data
    if agent.agent_id is not None:
        return dict(data)
    # A copy with the generated key as ID; original/ keeps the record exactly as exported.
    return {**data, "id": agent.key} if isinstance(data, dict) else {"id": agent.key}


def normalize(agents: list[ArchivedAgent], settings: Settings, usage: dict[str, UsageInfo] | None) -> None:
    """Run the existing converter on every primary record and attach the result."""
    by_key = {agent.key: agent for agent in agents}
    records = [SourceRecord(_mapping_data(a), Path(a.primary_source.filename), a.primary_source.index) for a in agents]
    converted, invalid = convert_records(records, settings, strict=False)
    for location, reason in invalid:  # cannot happen: every record has a key; kept as a safeguard
        logger.warning("Could not normalise %s: %s", location, reason)
    apply_selection(converted, SelectionCriteria(), usage)
    for item in converted:
        agent = by_key[item.source_agent_id]
        if agent.agent_id is None:
            item.source_agent_id = agent.key
            item.warn("missing_id", f"Record has no usable 'id'; archived under generated key {agent.key}.", "id")
            if not isinstance(agent.primary.data, dict):
                item.error("invalid_record", "Agent record is not a JSON object.")
        if agent.variants:
            item.warn(
                "duplicate_id",
                f"{len(agent.versions)} different versions of this agent were found; "
                f"the newest is primary, the others are in {ORIGINAL_DIR}/{VARIANTS_DIR}/.",
                "id",
            )
        finalize(item)
        item.slug = agent.slug
        agent.converted = item


# --- output preparation ----------------------------------------------------------------------------
def _is_archive_entry(path: Path) -> bool:
    if path.name in TOP_LEVEL_FILES or path.name == SOURCE_EXPORTS_DIR:
        return True
    return path.is_dir() and (path / METADATA_FILE).is_file()


def check_output(output_dir: Path, input_path: Path, force: bool) -> bool:
    """Refuse unsafe locations and existing archives without ``force``. Nothing is changed here.

    Returns True when ``output_dir`` holds a previous archive that a successful run will replace.
    """
    out = output_dir.resolve()
    inp = input_path.resolve()
    input_dir = inp if inp.is_dir() else inp.parent
    if out == input_dir or out.is_relative_to(input_dir):
        raise OutputError("Archive output directory must not be inside the input directory")
    if inp.is_relative_to(out):
        raise OutputError("Input must not be inside the archive output directory")
    if out.exists() and not out.is_dir():
        raise OutputError(f"Output path exists and is not a directory: {output_dir}")
    entries = sorted(out.iterdir()) if out.exists() else []
    if not entries:
        return False
    if not force:
        raise OutputError(f"Archive directory {output_dir} is not empty; use --force to replace a previous archive")
    unknown = [e.name for e in entries if not _is_archive_entry(e)]
    if not (out / RUN_REPORT_FILE).is_file() or unknown:
        shown = ", ".join(unknown[:5]) or "no archive-run-report.json"
        raise OutputError(f"Refusing to replace {output_dir}: it is not a previous archive ({shown})")
    return True


def sibling_path(target: Path, kind: str) -> Path:
    """A new, unused path next to ``target``: ``<name>.<kind>-<UTC timestamp>``."""
    stamp = datetime.now(tz=UTC).strftime("%Y%m%dT%H%M%S%fZ")
    base = target.with_name(f"{target.name}.{kind}-{stamp}")
    candidate, counter = base, 1
    while candidate.exists():
        candidate = base.with_name(f"{base.name}-{counter}")
        counter += 1
    return candidate


RENAME_ATTEMPTS = 8
RENAME_FIRST_DELAY_SECONDS = 0.05


def rename_with_retry(source: Path, destination: Path) -> None:
    """Rename a folder, retrying briefly on PermissionError.

    On Windows a virus scanner or the search indexer can hold a handle on freshly written files
    for a moment, which makes a directory rename fail with "access denied".
    """
    delay = RENAME_FIRST_DELAY_SECONDS
    for attempt in range(1, RENAME_ATTEMPTS + 1):
        try:
            source.rename(destination)
            return
        except PermissionError:
            if attempt == RENAME_ATTEMPTS:
                raise
            logger.debug("Rename of %s refused (attempt %d); retrying", source.name, attempt)
            time.sleep(delay)
            delay *= 2


def promote(staging: Path, target: Path, replace: bool) -> Path | None:
    """Move the validated new archive into place. A replaced archive is renamed to ``.bak-*``, never deleted.

    If the new archive cannot be moved into place, the previous archive is renamed back, so the
    target never ends up missing.
    """
    backup = None
    if replace:
        backup = sibling_path(target, "bak")
        rename_with_retry(target, backup)
    elif target.exists():
        target.rmdir()  # check_output() guaranteed it is empty
    try:
        rename_with_retry(staging, target)
    except OSError:
        if backup is not None:
            rename_with_retry(backup, target)
        raise
    return backup


# --- writing ---------------------------------------------------------------------------------------
def _write_bytes(path: Path, data: bytes) -> None:
    with path.open("xb") as handle:  # never overwrite inside an archive
        handle.write(data)


def _write_text(path: Path, text: str) -> None:
    _write_bytes(path, text.encode("utf-8"))


def copy_source_exports(root: Path, exports: list[SourceExport]) -> list[dict[str, str]]:
    """Copy every export byte-identically to ``_source-exports/``. Returns failures."""
    target = safe_child(root, SOURCE_EXPORTS_DIR)
    target.mkdir()
    failures: list[dict[str, str]] = []
    for export in exports:
        destination = safe_child(target, export.name)
        try:
            if export.raw is not None:
                _write_bytes(destination, export.raw)
            else:
                shutil.copyfile(export.path, destination)
            if sha256_file(destination) != export.sha256:
                raise OutputError("checksum of the copy differs from the source file")
        except (OSError, OutputError) as exc:
            failures.append({"kind": "source_copy", "name": export.name, "reason": str(exc)})
    _write_text(safe_child(target, CHECKSUM_FILE), dump_json(checksum_document(target)))
    return failures


def metadata_document(agent: ArchivedAgent, timestamp: str, exports: dict[str, SourceExport]) -> dict[str, Any]:
    """Content of ``metadata.json``."""
    item = agent.normalized
    source = exports[agent.primary_source.filename]
    exported_at = export_timestamp(source.name)
    usage = item.usage
    return {
        "archive_schema_version": ARCHIVE_SCHEMA_VERSION,
        "archive_key": agent.key,
        "source_system": SOURCE_SYSTEM,
        "source_agent_id": agent.agent_id,
        "source_agent_name": item.name,
        "owner": item.owner_name,
        "exported_at": exported_at,
        "exported_at_source": "filename" if exported_at else None,
        "archived_at": timestamp,
        "converter_version": __version__,
        "source_format": f"{SOURCE_FORMAT} ({source.shape})",
        "primary_source": agent.primary_source.to_dict(),
        "source_files": [ref.to_dict() for ref in agent.primary.refs],
        "variants": len(agent.variants),
        "is_active": item.is_active,
        "complexity": str(item.complexity),
        "deployment_readiness": str(item.readiness),
        "migration_status": reporting.MIGRATION_STATUS[item.readiness],
        "last_used": usage.last_used if usage else None,
        "runs_30d": usage.runs_30d if usage else None,
        "unique_users_30d": usage.unique_users_30d if usage else None,
    }


def _variant_name(version: RecordVersion) -> str:
    return f"{version.sha256[:16]}.json"


def source_reference_document(agent: ArchivedAgent) -> dict[str, Any]:
    """Content of ``original/source.json``: where each stored version came from."""

    def entry(version: RecordVersion, path: str) -> dict[str, Any]:
        return {
            "record_file": path,
            "record_sha256": version.sha256,
            "updated_at": epoch_to_iso(version.data.get("updated_at")) if isinstance(version.data, dict) else None,
            "sources": [ref.to_dict() for ref in version.refs],
        }

    return {
        "archive_key": agent.key,
        "primary_source": agent.primary_source.to_dict(),
        "primary": entry(agent.primary, RECORD_FILE),
        "variants": [entry(v, f"{VARIANTS_DIR}/{_variant_name(v)}") for v in agent.variants],
    }


def write_agent_folder(root: Path, agent: ArchivedAgent, timestamp: str, exports: dict[str, SourceExport]) -> Path:
    """Write one agent folder and its ``checksum.json``; verify it by reading everything back."""
    item = agent.normalized
    folder = safe_child(root, agent.slug)
    folder.mkdir()
    original = safe_child(folder, ORIGINAL_DIR)
    original.mkdir()
    _write_bytes(safe_child(original, RECORD_FILE), agent.primary.content)
    if agent.variants:
        variants = safe_child(original, VARIANTS_DIR)
        variants.mkdir()
        for version in agent.variants:
            _write_bytes(safe_child(variants, _variant_name(version)), version.content)
    _write_text(safe_child(original, SOURCE_REF_FILE), dump_json(source_reference_document(agent)))

    rendered = agent_files(item, timestamp)
    normalized = safe_child(folder, NORMALIZED_DIR)
    normalized.mkdir()
    for name in NORMALIZED_FILES:
        _write_text(safe_child(normalized, name), rendered[name])
    _write_text(safe_child(folder, REPORT_FILE), rendered[REPORT_FILE])
    _write_text(safe_child(folder, METADATA_FILE), dump_json(metadata_document(agent, timestamp, exports)))

    source_files = sorted({ref.filename: ref.file_sha256 for v in agent.versions for ref in v.refs}.items())
    document = checksum_document(
        folder, source_exports=[{"filename": name, "sha256": digest} for name, digest in source_files]
    )
    _write_text(safe_child(folder, CHECKSUM_FILE), dump_json(document))
    problems = verify_checksum_file(folder)
    if problems:
        raise OutputError("; ".join(problems))
    return folder


def manifest_row(agent: ArchivedAgent, timestamp: str) -> dict[str, Any]:
    item = agent.normalized
    usage = item.usage
    first = agent.primary_source
    return {
        "agent_id": agent.agent_id or "",
        "archive_key": agent.key,
        "agent_name": item.name or "",
        "owner": item.owner_name or "",
        "archive_path": agent.slug,
        "source_filename": first.filename,
        "source_sha256": first.file_sha256,
        "sha256": agent.primary.sha256,
        "complexity": str(item.complexity),
        "deployment_readiness": str(item.readiness),
        "migration_status": reporting.MIGRATION_STATUS[item.readiness],
        "is_active": "" if item.is_active is None else ("Ja" if item.is_active else "Nee"),
        "variants": len(agent.variants),
        "archived_at": timestamp,
        "last_used": (usage.last_used if usage else None) or "",
        "runs_30d": "" if usage is None or usage.runs_30d is None else usage.runs_30d,
        "unique_users_30d": "" if usage is None or usage.unique_users_30d is None else usage.unique_users_30d,
    }


def run_report(
    exports: list[SourceExport],
    agents: list[ArchivedAgent],
    archived: list[ArchivedAgent],
    failures: list[dict[str, str]],
    timestamp: str,
) -> dict[str, Any]:
    """Content of ``archive-run-report.json``; ``success`` only when every agent is archived."""
    missing_ids = [
        {"archive_key": a.key, "sources": [r.to_dict() for v in a.versions for r in v.refs]}
        for a in agents
        if a.agent_id is None
    ]
    duplicate_ids = [
        {
            "agent_id": a.agent_id,
            "archive_key": a.key,
            "versions": len(a.versions),
            "primary_sha256": a.primary.sha256,
            "variant_sha256": [v.sha256 for v in a.variants],
        }
        for a in agents
        if a.variants
    ]
    identical = [
        {"archive_key": a.key, "record_sha256": v.sha256, "sources": [r.to_dict() for r in v.refs]}
        for a in agents
        for v in a.versions
        if len(v.refs) > 1
    ]
    warnings = [
        {"code": "missing_id", "archive_key": m["archive_key"], "message": "Record without id; generated key used."}
        for m in missing_ids
    ] + [
        {"code": "duplicate_id", "archive_key": d["archive_key"], "message": f"{d['versions']} different versions."}
        for d in duplicate_ids
    ]
    total_records = sum(len(e.records or ()) for e in exports)
    failed = len(failures)
    return {
        "archive_schema_version": ARCHIVE_SCHEMA_VERSION,
        "archived_at": timestamp,
        "converter_version": __version__,
        "success": len(agents) == len(archived) and failed == 0,
        "expected_agents": len(agents),
        "archived_agents": len(archived),
        "total_records": total_records,
        "unique_agents": len(agents),
        "variants": sum(len(a.variants) for a in agents),
        "identical_duplicate_records": sum(len(v.refs) - 1 for a in agents for v in a.versions),
        "failed": failed,
        "failures": failures,
        "warnings": warnings,
        "missing_ids": missing_ids,
        "duplicate_ids": duplicate_ids,
        "identical_duplicates": identical,
        "source_exports": [e.to_dict() for e in exports],
    }


# --- orchestration ---------------------------------------------------------------------------------
def write_archive(
    root: Path, exports: list[SourceExport], agents: list[ArchivedAgent], timestamp: str
) -> tuple[dict[str, Any], list[ArchivedAgent], list[ExitCode]]:
    """Write a complete archive into the empty folder ``root``. Returns (run report, archived, exit codes)."""
    failures = [
        {"kind": "source_export", "name": e.name, "reason": e.error or "unreadable"}
        for e in exports
        if e.records is None
    ]
    for item in failures:
        logger.error("Unreadable export %s: %s", item["name"], item["reason"])
    failures += copy_source_exports(root, exports)
    by_name = {export.name: export for export in exports}
    archived: list[ArchivedAgent] = []
    for agent in agents:
        try:
            write_agent_folder(root, agent, timestamp, by_name)
        except (OSError, OutputError) as exc:
            logger.error("Failed to archive %s: %s", agent.key, exc)
            failures.append({"kind": "agent", "name": agent.key, "reason": str(exc)})
            continue
        archived.append(agent)

    rows = [manifest_row(agent, timestamp) for agent in archived]
    manifest = {
        "archive_schema_version": ARCHIVE_SCHEMA_VERSION,
        "archived_at": timestamp,
        "converter_version": __version__,
        "agent_count": len(rows),
        "agents": rows,
    }
    _write_text(safe_child(root, MANIFEST_JSON), dump_json(manifest))
    csv_text = reporting.excel_csv(MANIFEST_COLUMNS, rows)
    _write_bytes(safe_child(root, MANIFEST_CSV), b"\xef\xbb\xbf" + csv_text.encode("utf-8"))
    report = run_report(exports, agents, archived, failures, timestamp)
    _write_text(safe_child(root, RUN_REPORT_FILE), dump_json(report))

    codes = [ExitCode.INVALID_INPUT] if any(f["kind"] == "source_export" for f in failures) else []
    if len(archived) != len(agents) or any(f["kind"] != "source_export" for f in failures):
        codes.append(ExitCode.ARCHIVE_INCOMPLETE)
    logger.info(
        "Archived %d of %d agent(s) from %d record(s); %d failure(s)",
        len(archived),
        len(agents),
        report["total_records"],
        len(failures),
    )
    return report, archived, codes


def archive(
    input_path: Path, output_dir: Path, settings: Settings, usage_file: Path | None = None, force: bool = False
) -> ArchiveResult:
    """Archive every agent from the export(s) at ``input_path`` into ``output_dir``.

    The archive is built in ``<output>.tmp-<timestamp>`` next to the target and checked with
    ``validate-archive``. A previous archive is only replaced (renamed to ``<output>.bak-<timestamp>``)
    when that check passes; otherwise it stays untouched and the new folder is not promoted.
    """
    # Imported here: archive_validate imports this module's layout constants.
    from mooregpt_converter.archive_validate import validate_archive

    timestamp = conversion_timestamp()
    files = discover_input_files(input_path)
    exports = [load_source_export(path, settings.max_input_bytes) for path in files]
    usage = load_usage_csv(usage_file, settings.max_input_bytes) if usage_file else None
    agents = group_records(exports)
    normalize(agents, settings, usage)
    replace = check_output(output_dir, input_path, force)

    target = output_dir.resolve()
    staging = sibling_path(target, "tmp")
    staging.parent.mkdir(parents=True, exist_ok=True)
    staging.mkdir()
    report, archived, codes = write_archive(staging, exports, agents, timestamp)

    problems = validate_archive(staging).problems
    if problems and not codes:
        codes.append(ExitCode.ARCHIVE_INCOMPLETE)
    if replace and problems:
        logger.error("New archive failed validation; previous archive left unchanged. New archive: %s", staging)
        return ArchiveResult(report, most_severe(codes), archived, False, staging, None, problems)
    backup = promote(staging, target, replace)
    if backup is not None:
        logger.info("Previous archive kept as %s", backup)
    return ArchiveResult(report, most_severe(codes), archived, True, target, backup, problems)
