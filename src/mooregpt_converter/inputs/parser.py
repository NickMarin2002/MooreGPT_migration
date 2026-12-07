"""Read MooreGPT export files safely. Input files are opened read-only and never modified."""

from __future__ import annotations

import json
import logging
from collections.abc import Iterable
from dataclasses import dataclass, field, replace
from pathlib import Path

from mooregpt_converter.inputs.components import component_from_record, component_kind_for_file
from mooregpt_converter.models import SourceComponent, SourceRecord

logger = logging.getLogger(__name__)

SUPPORTED_FORMATS: tuple[str, ...] = ("auto", "json")
JSON_SUFFIXES: frozenset[str] = frozenset({".json"})


class InputError(Exception):
    """The input path or file content is invalid."""


@dataclass
class ParseResult:
    """Records read from all input files plus files that could not be read."""

    records: list[SourceRecord] = field(default_factory=list)
    components: list[SourceComponent] = field(default_factory=list)
    invalid_files: list[tuple[str, str]] = field(default_factory=list)  # (file name, reason)


def discover_input_files(input_path: Path) -> list[Path]:
    """Return the export files to process for a file or a directory (non-recursive).

    A single file is always validated by content, whatever its extension. In a directory only
    ``*.json`` files are considered; results are sorted for deterministic processing.
    """
    if not input_path.exists():
        raise InputError(f"Input path does not exist: {input_path}")
    if input_path.is_file():
        return [input_path]
    if not input_path.is_dir():
        raise InputError(f"Input path is neither a file nor a directory: {input_path}")
    files = sorted(
        (p for p in input_path.iterdir() if p.is_file() and p.suffix.lower() in JSON_SUFFIXES),
        key=lambda p: p.name,
    )
    if not files:
        raise InputError(f"No *.json export files found in directory: {input_path}")
    return files


def read_json_file(path: Path, max_bytes: int) -> object:
    """Read and parse one JSON file after size and content sniffing checks."""
    size = path.stat().st_size
    if size > max_bytes:
        raise InputError(f"{path.name}: file is {size} bytes, limit is {max_bytes} bytes")
    if size == 0:
        raise InputError(f"{path.name}: file is empty")
    raw = path.read_bytes()
    try:
        text = raw.decode("utf-8-sig")
    except UnicodeDecodeError as exc:
        raise InputError(f"{path.name}: file is not valid UTF-8 ({exc.reason})") from exc
    stripped = text.lstrip()
    if not stripped or stripped[0] not in "[{":
        raise InputError(f"{path.name}: content is not a JSON object or array")
    try:
        return json.loads(text)
    except json.JSONDecodeError as exc:
        raise InputError(f"{path.name}: invalid JSON at line {exc.lineno}, column {exc.colno}: {exc.msg}") from exc


def records_from_document(document: object, path: Path) -> list[SourceRecord]:
    """Turn a parsed document (array of agents or a single agent object) into records."""
    if isinstance(document, list):
        return [SourceRecord(item, path, index) for index, item in enumerate(document)]
    if isinstance(document, dict):
        return [SourceRecord(document, path, 0)]
    raise InputError(f"{path.name}: expected a JSON array of agents or a single agent object")


def parse_inputs(files: Iterable[Path], input_format: str, max_bytes: int) -> ParseResult:
    """Parse all files. Unreadable files are collected in ``invalid_files``, not raised."""
    if input_format not in SUPPORTED_FORMATS:
        raise InputError(f"Unsupported format {input_format!r}; supported: {', '.join(SUPPORTED_FORMATS)}")
    result = ParseResult()
    for path in files:
        try:
            document = read_json_file(path, max_bytes)
            records = records_from_document(document, path)
        except InputError as exc:
            logger.error("Invalid input: %s", exc)
            result.invalid_files.append((path.name, str(exc)))
            continue
        except OSError as exc:
            logger.error("Cannot read %s: %s", path.name, exc.strerror)
            result.invalid_files.append((path.name, f"cannot read file: {exc.strerror}"))
            continue
        logger.debug("Read %d agent record(s) from %s", len(records), path.name)
        for record in records:
            typed_record = replace(record, kind=component_kind_for_file(path.name))
            result.records.append(typed_record)
            result.components.append(component_from_record(typed_record))
    return result


class MooreGPTExportParser:
    """Discover, decode, and normalize MooreGPT export files into shared input models."""

    def __init__(self, max_bytes: int) -> None:
        self.max_bytes = max_bytes

    def parse(self, input_path: Path, input_format: str = "auto") -> ParseResult:
        """Parse a file or directory of exports while retaining source provenance."""
        files = discover_input_files(input_path)
        return parse_inputs(files, input_format, self.max_bytes)
