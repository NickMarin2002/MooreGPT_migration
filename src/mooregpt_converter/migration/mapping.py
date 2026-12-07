"""Map a validated MooreGPT record onto :class:`ConvertedAgent`, registering a status per field.

Logging in this module only mentions agent IDs, field paths and counts, never prompt text,
document contents or personal data.
"""

from __future__ import annotations

import re
from collections import Counter
from datetime import UTC, datetime
from typing import Any
from urllib.parse import urlparse

from mooregpt_converter.config import Settings
from mooregpt_converter.inputs.schema import (
    BUILTIN_TOOL_RULES,
    CAPABILITY_RULES,
    DEFAULT_PROFILE_IMAGE_URL,
    INTEGRATION_LISTS,
    META_FIELDS,
    META_UI_ONLY_FIELDS,
    MODEL_PARAMETER_FIELDS,
    PROMPT_VARIABLE_PATTERN,
    TOP_LEVEL_FIELDS,
    FeatureRule,
)
from mooregpt_converter.models import (
    ActionPhase,
    ComponentKind,
    ConversationStarter,
    ConvertedAgent,
    FieldStatus,
    KnowledgeFile,
    KnowledgeSource,
    SourceRecord,
    ToolReference,
)

_PROMPT_VARIABLE_RE = re.compile(PROMPT_VARIABLE_PATTERN)
_IMAGE_MODEL_RE = re.compile(r"(^|[-_./])image([-_./]|$)", re.IGNORECASE)


def _as_dict(value: Any) -> dict[str, Any]:
    return value if isinstance(value, dict) else {}


def _as_list(value: Any) -> list[Any]:
    return value if isinstance(value, list) else []


def _clean_str(value: Any) -> str | None:
    if isinstance(value, str) and value.strip():
        return value.strip()
    return None


def _as_int(value: Any) -> int | None:
    if isinstance(value, int) and not isinstance(value, bool):
        return value
    return None


def epoch_to_iso(value: Any) -> str | None:
    """Convert an epoch timestamp (seconds, milliseconds or nanoseconds) to ISO 8601 UTC."""
    if isinstance(value, bool) or not isinstance(value, int | float):
        return None
    seconds = float(value)
    if seconds > 1e14:
        seconds /= 1e9
    elif seconds > 1e11:
        seconds /= 1e3
    try:
        stamp = datetime.fromtimestamp(seconds, tz=UTC)
    except (OverflowError, OSError, ValueError):
        return None
    return stamp.replace(microsecond=0).isoformat().replace("+00:00", "Z")


