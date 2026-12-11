"""File-based adapter: stage deployable agents in a hand-off directory with a manifest."""

from __future__ import annotations

import shutil
from pathlib import Path

from mooregpt_converter.deployment.base import AgentBundle, DeploymentError, DeploymentResult
from mooregpt_converter.exporters.copilot_studio.writer import AGENT_FILES
from mooregpt_converter.exporters.files import dump_json, safe_child

MANIFEST = "deployment-manifest.json"


class FileBundleAdapter:
    """Copies agent folders to ``target_dir/<slug>/``; never overwrites without ``force``."""

    name = "file"

    def __init__(self, target_dir: Path, force: bool = False) -> None:
        self.target_dir = target_dir
        self.force = force
        self.staged: list[dict[str, str]] = []

    def deploy(self, bundle: AgentBundle, dry_run: bool) -> DeploymentResult:
        destination = safe_child(self.target_dir, bundle.slug) if self.target_dir.exists() else None
        if destination is not None and destination.exists() and not self.force:
            raise DeploymentError(f"{destination} already exists; use --force to overwrite")
        if not dry_run:
            self.target_dir.mkdir(parents=True, exist_ok=True)
            destination = safe_child(self.target_dir, bundle.slug)
            if destination.exists():
                shutil.rmtree(destination)
            destination.mkdir()
            for name in AGENT_FILES:
                shutil.copyfile(bundle.path / name, destination / name)
        self.staged.append({"slug": bundle.slug, "agent_id": bundle.agent_id, "readiness": str(bundle.readiness)})
        verb = "Would stage" if dry_run else "Staged"
        return DeploymentResult(
            bundle.slug, bundle.agent_id, "staged", f"{verb} in {self.target_dir.name}/{bundle.slug}"
        )

    def finish(self, dry_run: bool) -> None:
        """Write the manifest listing every staged agent."""
        if dry_run or not self.staged:
            return
        manifest = {
            "adapter": self.name,
            "note": "Hand-off package. Nothing has been deployed to Copilot Studio.",
            "agents": self.staged,
        }
        path = safe_child(self.target_dir, MANIFEST)
        with path.open("w", encoding="utf-8", newline="") as handle:
            handle.write(dump_json(manifest))
