"""Known MooreGPT (Open WebUI "models export") fields and how they map to Copilot Studio.

The field inventory below was derived from the structure of real MooreGPT exports (field names
and value types only). Any field that is not listed here is reported as an *unknown* field with
status ``unsupported``; the converter never guesses the meaning of undocumented fields.
"""

from __future__ import annotations

from dataclasses import dataclass

from mooregpt_converter.models import ActionPhase, FieldStatus

SOURCE_PLATFORM = "MooreGPT (Open WebUI models export)"
OUTPUT_SCHEMA_VERSION = "1.0"

TOP_LEVEL_FIELDS: frozenset[str] = frozenset(
    {
        "id",
        "user_id",
        "base_model_id",
        "name",
        "params",
        "meta",
        "access_grants",
        "is_active",
        "updated_at",
        "created_at",
        "user",
        "write_access",
    }
)

META_FIELDS: frozenset[str] = frozenset(
    {
        "profile_image_url",
        "description",
        "capabilities",
        "guidelines",
        "suggestion_prompts",
        "tags",
        "app_link",
        "app_link_use_proxy",
        "pin_by_default",
        "hidden",
        "knowledge",
        "builtinTools",
        "toolIds",
        "actionIds",
        "skillIds",
        "defaultFeatureIds",
        "tts",
    }
)

# Open WebUI UI/presentation settings without a Copilot Studio counterpart.
META_UI_ONLY_FIELDS: tuple[str, ...] = ("app_link", "app_link_use_proxy", "pin_by_default", "hidden", "tts")

# Generation parameters that live next to ``system`` inside ``params``.
MODEL_PARAMETER_FIELDS: frozenset[str] = frozenset(
    {
        "temperature",
        "top_p",
        "max_tokens",
        "frequency_penalty",
        "presence_penalty",
        "repeat_penalty",
        "stream_response",
        "function_calling",
        "custom_params",
    }
)

DEFAULT_PROFILE_IMAGE_URL = "/static/favicon.png"

# Integration lists: every entry needs a manually designed Copilot Studio counterpart.
INTEGRATION_LISTS: dict[str, tuple[str, str]] = {
    "toolIds": (
        "tool",
        "Rebuild as a Power Platform connector, custom connector or agent flow; "
        "review authentication and data access first.",
    ),
    "actionIds": (
        "action",
        "Open WebUI action function: determine its purpose and rebuild as a Copilot Studio "
        "tool/topic or drop it after review.",
    ),
    "skillIds": (
        "skill",
        "Open WebUI skill: determine its purpose and rebuild as a Copilot Studio tool or topic.",
    ),
}


@dataclass(frozen=True)
class FeatureRule:
    """How an Open WebUI capability / built-in tool translates to Copilot Studio."""

    status_when_enabled: FieldStatus
    setting: str | None  # key in agent.json ``recommended_settings`` (None = no setting)
    note: str
    # Phase of the manual action for REQUIRES_MANUAL_REVIEW features. Open WebUI enables
    # vision/image generation by default, so the flag alone does not prove a dependency: those
    # are checked after deployment unless the source model itself is an image model.
    review_phase: ActionPhase = ActionPhase.PRE_DEPLOYMENT


# meta.capabilities.<name>
CAPABILITY_RULES: dict[str, FeatureRule] = {
    "web_search": FeatureRule(
        FieldStatus.TRANSFORMED,
        "web_search",
        "Enable web search in Copilot Studio (verify the setting name in the current UI).",
    ),
    "file_upload": FeatureRule(
        FieldStatus.TRANSFORMED,
        "file_uploads",
        "Enable user file uploads in Copilot Studio (verify the setting name in the current UI).",
    ),
    "code_interpreter": FeatureRule(
        FieldStatus.TRANSFORMED,
        "code_interpreter",
        "Enable code interpreter in Copilot Studio (verify availability in the tenant).",
    ),
    "vision": FeatureRule(
        FieldStatus.REQUIRES_MANUAL_REVIEW,
        None,
        "Image input: check whether the agent depends on analysing images.",
        ActionPhase.POST_DEPLOYMENT,
    ),
    "image_generation": FeatureRule(
        FieldStatus.REQUIRES_MANUAL_REVIEW,
        None,
        "Image generation: check whether the agent depends on it and whether Copilot Studio "
        "offers an equivalent in this tenant.",
        ActionPhase.POST_DEPLOYMENT,
    ),
    "citations": FeatureRule(FieldStatus.UNSUPPORTED, None, "Open WebUI UI behaviour; no setting migrated."),
    "status_updates": FeatureRule(FieldStatus.UNSUPPORTED, None, "Open WebUI UI behaviour; no setting migrated."),
    "usage": FeatureRule(FieldStatus.UNSUPPORTED, None, "Open WebUI UI behaviour; no setting migrated."),
    "file_context": FeatureRule(FieldStatus.UNSUPPORTED, None, "Open WebUI UI behaviour; no setting migrated."),
    "builtin_tools": FeatureRule(
        FieldStatus.UNSUPPORTED, None, "Open WebUI switch for meta.builtinTools; see those fields."
    ),
}

# meta.builtinTools.<name>
BUILTIN_TOOL_RULES: dict[str, FeatureRule] = {
    "web_search": CAPABILITY_RULES["web_search"],
    "code_interpreter": CAPABILITY_RULES["code_interpreter"],
    "image_generation": CAPABILITY_RULES["image_generation"],
    "knowledge": FeatureRule(FieldStatus.MAPPED, None, "Knowledge retrieval is covered by knowledge.json."),
    "time": FeatureRule(FieldStatus.UNSUPPORTED, None, "Open WebUI built-in tool; not migrated."),
    "memory": FeatureRule(FieldStatus.UNSUPPORTED, None, "Open WebUI user memory; not migrated, behaviour may differ."),
    "chats": FeatureRule(
        FieldStatus.UNSUPPORTED, None, "Access to Open WebUI chat history; not available after migration."
    ),
    "notes": FeatureRule(FieldStatus.UNSUPPORTED, None, "Access to Open WebUI notes; not available after migration."),
    "channels": FeatureRule(
        FieldStatus.UNSUPPORTED, None, "Access to Open WebUI channels; not available after migration."
    ),
}

# Open WebUI prompt variables such as {{CURRENT_DATE}} are not resolved by Copilot Studio.
PROMPT_VARIABLE_PATTERN = r"\{\{\s*([A-Z][A-Z0-9_]*)\s*\}\}"
