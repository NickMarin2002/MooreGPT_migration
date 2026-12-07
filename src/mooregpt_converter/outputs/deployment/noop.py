"""No-op adapter: describes what would be deployed and sends nothing anywhere."""

from __future__ import annotations

from mooregpt_converter.outputs.deployment.base import AgentBundle, DeploymentResult


class NoOpAdapter:
    """Safe default adapter."""

    name = "noop"

    def deploy(self, bundle: AgentBundle, dry_run: bool) -> DeploymentResult:
        name = bundle.agent.get("copilot", {}).get("name")
        return DeploymentResult(
            bundle.slug,
            bundle.agent_id,
            "not_deployed",
            f"No-op adapter: agent '{name}' would be deployed; nothing was sent to Copilot Studio.",
        )
