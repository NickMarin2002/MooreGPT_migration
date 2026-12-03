"""Build the per-agent output documents, the migration report and the run summary."""

from __future__ import annotations

import csv
import io
from collections.abc import Iterable, Mapping, Sequence
from typing import Any

from mooregpt_converter import __version__
from mooregpt_converter.classification import recommended_next_step
from mooregpt_converter.models import ConvertedAgent, FieldStatus, JsonDict, Readiness
from mooregpt_converter.schema import OUTPUT_SCHEMA_VERSION, SOURCE_PLATFORM

REPORT_SCHEMA_VERSION = "1.0"

MIGRATION_STATUS: dict[Readiness, str] = {
    Readiness.READY: "converted_ready_for_deployment",
    Readiness.NEEDS_MANUAL_REVIEW: "converted_manual_actions_required",
    Readiness.BLOCKED: "blocked",
}

# Column names follow the AgentMigratieTabel where a column exists there; technical columns
# without a counterpart in the master table are in English.
SUMMARY_COLUMNS: tuple[str, ...] = (
    "Agent ID",
    "Agentnaam",
    "Eigenaar",
    "Prioriteit",
    "Actief laatste 30d?",
    "Instructions beschikbaar?",
    "Knowledge-bronnen",
    "Tools / integraties",
    "Complexiteit",
    "Migratiestatus",
    "Blokkade / notities",
    "Volgende actie",
    "deployment_readiness",
    "usage_filter_status",
    "output_folder",
    "warnings",
    "errors",
    "manual_actions",
    "source_file",
)


def agent_document(agent: ConvertedAgent) -> JsonDict:
    """Content of ``agent.json``."""
    return {
        "schema_version": OUTPUT_SCHEMA_VERSION,
        "source": {
            "platform": SOURCE_PLATFORM,
            "agent_id": agent.source_agent_id,
            "file": agent.source_file,
            "owner": {"id": agent.owner_id, "name": agent.owner_name},
            "is_active": agent.is_active,
            "created_at": agent.created_at,
            "updated_at": agent.updated_at,
            "sharing_principals": agent.sharing_principals,
        },
        "copilot": {
            "name": agent.name,
            "description": agent.description,
            "instructions_file": "instructions.md",
            "conversation_starters_file": "conversation-starters.json",
            "knowledge_file": "knowledge.json",
            "tools_file": "tools.json",
            "recommended_settings": dict(sorted(agent.recommended_settings.items())),
        },
        "compatibility": {
            "source_model": agent.source_model,
            "model_parameters": dict(sorted(agent.model_parameters.items())),
            "default_features": agent.default_features,
        },
        "metadata": {"tags": agent.tags},
        "complexity": str(agent.complexity),
        "deployment_readiness": str(agent.readiness),
    }


def knowledge_document(agent: ConvertedAgent) -> JsonDict:
    """Content of ``knowledge.json`` (a manifest; file contents are never included)."""
    return {
        "schema_version": OUTPUT_SCHEMA_VERSION,
        "sources": [source.to_dict() for source in agent.knowledge],
        "websites": [s.url for s in agent.knowledge if s.kind == "website"],
        "sharepoint": [s.url for s in agent.knowledge if s.kind == "sharepoint"],
    }


def tools_document(agent: ConvertedAgent) -> JsonDict:
    """Content of ``tools.json``."""
    return {"schema_version": OUTPUT_SCHEMA_VERSION, "tools": [tool.to_dict() for tool in agent.tools]}


def starters_document(agent: ConvertedAgent) -> JsonDict:
    """Content of ``conversation-starters.json``."""
    return {
        "schema_version": OUTPUT_SCHEMA_VERSION,
        "conversation_starters": [starter.to_dict() for starter in agent.conversation_starters],
    }


