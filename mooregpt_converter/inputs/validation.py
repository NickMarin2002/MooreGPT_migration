"""Structural validation of source records before any mapping takes place."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

from mooregpt_converter.models import ComponentKind, Issue, SourceRecord


@dataclass
class ValidationResult:
    """Outcome of validating one record.

    ``identifiable`` is False when the record has no usable agent ID; such records cannot be
    converted at all and count as invalid input.
    """

    identifiable: bool
    errors: list[Issue] = field(default_factory=list)


_EXPECTED_TYPES: tuple[tuple[str, tuple[type, ...], str], ...] = (
    ("name", (str,), "string"),
    ("params", (dict,), "object"),
    ("meta", (dict,), "object"),
    ("user", (dict,), "object"),
    ("user_id", (str,), "string"),
    ("base_model_id", (str,), "string"),
    ("is_active", (bool,), "boolean"),
    ("access_grants", (list,), "array"),
    ("created_at", (int, float), "number"),
    ("updated_at", (int, float), "number"),
)

_EXPECTED_META_TYPES: tuple[tuple[str, tuple[type, ...], str], ...] = (
    ("description", (str,), "string"),
    ("capabilities", (dict,), "object"),
    ("builtinTools", (dict,), "object"),
    ("knowledge", (list,), "array"),
    ("suggestion_prompts", (list,), "array"),
    ("tags", (list,), "array"),
    ("toolIds", (list,), "array"),
    ("actionIds", (list,), "array"),
    ("skillIds", (list,), "array"),
    ("defaultFeatureIds", (list,), "array"),
    ("guidelines", (str,), "string"),
)


def _type_errors(obj: dict[str, Any], rules: tuple[tuple[str, tuple[type, ...], str], ...], prefix: str) -> list[Issue]:
    errors: list[Issue] = []
    for key, types, label in rules:
        value = obj.get(key)
        if value is None:
            continue
        # bool is a subclass of int; do not accept booleans for numeric fields.
        if not isinstance(value, types) or (bool not in types and isinstance(value, bool)):
            errors.append(
                Issue("invalid_type", f"Field must be a {label}, got {type(value).__name__}", f"{prefix}{key}")
            )
    return errors


def validate_record(record: SourceRecord) -> ValidationResult:
    """Validate the structure of one agent record (types only, no business rules)."""
    data = record.data
    if not isinstance(data, dict):
        return ValidationResult(
            identifiable=False,
            errors=[Issue("invalid_record", f"Agent record must be an object, got {type(data).__name__}")],
        )
    agent_id = data.get("id")
    if not isinstance(agent_id, str) or not agent_id.strip():
        return ValidationResult(
            identifiable=False,
            errors=[Issue("missing_id", "Agent record has no non-empty string 'id'", "id")],
        )
    errors = _type_errors(data, _EXPECTED_TYPES, "")
    if record.kind is ComponentKind.PROMPT and data.get("content") is not None and not isinstance(data["content"], str):
        errors.append(Issue("invalid_type", "Field must be a string", "content"))
    params = data.get("params")
    if isinstance(params, dict) and params.get("system") is not None and not isinstance(params["system"], str):
        errors.append(Issue("invalid_type", "Field must be a string", "params.system"))
    meta = data.get("meta")
    if isinstance(meta, dict):
        errors.extend(_type_errors(meta, _EXPECTED_META_TYPES, "meta."))
    return ValidationResult(identifiable=True, errors=errors)
