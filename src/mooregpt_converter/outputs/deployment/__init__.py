"""Deployment adapters. Kept separate from conversion: the converter never deploys anything.

Available adapters:

* ``noop`` - reports what would be deployed; sends nothing anywhere.
* ``file`` - copies deployable agent folders into a staging directory with a manifest, as a
  hand-off package for manual creation in Copilot Studio or a future automated adapter.

No adapter talks to Copilot Studio / Power Platform yet; see docs/DEPLOYMENT.md.
"""

from mooregpt_converter.outputs.deployment.base import (
    AgentBundle,
    DeploymentAdapter,
    DeploymentError,
    DeploymentResult,
    load_bundles,
)
from mooregpt_converter.outputs.deployment.file_bundle import FileBundleAdapter
from mooregpt_converter.outputs.deployment.noop import NoOpAdapter

ADAPTERS: tuple[str, ...] = ("noop", "file")

__all__ = [
    "ADAPTERS",
    "AgentBundle",
    "DeploymentAdapter",
    "DeploymentError",
    "DeploymentResult",
    "FileBundleAdapter",
    "NoOpAdapter",
    "load_bundles",
]
