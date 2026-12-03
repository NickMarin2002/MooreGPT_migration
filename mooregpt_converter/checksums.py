"""SHA-256 helpers and ``checksum.json`` files used by the archive."""

from __future__ import annotations

import hashlib
import json
from pathlib import Path
from typing import Any

CHECKSUM_FILE = "checksum.json"
ALGORITHM = "sha256"
_CHUNK = 1024 * 1024


def sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def sha256_file(path: Path) -> str:
    """SHA-256 of a file, read in chunks (read-only)."""
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        while chunk := handle.read(_CHUNK):
            digest.update(chunk)
    return digest.hexdigest()


def tree_checksums(folder: Path) -> dict[str, str]:
    """SHA-256 of every file below ``folder`` (POSIX relative paths), except ``checksum.json``."""
    result: dict[str, str] = {}
    for path in sorted(folder.rglob("*")):
        if path.is_file():
            relative = path.relative_to(folder).as_posix()
            if relative != CHECKSUM_FILE:
                result[relative] = sha256_file(path)
    return result


def checksum_document(folder: Path, **extra: Any) -> dict[str, Any]:
    """Content of ``checksum.json`` for ``folder``; ``extra`` keys are added verbatim."""
    return {"algorithm": ALGORITHM, "files": tree_checksums(folder), **extra}


def load_checksum_file(folder: Path) -> dict[str, Any]:
    path = folder / CHECKSUM_FILE
    data = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(data, dict) or not isinstance(data.get("files"), dict):
        raise ValueError(f"{path.name} in {folder.name} has no 'files' object")
    return data


def verify_checksum_file(folder: Path) -> list[str]:
    """Compare ``folder`` with its ``checksum.json``. Returns human-readable problems (empty = OK)."""
    label = folder.name
    if not folder.is_dir():
        return [f"{label}: folder is missing"]
    try:
        expected: dict[str, Any] = load_checksum_file(folder)["files"]
    except (OSError, ValueError) as exc:
        return [f"{label}: cannot read {CHECKSUM_FILE} ({exc})"]
    actual = tree_checksums(folder)
    problems = [f"{label}/{name}: file is missing" for name in sorted(set(expected) - set(actual))]
    problems += [
        f"{label}/{name}: file is not listed in {CHECKSUM_FILE}" for name in sorted(set(actual) - set(expected))
    ]
    problems += [
        f"{label}/{name}: checksum mismatch"
        for name in sorted(set(expected) & set(actual))
        if expected[name] != actual[name]
    ]
    return problems
