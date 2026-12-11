"""Adapter interface and loading of converted agent folders."""

from __future__ import annotations

import json
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Protocol

from mooregpt_converter.exporters.copilot_studio.writer import AGENT_FILES
from mooregpt_converter.models import Readiness


class DeploymentError(Exception):
    """A deployment adapter could not complete its work."""


@dataclass(frozen=True)
class AgentBundle:
    """One converted agent folder as produced by ``convert``."""

    slug: str
    path: Path
    agent: dict[str, Any]
    report: dict[str, Any]

    @property
    def agent_id(self) -> str:
        return str(self.report.get("source_agent_id", ""))

    @property
    def readiness(self) -> Readiness:
        try:
            return Readiness(str(self.report.get("deployment_readiness")))
        except ValueError:
            return Readiness.BLOCKED


@dataclass(frozen=True)
class DeploymentResult:
    """Outcome for one agent."""

    slug: str
    agent_id: str
    status: str  # not_deployed | staged | skipped
    message: str


class DeploymentAdapter(Protocol):
    """Interface every deployment adapter implements."""

    name: str

    def deploy(self, bundle: AgentBundle, dry_run: bool) -> DeploymentResult:
        """Deploy (or stage) one agent bundle."""
        ...


def _read_json(path: Path) -> dict[str, Any]:
    data = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(data, dict):
        raise DeploymentError(f"{path.name} in {path.parent.name} is not a JSON object")
    return data


def load_bundles(converted_dir: Path) -> list[AgentBundle]:
    """Load all complete agent folders from a ``convert`` output directory (sorted by slug)."""
    if not converted_dir.is_dir():
        raise DeploymentError(f"Converted directory not found: {converted_dir}")
    bundles: list[AgentBundle] = []
    for folder in sorted(p for p in converted_dir.iterdir() if p.is_dir() and not p.name.startswith(".")):
        if not all((folder / name).is_file() for name in AGENT_FILES):
            continue
        bundles.append(
            AgentBundle(
                slug=folder.name,
                path=folder,
                agent=_read_json(folder / "agent.json"),
                report=_read_json(folder / "migration-report.json"),
            )
        )
    return bundles
