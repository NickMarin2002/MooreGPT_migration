"""Explicit data models for source records and converted (target) data.

Source side
    MooreGPT is built on Open WebUI. Its "models export" is a JSON array of model objects; the
    fields the converter understands are listed in :mod:`mooregpt_converter.inputs.schema`.

Target side
    :class:`ConvertedAgent` is the standardised intermediate format. It is serialised to the
    per-agent output directory by :mod:`mooregpt_converter.exporters.copilot_studio.writer`.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from enum import StrEnum
from pathlib import Path
from typing import Any

JsonDict = dict[str, Any]


class FieldStatus(StrEnum):
    """Conversion status of a single source field."""

    MAPPED = "mapped"
    TRANSFORMED = "transformed"
    UNSUPPORTED = "unsupported"
    MISSING = "missing"
    REQUIRES_MANUAL_REVIEW = "requires_manual_review"


class Complexity(StrEnum):
    """Migration complexity class."""

    A_SIMPLE = "A_SIMPLE"
    B_KNOWLEDGE = "B_KNOWLEDGE"
    C_INTEGRATIONS = "C_INTEGRATIONS"


class Readiness(StrEnum):
    """Whether the converted agent can be handed to a deployment adapter."""

    READY = "ready"
    NEEDS_MANUAL_REVIEW = "needs_manual_review"
    BLOCKED = "blocked"


class UsageFilterStatus(StrEnum):
    """Outcome of usage-based selection for one agent."""

    NOT_APPLIED = "not_applied"
    MATCHED = "matched"
    UNKNOWN = "unknown"


class ActionPhase(StrEnum):
    """When a manual action must happen relative to deployment."""

    PRE_DEPLOYMENT = "pre_deployment"
    POST_DEPLOYMENT = "post_deployment"


class ComponentKind(StrEnum):
    """Kinds of OpenWebUI components understood by the shared input layer."""

    MODEL = "models"
    PROMPT = "prompts"
    FUNCTION = "functions"
    TOOL = "tools"
    SKILL = "skills"


@dataclass(frozen=True)
class SourceRecord:
    """One raw agent object read from an export file."""

    data: Any
    source_file: Path
    index: int
    kind: ComponentKind = ComponentKind.MODEL

    @property
    def location(self) -> str:
        """Human-readable location without leaking the full local path."""
        return f"{self.source_file.name}[{self.index}]"


@dataclass(frozen=True)
class SourceComponent:
    """Format-neutral view of one OpenWebUI component with its source record retained."""

    kind: ComponentKind
    source_id: str | None
    name: str | None
    description: str | None
    instructions: str | None
    active: bool | None
    dependencies: tuple[str, ...]
    source_record: SourceRecord

    @property
    def key(self) -> str:
        return f"{self.kind}:{self.source_id or self.source_record.index}"


@dataclass(frozen=True)
class FieldRecord:
    """Status of one source field path (e.g. ``meta.toolIds[0]``)."""

    field: str
    status: FieldStatus
    target: str | None = None
    note: str | None = None

    def to_dict(self) -> JsonDict:
        return {"field": self.field, "status": str(self.status), "target": self.target, "note": self.note}


@dataclass(frozen=True)
class Issue:
    """A warning or error raised during validation or mapping."""

    code: str
    message: str
    field: str | None = None

    def to_dict(self) -> JsonDict:
        return {"code": self.code, "message": self.message, "field": self.field}


@dataclass(frozen=True)
class ManualAction:
    """Something a person has to do in Copilot Studio (or elsewhere)."""

    field: str
    phase: ActionPhase
    action: str

    def to_dict(self) -> JsonDict:
        return {"field": self.field, "phase": str(self.phase), "action": self.action}


@dataclass(frozen=True)
class ConversationStarter:
    """A suggested prompt shown to users."""

    title: str | None
    text: str

    def to_dict(self) -> JsonDict:
        return {"title": self.title, "text": self.text}


@dataclass(frozen=True)
class KnowledgeFile:
    """A file that must be re-uploaded or linked as knowledge. File contents are never copied."""

    source_id: str | None
    name: str | None
    content_type: str | None
    size_bytes: int | None

    def to_dict(self) -> JsonDict:
        return {
            "source_id": self.source_id,
            "name": self.name,
            "content_type": self.content_type,
            "size_bytes": self.size_bytes,
        }


@dataclass(frozen=True)
class KnowledgeSource:
    """A knowledge source entry in ``knowledge.json``."""

    kind: str  # file | collection | website | sharepoint | unknown
    source_id: str | None
    name: str | None
    description: str | None = None
    url: str | None = None
    status: str | None = None
    files: tuple[KnowledgeFile, ...] = ()
    shared_with_principals: int = 0

    def to_dict(self) -> JsonDict:
        return {
            "kind": self.kind,
            "source_id": self.source_id,
            "name": self.name,
            "description": self.description,
            "url": self.url,
            "source_status": self.status,
            "files": [f.to_dict() for f in self.files],
            "shared_with_principals": self.shared_with_principals,
            "migration_action": "requires_manual_review",
        }


@dataclass(frozen=True)
class ToolReference:
    """A tool, action, skill or built-in feature that needs a Copilot Studio counterpart."""

    kind: str  # tool | action | skill | builtin_tool | capability
    source_id: str
    enabled: bool
    status: FieldStatus
    recommendation: str

    def to_dict(self) -> JsonDict:
        return {
            "kind": self.kind,
            "source_id": self.source_id,
            "enabled": self.enabled,
            "status": str(self.status),
            "copilot_recommendation": self.recommendation,
        }


@dataclass(frozen=True)
class UsageInfo:
    """Usage metadata from the migration master (CSV export), if supplied."""

    agent_id: str
    active_30d: bool | None
    priority: str | None
    runs_30d: int | None
    days_since_use: int | None
    last_used: str | None

    def to_dict(self) -> JsonDict:
        return {
            "active_30d": self.active_30d,
            "priority": self.priority,
            "runs_30d": self.runs_30d,
            "days_since_use": self.days_since_use,
            "last_used": self.last_used,
        }


@dataclass
class ConvertedAgent:
    """Standardised intermediate representation of one migrated agent."""

    source_agent_id: str
    source_file: str
    source_kind: ComponentKind = ComponentKind.MODEL
    name: str | None = None
    description: str | None = None
    instructions: str | None = None
    owner_id: str | None = None
    owner_name: str | None = None
    is_active: bool | None = None
    created_at: str | None = None
    updated_at: str | None = None
    source_model: str | None = None
    model_parameters: JsonDict = field(default_factory=dict)
    tags: list[str] = field(default_factory=list)
    conversation_starters: list[ConversationStarter] = field(default_factory=list)
    knowledge: list[KnowledgeSource] = field(default_factory=list)
    tools: list[ToolReference] = field(default_factory=list)
    recommended_settings: dict[str, bool] = field(default_factory=dict)
    default_features: list[str] = field(default_factory=list)
    sharing_principals: dict[str, int] = field(default_factory=dict)
    field_records: list[FieldRecord] = field(default_factory=list)
    warnings: list[Issue] = field(default_factory=list)
    errors: list[Issue] = field(default_factory=list)
    manual_actions: list[ManualAction] = field(default_factory=list)
    complexity: Complexity = Complexity.A_SIMPLE
    readiness: Readiness = Readiness.BLOCKED
    usage: UsageInfo | None = None
    usage_filter_status: UsageFilterStatus = UsageFilterStatus.NOT_APPLIED
    slug: str = ""

    # --- recording helpers -------------------------------------------------------------------
    def record(self, path: str, status: FieldStatus, target: str | None = None, note: str | None = None) -> None:
        """Register the conversion status of a source field."""
        self.field_records.append(FieldRecord(path, status, target, note))

    def warn(self, code: str, message: str, path: str | None = None) -> None:
        self.warnings.append(Issue(code, message, path))

    def error(self, code: str, message: str, path: str | None = None) -> None:
        self.errors.append(Issue(code, message, path))

    def manual(self, path: str, phase: ActionPhase, action: str) -> None:
        self.manual_actions.append(ManualAction(path, phase, action))

    def fields_with(self, status: FieldStatus) -> list[str]:
        """Return field paths that have ``status`` (in recording order)."""
        return [r.field for r in self.field_records if r.status is status]

    @property
    def pre_deployment_actions(self) -> list[ManualAction]:
        return [a for a in self.manual_actions if a.phase is ActionPhase.PRE_DEPLOYMENT]
