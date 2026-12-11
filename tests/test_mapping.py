"""Unit tests for validation, mapping, classification and readiness."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest

from mooregpt_converter.config import Settings
from mooregpt_converter.exporters.copilot_studio.reporting import migration_report
from mooregpt_converter.inputs.validation import validate_record
from mooregpt_converter.migration.classification import finalize
from mooregpt_converter.migration.mapping import AgentMapper, epoch_to_iso
from mooregpt_converter.migration.pipeline import convert_records
from mooregpt_converter.models import (
    ActionPhase,
    Complexity,
    ConvertedAgent,
    FieldStatus,
    Readiness,
    SourceRecord,
)
from tests.conftest import make_agent


def convert(data: dict[str, Any], strict: bool = False, settings: Settings | None = None) -> ConvertedAgent:
    record = SourceRecord(data, Path("synthetic.json"), 0)
    agents, invalid = convert_records([record], settings or Settings(), strict)
    assert not invalid
    agent = agents[0]
    finalize(agent)
    return agent


def status_of(agent: ConvertedAgent, path: str) -> FieldStatus:
    matches = [r.status for r in agent.field_records if r.field == path]
    assert matches, f"no record for {path}"
    return matches[0]


# --- simple agent ---------------------------------------------------------------------------------
def test_simple_agent_is_ready_and_class_a() -> None:
    agent = convert(make_agent())
    assert agent.complexity is Complexity.A_SIMPLE
    assert agent.readiness is Readiness.READY
    assert agent.name == "Synthetische Testagent"
    assert agent.instructions == "Je bent een behulpzame assistent voor synthetische tests."
    assert status_of(agent, "name") is FieldStatus.MAPPED
    assert status_of(agent, "params.system") is FieldStatus.MAPPED
    assert status_of(agent, "meta.description") is FieldStatus.MAPPED
    assert status_of(agent, "meta.suggestion_prompts[0]") is FieldStatus.TRANSFORMED
    assert agent.conversation_starters[0].title == "Samenvatten een document"
    assert agent.recommended_settings == {"code_interpreter": False, "file_uploads": True, "web_search": False}


def test_default_vision_and_image_flags_are_post_deployment_checks() -> None:
    agent = convert(make_agent())
    phases = {a.field: a.phase for a in agent.manual_actions}
    assert phases["meta.capabilities.vision"] is ActionPhase.POST_DEPLOYMENT
    assert phases["meta.capabilities.image_generation"] is ActionPhase.POST_DEPLOYMENT


def test_image_model_makes_image_generation_blocking_review() -> None:
    agent = convert(make_agent(base_model_id="provider.model-3-pro-image-preview"))
    phases = {a.field: a.phase for a in agent.manual_actions}
    assert phases["meta.capabilities.image_generation"] is ActionPhase.PRE_DEPLOYMENT
    assert agent.readiness is Readiness.NEEDS_MANUAL_REVIEW


def test_owner_email_is_not_copied() -> None:
    agent = convert(make_agent())
    report = migration_report(agent, "2025-01-01T00:00:00Z")
    assert agent.owner_name == "Test Eigenaar"
    assert "owner@example.invalid" not in repr(report)
    assert "owner@example.invalid" not in repr(agent)


# --- knowledge ------------------------------------------------------------------------------------
def test_knowledge_agent_is_class_b_and_needs_review() -> None:
    knowledge = [
        {"type": "file", "id": "f1", "name": "doc.pdf", "size": 10, "status": "uploaded", "error": "", "file": {}},
        {"type": "web", "id": "w1", "name": "Site", "url": "https://www.example.org/info"},
        {"type": "web", "id": "s1", "name": "SP", "url": "https://contoso.sharepoint.com/sites/x"},
    ]
    agent = convert(make_agent(meta__knowledge=knowledge))
    assert agent.complexity is Complexity.B_KNOWLEDGE
    assert agent.readiness is Readiness.NEEDS_MANUAL_REVIEW
    assert [s.kind for s in agent.knowledge] == ["file", "website", "sharepoint"]
    assert all(status_of(agent, f"meta.knowledge[{i}]") is FieldStatus.REQUIRES_MANUAL_REVIEW for i in range(3))
    assert len(agent.pre_deployment_actions) == 3


def test_unknown_knowledge_type_is_reported() -> None:
    agent = convert(make_agent(meta__knowledge=[{"type": "mystery", "id": "m1", "name": "?"}]))
    assert agent.knowledge[0].kind == "unknown"
    assert any(w.code == "unknown_field" for w in agent.warnings)
    assert agent.readiness is Readiness.NEEDS_MANUAL_REVIEW


def test_knowledge_error_becomes_warning() -> None:
    item = {"type": "file", "id": "f1", "name": "x.pdf", "status": "failed", "error": "parse failed", "file": {}}
    agent = convert(make_agent(meta__knowledge=[item]))
    assert any(w.code == "knowledge_source_error" for w in agent.warnings)


# --- integrations ---------------------------------------------------------------------------------
def test_tools_make_class_c_and_require_manual_actions() -> None:
    agent = convert(make_agent(meta__toolIds=["tool_a"], meta__actionIds=["action_b"], meta__skillIds=["skill_c"]))
    assert agent.complexity is Complexity.C_INTEGRATIONS
    assert agent.readiness is Readiness.NEEDS_MANUAL_REVIEW
    kinds = {(t.kind, t.source_id) for t in agent.tools}
    assert {("tool", "tool_a"), ("action", "action_b"), ("skill", "skill_c")} <= kinds
    pre = " ".join(a.action for a in agent.pre_deployment_actions)
    for name in ("tool_a", "action_b", "skill_c"):
        assert name in pre


def test_knowledge_and_tools_is_class_c() -> None:
    agent = convert(
        make_agent(meta__toolIds=["t"], meta__knowledge=[{"type": "file", "id": "f", "name": "a", "file": {}}])
    )
    assert agent.complexity is Complexity.C_INTEGRATIONS


def test_model_parameters_require_review_and_custom_values_not_copied() -> None:
    agent = convert(make_agent(params={"system": "x", "temperature": 0.3, "custom_params": {"k": "v"}}))
    assert status_of(agent, "params.temperature") is FieldStatus.REQUIRES_MANUAL_REVIEW
    assert agent.model_parameters == {"temperature": 0.3, "custom_params": ["k"]}
    assert status_of(agent, "base_model_id") is FieldStatus.TRANSFORMED


def test_sharing_is_post_deployment_action() -> None:
    grants = [{"principal_type": "group", "principal_id": "g"}, {"principal_type": "user", "principal_id": "u"}]
    agent = convert(make_agent(access_grants=grants))
    assert agent.sharing_principals == {"group": 1, "user": 1}
    assert agent.readiness is Readiness.READY
    assert any(a.field == "access_grants" and a.phase is ActionPhase.POST_DEPLOYMENT for a in agent.manual_actions)


def test_guidelines_require_review() -> None:
    agent = convert(make_agent(meta__guidelines="Wees beleefd."))
    assert status_of(agent, "meta.guidelines") is FieldStatus.REQUIRES_MANUAL_REVIEW
    assert agent.readiness is Readiness.NEEDS_MANUAL_REVIEW


# --- missing / invalid ----------------------------------------------------------------------------
@pytest.mark.parametrize("name", [..., "", "   ", None])
def test_missing_name_blocks(name: Any) -> None:
    agent = convert(make_agent(name=name))
    assert agent.readiness is Readiness.BLOCKED
    assert status_of(agent, "name") is FieldStatus.MISSING
    report = migration_report(agent, "t")
    assert "name" in report["missing_required_fields"]


@pytest.mark.parametrize("params", [{}, {"system": ""}, {"system": "  \n "}])
def test_missing_instructions_blocks(params: dict[str, Any]) -> None:
    agent = convert(make_agent(params=params))
    assert agent.readiness is Readiness.BLOCKED
    assert "params.system" in migration_report(agent, "t")["missing_required_fields"]


def test_invalid_types_block() -> None:
    agent = convert(make_agent(meta__toolIds="not-a-list", is_active="yes"))
    assert agent.readiness is Readiness.BLOCKED
    assert {e.field for e in agent.errors} >= {"meta.toolIds", "is_active"}


@pytest.mark.parametrize("data", [[], "x", {"name": "no id"}, {"id": ""}, {"id": 5}])
def test_unidentifiable_records_are_invalid(data: Any) -> None:
    result = validate_record(SourceRecord(data, Path("x.json"), 0))
    assert not result.identifiable


# --- unknown fields / strict ----------------------------------------------------------------------
def test_unknown_fields_are_unsupported_with_warning() -> None:
    agent = convert(make_agent(extra_top="x", meta__newThing=1, params={"system": "x", "weird": 1}))
    unsupported = migration_report(agent, "t")["unsupported_fields"]
    assert {"extra_top", "meta.newThing", "params.weird"} <= set(unsupported)
    assert sum(w.code == "unknown_field" for w in agent.warnings) == 3
    assert agent.readiness is Readiness.READY


def test_strict_mode_turns_unknown_fields_into_errors() -> None:
    agent = convert(make_agent(extra_top="x"), strict=True)
    assert agent.readiness is Readiness.BLOCKED
    assert any(e.code == "unknown_field" for e in agent.errors)


def test_unknown_capability_is_reported() -> None:
    agent = convert(make_agent(meta__capabilities={"teleport": True}))
    assert status_of(agent, "meta.capabilities.teleport") is FieldStatus.UNSUPPORTED


# --- instructions checks --------------------------------------------------------------------------
def test_prompt_variables_require_rewrite() -> None:
    agent = convert(make_agent(params={"system": "Vandaag is {{CURRENT_DATE}} voor {{ USER_NAME }}."}))
    assert any(w.code == "prompt_variables" and "CURRENT_DATE, USER_NAME" in w.message for w in agent.warnings)
    assert agent.readiness is Readiness.NEEDS_MANUAL_REVIEW


def test_long_instructions_flagged() -> None:
    agent = convert(make_agent(params={"system": "x" * 50}), settings=Settings(max_instructions_chars=10))
    assert any(w.code == "instructions_too_long" for w in agent.warnings)
    assert agent.readiness is Readiness.NEEDS_MANUAL_REVIEW


def test_too_many_starters_flagged() -> None:
    prompts = [{"content": f"vraag {i}", "title": [f"t{i}"]} for i in range(3)]
    agent = convert(make_agent(meta__suggestion_prompts=prompts), settings=Settings(max_conversation_starters=2))
    assert any(w.code == "too_many_starters" for w in agent.warnings)


def test_empty_starter_skipped() -> None:
    agent = convert(make_agent(meta__suggestion_prompts=[{"content": " ", "title": ["x"]}, {"content": "ok"}]))
    assert [s.text for s in agent.conversation_starters] == ["ok"]
    assert agent.conversation_starters[0].title is None


# --- misc -----------------------------------------------------------------------------------------
@pytest.mark.parametrize(
    ("value", "expected"),
    [
        (1_700_000_000, "2023-11-14T22:13:20Z"),
        (1_700_000_000_000, "2023-11-14T22:13:20Z"),
        (1_700_000_000_000_000_000, "2023-11-14T22:13:20Z"),
        ("x", None),
        (True, None),
    ],
)
def test_epoch_to_iso(value: Any, expected: str | None) -> None:
    assert epoch_to_iso(value) == expected


def test_inactive_agent_warns() -> None:
    agent = convert(make_agent(is_active=False))
    assert any(w.code == "inactive_agent" for w in agent.warnings)


def test_duplicate_ids_deduplicated_newest_wins() -> None:
    old = SourceRecord(make_agent(updated_at=1, name="Oud"), Path("a.json"), 0)
    new = SourceRecord(make_agent(updated_at=2, name="Nieuw"), Path("b.json"), 0)
    agents, _ = convert_records([old, new], Settings(), strict=False)
    assert len(agents) == 1
    assert agents[0].name == "Nieuw"
    assert any(w.code == "duplicate_source" and "different" in w.message for w in agents[0].warnings)


def test_every_field_has_a_valid_status() -> None:
    agent = convert(make_agent(meta__toolIds=["t"], meta__tts={"voice": "x"}, meta__hidden=True))
    allowed = set(FieldStatus)
    assert all(r.status in allowed for r in agent.field_records)
    assert agent.field_records, "expected field records"


def test_mapper_reusable_across_agents() -> None:
    mapper = AgentMapper(Settings())
    first = mapper.map(SourceRecord(make_agent(id="a1"), Path("x.json"), 0))
    second = mapper.map(SourceRecord(make_agent(id="a2", meta__toolIds=["t"]), Path("x.json"), 1))
    assert not first.tools or all(t.kind != "tool" for t in first.tools)
    assert any(t.kind == "tool" for t in second.tools)
