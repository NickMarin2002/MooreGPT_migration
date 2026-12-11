"""File-system helpers shared by every exporter: safe names, safe paths and JSON serialisation."""

from __future__ import annotations

import hashlib
import json
import re
import unicodedata
from pathlib import Path
from typing import Any

MAX_SLUG_BASE = 60


class OutputError(Exception):
    """Output cannot be written (e.g. it exists and --force was not given)."""


def make_slug(name: str | None, key: str) -> str:
    """Return a filesystem-safe, unique and deterministic name.

    The readable part is ASCII-folded and limited to ``[a-z0-9-]``; a short hash of ``key``
    guarantees uniqueness and avoids reserved names (``CON``, ``..``) on every platform.
    """
    base = slugify(name)
    digest = hashlib.sha256(key.encode("utf-8")).hexdigest()[:8]
    return f"{base or 'agent'}-{digest}"


def slugify(text: str | None, max_length: int = MAX_SLUG_BASE) -> str:
    """ASCII-fold ``text`` to ``[a-z0-9-]`` (may return an empty string)."""
    base = unicodedata.normalize("NFKD", text or "").encode("ascii", "ignore").decode("ascii")
    return re.sub(r"[^a-z0-9]+", "-", base.lower()).strip("-")[:max_length].strip("-")


def safe_child(root: Path, name: str) -> Path:
    """Return ``root / name`` and verify it cannot escape ``root``."""
    if not name or name in (".", "..") or "/" in name or "\\" in name or "\x00" in name:
        raise OutputError(f"Unsafe output name: {name!r}")
    candidate = (root / name).resolve()
    if candidate.parent != root.resolve():
        raise OutputError(f"Output path escapes the output directory: {name!r}")
    return candidate


def dump_json(data: Any) -> str:
    """Deterministic, Unicode-preserving JSON serialisation."""
    return json.dumps(data, ensure_ascii=False, indent=2) + "\n"


def write_text(path: Path, text: str) -> None:
    """Write UTF-8 text without newline translation."""
    with path.open("w", encoding="utf-8", newline="") as handle:
        handle.write(text)


def write_json(path: Path, data: Any) -> None:
    """Write ``data`` as deterministic JSON, creating parent folders."""
    path.parent.mkdir(parents=True, exist_ok=True)
    write_text(path, dump_json(data))


def check_output_dir(input_path: Path, output_dir: Path) -> None:
    """Reject an output directory that is the input itself or an existing file."""
    if output_dir.resolve() == input_path.resolve():
        raise OutputError("Output directory must differ from the input path")
    if output_dir.exists() and not output_dir.is_dir():
        raise OutputError(f"Output path exists and is not a directory: {output_dir}")
