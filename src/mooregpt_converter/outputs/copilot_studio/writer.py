"""Write converted agents to disk safely (slugging, path-traversal checks, no silent overwrite)."""

from __future__ import annotations

import hashlib
import json
import logging
import os
import re
import shutil
import unicodedata
from collections.abc import Iterable
from pathlib import Path
from typing import Any

from mooregpt_converter.models import ConvertedAgent
from mooregpt_converter.outputs.copilot_studio import reporting

logger = logging.getLogger(__name__)

AGENT_FILES: tuple[str, ...] = (
    "agent.json",
    "instructions.md",
    "knowledge.json",
    "tools.json",
    "conversation-starters.json",
    "migration-report.json",
)
SUMMARY_FILES: tuple[str, ...] = ("migration-summary.json", "migration-summary.csv")
MAX_SLUG_BASE = 60
_MARKER = "migration-report.json"


class OutputError(Exception):
    """Output cannot be written (e.g. it exists and --force was not given)."""


def make_slug(name: str | None, agent_id: str) -> str:
    """Return a filesystem-safe, unique and deterministic folder name.

    The readable part is ASCII-folded and limited to ``[a-z0-9-]``; a short hash of the agent ID
    guarantees uniqueness and avoids reserved names (``CON``, ``..``) on every platform.
    """
    base = unicodedata.normalize("NFKD", name or "").encode("ascii", "ignore").decode("ascii")
    base = re.sub(r"[^a-z0-9]+", "-", base.lower()).strip("-")[:MAX_SLUG_BASE].strip("-")
    digest = hashlib.sha256(agent_id.encode("utf-8")).hexdigest()[:8]
    return f"{base or 'agent'}-{digest}"


def assign_slugs(agents: Iterable[ConvertedAgent]) -> None:
    for agent in agents:
        slug_id = agent.source_agent_id
        if agent.source_kind.value != "models":
            slug_id = f"{agent.source_kind.value}:{agent.source_agent_id}"
        agent.slug = make_slug(agent.name, slug_id)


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


def find_conflicts(output_dir: Path, agents: Iterable[ConvertedAgent]) -> list[str]:
    """Return output entries that already exist and would be overwritten."""
    if not output_dir.exists():
        return []
    names = [agent.slug for agent in agents] + list(SUMMARY_FILES)
    return sorted(name for name in names if (output_dir / name).exists())


def _write_text(path: Path, text: str) -> None:
    with path.open("w", encoding="utf-8", newline="") as handle:
        handle.write(text)


def agent_files(agent: ConvertedAgent, timestamp: str) -> dict[str, str]:
    """Render all per-agent files as text."""
    return {
        "agent.json": dump_json(reporting.agent_document(agent)),
        "instructions.md": agent.instructions or "",
        "knowledge.json": dump_json(reporting.knowledge_document(agent)),
        "tools.json": dump_json(reporting.tools_document(agent)),
        "conversation-starters.json": dump_json(reporting.starters_document(agent)),
        "migration-report.json": dump_json(reporting.migration_report(agent, timestamp)),
    }


def _replace_dir(staging: Path, target: Path) -> None:
    if target.exists():
        if not target.is_dir() or not (target / _MARKER).is_file():
            raise OutputError(f"Refusing to replace {target.name}: it is not a converter output folder")
        shutil.rmtree(target)
    staging.rename(target)


def write_agent(output_dir: Path, agent: ConvertedAgent, timestamp: str) -> Path:
    """Write one agent folder atomically-ish: render into a staging folder, then rename."""
    target = safe_child(output_dir, agent.slug)
    staging = safe_child(output_dir, f".{agent.slug}.tmp-{os.getpid()}")
    if staging.exists():
        shutil.rmtree(staging)
    staging.mkdir()
    try:
        for name, text in agent_files(agent, timestamp).items():
            _write_text(safe_child(staging, name), text)
        _replace_dir(staging, target)
    finally:
        if staging.exists():
            shutil.rmtree(staging, ignore_errors=True)
    logger.debug("Wrote %s", target.name)
    return target


def write_all(
    output_dir: Path,
    agents: list[ConvertedAgent],
    timestamp: str,
    excluded: list[tuple[str, str]],
    invalid: list[tuple[str, str]],
    force: bool,
    selection_config: dict[str, object] | None = None,
) -> None:
    """Write every agent folder plus the run summary. Never overwrites without ``force``."""
    if output_dir.exists() and not output_dir.is_dir():
        raise OutputError(f"Output path exists and is not a directory: {output_dir}")
    conflicts = find_conflicts(output_dir, agents)
    if conflicts and not force:
        shown = ", ".join(conflicts[:5]) + (" ..." if len(conflicts) > 5 else "")
        raise OutputError(f"Output already exists ({shown}); use --force to overwrite")
    output_dir.mkdir(parents=True, exist_ok=True)
    for agent in agents:
        write_agent(output_dir, agent, timestamp)
    summary = reporting.summary_document(agents, timestamp, excluded, invalid, selection_config)
    _write_text(safe_child(output_dir, "migration-summary.json"), dump_json(summary))
    with safe_child(output_dir, "migration-summary.csv").open("w", encoding="utf-8-sig", newline="") as handle:
        handle.write(reporting.summary_csv(agents))