class AgentMapper:
    """Converts one source record. Create one mapper per run; it holds no per-agent state."""

    def __init__(self, settings: Settings, strict: bool = False) -> None:
        self.settings = settings
        self.strict = strict

    # ------------------------------------------------------------------------------------------
    def map(self, record: SourceRecord) -> ConvertedAgent:
        """Map ``record`` (which must have passed :func:`validate_record`) to a ConvertedAgent."""
        data: dict[str, Any] = record.data
        agent = ConvertedAgent(
            source_agent_id=str(data["id"]),
            source_file=record.location,
            source_kind=record.kind,
        )
        agent.record("id", FieldStatus.MAPPED, "agent.json:source.agent_id")
        if record.kind is ComponentKind.PROMPT:
            agent.record("content", FieldStatus.TRANSFORMED, "instructions.md")
        params = _as_dict(data.get("params"))
        meta = _as_dict(data.get("meta"))

        self._map_name(data, agent)
        self._map_description(meta, agent)
        self._map_owner(data, agent)
        self._map_lifecycle(data, agent)
        self._map_instructions(params, agent)
        self._map_model(data, params, agent)
        self._map_sharing(data, agent)
        self._map_meta(meta, agent)
        self._report_unknown(data, TOP_LEVEL_FIELDS, "", agent)
        return agent

    # --- identity -------------------------------------------------------------------------------
    def _map_name(self, data: dict[str, Any], agent: ConvertedAgent) -> None:
        name = _clean_str(data.get("name"))
        if name is None:
            agent.record("name", FieldStatus.MISSING, "agent.json:copilot.name")
            agent.error("missing_name", "Agent name is missing or empty; a Copilot agent needs a name.", "name")
            return
        agent.name = name
        agent.record("name", FieldStatus.MAPPED, "agent.json:copilot.name")

    def _map_description(self, meta: dict[str, Any], agent: ConvertedAgent) -> None:
        description = _clean_str(meta.get("description"))
        if description is None:
            agent.record("meta.description", FieldStatus.MISSING, "agent.json:copilot.description")
            agent.warn("missing_description", "No description; write one in Copilot Studio.", "meta.description")
            return
        agent.description = description
        agent.record("meta.description", FieldStatus.MAPPED, "agent.json:copilot.description")

    def _map_owner(self, data: dict[str, Any], agent: ConvertedAgent) -> None:
        user_id = _clean_str(data.get("user_id"))
        if user_id is not None:
            agent.owner_id = user_id
            agent.record("user_id", FieldStatus.MAPPED, "agent.json:source.owner.id")
        user = data.get("user")
        if isinstance(user, dict):
            agent.owner_name = _clean_str(user.get("name"))
            agent.owner_id = agent.owner_id or _clean_str(user.get("id"))
            agent.record(
                "user",
                FieldStatus.TRANSFORMED,
                "agent.json:source.owner",
                "Owner name and ID kept; e-mail address and role are not copied (data minimisation).",
            )
        else:
            agent.record("user", FieldStatus.MISSING, "agent.json:source.owner")
        if agent.owner_name is None:
            agent.warn("missing_owner", "Owner name not present; confirm the owner manually.", "user")

    def _map_lifecycle(self, data: dict[str, Any], agent: ConvertedAgent) -> None:
        for key in ("created_at", "updated_at"):
            if key not in data:
                continue
            iso = epoch_to_iso(data[key])
            if iso is None:
                agent.record(key, FieldStatus.UNSUPPORTED, note="Not a valid epoch timestamp.")
                agent.warn("invalid_timestamp", f"{key} is not a valid epoch timestamp.", key)
                continue
            setattr(agent, key, iso)
            agent.record(key, FieldStatus.TRANSFORMED, f"agent.json:source.{key}", "Epoch converted to ISO 8601 UTC.")
        is_active = data.get("is_active")
        if isinstance(is_active, bool):
            agent.is_active = is_active
            agent.record("is_active", FieldStatus.MAPPED, "agent.json:source.is_active")
            if not is_active:
                agent.warn(
                    "inactive_agent", "Agent is inactive in MooreGPT; confirm it still needs migrating.", "is_active"
                )
        if "write_access" in data:
            agent.record(
                "write_access", FieldStatus.UNSUPPORTED, note="Permission of the exporting user; not migrated."
            )

    # --- instructions & model -------------------------------------------------------------------
    def _map_instructions(self, params: dict[str, Any], agent: ConvertedAgent) -> None:
        system = params.get("system")
        if not isinstance(system, str) or not system.strip():
            agent.record("params.system", FieldStatus.MISSING, "instructions.md")
            agent.error(
                "missing_instructions",
                "Instructions (system prompt) are missing or empty; a Copilot agent needs instructions.",
                "params.system",
            )
            return
        agent.instructions = system
        agent.record("params.system", FieldStatus.MAPPED, "instructions.md")
        limit = self.settings.max_instructions_chars
        if len(system) > limit:
            agent.warn(
                "instructions_too_long",
                f"Instructions are {len(system)} characters; configured limit is {limit}.",
                "params.system",
            )
            agent.manual(
                "params.system",
                ActionPhase.PRE_DEPLOYMENT,
                f"Shorten the instructions to at most {limit} characters (verify the current Copilot Studio limit).",
            )
        variables = sorted(set(_PROMPT_VARIABLE_RE.findall(system)))
        if variables:
            names = ", ".join(variables)
            agent.warn(
                "prompt_variables",
                f"Instructions use Open WebUI prompt variables that Copilot Studio does not resolve: {names}.",
                "params.system",
            )
            agent.manual(
                "params.system",
                ActionPhase.PRE_DEPLOYMENT,
                f"Rewrite the instructions without the Open WebUI variables {names}.",
            )

    def _map_model(self, data: dict[str, Any], params: dict[str, Any], agent: ConvertedAgent) -> None:
        model = _clean_str(data.get("base_model_id"))
        if model is not None:
            agent.source_model = model
            agent.record(
                "base_model_id",
                FieldStatus.TRANSFORMED,
                "agent.json:compatibility.source_model",
                "Recorded for compatibility review; Copilot Studio uses its own model selection.",
            )
            agent.manual(
                "base_model_id",
                ActionPhase.POST_DEPLOYMENT,
                f"Choose the model in Copilot Studio and compare answers with source model '{model}'.",
            )
        for key in sorted(params):
            if key == "system":
                continue
            path = f"params.{key}"
            if key not in MODEL_PARAMETER_FIELDS:
                self._unknown(path, agent)
                continue
            value = params[key]
            # custom_params may contain arbitrary values; keep only the parameter names.
            agent.model_parameters[key] = sorted(_as_dict(value)) if key == "custom_params" else value
            agent.record(
                path,
                FieldStatus.REQUIRES_MANUAL_REVIEW,
                f"agent.json:compatibility.model_parameters.{key}",
                "Generation parameter is not migrated automatically.",
            )
        if agent.model_parameters:
            agent.manual(
                "params",
                ActionPhase.POST_DEPLOYMENT,
                "Check whether answers depend on the source generation parameters "
                f"({', '.join(sorted(agent.model_parameters))}); they are not migrated automatically.",
            )

    # --- sharing --------------------------------------------------------------------------------
    def _map_sharing(self, data: dict[str, Any], agent: ConvertedAgent) -> None:
        if "access_grants" not in data:
            return
        grants = [g for g in _as_list(data.get("access_grants")) if isinstance(g, dict)]
        if not grants:
            agent.record("access_grants", FieldStatus.MAPPED, note="Not shared in MooreGPT.")
            return
        principals = Counter(str(g.get("principal_type") or "unknown") for g in grants)
        agent.sharing_principals = dict(sorted(principals.items()))
        summary = ", ".join(f"{count} {kind}" for kind, count in agent.sharing_principals.items())
        agent.record(
            "access_grants",
            FieldStatus.REQUIRES_MANUAL_REVIEW,
            "agent.json:source.sharing_principals",
            "Principal IDs are not copied; only counts per principal type.",
        )
        agent.manual(
            "access_grants",
            ActionPhase.POST_DEPLOYMENT,
            f"Share the Copilot agent again with the intended audience (MooreGPT: {summary}).",
        )

    # --- meta -----------------------------------------------------------------------------------
    def _map_meta(self, meta: dict[str, Any], agent: ConvertedAgent) -> None:
        self._map_features(meta.get("capabilities"), "meta.capabilities", "capability", CAPABILITY_RULES, agent)
        self._map_features(meta.get("builtinTools"), "meta.builtinTools", "builtin_tool", BUILTIN_TOOL_RULES, agent)
        self._map_knowledge(_as_list(meta.get("knowledge")), agent)
        self._map_starters(meta.get("suggestion_prompts"), agent)
        self._map_integrations(meta, agent)
        self._map_tags(_as_list(meta.get("tags")), agent)
        self._map_default_features(_as_list(meta.get("defaultFeatureIds")), agent)
        self._map_guidelines(meta, agent)
        self._map_presentation(meta, agent)
        self._report_unknown(meta, META_FIELDS, "meta.", agent)

    def _map_features(
        self, value: Any, prefix: str, kind: str, rules: dict[str, FeatureRule], agent: ConvertedAgent
    ) -> None:
        for key, enabled in sorted(_as_dict(value).items()):
            path = f"{prefix}.{key}"
            rule = rules.get(key)
            if rule is None:
                self._unknown(path, agent)
                continue
            if not isinstance(enabled, bool):
                agent.record(path, FieldStatus.UNSUPPORTED, note="Expected a boolean.")
                agent.warn("invalid_type", "Feature flag is not a boolean.", path)
                continue
            if rule.setting is not None:
                agent.recommended_settings[rule.setting] = (
                    agent.recommended_settings.get(rule.setting, False) or enabled
                )
            if not enabled:
                agent.record(path, FieldStatus.MAPPED, note="Disabled in MooreGPT; nothing to migrate.")
                continue
            target = f"agent.json:copilot.recommended_settings.{rule.setting}" if rule.setting else "tools.json"
            agent.record(path, rule.status_when_enabled, target, rule.note)
            agent.tools.append(ToolReference(kind, key, True, rule.status_when_enabled, rule.note))
            if rule.status_when_enabled is FieldStatus.REQUIRES_MANUAL_REVIEW:
                agent.manual(path, self._review_phase(rule, agent), rule.note)

    @staticmethod
    def _review_phase(rule: FeatureRule, agent: ConvertedAgent) -> ActionPhase:
        """Image features block deployment only when the source model is an image model."""
        if agent.source_model and _IMAGE_MODEL_RE.search(agent.source_model):
            return ActionPhase.PRE_DEPLOYMENT
        return rule.review_phase

    def _map_knowledge(self, items: list[Any], agent: ConvertedAgent) -> None:
        for index, item in enumerate(items):
            path = f"meta.knowledge[{index}]"
            if not isinstance(item, dict):
                agent.record(path, FieldStatus.UNSUPPORTED, note="Knowledge entry is not an object.")
                agent.warn("invalid_knowledge_entry", "Knowledge entry is not an object.", path)
                agent.manual(path, ActionPhase.PRE_DEPLOYMENT, "Inspect this knowledge entry in MooreGPT manually.")
                continue
            source = self._knowledge_source(item, path, agent)
            target = f"knowledge.json:sources[{len(agent.knowledge)}]"
            agent.knowledge.append(source)
            agent.record(path, FieldStatus.REQUIRES_MANUAL_REVIEW, target, f"Knowledge source of kind '{source.kind}'.")
            agent.manual(path, ActionPhase.PRE_DEPLOYMENT, self._knowledge_action(source))
            error = _clean_str(item.get("error"))
            if error is not None:
                agent.warn("knowledge_source_error", f"MooreGPT reported an error for this source: {error[:200]}", path)

    def _knowledge_source(self, item: dict[str, Any], path: str, agent: ConvertedAgent) -> KnowledgeSource:
        kind = item.get("type")
        if kind == "file":
            return self._file_source(item)
        if kind == "collection":
            return self._collection_source(item)
        url = _clean_str(item.get("url"))
        parsed = urlparse(url) if url else None
        if parsed is not None and parsed.scheme in ("http", "https") and parsed.hostname:
            web_kind = "sharepoint" if parsed.hostname.lower().endswith(".sharepoint.com") else "website"
            return KnowledgeSource(web_kind, _clean_str(item.get("id")), _clean_str(item.get("name")), url=url)
        self._unknown(f"{path}.type", agent, f"Unknown knowledge type {kind!r}.")
        return KnowledgeSource("unknown", _clean_str(item.get("id")), _clean_str(item.get("name")))

    @staticmethod
    def _file_source(item: dict[str, Any]) -> KnowledgeSource:
        file_obj = _as_dict(item.get("file"))
        file_meta = _as_dict(file_obj.get("meta")) or _as_dict(item.get("meta"))
        name = _clean_str(item.get("name")) or _clean_str(file_obj.get("filename")) or _clean_str(file_meta.get("name"))
        knowledge_file = KnowledgeFile(
            source_id=_clean_str(item.get("id")),
            name=name,
            content_type=_clean_str(file_meta.get("content_type")),
            size_bytes=_as_int(item.get("size")) or _as_int(file_meta.get("size")),
        )
        return KnowledgeSource(
            "file", knowledge_file.source_id, name, status=_clean_str(item.get("status")), files=(knowledge_file,)
        )

    @staticmethod
    def _collection_source(item: dict[str, Any]) -> KnowledgeSource:
        files = []
        for entry in _as_list(item.get("files")):
            entry_dict = _as_dict(entry)
            meta = _as_dict(entry_dict.get("meta"))
            files.append(
                KnowledgeFile(
                    source_id=_clean_str(entry_dict.get("id")),
                    name=_clean_str(meta.get("name")),
                    content_type=_clean_str(meta.get("content_type")),
                    size_bytes=_as_int(meta.get("size")),
                )
            )
        files.sort(key=lambda f: (f.name or "", f.source_id or ""))
        access = _as_dict(item.get("access_control"))
        principals = len(_as_list(item.get("access_grants"))) + sum(
            len(_as_list(_as_dict(access.get(mode)).get(key)))
            for mode in ("read", "write")
            for key in ("group_ids", "user_ids")
        )
        return KnowledgeSource(
            "collection",
            _clean_str(item.get("id")),
            _clean_str(item.get("name")),
            description=_clean_str(item.get("description")),
            files=tuple(files),
            shared_with_principals=principals,
        )

    @staticmethod
    def _knowledge_action(source: KnowledgeSource) -> str:
        label = source.name or source.source_id or "unnamed source"
        if source.kind == "file":
            return f"Upload or link file '{label}' as Copilot Studio knowledge (file content is not in the export)."
        if source.kind == "collection":
            return (
                f"Recreate knowledge collection '{label}' ({len(source.files)} files), e.g. as a SharePoint "
                "library or uploaded files, and add it as knowledge."
            )
        if source.kind in ("website", "sharepoint"):
            return f"Add {source.kind} '{source.url}' as a knowledge source and verify access rights."
        return f"Determine what knowledge source '{label}' is and recreate it manually."

    def _map_starters(self, value: Any, agent: ConvertedAgent) -> None:
        prompts = _as_list(value)
        if not prompts:
            agent.record("meta.suggestion_prompts", FieldStatus.MISSING, "conversation-starters.json")
            return
        for index, prompt in enumerate(prompts):
            path = f"meta.suggestion_prompts[{index}]"
            prompt_dict = _as_dict(prompt)
            text = _clean_str(prompt_dict.get("content"))
            if text is None:
                agent.record(path, FieldStatus.UNSUPPORTED, note="Starter without content.")
                agent.warn("empty_starter", "Conversation starter has no content and was skipped.", path)
                continue
            raw_title = prompt_dict.get("title")
            parts = raw_title if isinstance(raw_title, list) else [raw_title]
            title = " ".join(p.strip() for p in parts if isinstance(p, str) and p.strip()) or None
            agent.conversation_starters.append(ConversationStarter(title, text))
            agent.record(
                path,
                FieldStatus.TRANSFORMED,
                f"conversation-starters.json[{len(agent.conversation_starters) - 1}]",
                "Title parts joined into one title.",
            )
        limit = self.settings.max_conversation_starters
        if len(agent.conversation_starters) > limit:
            agent.warn(
                "too_many_starters",
                f"{len(agent.conversation_starters)} conversation starters; configured limit is {limit}.",
                "meta.suggestion_prompts",
            )
            agent.manual(
                "meta.suggestion_prompts",
                ActionPhase.PRE_DEPLOYMENT,
                f"Choose at most {limit} conversation starters (verify the current Copilot Studio limit).",
            )

    def _map_integrations(self, meta: dict[str, Any], agent: ConvertedAgent) -> None:
        for key, (kind, recommendation) in INTEGRATION_LISTS.items():
            for index, item in enumerate(_as_list(meta.get(key))):
                path = f"meta.{key}[{index}]"
                identifier = _clean_str(item)
                if identifier is None:
                    agent.record(path, FieldStatus.UNSUPPORTED, note="Integration reference is not a string.")
                    agent.warn("invalid_integration_reference", "Integration reference is not a string.", path)
                    agent.manual(path, ActionPhase.PRE_DEPLOYMENT, f"Inspect this {kind} reference in MooreGPT.")
                    continue
                agent.tools.append(
                    ToolReference(kind, identifier, True, FieldStatus.REQUIRES_MANUAL_REVIEW, recommendation)
                )
                agent.record(
                    path, FieldStatus.REQUIRES_MANUAL_REVIEW, f"tools.json:{kind}:{identifier}", recommendation
                )
                agent.manual(path, ActionPhase.PRE_DEPLOYMENT, f"{kind.capitalize()} '{identifier}': {recommendation}")

    def _map_tags(self, tags: list[Any], agent: ConvertedAgent) -> None:
        for index, tag in enumerate(tags):
            name = _clean_str(_as_dict(tag).get("name")) if isinstance(tag, dict) else _clean_str(tag)
            path = f"meta.tags[{index}]"
            if name is None:
                agent.record(path, FieldStatus.UNSUPPORTED, note="Tag without name.")
                continue
            agent.tags.append(name)
            agent.record(path, FieldStatus.MAPPED, "agent.json:metadata.tags")

    def _map_default_features(self, features: list[Any], agent: ConvertedAgent) -> None:
        for index, feature in enumerate(features):
            name = _clean_str(feature)
            path = f"meta.defaultFeatureIds[{index}]"
            if name is None:
                agent.record(path, FieldStatus.UNSUPPORTED, note="Feature ID is not a string.")
                continue
            agent.default_features.append(name)
            agent.record(
                path,
                FieldStatus.TRANSFORMED,
                "agent.json:compatibility.default_features",
                "Recorded for review; Copilot Studio has no per-chat default feature toggles.",
            )

    def _map_guidelines(self, meta: dict[str, Any], agent: ConvertedAgent) -> None:
        if "guidelines" not in meta:
            return
        if _clean_str(meta.get("guidelines")) is None:
            agent.record("meta.guidelines", FieldStatus.MISSING)
            return
        agent.record(
            "meta.guidelines",
            FieldStatus.REQUIRES_MANUAL_REVIEW,
            note="Semantics of Open WebUI guidelines are not documented; content is not copied automatically.",
        )
        agent.manual(
            "meta.guidelines",
            ActionPhase.PRE_DEPLOYMENT,
            "Review the MooreGPT guidelines of this agent and merge them into the instructions if still relevant.",
        )

    def _map_presentation(self, meta: dict[str, Any], agent: ConvertedAgent) -> None:
        if "profile_image_url" in meta:
            image = _clean_str(meta.get("profile_image_url"))
            custom = image is not None and image != DEFAULT_PROFILE_IMAGE_URL
            agent.record(
                "meta.profile_image_url",
                FieldStatus.UNSUPPORTED,
                note="Custom icon is not migrated." if custom else "Default icon.",
            )
            if custom:
                agent.manual(
                    "meta.profile_image_url",
                    ActionPhase.POST_DEPLOYMENT,
                    "Upload an agent icon in Copilot Studio if the custom MooreGPT icon is still wanted.",
                )
        for key in META_UI_ONLY_FIELDS:
            if key in meta:
                agent.record(f"meta.{key}", FieldStatus.UNSUPPORTED, note="Open WebUI UI setting; not migrated.")

    # --- unknown fields -------------------------------------------------------------------------
    def _report_unknown(self, obj: dict[str, Any], known: frozenset[str], prefix: str, agent: ConvertedAgent) -> None:
        for key in sorted(set(obj) - known):
            self._unknown(f"{prefix}{key}", agent)

    def _unknown(self, path: str, agent: ConvertedAgent, message: str | None = None) -> None:
        text = message or "Unknown field; not mapped (its meaning is not documented)."
        agent.record(path, FieldStatus.UNSUPPORTED, note=text)
        if self.strict:
            agent.error("unknown_field", f"{text} (strict mode)", path)
        else:
            agent.warn("unknown_field", text, path)
