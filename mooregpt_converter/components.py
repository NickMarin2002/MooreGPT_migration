"""Normalize OpenWebUI exports into a target-independent component representation."""

from __future__ import annotations

from typing import Any

from mooregpt_converter.models import ComponentKind, SourceComponent, SourceRecord


def component_kind_for_file(source_file: str) -> ComponentKind:
    stem = source_file.rsplit("/", 1)[-1].rsplit("\\", 1)[-1].rsplit(".", 1)[0].lower()
    for kind in ComponentKind:
        if stem == kind.value or stem.startswith(f"{kind.value}-") or stem.startswith(f"{kind.value}_"):
            return kind
    return ComponentKind.MODEL


def _object(value: Any) -> dict[str, Any]:
    return value if isinstance(value, dict) else {}


def component_from_record(record: SourceRecord) -> SourceComponent:
    """Create the shared component view without evaluating or copying embedded code to output."""
    data = _object(record.data)
    kind = record.kind if record.kind is not ComponentKind.MODEL else component_kind_for_file(record.source_file.name)
    meta = _object(data.get("meta"))
    params = _object(data.get("params"))
    source_id_value = data.get("id")
    source_id = str(source_id_value).strip() if source_id_value is not None else None
    source_id = source_id or None

    dependencies: list[str] = []
    for value in (data.get("base_model_id"),):
        if value:
            dependencies.append(str(value))
    for key in ("function_ids", "tool_ids"):
        values = params.get(key)
        if isinstance(values, list):
            dependencies.extend(str(value) for value in values if value)
    for key in ("toolIds", "actionIds", "skillIds"):
        values = meta.get(key)
        if isinstance(values, list):
            dependencies.extend(str(value) for value in values if value)

    instructions_value = data.get("content") if kind is ComponentKind.PROMPT else params.get("system")
    instructions = instructions_value if isinstance(instructions_value, str) else None

    description_value = meta.get("description", data.get("description"))
    description = description_value if isinstance(description_value, str) else None
    active_value = data.get("is_active", True)
    active = active_value if isinstance(active_value, bool) else None
    name_value = data.get("name")
    name = name_value if isinstance(name_value, str) else None

    return SourceComponent(
        kind=kind,
        source_id=source_id,
        name=name,
        description=description,
        instructions=instructions,
        active=active,
        dependencies=tuple(dict.fromkeys(dependencies)),
        source_record=record,
    )


def agent_record_for_component(component: SourceComponent) -> SourceRecord:
    """Adapt prompt exports into the existing agent mapper's input shape."""
    record = component.source_record
    if component.kind is not ComponentKind.PROMPT or not isinstance(record.data, dict):
        return record

    data = dict(record.data)
    original_params = _object(data.get("params"))
    original_meta = _object(data.get("meta"))
    data.pop("content", None)
    prompt_description = data.pop("description", None)
    data["params"] = {**original_params, "system": component.instructions}
    meta = dict(original_meta)
    if component.description is not None:
        meta["description"] = component.description
    elif isinstance(prompt_description, str):
        meta["description"] = prompt_description
    data["meta"] = meta
    return SourceRecord(data, record.source_file, record.index, component.kind)