def migration_report(agent: ConvertedAgent, timestamp: str) -> JsonDict:
    """Content of ``migration-report.json``."""
    return {
        "report_schema_version": REPORT_SCHEMA_VERSION,
        "source_agent_id": agent.source_agent_id,
        "source_agent_name": agent.name,
        "source_file": agent.source_file,
        "conversion_timestamp": timestamp,
        "converter_version": __version__,
        "complexity": str(agent.complexity),
        "deployment_readiness": str(agent.readiness),
        "usage_filter_status": str(agent.usage_filter_status),
        "usage": agent.usage.to_dict() if agent.usage else None,
        "mapped_fields": agent.fields_with(FieldStatus.MAPPED),
        "transformed_fields": agent.fields_with(FieldStatus.TRANSFORMED),
        "unsupported_fields": agent.fields_with(FieldStatus.UNSUPPORTED),
        "requires_manual_review_fields": agent.fields_with(FieldStatus.REQUIRES_MANUAL_REVIEW),
        "missing_fields": agent.fields_with(FieldStatus.MISSING),
        "missing_required_fields": [e.field for e in agent.errors if e.code.startswith("missing_") and e.field],
        "field_statuses": [record.to_dict() for record in agent.field_records],
        "warnings": [issue.to_dict() for issue in agent.warnings],
        "errors": [issue.to_dict() for issue in agent.errors],
        "manual_actions": [action.to_dict() for action in agent.manual_actions],
        "recommended_next_step": recommended_next_step(agent),
    }


def summary_row(agent: ConvertedAgent) -> dict[str, Any]:
    """One summary record per agent, aligned with the master table where possible."""
    integrations = [t.source_id for t in agent.tools if t.kind in ("tool", "action", "skill")]
    usage = agent.usage
    active = None if usage is None or usage.active_30d is None else ("Ja" if usage.active_30d else "Nee")
    notes = "; ".join(e.message for e in agent.errors) or (
        f"{len(agent.pre_deployment_actions)} handmatige actie(s) vóór deployment"
        if agent.pre_deployment_actions
        else ""
    )
    return {
        "Agent ID": agent.source_agent_id,
        "Agentnaam": agent.name or "",
        "Eigenaar": agent.owner_name or "",
        "Prioriteit": (usage.priority if usage else None) or "",
        "Actief laatste 30d?": active or "",
        "Instructions beschikbaar?": "Ja" if agent.instructions else "Nee",
        "Knowledge-bronnen": len(agent.knowledge),
        "Tools / integraties": ", ".join(integrations),
        "Complexiteit": str(agent.complexity),
        "Migratiestatus": MIGRATION_STATUS[agent.readiness],
        "Blokkade / notities": notes,
        "Volgende actie": recommended_next_step(agent),
        "deployment_readiness": str(agent.readiness),
        "usage_filter_status": str(agent.usage_filter_status),
        "output_folder": agent.slug,
        "warnings": len(agent.warnings),
        "errors": len(agent.errors),
        "manual_actions": len(agent.manual_actions),
        "source_file": agent.source_file,
    }


def summary_document(
    agents: list[ConvertedAgent],
    timestamp: str,
    excluded: list[tuple[str, str]],
    invalid: list[tuple[str, str]],
) -> JsonDict:
    """Content of ``migration-summary.json``."""
    counts: dict[str, int] = {}
    for agent in agents:
        counts[str(agent.readiness)] = counts.get(str(agent.readiness), 0) + 1
    return {
        "report_schema_version": REPORT_SCHEMA_VERSION,
        "converter_version": __version__,
        "conversion_timestamp": timestamp,
        "totals": {
            "converted": len(agents),
            "excluded": len(excluded),
            "invalid_inputs": len(invalid),
            "by_readiness": dict(sorted(counts.items())),
        },
        "agents": [summary_row(agent) for agent in agents],
        "excluded": [{"agent_id": agent_id, "reason": reason} for agent_id, reason in excluded],
        "invalid_inputs": [{"source": source, "reason": reason} for source, reason in invalid],
    }


def excel_safe(value: Any) -> str:
    """Neutralise CSV formula injection when the summary is opened in Excel."""
    text = "" if value is None else str(value)
    return "'" + text if text[:1] in ("=", "+", "-", "@", "\t", "\r") else text


def excel_csv(columns: Sequence[str], rows: Iterable[Mapping[str, Any]]) -> str:
    """Semicolon-separated CSV (Dutch Excel default) with formula-injection protection.

    Write the result with encoding ``utf-8-sig`` so Excel detects UTF-8.
    """
    buffer = io.StringIO()
    writer = csv.DictWriter(buffer, fieldnames=list(columns), delimiter=";", lineterminator="\n")
    writer.writeheader()
    for row in rows:
        writer.writerow({key: excel_safe(row.get(key)) for key in columns})
    return buffer.getvalue()


def summary_csv(agents: list[ConvertedAgent]) -> str:
    """Semicolon-separated CSV with one row per agent."""
    return excel_csv(SUMMARY_COLUMNS, (summary_row(agent) for agent in agents))
