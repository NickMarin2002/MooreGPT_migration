"""Tests for safe input reading."""

from __future__ import annotations

from pathlib import Path

import pytest

from mooregpt_converter.inputs.parser import (
    InputError,
    MooreGPTExportParser,
    discover_input_files,
    parse_inputs,
    read_json_file,
)
from tests.conftest import FIXTURES, make_agent, write_json


def test_corrupt_json_reports_position() -> None:
    with pytest.raises(InputError, match="invalid JSON at line"):
        read_json_file(FIXTURES / "corrupt.json", 10_000)


def test_extension_is_not_trusted(tmp_path: Path) -> None:
    fake = tmp_path / "agents.json"
    fake.write_bytes(b"PK\x03\x04 not json at all")
    with pytest.raises(InputError):
        read_json_file(fake, 10_000)


def test_valid_json_with_other_extension_accepted_as_single_file(tmp_path: Path) -> None:
    path = write_json(tmp_path / "export.txt", [make_agent()])
    assert discover_input_files(path) == [path]
    assert len(parse_inputs([path], "auto", 10_000).records) == 1


def test_parser_returns_raw_records_and_normalized_components(tmp_path: Path) -> None:
    path = write_json(tmp_path / "models-export.json", [make_agent()])
    result = MooreGPTExportParser(10_000).parse(path)
    assert len(result.records) == len(result.components) == 1
    assert result.components[0].source_record == result.records[0]


def test_size_limit(tmp_path: Path) -> None:
    path = write_json(tmp_path / "big.json", [make_agent()])
    with pytest.raises(InputError, match="limit"):
        read_json_file(path, 10)


def test_empty_file(tmp_path: Path) -> None:
    path = tmp_path / "empty.json"
    path.write_text("", encoding="utf-8")
    with pytest.raises(InputError, match="empty"):
        read_json_file(path, 100)


def test_non_utf8(tmp_path: Path) -> None:
    path = tmp_path / "latin.json"
    path.write_bytes('{"id": "café"}'.encode("latin-1"))
    with pytest.raises(InputError, match="UTF-8"):
        read_json_file(path, 100)


def test_utf8_bom_accepted(tmp_path: Path) -> None:
    path = tmp_path / "bom.json"
    path.write_bytes(b"\xef\xbb\xbf" + b'{"id": "x"}')
    assert read_json_file(path, 100) == {"id": "x"}


def test_scalar_document_rejected(tmp_path: Path) -> None:
    path = tmp_path / "scalar.json"
    path.write_text('"just a string"', encoding="utf-8")
    result = parse_inputs([path], "auto", 100)
    assert result.invalid_files and not result.records


def test_directory_without_json(tmp_path: Path) -> None:
    (tmp_path / "readme.md").write_text("x", encoding="utf-8")
    with pytest.raises(InputError, match=r"No \*\.json"):
        discover_input_files(tmp_path)


def test_missing_path(tmp_path: Path) -> None:
    with pytest.raises(InputError, match="does not exist"):
        discover_input_files(tmp_path / "nope")


def test_directory_listing_is_sorted_and_non_recursive(tmp_path: Path) -> None:
    write_json(tmp_path / "b.json", [])
    write_json(tmp_path / "a.json", [])
    write_json(tmp_path / "sub" / "c.json", [])
    assert [p.name for p in discover_input_files(tmp_path)] == ["a.json", "b.json"]


def test_unsupported_format() -> None:
    with pytest.raises(InputError, match="Unsupported format"):
        parse_inputs([], "xlsx", 100)
