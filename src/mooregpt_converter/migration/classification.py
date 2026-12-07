"""Complexity classification, deployment readiness and next-step advice."""

from __future__ import annotations

from mooregpt_converter.models import ActionPhase, Complexity, ConvertedAgent, Readiness

INTEGRATION_KINDS: frozenset[str] = frozenset({"tool", "action", "skill"})


def classify_complexity(agent: ConvertedAgent) -> Complexity:
    """C when tools/actions/skills are present, B when knowledge is present, A otherwise."""
    if any(tool.kind in INTEGRATION_KINDS for tool in agent.tools):
        return Complexity.C_INTEGRATIONS
    if agent.knowledge:
        return Complexity.B_KNOWLEDGE
    return Complexity.A_SIMPLE


def ensure_integrations_reported(agent: ConvertedAgent) -> None:
    """Guard: every integration must have a pre-deployment manual action (never silently dropped)."""
    pre_actions = [a.action for a in agent.manual_actions if a.phase is ActionPhase.PRE_DEPLOYMENT]
    for tool in agent.tools:
        if tool.kind in INTEGRATION_KINDS and not any(tool.source_id in text for text in pre_actions):
            agent.error(
                "unreported_integration",
                f"Integration '{tool.source_id}' has no manual action; refusing to mark it ready.",
            )


def determine_readiness(agent: ConvertedAgent) -> Readiness:
    """``ready`` only with a name, instructions, no errors and no open pre-deployment actions."""
    if agent.errors or agent.name is None or agent.instructions is None:
        return Readiness.BLOCKED
    if agent.pre_deployment_actions:
        return Readiness.NEEDS_MANUAL_REVIEW
    return Readiness.READY


def recommended_next_step(agent: ConvertedAgent) -> str:
    """Short advice for the migration team."""
    if agent.readiness is Readiness.BLOCKED:
        codes = ", ".join(sorted({e.code for e in agent.errors})) or "missing required fields"
        return f"Fix blocking issues in the MooreGPT source ({codes}) and convert again."
    if agent.readiness is Readiness.NEEDS_MANUAL_REVIEW:
        count = len(agent.pre_deployment_actions)
        return f"Complete {count} pre-deployment manual action(s) from migration-report.json, then deploy."
    return "Deploy via a deployment adapter, then run the test cases and validate with the owner."


def finalize(agent: ConvertedAgent) -> None:
    """Compute derived fields once mapping (and usage enrichment) is complete."""
    agent.complexity = classify_complexity(agent)
    ensure_integrations_reported(agent)
    agent.readiness = determine_readiness(agent)
