from __future__ import annotations

import asyncio
import ast
import importlib.util
import inspect
import json
from pathlib import Path

import pytest
import yaml


def _module():
    path = Path(__file__).resolve().parents[1] / "handlers" / "main.py"
    spec = importlib.util.spec_from_file_location(
        "builder_sdk_control_skill_test_handler", path
    )
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


@pytest.fixture(autouse=True)
def local_trial_sdk(monkeypatch):
    from adaos.sdk import applications as catalog
    monkeypatch.setattr(catalog, "get_lifecycle_for_source", lambda *args, **kwargs: {"available": False})
    from adaos.sdk.builder import applications
    from adaos.sdk.developer import compositions

    calls = []
    monkeypatch.setattr(compositions, "project_for_component", lambda _ref: None)
    monkeypatch.setattr(applications, "production_webspace_id", lambda value: "desktop")
    monkeypatch.setattr(
        applications,
        "verify_candidate_access",
        lambda *args, **kwargs: {
            "required": False,
            "status": "not_applicable",
            "reason": "unit_test_without_application_aggregate",
        },
    )
    def place(candidate_id, **kwargs):
        calls.append((candidate_id, kwargs))
        return {"ok": True, "trial_activation": {
            "activation_id": "trial:" + candidate_id,
            "target": {"webspace_id": kwargs["webspace_id"], "space_kind": "workspace"},
            "data_mode": "empty", "runtime_binding": {"kind": "isolated_trial_workspace"}}}
    monkeypatch.setattr(applications, "place_local_trial", place)
    return calls


def test_replaying_existing_trial_still_reconciles_native_desktop(local_trial_sdk, monkeypatch):
    module = _module()
    state = {"generation": 7, "project": {"placements": [{
        "kind": "trial", "status": "active", "result_ref": {"id": "candidate-example"},
        "target": {"webspace_id": "desktop"}}]}, "delivery": {
            "status": "trial", "candidate_id": "candidate-example", "package_digest": "sha256:example",
            "release_digest": "sha256:release"}}
    monkeypatch.setattr(module.workflow, "get_state", lambda *args: state)
    for _ in range(2):
        result = module._ensure_trial_placement("scenario", "example", result={},
            candidate_id="candidate-example", release_data={"version": "0.1.0"},
            package_digest="sha256:example", trial_workflow=state, webspace_id="desktop-dev", meta=None)
        assert result == state
    assert len(local_trial_sdk) == 2
    assert all(call[1]["webspace_id"] == "desktop" for call in local_trial_sdk)


@pytest.mark.parametrize("changed", [None, "status", "candidate_id", "package_digest", "release_digest"])
def test_trial_placement_refreshes_generation_but_not_candidate(monkeypatch, local_trial_sdk, changed):
    module = _module()
    before = {"generation": 7, "project": {"placements": []}, "delivery": {
        "status": "trial", "candidate_id": "candidate-example", "package_digest": "sha256:example",
        "release_digest": "sha256:release"}}
    current = {**before, "generation": 8, "delivery": dict(before["delivery"])}
    if changed:
        current["delivery"][changed] = "different"
    monkeypatch.setattr(module.workflow, "get_state", lambda *args: current)
    writes = []
    def record(*args, expected_generation):
        assert expected_generation == 8
        writes.append(args)
        return {"workflow": current}
    monkeypatch.setattr(module.workflow, "record_project_placement", record)
    def reconcile():
        return module._ensure_trial_placement("scenario", "example", result={}, candidate_id="candidate-example",
            release_data={"version": "0.1.0"}, package_digest="sha256:example", trial_workflow=before,
            webspace_id="desktop-dev", meta=None)
    if changed:
        with pytest.raises(ValueError, match="delivery changed"):
            reconcile()
        assert not writes
    else:
        assert reconcile() == current
        assert len(writes) == 1


def test_handler_has_sdk_only_adaos_imports() -> None:
    path = Path(__file__).resolve().parents[1] / "handlers" / "main.py"
    tree = ast.parse(path.read_text(encoding="utf-8"))
    imports: list[str] = []
    for node in ast.walk(tree):
        if isinstance(node, ast.ImportFrom) and node.module:
            imports.append(node.module)
        elif isinstance(node, ast.Import):
            imports.extend(alias.name for alias in node.names)
    adaos_imports = [
        name for name in imports if name == "adaos" or name.startswith("adaos.")
    ]

    assert adaos_imports
    assert all(
        name == "adaos.sdk" or name.startswith("adaos.sdk.") for name in adaos_imports
    )


def test_access_review_binds_declared_permissions_to_sealed_automation(monkeypatch) -> None:
    from adaos.sdk.builder import applications, automation

    module = _module()
    monkeypatch.setattr(module, "_identity", lambda *_args: ("project", "roster"))
    monkeypatch.setattr(module, "_execution_identity", lambda *_args: ("scenario", "roster"))
    monkeypatch.setattr(
        applications,
        "project_access_contract",
        lambda *_args, **_kwargs: {
            "status": "present",
            "declaration_status": "present",
            "authority_status": "valid",
            "project_ref": "project:roster",
            "manifest_ref": "projects/roster/project.yaml",
            "manifest_digest": "sha256:" + "d" * 64,
            "profile_digest": "sha256:" + "e" * 64,
            "profile": {
                "required": [
                    {"id": "workspace.read", "purpose": "Read roster"},
                    {"id": "workspace.write", "purpose": "Manage roster"},
                ],
                "optional": [],
                "data_practices": {
                    "collected": ["volunteer_profile"],
                    "linked_to_user": ["volunteer_profile"],
                    "sent_off_device": [],
                    "retention": "Until removed",
                },
            },
            "roles": [
                {
                    "id": "viewer",
                    "title": "Viewer",
                    "grants": ["workspace.read"],
                    "assignable_to": ["guest"],
                }
            ],
            "statically_inferred": ["workspace.read", "workspace.write"],
            "undeclared_inferred": [],
            "unused_declared": [],
            "diagnostics": [],
        },
    )
    monkeypatch.setattr(
        automation,
        "trial_verification_evidence",
        lambda **_kwargs: {
            "ok": True,
            "status": "ready",
            "task_id": "task.01TEST",
            "source_commit": "a" * 40,
            "release_scope": "trial",
            "regression_evidence": ["suite:checkpoint:test-report"],
            "access_matrix_evidence": ["suite:access-matrix:contract"],
            "audit_evidence": ["provenance:test"],
        },
    )

    review = module.get_project_access_contract("project", "roster")

    assert review["status"] == "ready"
    assert review["approval_required"] is True
    assert review["verification_task_id"] == "task.01TEST"
    evidence = review["verification_evidence"]
    assert evidence["source_commit"] == "a" * 40
    assert evidence["observed_capabilities"] == ["workspace.read", "workspace.write"]
    assert evidence["release_scope"] == "trial"
    assert evidence["disclosure_evidence"]
    assert evidence["redaction_evidence"]


def test_workbench_tools_manifest_matches_python_parameters() -> None:
    module = _module()
    manifest = yaml.safe_load((Path(__file__).resolve().parents[1] / "skill.yaml").read_text(encoding="utf-8"))
    names = {"get_workbench", "get_review", "get_codex_options", "set_codex_profile", "get_model_settings",
             "get_prototype_model_choices", "save_specification_delta", "get_workbench_messages",
             "append_discussion", "read_readme", "save_readme", "get_about", "list_icon_drafts",
             "get_data_profiles", "select_data_profile"}
    for entry in manifest["tools"]:
        if entry["name"] in names:
            signature = inspect.signature(getattr(module, entry["name"]))
            assert set(entry["input_schema"]["properties"]) <= set(signature.parameters), entry["name"]


def test_builder_declares_application_lifecycle_capabilities() -> None:
    manifest = yaml.safe_load(
        (Path(__file__).resolve().parents[1] / "skill.yaml").read_text(encoding="utf-8")
    )

    assert set(manifest["capabilities"]) >= {
        "applications.develop",
        "applications.publish",
    }


def test_data_profile_tools_use_the_selected_projects_scenario_and_builder_host(monkeypatch) -> None:
    module = _module()
    monkeypatch.setattr(module, "_execution_identity", lambda *_args: ("scenario", "primary"))
    monkeypatch.setattr(module, "_preview_source_webspace_id", lambda *_args: "desktop")
    monkeypatch.setattr(
        module.preview,
        "get_data_profile",
        lambda scenario_id, **kwargs: {
            "scenario_id": scenario_id,
            "profile_id": "fixture",
            "generation": 2,
            "options": [{"id": "fixture", "label": "Fixture"}],
            **kwargs,
        },
    )
    selected = []
    monkeypatch.setattr(
        module.preview,
        "select_data_profile",
        lambda *args, **kwargs: selected.append((args, kwargs)) or {"ok": True},
    )

    listed = module.get_data_profiles("project", "application", webspace_id="desktop-dev")
    switched = module.select_data_profile(
        "fixture",
        2,
        object_type="project",
        object_id="application",
        webspace_id="desktop-dev",
    )

    assert listed["items"] == [{"id": "fixture", "label": "Fixture"}]
    assert listed["source_webspace_id"] == "desktop"
    assert switched == {"ok": True}
    assert selected == [(('primary', 'fixture'), {
        "expected_generation": 2,
        "confirmed": False,
        "source_webspace_id": "desktop",
    })]


def test_workbench_projects_canonical_state_without_fixture_or_inferred_actor(monkeypatch) -> None:
    module = _module()
    monkeypatch.setattr(module, "get_project", lambda *args: {"title": "A long application suffix", "availability_state": "available"})
    monkeypatch.setattr(module, "_execution_identity", lambda *args: ("scenario", "primary"))
    monkeypatch.setattr(module.compositions, "get", lambda *args: {"development": {"initiator_ref": "scenario:initiating_app"}})
    monkeypatch.setattr(module.workflow, "get_state", lambda *args: {
        "generation": 42, "active_phase": "automation",
        "workflow_description": {"state": "automation_waiting", "progress": {"wait_explanation": "Pending execution"},
            "allowed_commands": [{"command": "accept_verification", "executor": {"available": False}},
                                 {"command": "retry_automation", "executor": {"available": True}}]},
        "prototype": {"head_revision": "008", "acceptance": {"revision": "008", "behavior_checks": [
            {"id": "render.ready", "status": "passed", "evidence_refs": ["report.json"]}]}},
        "change": {"change_id": "change.1", "source_message_ids": ["message.1"],
                   "issues": [{"issue_id": "issue.1", "lane": "automation", "source_message_ids": ["message.1"]}],
                   "runs": [{"run_id": "run.1", "activity": "automation_started", "status": "running", "input_refs": ["input.1"]}]}})
    result = module.get_workbench("project", "sample")
    assert result["commands"] == {"retry_automation": True}
    assert result["view"]["title"] == "A long application suffix"
    assert result["current"]["summary"] == "Pending execution"
    assert "actor" not in result["current"]
    assert result["revision_label"] == "008 | change.1"
    assert result["initiator"] == "scenario:initiating_app"
    assert result["issues"][0]["sources"] == "message.1"
    assert result["runs"][0]["stage"] == "automation_started"
    assert result["checks"][0]["evidence_refs"] == ["report.json"]


@pytest.mark.parametrize("phase,status,summary", [
    ("automation", "failed", "automation_failed"),
    ("automation", "cancelled", "automation_cancelled"),
    ("automation", "running", "automation_ready"),
    ("prototype", "failed", "automation_ready"),
])
def test_workbench_distinguishes_execution_failure_from_retry_gate(monkeypatch, phase, status, summary) -> None:
    module = _module()
    monkeypatch.setattr(module, 'get_clarification', lambda *args: {'pending': False})
    monkeypatch.setattr(module, "get_project", lambda *args: {"title": "Sample"})
    monkeypatch.setattr(module, "_execution_identity", lambda *args: ("scenario", "primary"))
    monkeypatch.setattr(module.compositions, "get", lambda *args: {})
    monkeypatch.setattr(module.workflow, "get_state", lambda *args: {
        "active_phase": phase, "automation": {"status": status, "head_task_id": "task.current"},
        "workflow_description": {"state": "automation_ready", "allowed_commands": [{"command": "retry_automation"}]},
    })
    result = module.get_workbench("project", "sample")
    assert result["current"]["id"] == "automation_ready"
    assert result["current"]["summary"] == summary
    assert result["current"]["summary_i18n"]["key"] == "builder.workbench.state." + summary
    assert result["commands"] == {"retry_automation": True}


def test_workbench_projects_cancelled_terminal_failure_as_cancellation(monkeypatch) -> None:
    module = _module()
    monkeypatch.setattr(module, 'get_clarification', lambda *args: {'pending': False})
    monkeypatch.setattr(module, "get_project", lambda *args: {"title": "Sample"})
    monkeypatch.setattr(module, "_execution_identity", lambda *args: ("scenario", "primary"))
    monkeypatch.setattr(module.compositions, "get", lambda *args: {})
    monkeypatch.setattr(module.workflow, "get_state", lambda *args: {
        "active_phase": "automation",
        "automation": {
            "status": "failed",
            "head_task_id": "task.cancelled",
            "error": "Cancelled before activation; Builder implementation is direct.",
        },
        "workflow_description": {
            "state": "automation_ready",
            "allowed_commands": [{"command": "retry_automation"}],
        },
    })

    result = module.get_workbench("project", "sample")

    assert result["current"]["execution_status"] == "cancelled"
    assert result["current"]["summary"] == "automation_cancelled"
    assert result["commands"] == {"retry_automation": True}


def test_missing_workbench_clears_previous_actions_and_evidence(monkeypatch) -> None:
    module = _module()
    monkeypatch.setattr(module, "get_project", lambda *args: {"availability_state": "not_found", "working_label": "Project not found"})
    monkeypatch.setattr(module.workflow, "get_state", lambda *args: pytest.fail("Missing project must not create workflow state"))
    result = module.get_workbench("project", "removed")
    assert result["commands"] == {}
    assert result["issues"] == result["runs"] == result["checks"] == []
    assert result["view"]["current"]["summary"] == "Project not found"


@pytest.mark.parametrize("task,receipts,expected", [
    ("task.new", [], "missing"),
    ("task.old", [{"requirement_id": "check", "ok": True, "digest": "sha256:old"}], "stale_or_unavailable"),
    ("task.new", [{"requirement_id": "check", "ok": False, "digest": "sha256:new"}], "recorded"),
])
def test_review_separates_prototype_from_actual_current_automation_evidence(monkeypatch, task, receipts, expected) -> None:
    module = _module()
    monkeypatch.setattr(module, "get_workbench", lambda *args: {"automation_task_id": "task.new", "checks": [
        {"id": "layout", "stage": "prototype", "result": "passed", "scope": "008"}]})
    monkeypatch.setattr(module, "_execution_identity", lambda *args: ("scenario", "primary"))
    monkeypatch.setattr(module.automation, "get_state", lambda **kwargs: {"session": {
        "current_task_id": task, "status": "completed", "completion_readiness": {
            "task_id": task, "ok": True, "acceptance": {"ok": True, "receipts": receipts}}}})
    result = module.get_review("project", "sample", "desktop-dev")
    assert result["automation_evidence"] == expected
    assert result["items"][0]["stage"] == "prototype"
    assert result["items"][1]["scope"] == "task.new"
    assert result["items"][1]["result"] == ("failed" if expected == "recorded" else expected)


def test_codex_preferences_resolve_aggregate_primary_without_changing_prototype(monkeypatch) -> None:
    module = _module()
    calls = []
    monkeypatch.setattr(module, "_execution_identity", lambda *args: ("scenario", "primary"))
    monkeypatch.setattr(module.model_settings, "set_codex_profile", lambda *args, **kwargs: calls.append((args, kwargs)) or {"ok": True})
    module.set_codex_profile("gpt-5.5", "high", "project", "aggregate")
    assert calls == [(("scenario", "primary"), {"model": "gpt-5.5", "reasoning_effort": "high"})]


def test_retry_automation_uses_current_primary_codex_profile(monkeypatch) -> None:
    module = _module()
    calls = []
    profile = {
        "provider": "openai-codex-cli",
        "model": "gpt-5.5",
        "reasoning_effort": "high",
    }
    monkeypatch.setattr(
        module, "_execution_identity", lambda *args: ("scenario", "primary")
    )
    monkeypatch.setattr(
        module.prompt_context,
        "get",
        lambda *args: {"builder_codex_profile": profile},
    )
    monkeypatch.setattr(
        module.automation,
        "retry_failed",
        lambda **kwargs: calls.append(kwargs) or {"ok": True},
    )

    module.retry_failed_automation("project", "aggregate", "desktop-dev")

    assert calls[0]["agent_profile"] == profile


def test_requirement_editor_saves_delta_with_exact_generation(monkeypatch) -> None:
    module = _module()
    calls = []
    monkeypatch.setattr(module, "_execution_identity", lambda *args: ("scenario", "primary"))
    monkeypatch.setattr(module.workflow, "save_specification_delta", lambda *args, **kwargs: calls.append((args, kwargs)) or {"ok": True})
    delta = {"operations": [{"op": "add", "stage": "prototype", "title": "A requirement"}]}
    module.save_specification_delta(json.dumps(delta), 12, "change.1", "project", "aggregate")
    assert calls[0][0] == ("scenario", "primary", delta)
    assert calls[0][1]["expected_generation"] == 12
    assert calls[0][1]["change_id"] == "change.1"


def test_prototype_model_preference_reaches_the_primary_execution_context(monkeypatch) -> None:
    module = _module()
    calls = []
    monkeypatch.setattr(module, "_execution_identity", lambda *args: ("scenario", "primary"))
    monkeypatch.setattr(module, "get_llm_options", lambda *args: {"options": [{"id": "gpt-5", "provider": "openai"}]})
    monkeypatch.setattr(module.prompt_context, "set_preferences", lambda *args, **kwargs: calls.append((args, kwargs)) or {"ok": True})
    module.set_llm_profile("gpt-5", "project", "aggregate")
    assert calls[0][0] == ("scenario", "primary")
    assert calls[0][1]["llm_model"] == "gpt-5"


def test_personal_model_choice_is_distinct_pinned_and_saved_without_root_substitution(monkeypatch):
    from adaos.sdk import ai
    module = _module()
    monkeypatch.setattr(module, '_execution_identity', lambda *args: ('scenario', 'primary'))
    monkeypatch.setattr(module, 'list_llm_models', lambda **_: {'data': [{'id': 'same-model', 'provider': 'openai'}]})
    monkeypatch.setattr(module, '_context', lambda *args: {'llm_profile': {'id': 'chatgpt/same-model'}})
    monkeypatch.setattr(ai, 'status', lambda: {'plan_enabled': True, 'binding_ref': 'exact-binding'})
    monkeypatch.setattr(ai, 'models', lambda: [{'id': 'same-model'}, {'id': 'not-available', 'available': False},
        {'id': 'not-admitted', 'reason': 'unsupported'}])
    calls = []
    monkeypatch.setattr(module.prompt_context, 'set_preferences', lambda *args, **kwargs: calls.append((args, kwargs)) or {'ok': True})
    options = module.get_llm_options('project', 'aggregate')
    assert options['value'] == 'chatgpt/same-model'
    assert [row['id'] for row in options['options']] == ['same-model', 'chatgpt/same-model']
    assert [row['selected'] for row in options['options']] == [False, True]
    module.set_llm_profile('chatgpt/same-model', 'project', 'aggregate')
    assert calls[0][0] == ('scenario', 'primary')
    saved = calls[0][1]
    assert saved['llm_model'] == 'same-model'
    assert saved['llm_profile']['resource_ref'] == ai.RESOURCE_REF
    assert saved['llm_profile']['binding_ref'] == 'exact-binding'
    assert saved['llm_profile']['subscription_output_policy'] == 'provider_default'


def test_disconnected_personal_selection_never_becomes_same_named_root_choice(monkeypatch):
    from adaos.sdk import ai
    module = _module()
    monkeypatch.setattr(module, '_execution_identity', lambda *args: ('scenario', 'primary'))
    monkeypatch.setattr(module, 'list_llm_models', lambda **_: {'data': [{'id': 'same-model', 'provider': 'openai'}]})
    monkeypatch.setattr(module, '_context', lambda *args: {'llm_profile': {'id': 'chatgpt/same-model'}})
    monkeypatch.setattr(ai, 'status', lambda: {'plan_enabled': False})
    monkeypatch.setattr(ai, 'models', lambda: pytest.fail('Disconnected catalog must not be queried'))
    options = module.get_llm_options('project', 'aggregate')
    assert options['value'] == 'chatgpt/same-model'
    assert not any(row['selected'] for row in options['options'])
    with pytest.raises(ValueError, match='not available'):
        module.set_llm_profile('chatgpt/same-model', 'project', 'aggregate')


def test_readme_conflict_does_not_record_a_successful_change(monkeypatch) -> None:
    module = _module()
    def reject(*args, **kwargs):
        assert kwargs["expected_digest"] == "old"
        raise ValueError("stale edit")
    monkeypatch.setattr(module.documents, "write", reject)
    monkeypatch.setattr(module, "_record_project_change", lambda **kwargs: pytest.fail("Write failed"))
    with pytest.raises(ValueError, match="stale edit"):
        module.save_readme("new text", "old", "project", "sample")


@pytest.mark.parametrize("registered", [True, False])
def test_about_uses_only_registered_owner_and_real_document(monkeypatch, registered):
    module = _module()
    monkeypatch.setattr(module, "_project_descriptor", lambda *args: {
        "title": "Actual application", "version": "1.2.3", "owner": "Untrusted manifest claim"})
    def identity(application_id):
        assert application_id == "sample"
        if not registered:
            raise FileNotFoundError(application_id)
        return {"display_name": "Registered owner", "publisher_ref": "subnet:foreign"}
    monkeypatch.setattr(module.applications, "get_identity", identity)
    monkeypatch.setattr(module.documents, "read", lambda *args: {"text": "Actual README", "digest": "sha256:one"})
    result = module.get_about("project", "sample")
    assert result["text"] == "Actual README" and result["version"] == "1.2.3"
    assert result["owner_ref"] == ("subnet:foreign" if registered else "")
    assert result["owner_status"] == ("registered" if registered else "not_registered")
    assert "Untrusted" not in json.dumps(result)


def test_about_does_not_hide_identity_errors_or_infer_component_owner(monkeypatch):
    module = _module()
    monkeypatch.setattr(module, "_project_descriptor", lambda *args: {})
    monkeypatch.setattr(module.documents, "read", lambda *args: {})
    def broken(*args):
        raise PermissionError("denied")
    monkeypatch.setattr(module.applications, "get_identity", broken)
    with pytest.raises(PermissionError):
        module.get_about("project", "sample")
    assert module.get_about("skill", "sample")["owner_status"] == "not_registered"


def test_icon_history_is_read_only_and_scoped_to_application(monkeypatch):
    module = _module()
    monkeypatch.setattr(module, "_project_descriptor", lambda *args: {})
    def drafts(**kwargs):
        assert kwargs == {"context": {"project_ref": "project:sample", "purpose": "application_icon"}, "limit": 10}
        return [{"request_id": "existing", "status": "completed"}]
    monkeypatch.setattr(module.image_generation, "list_drafts", drafts)
    monkeypatch.setattr(module.image_generation, "generate", lambda **kwargs: pytest.fail("No generation on read"))
    assert module.list_icon_drafts("project", "sample")["items"][0]["request_id"] == "existing"


def test_informal_note_is_persisted_but_does_not_execute(monkeypatch) -> None:
    module = _module()
    calls = []
    monkeypatch.setattr(module, "get_workbench_messages", lambda *args: {"conversation_id": "conv", "thread_id": "sample:discussion"})
    monkeypatch.setattr(module.conversation, "append", lambda **kwargs: calls.append(kwargs) or {"message_id": "message.1"})
    monkeypatch.setattr(module.automation, "start", lambda **kwargs: pytest.fail("Discussion is not task authorization"))
    result = module.append_discussion("A note", "project", "sample", "desktop-dev")
    assert calls[0]["thread_id"] == "sample:discussion"
    assert calls[0]["meta"]["project_ref"] == "project:sample"
    assert result["disposition"] == "discussion_only"


def test_development_session_resolution_is_scoped_to_selected_project(
    monkeypatch,
) -> None:
    module = _module()
    captured = {}
    monkeypatch.setattr(
        module.preview,
        "get_binding",
        lambda _source: {
            "selection": {"object_type": "project", "object_id": "applications"}
        },
    )
    monkeypatch.setattr(
        module.development_sessions,
        "binding_for_selection",
        lambda source, selected_ref: captured.update(
            {"source": source, "selected_ref": selected_ref}
        )
        or None,
    )

    assert module._bound_development_session("desktop-dev") is None
    assert captured == {
        "source": "desktop-dev",
        "selected_ref": "project:applications",
    }


def test_unrelated_project_does_not_inherit_webspace_development_session(
    monkeypatch,
) -> None:
    module = _module()
    monkeypatch.setattr(
        module, "_preview_source_webspace_id", lambda *_args: "desktop-dev"
    )
    monkeypatch.setattr(module, "_bound_development_session", lambda _source: None)

    result = module.get_development_session(webspace_id="desktop-dev")

    assert result["ok"] is True
    assert result["bound"] is False
    assert "No external Development Session" in result["content"]


def test_development_session_mutations_fail_closed_for_unrelated_project(
    monkeypatch,
) -> None:
    module = _module()
    monkeypatch.setattr(
        module, "_preview_source_webspace_id", lambda *_args: "desktop-dev"
    )
    monkeypatch.setattr(module, "_bound_development_session", lambda _source: None)

    with pytest.raises(ValueError, match="selected Builder project"):
        module.review_development_changes(["skills/applications/skill.yaml"])
    with pytest.raises(ValueError, match="selected Builder project"):
        module.request_development_scope(
            "skill:another",
            "Need a reviewed dependency change",
        )


def test_manifest_declares_trusted_local_effects_for_interactive_tools() -> None:
    manifest_path = Path(__file__).resolve().parents[1] / "skill.yaml"
    manifest = yaml.safe_load(manifest_path.read_text(encoding="utf-8"))
    tools = {item["name"]: item for item in manifest["tools"]}

    assert tools["save_project_file"]["side_effects"] == "local_write"
    assert tools["create_project"]["side_effects"] == "local_write"
    assert tools["start_automation"]["side_effects"] == "local_write"
    assert tools["submit_automation"]["side_effects"] == "local_write"
    assert tools["save_prompt_context"]["side_effects"] == "local_write"
    assert tools["append_prompt_addendum"]["side_effects"] == "local_write"
    assert tools["set_llm_profile"]["side_effects"] == "local_write"
    assert tools["update_project_metadata"]["side_effects"] == "local_write"
    assert tools["archive_project"]["side_effects"] == "local_write"
    assert "update_project" not in tools
    assert tools["select_preview"]["side_effects"] == "ui_navigation"
    assert tools["select_preview_target"]["side_effects"] == "ui_navigation"
    assert tools["transition_workflow"]["side_effects"] == "local_write"
    assert tools["accept_prototype"]["side_effects"] == "local_write"
    transition_actions = tools["transition_workflow"]["input_schema"]["properties"][
        "action"
    ]["enum"]
    assert {
        "reconcile_automation",
        "reconcile_verification",
        "reconcile_publication",
    }.issubset(transition_actions)
    assert tools["inspect_process_ref"]["side_effects"] == "local_write"
    assert tools["apply_semantic_ui_change"]["side_effects"] == "local_write"
    assert tools["register_review_constraint"]["side_effects"] == "local_write"
    assert tools["evaluate_review_constraints"]["side_effects"] == "local_write"
    assert tools["get_interaction_frame"]["side_effects"] == "none"
    assert tools["list_development_feedback"]["side_effects"] == "none"
    assert tools["get_development_feedback"]["side_effects"] == "none"
    assert tools["get_process"]["side_effects"] == "none"
    assert tools["get_project_placement_navigation"]["side_effects"] == "ui_navigation"
    assert tools["get_change_context"]["side_effects"] == "none"
    assert tools["plan_change_set"]["side_effects"] == "local_write"
    assert tools["add_change_issues"]["side_effects"] == "local_write"
    assert tools["update_change_issue"]["side_effects"] == "local_write"
    assert tools["link_dependency_checkpoint"]["side_effects"] == "local_write"
    link_schema = tools["link_dependency_checkpoint"]["input_schema"]
    assert set(link_schema["required"]) == {
        "object_type",
        "object_id",
        "dependency_type",
        "dependency_id",
        "checkpoint_change_id",
    }
    assert tools["return_to_prototype"]["side_effects"] == "local_write"
    assert tools["recover_validated_automation"]["side_effects"] == "local_write"
    assert tools["reconcile_automation_checkpoint"]["side_effects"] == "external_write"
    assert tools["apply_subscription_update"]["side_effects"] == "external_write"
    assert tools["push_project"]["side_effects"] == "local_write"
    assert tools["publish_project"]["side_effects"] == "external_write"
    assert tools["delete_project"]["side_effects"] == "external_write"
    declared_effects = {"none", "read_only", "local_write", "ui_navigation", "external_write"}
    assert all(tool.get("side_effects") in declared_effects for tool in tools.values())
    push_schema = tools["push_project"]["input_schema"]
    assert "checkpoint_id" in push_schema["required"]
    assert push_schema["properties"]["checkpoint_id"]["minLength"] == 1
    assert (
        "project"
        in tools["list_projects"]["input_schema"]["properties"]["kind"]["enum"]
    )
    assert (
        "project"
        in tools["get_project"]["input_schema"]["properties"]["object_type"]["enum"]
    )
    assert (
        "project"
        in tools["push_project"]["input_schema"]["properties"]["object_type"]["enum"]
    )
    assert (
        "project"
        in tools["start_automation"]["input_schema"]["properties"]["object_type"][
            "enum"
        ]
    )
    assert (
        "project"
        in tools["publish_project"]["input_schema"]["properties"]["object_type"]["enum"]
    )


def test_subscription_update_projection_exposes_review_contract(monkeypatch) -> None:
    module = _module()
    monkeypatch.setattr(
        module.projects,
        "inspect_subscription_update",
        lambda _project_id: {
            "ok": True,
            "subscription": {
                "project_id": "builder",
                "policy": "notify",
                "installed_release": "builder@1.0.0",
            },
            "pointer": {"release": "builder@1.1.0"},
            "available": True,
            "activation_allowed": True,
            "update_plan": {
                "plan_digest": "sha256:" + "a" * 64,
                "activation": {
                    "target_release": "builder@1.1.0",
                    "observed_lock_digest": "sha256:" + "b" * 64,
                    "component_changes": {
                        "added": ["skill:builder_skill"],
                        "changed": ["scenario:builder"],
                        "removed": [],
                        "retained": [],
                    },
                    "resolved_dependencies": [
                        {
                            "kind": "skill",
                            "artifact_id": "builder_skill",
                            "version": "1.1.0",
                        }
                    ],
                    "permissions": {"introduced": ["network.read"], "removed": []},
                    "schemas": {"added": ["builder.v2"], "changed": [], "removed": []},
                    "migrations": {"count": 1, "rollback_ready": True},
                    "rollback": {
                        "available": True,
                        "reason": "previous_workspace_lock",
                    },
                    "warnings": [],
                },
            },
        },
    )

    result = module.get_subscription_update("scenario", "builder")

    assert result["available"] is True
    assert result["target_release"] == "builder@1.1.0"
    assert "scenario:builder" in result["components"]
    assert "skill:builder_skill @ 1.1.0" in result["dependencies"]
    assert result["permissions"] == "network.read"
    assert result["rollback_available"] is True


def test_subscription_update_apply_binds_digest_and_explicit_attempt(
    monkeypatch,
) -> None:
    module = _module()
    calls: list[dict] = []

    async def _apply(kind: str, project_id: str, **kwargs):
        calls.append({"kind": kind, "project_id": project_id, **kwargs})
        return {"ok": True, "mode": "package_activation"}

    monkeypatch.setattr(module.projects, "apply_subscription_update", _apply)
    result = asyncio.run(
        module.apply_subscription_update(
            "sha256:" + "a" * 64,
            "scenario",
            "builder",
            approve_permissions=True,
            webspace_id="desktop",
        )
    )

    assert result["idempotency_key"] == (
        "builder-update:scenario:builder:sha256:" + "a" * 64
    )
    assert calls[0]["expected_plan_digest"] == "sha256:" + "a" * 64
    assert calls[0]["permission_decision"]["actor"] == "builder.user"
    assert calls[0]["idempotency_key"] == result["idempotency_key"]


def test_push_requires_explicit_checkpoint_identity() -> None:
    module = _module()

    try:
        module.push_project(checkpoint_id="   ")
    except ValueError as exc:
        assert str(exc) == "checkpoint_id is required"
    else:
        raise AssertionError("blank checkpoint identity must be rejected")


def test_push_requires_explicit_confirmation() -> None:
    module = _module()

    try:
        module.push_project(checkpoint_id="checkpoint-1")
    except ValueError as exc:
        assert str(exc) == "Checkpoint acceptance requires explicit user confirmation"
    else:
        raise AssertionError("unconfirmed checkpoint acceptance must be rejected")


def _root_mgmnt_project(manifest_digest: str = "sha256:" + "c" * 64) -> dict:
    return {
        "schema": "adaos.project.v1",
        "kind": "project",
        "id": "root_mgmnt",
        "version": "0.1.0",
        "profiles": ["adaos.root_mgmnt.operator.v1"],
        "components": {
            "owned": [
                {"ref": "scenario:root_mgmnt_ops", "role": "primary"},
                {"ref": "skill:root_mgmnt", "role": "implementation"},
            ],
            "dependencies": [],
        },
        "entrypoints": [
            {
                "id": "ops",
                "presentation": "scenario:root_mgmnt_ops",
                "default": True,
                "bindings": {"operator_scope": "root"},
            }
        ],
        "catalog": {
            "title": "Root Management",
            "description": "Private operator project",
            "categories": ["ops"],
            "tags": ["root"],
        },
        "lifecycle": {
            "uninstall": {
                "components": "retain",
                "runtime_data": "retain",
                "source_artifacts": "retain",
            }
        },
        "manifest_digest": manifest_digest,
    }


def _idle_builder_workflow() -> dict:
    return {
        "active_phase": "prototype",
        "prototype": {"status": "working"},
        "automation": {"status": "not_started"},
        "delivery": {"status": "idle"},
        "publication": {"status": "not_started"},
        "change_set": None,
        "capabilities": {
            "can_edit_prototype": True,
            "can_stabilize_prototype": True,
            "can_handoff_to_automation": True,
            "can_edit_automation": False,
            "can_return_to_prototype": False,
            "can_prepare_candidate": False,
            "can_decide_candidate": False,
            "can_publish": False,
            "can_preview_prototype": True,
            "can_preview_automation": False,
            "can_preview_publication": False,
            "can_plan_change_set": True,
            "can_update_change_set": False,
        },
    }


def test_catalog_lists_composition_project(monkeypatch) -> None:
    module = _module()
    project = _root_mgmnt_project()
    monkeypatch.setattr(
        module.project_catalog,
        "list_projects",
        lambda **_kwargs: [
            {
                **dict(project),
                "title": "Root Management",
                "description": "Private operator project",
                "primary_ref": "scenario:root_mgmnt_ops",
                "component_refs": ["scenario:root_mgmnt_ops", "skill:root_mgmnt"],
            }
        ],
    )
    monkeypatch.setattr(module.compositions, "get", lambda _project_id: dict(project))
    monkeypatch.setattr(module.projects, "list_projects", lambda **_kwargs: [])
    monkeypatch.setattr(module, "_context", lambda *_args: {})
    monkeypatch.setattr(module, "_preview_source_webspace_id", lambda *_args: "desktop")
    monkeypatch.setattr(
        module, "_preview_dev_webspace_id", lambda source: f"{source}-dev"
    )

    items = module.list_projects(
        query="root",
        selected_object_type="project",
        selected_object_id="root_mgmnt",
    )

    assert [item["id"] for item in items] == ["project:root_mgmnt"]
    assert items[0]["title"] == "Root Management"
    assert items[0]["type_i18n"] == {"key": "builder.project_type.project"}
    assert items[0]["primary_ref"] == "scenario:root_mgmnt_ops"
    assert items[0]["component_refs"] == ["scenario:root_mgmnt_ops", "skill:root_mgmnt"]
    assert items[0]["context_topic_id"] == "prompt-project:project:root_mgmnt"
    assert items[0]["conversation_topic_id"] == "prompt-project:scenario:root_mgmnt_ops"
    assert items[0]["current"] is True


def test_project_file_paths_route_owned_components(monkeypatch, tmp_path: Path) -> None:
    module = _module()
    project_root = tmp_path / "root_mgmnt"
    project_root.mkdir()
    (project_root / "project.yaml").write_text("id: root_mgmnt\n", encoding="utf-8")
    project = _root_mgmnt_project()
    monkeypatch.setattr(module.compositions, "get", lambda _project_id: dict(project))
    monkeypatch.setattr(
        module.compositions, "resolve_root", lambda _project_id: project_root
    )
    monkeypatch.setattr(
        module.projects,
        "list_files",
        lambda kind, project_id, **_kwargs: [
            {
                "kind": kind,
                "project_id": project_id,
                "path": "webui/app.js",
                "size_bytes": 12,
                "updated_at": "2026-08-26T00:00:00+00:00",
                "editable": True,
                "readonly_reason": "",
            }
        ],
    )

    files = module.list_project_files("project", "root_mgmnt")

    paths = {item["path"] for item in files}
    assert "project.yaml" in paths
    assert "components/scenario/root_mgmnt_ops/webui/app.js" in paths
    assert "components/skill/root_mgmnt/webui/app.js" in paths

    read_calls: list[tuple] = []
    monkeypatch.setattr(
        module.projects,
        "read_file",
        lambda *args, **kwargs: read_calls.append((args, kwargs))
        or {
            "ok": True,
            "kind": args[0],
            "project_id": args[1],
            "path": args[2],
            "content": "old",
            "editable": True,
        },
    )
    read = module.read_project_file(
        "components/scenario/root_mgmnt_ops/webui/app.js",
        "project",
        "root_mgmnt",
    )

    assert read_calls[0][0][:3] == ("scenario", "root_mgmnt_ops", "webui/app.js")
    assert read["path"] == "components/scenario/root_mgmnt_ops/webui/app.js"
    assert read["component_ref"] == "scenario:root_mgmnt_ops"

    write_calls: list[tuple] = []
    monkeypatch.setattr(
        module.projects,
        "write_file",
        lambda *args, **kwargs: write_calls.append((args, kwargs))
        or {"ok": True, "kind": args[0], "project_id": args[1], "path": args[2]},
    )
    monkeypatch.setattr(
        module,
        "_record_project_change",
        lambda **kwargs: {
            "change_id": kwargs.get("change_id") or "change-1",
            "status": "accepted",
        },
    )
    saved = module.save_project_file(
        "components/scenario/root_mgmnt_ops/webui/app.js",
        "new",
        "project",
        "root_mgmnt",
        webspace_id="desktop",
    )

    assert write_calls[0][0][:4] == (
        "scenario",
        "root_mgmnt_ops",
        "webui/app.js",
        "new",
    )
    assert saved["path"] == "components/scenario/root_mgmnt_ops/webui/app.js"
    assert saved["change_id"] == "change-1"


def test_project_push_checkpoints_owned_components(monkeypatch) -> None:
    module = _module()
    project = _root_mgmnt_project()
    pushes: list[tuple[str, str, dict]] = []
    version_advances: list[dict] = []
    transitions: list[tuple[str, str, str, dict]] = []
    monkeypatch.setattr(module.compositions, "get", lambda _project_id: dict(project))
    monkeypatch.setattr(
        module.compositions,
        "release_versions",
        lambda project_id: {
            "0.1.1": "sha256:" + "1" * 64,
            "0.1.2": "sha256:" + "2" * 64,
        },
    )
    monkeypatch.setattr(
        module.compositions,
        "advance_version",
        lambda project_id, **kwargs: version_advances.append(
            {"project_id": project_id, **kwargs}
        )
        or {
            **project,
            "version": "0.1.1",
            "previous_version": "0.1.0",
            "version_bump": kwargs["bump"],
            "skipped_occupied_versions": [],
            "manifest_digest": "sha256:" + "d" * 64,
        },
    )
    monkeypatch.setattr(
        module.workflow,
        "get_state",
        lambda *_args: {
            "governed": {"state": "verification"},
            "workflow_description": {
                "allowed_commands": [{"command": "accept_verification"}],
            },
            "change": {
                "change_id": "CS-root",
                "context_packet_digest": "sha256:" + "a" * 64,
            },
            "change_set": {"change_set_id": "CS-root"},
        },
    )
    monkeypatch.setattr(
        module.projects,
        "push",
        lambda kind, project_id, **kwargs: pushes.append((kind, project_id, kwargs))
        or {
            "ok": True,
            "kind": kind,
            "name": project_id,
            "commit": f"{project_id}-commit",
            "package_digest": "sha256:" + kind[0] * 64,
        },
    )
    monkeypatch.setattr(
        module,
        "_record_project_change",
        lambda **kwargs: {"change_id": kwargs["change_id"], "status": "pushed"},
    )
    monkeypatch.setattr(module, "_sync_change_set_record", lambda **_kwargs: {})
    monkeypatch.setattr(
        module.workflow,
        "transition",
        lambda kind, project_id, action, **kwargs: transitions.append(
            (kind, project_id, action, kwargs)
        )
        or {"ok": True, "workflow": {"change_set": {"change_set_id": "CS-root"}}},
    )

    result = module.push_project(
        "project", "root_mgmnt", checkpoint_id="CP-root", confirmed=True
    )

    assert [call[:2] for call in pushes] == [
        ("scenario", "root_mgmnt_ops"),
        ("skill", "root_mgmnt"),
    ]
    assert result["package_digest"] == "sha256:" + "s" * 64
    assert result["manifest_digest"] == "sha256:" + "d" * 64
    assert result["version"] == "0.1.1"
    assert result["previous_version"] == "0.1.0"
    assert version_advances == [
        {
            "project_id": "root_mgmnt",
            "bump": "patch",
            "expected_manifest_digest": project["manifest_digest"],
            "occupied_versions": ("0.1.1", "0.1.2"),
        }
    ]
    assert result["source_revision"] == "root_mgmnt_ops-commit"
    assert result["verification_source_ref"] == "scenario:root_mgmnt_ops"
    assert result["change_id"] == "CP-root"
    assert transitions[0][:3] == ("scenario", "root_mgmnt_ops", "checkpoint_recorded")
    assert transitions[0][3]["metadata"]["package_digest"] == "sha256:" + "s" * 64
    assert result["execution_scope"]["context_ref"] == "project:root_mgmnt"
    assert result["execution_scope"]["execution_ref"] == "scenario:root_mgmnt_ops"


def test_project_push_rejects_blocked_checkpoint_before_mutating_sources(
    monkeypatch,
) -> None:
    module = _module()
    mutations: list[tuple[str, str]] = []
    monkeypatch.setattr(
        module.compositions, "get", lambda _project_id: _root_mgmnt_project()
    )
    monkeypatch.setattr(
        module.workflow,
        "get_state",
        lambda *_args: {
            "governed": {"state": "published"},
            "workflow_description": {
                "allowed_commands": [{"command": "plan_automation_change"}],
                "blocked_commands": [
                    {
                        "command": "accept_verification",
                        "reason_code": "command_not_allowed",
                    }
                ],
            },
        },
    )
    monkeypatch.setattr(
        module.compositions,
        "advance_version",
        lambda *_args, **_kwargs: mutations.append(("advance", "project")),
    )
    monkeypatch.setattr(
        module.projects,
        "push",
        lambda kind, project_id, **_kwargs: mutations.append((kind, project_id)),
    )

    with pytest.raises(ValueError, match="unavailable before source mutation"):
        module.push_project(
            "project",
            "root_mgmnt",
            checkpoint_id="CP-blocked",
            confirmed=True,
        )

    assert mutations == []


def test_project_automation_uses_primary_workflow_and_aggregate_worker_scope(
    monkeypatch,
) -> None:
    module = _module()
    monkeypatch.setattr(
        module.workflow,
        "require_current_prototype_acceptance",
        lambda *_args: {"revision": "001"},
    )
    monkeypatch.setattr(module.prompt_context, "get", lambda *args: {"builder_codex_profile": {"model": "gpt-5.5", "provider": "openai-codex-cli"}})
    workflow_reads: list[tuple[str, str]] = []
    automation_calls: list[dict] = []
    monkeypatch.setattr(
        module.compositions, "get", lambda _project_id: _root_mgmnt_project()
    )
    monkeypatch.setattr(
        module.workflow,
        "get_state",
        lambda kind, object_id: workflow_reads.append((kind, object_id))
        or {"change_set": {"change_set_id": "CS-root", "status": "planned"}},
    )
    monkeypatch.setattr(
        module.preview, "canonical_source_webspace_id", lambda source: source
    )
    monkeypatch.setattr(
        module.preview, "dev_webspace_id", lambda source: f"{source}-dev"
    )
    monkeypatch.setattr(
        module.conversation,
        "ensure_builder_topic",
        lambda **_kwargs: {
            "conversation_id": "conv.builder.root",
            "topic_id": "prompt-project:scenario:root_mgmnt_ops",
            "thread_id": "prompt-project:scenario:root_mgmnt_ops",
        },
    )
    monkeypatch.setattr(
        module.automation,
        "start",
        lambda **kwargs: automation_calls.append(kwargs)
        or {"ok": True, "status": "queued"},
    )

    result = module.start_automation(
        "Adjust the operator layout",
        object_type="project",
        object_id="root_mgmnt",
        webspace_id="desktop",
    )

    assert workflow_reads == [("scenario", "root_mgmnt_ops")]
    assert automation_calls[0]["object_type"] == "project"
    assert automation_calls[0]["object_id"] == "root_mgmnt"
    assert automation_calls[0]["change_set_id"] == "CS-root"
    assert automation_calls[0]["conversation_id"] == "conv.builder.root"
    assert result["execution_scope"]["context_ref"] == "project:root_mgmnt"
    assert result["execution_scope"]["execution_ref"] == "scenario:root_mgmnt_ops"


@pytest.mark.parametrize(
    ("object_type", "object_id"),
    [
        ("project", "root_mgmnt"),
        ("scenario", "root_mgmnt_ops"),
    ],
)
def test_project_trial_uses_composition_candidate_and_component_checkpoint(
    monkeypatch, object_type: str, object_id: str
) -> None:
    module = _module()
    from adaos.sdk.builder import applications as builder_applications

    project = _root_mgmnt_project()
    transitions: list[tuple[str, str, str]] = []
    placements: list[tuple[str, str, dict, int]] = []
    candidate_calls: list[tuple[str, dict]] = []
    verification_calls: list[tuple[tuple, dict]] = []
    workflow_state = {
        "capabilities": {"can_prepare_candidate": True},
        "change": {
            "change_id": "CS-root",
            "context_packet_digest": "sha256:" + "a" * 64,
        },
        "change_set": {
            "change_set_id": "CS-root",
            "member_change_ids": ["CS-root", "CP-root"],
        },
        "automation": {"head_task_id": "task-root"},
        "delivery": {
            "status": "checkpoint",
            "checkpoint_change_id": "CP-root",
            "package_digest": "sha256:" + "s" * 64,
            "source_revision": "root_mgmnt_ops-commit",
        },
    }
    monkeypatch.setattr(module.compositions, "get", lambda _project_id: dict(project))
    monkeypatch.setattr(
        module.compositions,
        "project_for_component",
        lambda component_ref: (
            dict(project) if component_ref == "scenario:root_mgmnt_ops" else None
        ),
    )
    monkeypatch.setattr(
        module.workflow, "get_state", lambda *_args: dict(workflow_state)
    )
    def transition(kind, object_id, action, **kwargs):
        transitions.append((kind, object_id, action))
        if action == "candidate_prepared":
            metadata = kwargs["metadata"]
            workflow_state["delivery"] = {"status": "trial", **{key: metadata[key]
                for key in ("candidate_id", "package_digest", "release_digest")}}
        return {"ok": True, "workflow": dict(workflow_state)}
    monkeypatch.setattr(module.workflow, "transition", transition)
    monkeypatch.setattr(
        module.workflow,
        "record_project_placement",
        lambda kind, object_id, placement, *, expected_generation: placements.append(
            (kind, object_id, placement, expected_generation)
        )
        or {
            "ok": True,
            "workflow": {
                "generation": expected_generation + 1,
                "change_set": workflow_state["change_set"],
            },
        },
    )
    monkeypatch.setattr(
        module, "_recover_running_checkpoint_candidate", lambda *_args: None
    )
    monkeypatch.setattr(module, "_sync_change_set_record", lambda **_kwargs: {})
    monkeypatch.setattr(
        module.compositions,
        "prepare_candidate",
        lambda project_id, **kwargs: candidate_calls.append((project_id, kwargs))
        or {
            "ok": True,
            "candidate": {
                "candidate_id": "candidate-root",
                "release_digest": "sha256:" + "r" * 64,
                "package_digest": "sha256:" + "p" * 64,
            },
            "release": {
                "project_id": "root_mgmnt",
                "version": "0.1.1",
                "release_digest": "sha256:" + "r" * 64,
            },
            "trial_workspace": "trials/candidate-root/workspace",
            "trial_activation": {
                "activation_id": "trial-activation:candidate-root",
                "target": {
                    "webspace_id": "desktop-dev",
                    "space_kind": "development",
                    "scenario_id": "root_mgmnt_ops",
                },
                "data_mode": "empty",
                "runtime_binding": {"kind": "derived_workspace_runtime"},
                "safety_evidence": {"status": "verified"},
            },
        },
    )
    monkeypatch.setattr(
        builder_applications,
        "verify_candidate_access",
        lambda *args, **kwargs: verification_calls.append((args, kwargs))
        or {"required": True, "status": "passed", "application_id": "app-root"},
    )

    result = module.publish_project(
        object_type,
        object_id,
        dry_run=True,
        confirmed=True,
        approve_permissions=True,
        verification_evidence={"source_commit": "root_mgmnt_ops-commit"},
    )

    assert transitions[0] == (
        "scenario",
        "root_mgmnt_ops",
        "candidate_preparation_started",
    )
    assert transitions[-1] == ("scenario", "root_mgmnt_ops", "candidate_prepared")
    assert candidate_calls[0][0] == "root_mgmnt"
    assert candidate_calls[0][1]["source_kind"] == "scenario"
    assert candidate_calls[0][1]["source_name"] == "root_mgmnt_ops"
    assert candidate_calls[0][1]["source_revision"] == "root_mgmnt_ops-commit"
    assert candidate_calls[0][1]["change_ids"] == ["CS-root", "CP-root"]
    assert candidate_calls[0][1]["target_webspace_id"] == "desktop"
    assert candidate_calls[0][1]["target_space_kind"] == "workspace"
    assert candidate_calls[0][1]["permission_decision"]["approved"] is True
    assert verification_calls == [
        (
            ("root_mgmnt", "candidate-root"),
            {
                "evidence": {"source_commit": "root_mgmnt_ops-commit"},
                "actor_ref": "builder.user",
            },
        )
    ]
    assert result["application_verification"]["status"] == "passed"
    assert result["trial_ready"] is True
    assert result["execution_scope"]["context_ref"] == "project:root_mgmnt"
    assert placements[0][0:2] == ("scenario", "root_mgmnt_ops")
    assert placements[0][2]["kind"] == "trial"
    assert placements[0][2]["result_ref"]["id"] == "candidate-root"
    assert placements[0][2]["target"]["webspace_id"] == "desktop"


def test_project_trial_decision_uses_governed_lifecycle(monkeypatch) -> None:
    module = _module()
    project = _root_mgmnt_project()
    decisions: list[tuple[str, str, dict]] = []
    synced: list[dict] = []
    monkeypatch.setattr(module.compositions, "get", lambda _project_id: dict(project))
    monkeypatch.setattr(
        module.workflow,
        "get_state",
        lambda *_args: {"generation": 17, "change_set": {"change_set_id": "CS-root"}},
    )
    monkeypatch.setattr(
        module.builder_lifecycle,
        "decide_trial",
        lambda kind, object_id, **kwargs: decisions.append((kind, object_id, kwargs))
        or {
            "ok": True,
            "candidate": {"candidate_id": "candidate-root", "status": "accepted"},
            "workflow": {
                "generation": 18,
                "delivery": {"status": "accepted"},
                "change_set": {"change_set_id": "CS-root"},
            },
        },
    )
    monkeypatch.setattr(
        module,
        "_sync_change_set_record",
        lambda **kwargs: synced.append(kwargs) or {},
    )

    result = module.decide_project_trial(
        "accept",
        "trial-decision-1",
        object_type="project",
        object_id="root_mgmnt",
        reviewer_id="user:test",
        expected_generation=17,
        webspace_id="desktop",
    )

    assert decisions == [
        (
            "scenario",
            "root_mgmnt_ops",
            {
                "accepted": True,
                "actor": "user:test",
                "idempotency_key": "trial-decision-1",
            },
        )
    ]
    assert synced[0]["kind"] == "project"
    assert synced[0]["project_id"] == "root_mgmnt"
    assert synced[0]["webspace_id"] == "desktop"
    assert result["decision"] == "accept"
    assert result["execution_scope"]["context_ref"] == "project:root_mgmnt"


def test_project_trial_replay_restores_missing_placement(monkeypatch) -> None:
    module = _module()
    project = _root_mgmnt_project()
    placements: list[tuple[str, str, dict, int]] = []
    verification_calls: list[tuple[tuple, dict]] = []
    workflow_state = {
        "generation": 17,
        "capabilities": {"can_prepare_candidate": False},
        "delivery": {
            "status": "trial",
            "candidate_id": "candidate-root",
            "release_digest": "sha256:" + "r" * 64,
            "package_digest": "sha256:" + "p" * 64,
        },
        "project": {"placements": []},
    }
    monkeypatch.setattr(
        module.compositions,
        "get",
        lambda *_args: project,
    )
    monkeypatch.setattr(module.workflow, "get_state", lambda *_args: workflow_state)
    monkeypatch.setattr(
        module.projects,
        "get_candidate",
        lambda candidate_id: {
            "ok": True,
            "candidate": {
                "candidate_id": candidate_id,
                "version": "0.1.1",
                "release_digest": "sha256:" + "r" * 64,
                "package_digest": "sha256:" + "p" * 64,
                "status": "trial",
            },
            "trial_workspace": "trials/candidate-root/workspace",
            "trial_activation": {
                "activation_id": "trial-activation:candidate-root",
                "target": {
                    "webspace_id": "desktop-dev",
                    "space_kind": "development",
                    "scenario_id": "root_mgmnt_ops",
                },
                "data_mode": "empty",
                "runtime_binding": {"kind": "derived_workspace_runtime"},
                "safety_evidence": {"status": "verified"},
            },
        },
    )
    monkeypatch.setattr(
        module.workflow,
        "record_project_placement",
        lambda kind, object_id, placement, *, expected_generation: placements.append(
            (kind, object_id, placement, expected_generation)
        )
        or {
            "ok": True,
            "workflow": {
                **workflow_state,
                "generation": expected_generation + 1,
                "project": {"placements": [placement]},
            },
        },
    )
    monkeypatch.setattr(
        module.compositions,
        "prepare_candidate",
        lambda *_args, **_kwargs: pytest.fail("candidate must not be rebuilt"),
    )
    from adaos.sdk.builder import applications as builder_applications

    monkeypatch.setattr(
        module,
        "_preflight_candidate_access",
        lambda *_args, **_kwargs: (
            {"source_commit": "sealed"},
            {"required": True, "status": "passed"},
        ),
    )
    monkeypatch.setattr(
        builder_applications,
        "verify_candidate_access",
        lambda *args, **kwargs: verification_calls.append((args, kwargs))
        or {"required": True, "status": "passed"},
    )

    result = module.publish_project(
        "project",
        "root_mgmnt",
        dry_run=True,
        confirmed=True,
        approve_permissions=True,
        webspace_id="desktop",
    )

    assert result["recovered"] is True
    assert result["recovery_reason"] == "active_trial_projection_reconciled"
    assert result["workflow"]["generation"] == 18
    assert len(placements) == 1
    assert placements[0][0:2] == ("scenario", "root_mgmnt_ops")
    assert placements[0][2]["kind"] == "trial"
    assert placements[0][2]["result_ref"]["id"] == "candidate-root"
    assert placements[0][2]["target"]["webspace_id"] == "desktop"
    assert placements[0][3] == 17
    assert verification_calls == [
        (
            ("root_mgmnt", "candidate-root"),
            {"evidence": {"source_commit": "sealed"}, "actor_ref": "builder.user"},
        )
    ]
    assert result["application_verification"]["status"] == "passed"


def _dependency_link_setup(
    monkeypatch, module, *, declared: bool = True, delivery: dict | None = None
):
    checkpoint_id = "dependency-checkpoint-1"
    change_set = {
        "change_set_id": "scenario-change-set-1",
        "status": "in_progress",
        "request": "Build candidate",
        "member_change_ids": ["scenario-change-set-1"],
    }
    manifest = (
        "name: recipes\ndepends:\n  - control_skill\n"
        if declared
        else "name: recipes\ndepends: []\n"
    )
    monkeypatch.setattr(
        module.projects,
        "read_file",
        lambda *args, **kwargs: {"content": manifest},
    )
    monkeypatch.setattr(module, "_context", lambda *args: {"archived": False})
    dependency_delivery = (
        delivery
        if delivery is not None
        else {
            "status": "checkpoint",
            "checkpoint_change_id": checkpoint_id,
            "package_digest": "sha256:" + "a" * 64,
            "source_revision": "b" * 40,
        }
    )

    def get_state(kind, project_id):
        if (kind, project_id) == ("skill", "control_skill"):
            return {"delivery": dict(dependency_delivery)}
        return {"change_set": change_set}

    transitions: list[dict] = []

    def transition(kind, project_id, action, **kwargs):
        transitions.append(
            {"kind": kind, "project_id": project_id, "action": action, **kwargs}
        )
        change_id = kwargs["metadata"]["change_id"]
        if change_id not in change_set["member_change_ids"]:
            change_set["member_change_ids"].append(change_id)
        return {"ok": True, "workflow": {"change_set": change_set}}

    monkeypatch.setattr(module.workflow, "get_state", get_state)
    monkeypatch.setattr(module.workflow, "transition", transition)
    monkeypatch.setattr(
        module,
        "_sync_change_set_record",
        lambda **kwargs: {"change_id": kwargs["change_set"]["change_set_id"]},
    )
    return checkpoint_id, change_set, transitions


def test_link_dependency_checkpoint_records_exact_immutable_receipt(
    monkeypatch,
) -> None:
    module = _module()
    checkpoint_id, change_set, transitions = _dependency_link_setup(monkeypatch, module)

    result = module.link_dependency_checkpoint(
        "skill",
        "control_skill",
        checkpoint_id,
        "scenario",
        "recipes",
        webspace_id="desktop",
    )

    assert result["linked"] is True
    assert result["idempotent"] is False
    assert change_set["member_change_ids"][-1] == checkpoint_id
    assert result["dependency_receipt"] == {
        "object_type": "skill",
        "object_id": "control_skill",
        "status": "checkpoint",
        "checkpoint_change_id": checkpoint_id,
        "package_digest": "sha256:" + "a" * 64,
        "source_revision": "b" * 40,
    }
    assert transitions[0]["action"] == "change_evidence_recorded"
    assert transitions[0]["metadata"] == {
        "change_set_id": "scenario-change-set-1",
        "change_id": checkpoint_id,
    }


def test_link_dependency_checkpoint_is_idempotent(monkeypatch) -> None:
    module = _module()
    checkpoint_id, change_set, _ = _dependency_link_setup(monkeypatch, module)

    module.link_dependency_checkpoint(
        "skill", "control_skill", checkpoint_id, "scenario", "recipes"
    )
    result = module.link_dependency_checkpoint(
        "skill", "control_skill", checkpoint_id, "scenario", "recipes"
    )

    assert result["linked"] is False
    assert result["idempotent"] is True
    assert change_set["member_change_ids"].count(checkpoint_id) == 1


def test_link_dependency_checkpoint_rejects_undeclared_dependency(monkeypatch) -> None:
    module = _module()
    checkpoint_id, _, transitions = _dependency_link_setup(
        monkeypatch, module, declared=False
    )

    try:
        module.link_dependency_checkpoint(
            "skill", "control_skill", checkpoint_id, "scenario", "recipes"
        )
    except ValueError as exc:
        assert "not declared" in str(exc)
    else:
        raise AssertionError("undeclared dependency must be rejected")
    assert transitions == []


def test_link_dependency_checkpoint_rejects_checkpoint_mismatch(monkeypatch) -> None:
    module = _module()
    _, _, transitions = _dependency_link_setup(monkeypatch, module)

    try:
        module.link_dependency_checkpoint(
            "skill", "control_skill", "different", "scenario", "recipes"
        )
    except ValueError as exc:
        assert "does not match" in str(exc)
    else:
        raise AssertionError("checkpoint mismatch must be rejected")
    assert transitions == []


def test_link_dependency_checkpoint_rejects_incomplete_receipt(monkeypatch) -> None:
    module = _module()
    delivery = {
        "status": "checkpoint",
        "checkpoint_change_id": "dependency-checkpoint-1",
        "package_digest": "",
        "source_revision": "b" * 40,
    }
    checkpoint_id, _, transitions = _dependency_link_setup(
        monkeypatch, module, delivery=delivery
    )

    try:
        module.link_dependency_checkpoint(
            "skill", "control_skill", checkpoint_id, "scenario", "recipes"
        )
    except ValueError as exc:
        assert "receipt is incomplete" in str(exc)
    else:
        raise AssertionError("incomplete immutable receipt must be rejected")
    assert transitions == []


def test_get_state_keeps_capability_failures_separate(monkeypatch) -> None:
    module = _module()
    monkeypatch.setattr(
        module.workflow, "get_state", lambda *_args: _idle_builder_workflow()
    )
    monkeypatch.setattr(
        module.projects, "describe", lambda *args: {"ok": True, "id": "builder"}
    )
    monkeypatch.setattr(
        module.projects,
        "list_files",
        lambda *args, **kwargs: [{"path": "scenario.json"}],
    )
    monkeypatch.setattr(
        module.preview, "dev_webspace_id", lambda source: f"{source}-dev"
    )
    monkeypatch.setattr(
        module.preview, "canonical_source_webspace_id", lambda source: source
    )
    monkeypatch.setattr(
        module.preview,
        "get_binding",
        lambda source: {"ok": True, "source_webspace_id": source},
    )
    monkeypatch.setattr(
        module.preview,
        "open_workspace",
        lambda source: {"url": f"/?webspace={source}-dev"},
    )
    monkeypatch.setattr(
        module.automation, "get_state", lambda **kwargs: {"ok": False, "error": "idle"}
    )
    monkeypatch.setattr(
        module.conversation, "list_development_changes", lambda **kwargs: []
    )

    result = module.get_state(webspace_id="desktop")

    assert result["ok"] is True
    assert result["schema"] == "adaos.builder.sdk_control.v2"
    assert result["checks"]["project"]["value"]["id"] == "builder"
    assert result["checks"]["automation"]["ok"] is False
    assert result["checks"]["changes"]["value"] == []


def test_file_and_automation_tools_forward_stable_project_identity(monkeypatch) -> None:
    module = _module()
    monkeypatch.setattr(
        module.workflow,
        "require_current_prototype_acceptance",
        lambda *_args: {"revision": "001"},
    )
    monkeypatch.setattr(module.prompt_context, "get", lambda *args: {})
    calls: list[tuple[str, tuple, dict]] = []
    run_calls: list[dict] = []
    monkeypatch.setattr(
        module.projects,
        "read_file",
        lambda *args, **kwargs: calls.append(("read", args, kwargs)) or {"ok": True},
    )
    monkeypatch.setattr(
        module.projects,
        "write_file",
        lambda *args, **kwargs: calls.append(("write", args, kwargs)) or {"ok": True},
    )
    monkeypatch.setattr(
        module.automation,
        "start",
        lambda **kwargs: calls.append(("start", (), kwargs))
        or {"ok": True, "status": "queued"},
    )
    monkeypatch.setattr(
        module.workflow,
        "get_state",
        lambda *args: {
            "change": {
                "change_id": "CS-builder",
                "context_packet_digest": "sha256:" + "a" * 64,
            },
            "change_set": {"change_set_id": "CS-builder"},
        },
    )
    monkeypatch.setattr(
        module.preview, "dev_webspace_id", lambda source: f"{source}-dev"
    )
    monkeypatch.setattr(
        module.conversation,
        "ensure_builder_topic",
        lambda **kwargs: {"conversation_id": "conv", "topic_id": "topic"},
    )
    monkeypatch.setattr(
        module.conversation,
        "upsert_development_change",
        lambda **kwargs: {"change_id": kwargs["change_id"], "status": kwargs["status"]},
    )
    monkeypatch.setattr(
        module.conversation,
        "get_development_change",
        lambda change_id: {"change_id": change_id},
    )
    monkeypatch.setattr(
        module.conversation,
        "upsert_development_run",
        lambda **kwargs: run_calls.append(kwargs)
        or {
            "schema": "adaos.builder.run.v1",
            "run_id": kwargs["run_id"],
            "change_id": kwargs["change_id"],
            "status": kwargs["status"],
        },
    )

    module.read_project_file("builder_memory.md")
    saved = module.save_project_file(
        "builder_memory.md", "memory", webspace_id="desktop"
    )
    started = module.start_automation("Implement it", webspace_id="desktop")

    assert calls[0][1][:2] == ("scenario", "builder")
    assert calls[1][1][:2] == ("scenario", "builder")
    assert calls[2][2]["object_type"] == "scenario"
    assert calls[2][2]["object_id"] == "builder"
    assert calls[2][2]["change_set_id"] == "CS-builder"
    assert calls[2][2]["conversation_id"] == "conv"
    assert saved["evidence"]["status"] == "accepted"
    assert saved["evidence"]["canonical_change_id"] == "CS-builder"
    assert saved["evidence"]["run_synced"] is True
    assert run_calls[0]["change_id"] == "CS-builder"
    assert run_calls[0]["run_id"] == saved["evidence"]["change_id"]
    assert run_calls[0]["context_packet_digest"] == "sha256:" + "a" * 64
    assert started["status"] == "queued"


def test_plan_change_set_persists_workflow_and_durable_change_evidence(
    monkeypatch,
) -> None:
    module = _module()
    transitions: list[dict] = []
    evidence_calls: list[dict] = []
    change_set = {
        "schema": "adaos.builder.change_set.v1",
        "change_set_id": "CS-builder-layout",
        "request": "Move the preview action into the Lifecycle node.",
        "route": "prototype_first",
        "gate": "prototype",
        "status": "planned",
        "issues": [
            {
                "issue_id": "layout",
                "title": "Move preview action",
                "lane": "prototype",
                "status": "open",
                "acceptance_criteria": ["The selected node exposes Show in Preview."],
            }
        ],
        "member_change_ids": ["CS-builder-layout"],
        "source_message_ids": ["message-1"],
    }
    monkeypatch.setattr(
        module.workflow,
        "transition",
        lambda *args, **kwargs: transitions.append(kwargs["metadata"])
        or {"ok": True, "workflow": {"change_set": change_set}},
    )
    monkeypatch.setattr(
        module.workflow,
        "build_context_packet",
        lambda *args, **kwargs: {
            "schema": "adaos.builder.context_packet.v1",
            "digest": "sha256:" + "a" * 64,
        },
    )
    monkeypatch.setattr(
        module.conversation,
        "ensure_builder_topic",
        lambda **kwargs: {
            "conversation_id": "conv",
            "topic_id": "topic",
            "thread_id": "thread",
        },
    )
    monkeypatch.setattr(
        module.conversation,
        "upsert_development_change",
        lambda **kwargs: evidence_calls.append(kwargs)
        or {"change_id": kwargs["change_id"], "status": kwargs["status"]},
    )

    result = module.plan_change_set(
        request=change_set["request"],
        issues=change_set["issues"],
        object_type="scenario",
        object_id="builder",
        change_set_id="CS-builder-layout",
        source_message_ids=["message-1"],
        webspace_id="desktop",
    )

    assert transitions[0]["change_set_id"] == "CS-builder-layout"
    assert transitions[0]["issues"][0]["lane"] == "prototype"
    assert transitions[0]["prototype_acceptance_required"] is True
    assert evidence_calls[0]["status"] == "planned"
    assert evidence_calls[0]["meta"]["change_set"]["route"] == "prototype_first"
    assert result["evidence_synced"] is True


def test_accept_prototype_forwards_exact_review_evidence(monkeypatch) -> None:
    module = _module()
    calls: list[dict] = []
    monkeypatch.setattr(
        module,
        "_execution_identity",
        lambda kind, object_id: ("scenario", object_id),
    )
    monkeypatch.setattr(
        module,
        "_composition_domain_packs",
        lambda kind, object_id: ("applications.compatibility.v1",),
    )
    monkeypatch.setattr(
        module.workflow,
        "accept_prototype",
        lambda *args, **kwargs: calls.append({"args": args, "kwargs": kwargs})
        or {"ok": True, "acceptance": {"revision": "003"}},
    )

    result = module.accept_prototype(
        reviewer_id="codex:platform-review",
        reviewer_kind="agent",
        delegated_by="user:dmitry",
        behavior_checks=[
            {"id": "board.move", "status": "passed", "evidence_refs": ["trace:move-1"]}
        ],
        visual_checks=[
            {
                "viewport": "compact",
                "status": "passed",
                "evidence_ref": "file:.tmp/compact.png",
            },
            {
                "viewport": "wide",
                "status": "passed",
                "evidence_ref": "file:.tmp/wide.png",
            },
        ],
        object_type="project",
        object_id="kanban",
        expected_generation=7,
    )

    assert result["ok"] is True
    assert calls[0]["args"][:2] == ("scenario", "kanban")
    assert calls[0]["kwargs"]["reviewer"] == {
        "id": "codex:platform-review",
        "kind": "agent",
        "delegated_by": "user:dmitry",
    }
    assert calls[0]["kwargs"]["expected_generation"] == 7
    assert calls[0]["kwargs"]["domain_packs"] == (
        "applications.compatibility.v1",
    )


def test_get_automation_exposes_missing_session_as_idle(monkeypatch) -> None:
    module = _module()
    monkeypatch.setattr(
        module.automation,
        "get_state",
        lambda **kwargs: {
            "ok": False,
            "error": "automation_session_not_found",
            "automation": {"status": "idle", "webspace_id": kwargs["webspace_id"]},
        },
    )

    result = module.get_automation(webspace_id="builder-dev")

    assert result["ok"] is True
    assert result["session_present"] is False
    assert result["automation"]["status"] == "idle"
    assert "error" not in result


def test_get_automation_exposes_source_prototype_metadata(monkeypatch) -> None:
    module = _module()
    monkeypatch.setattr(
        module.automation,
        "get_state",
        lambda **kwargs: {
            "ok": True,
            "session": {"private_history": ["x" * 20_000]},
            "automation": {
                "status": "running",
                "version": "0.4.0",
                "source_prototype_version": "UI 037",
                "updated_at": 1784790000,
                "task_id": "task-42",
                "evidence": {
                    "events_path": "C:/private/codex-live.jsonl",
                    "stderr_path": "C:/private/codex-live.stderr.log",
                },
            },
        },
    )

    result = module.get_automation(webspace_id="builder-dev")

    assert len(result["version"].split(".")) == 3
    assert all(part.isdigit() for part in result["version"].split("."))
    assert result["source_prototype_version"] == "UI 037"
    assert result["updated_at"].endswith("Z")
    assert "session" not in result
    assert result["diagnostics_available"] is True
    assert "events_path" not in result
    assert "stderr_path" not in result


def test_get_automation_exposes_exact_validated_activation_recovery(monkeypatch) -> None:
    module = _module()
    monkeypatch.setattr(
        module.automation,
        "get_state",
        lambda **kwargs: {
            "ok": True,
            "session": {
                "status": "failed",
                "current_task_id": "task-validated",
                "task": {"status": "completed"},
                "completion_readiness": {
                    "ok": False,
                    "stage": "activation",
                    "task_id": "task-validated",
                },
                "last_result": {"ok": True},
                "last_failure": {"stage": "activation"},
            },
            "automation": {
                "status": "failed",
                "task_id": "task-validated",
                "failure_stage": "activation",
            },
        },
    )

    result = module.get_automation(webspace_id="desktop")

    assert result["recovery_available"] is True
    assert result["recovery_command"] == "recover_validated_automation"
    assert "session" not in result


def test_get_automation_diagnostics_projects_managed_search_page(monkeypatch) -> None:
    module = _module()
    monkeypatch.setattr(
        module.automation,
        "get_diagnostics",
        lambda **kwargs: {
            "available": True,
            "task_id": "task-42",
            "stream": kwargs["stream"],
            "content_search": {
                "query": kwargs["query"],
                "matches": [
                    {
                        "file": "codex-live.stderr.log",
                        "line_from_end": 3,
                        "text": "validation failed",
                    }
                ],
                "next_cursor": "cursor-2",
                "has_more": True,
                "scanned_files": 1,
                "scanned_bytes": 128,
                "truncated": False,
            },
        },
    )

    result = module.get_automation_diagnostics(
        object_type="scenario",
        object_id="builder",
        stream="stderr",
        query="failed",
        page_size=25,
    )

    assert result["ok"] is True
    assert result["items"] == [
        {
            "id": "codex-live.stderr.log:3",
            "file": "codex-live.stderr.log",
            "line_from_end": 3,
            "text": "validation failed",
        }
    ]
    assert result["next_cursor"] == "cursor-2"
    assert not any("path" in key for key in result["items"][0])


def test_lifecycle_exposes_bounded_automation_result_children(monkeypatch) -> None:
    module = _module()
    monkeypatch.setattr(module.prototype, "history", lambda *args, **kwargs: _history_page(['001'], '001'))
    monkeypatch.setattr(
        module.workflow, "get_lifecycle_state", lambda *_args: _idle_builder_workflow()
    )
    monkeypatch.setattr(module.projects, "describe", lambda *args: {"version": "0.2.0"})
    monkeypatch.setattr(module.projects, "list_files", lambda *args, **kwargs: [])
    monkeypatch.setattr(
        module.conversation, "list_development_changes", lambda **kwargs: []
    )
    monkeypatch.setattr(
        module.automation,
        "get_state",
        lambda **kwargs: {
            "ok": True,
            "automation": {
                "status": "succeeded",
                "phase": "verification",
                "task_id": "task-42",
                "summary": "Implementation and checks completed",
                "result_branch": "builder/task-42",
                "evidence": {
                    "result_path": "results/task-42.json",
                    "events_path": "events/task-42.jsonl",
                    "stderr_path": "logs/task-42.stderr",
                    "extra_path": "logs/task-42.extra",
                    "trace_path": "logs/task-42.trace",
                    "overflow_path": "logs/task-42.overflow",
                },
            },
        },
    )

    lifecycle = module.get_lifecycle("skill", "builder")
    child = lifecycle[0]["children"][0]["children"][0]

    assert child["kind"] == "automation_result"
    assert child["title"] == "v DEV"
    assert child["version"] in child["title"]
    assert child["version"] != child["source_prototype_version"]
    assert child["source_prototype_version"] == "001"
    assert child["status"] == "succeeded"
    assert child["phase"] == "verification"
    assert child["summary"] == "Implementation and checks completed"
    assert child["task_id"] == "task-42"
    assert child["result_branch"] == "builder/task-42"
    assert len(child["evidence"]) == module.MAX_LIFECYCLE_CHILDREN
    assert child["lifecycleStage"] == "automation"
    assert child["conversationLabel"] == "Automation conversation"


def test_new_scenario_has_only_prototype_before_handoff(monkeypatch) -> None:
    module = _module()
    monkeypatch.setattr(module.prototype, "history", lambda *args, **kwargs: _history_page([], None))
    monkeypatch.setattr(
        module.projects,
        "describe",
        lambda *args: {"version": "9.9.9", "title": "stale scenario.json title"},
    )
    monkeypatch.setattr(
        module.projects,
        "read_file",
        lambda *args, **kwargs: {
            "content": "name: test04_recipes\ntitle: Recipes\nversion: 0.1.0\n"
            if args[2] == "scenario.yaml"
            else ""
        },
    )
    monkeypatch.setattr(module.projects, "list_files", lambda *args, **kwargs: [])
    monkeypatch.setattr(
        module.workflow,
        "get_lifecycle_state",
        lambda *args: {
            "active_phase": "prototype",
            "automation": {"status": "not_started"},
            "publication": {"status": "not_started"},
            "capabilities": {},
        },
    )
    monkeypatch.setattr(
        module.automation,
        "get_state",
        lambda **kwargs: {
            "ok": True,
            "automation": {
                "status": "idle",
                "phase": "not_started",
                "version": "0.1.0",
            },
        },
    )
    monkeypatch.setattr(
        module.conversation, "list_development_changes", lambda **kwargs: []
    )

    lifecycle = module.get_lifecycle("scenario", "test04_recipes")

    assert len(lifecycle) == 1
    assert len(lifecycle[0]["version"].split(".")) == 3
    assert all(part.isdigit() for part in lifecycle[0]["version"].split("."))
    assert lifecycle[0]["version"] == "0.1.0"
    assert lifecycle[0]["children"] == []  # No fabricated release-as-Prototype node.
    assert lifecycle[0]["automationUpdatedAt"] is None
    assert lifecycle[0]["publicationUpdatedAt"] is None


def test_return_to_prototype_adaptation_does_not_replace_automation_head(
    monkeypatch,
) -> None:
    module = _module()
    monkeypatch.setattr(module.prototype, "history", lambda *args, **kwargs: _history_page(['050', '051'], '051'))
    monkeypatch.setattr(
        module,
        "_project_descriptor",
        lambda *_args: {"version": "0.4.2", "title": "Recipes"},
    )
    monkeypatch.setattr(module, "_context", lambda *_args: {})
    monkeypatch.setattr(module.projects, "list_files", lambda *_args, **_kwargs: [])
    monkeypatch.setattr(
        module.projects, "read_file", lambda *_args, **_kwargs: {"content": ""}
    )
    monkeypatch.setattr(
        module.conversation, "list_development_changes", lambda **_kwargs: []
    )
    monkeypatch.setattr(
        module.workflow,
        "get_lifecycle_state",
        lambda *_args: {
            "active_phase": "prototype",
            "automation": {
                "status": "frozen",
                "head_task_id": "automation-real",
                "snapshot_task_id": "automation-real",
                "result_version": "0.4.2",
                "source_prototype_revision": "050",
            },
            "publication": {"status": "not_started"},
            "capabilities": {},
        },
    )
    monkeypatch.setattr(
        module,
        "get_automation",
        lambda *_args, **_kwargs: {
            "automation": {
                "status": "succeeded",
                "task_id": "adaptation-task",
                "current_task_id": "adaptation-task",
                "pending_workflow_transition": "return_to_prototype",
                "summary": "Derived Prototype UI 051",
            }
        },
    )

    lifecycle = module.get_lifecycle("scenario", "recipes")
    automation_nodes = lifecycle[0]["children"][0]["children"]

    assert len(automation_nodes) == 1
    assert automation_nodes[0]["task_id"] == "automation-real"
    version_parts = automation_nodes[0]["version"].split(".")
    assert len(version_parts) == 3
    assert all(part.isdigit() for part in version_parts)


def test_real_automation_task_does_not_borrow_prototype_version(monkeypatch) -> None:
    module = _module()
    projection = {
        "status": "running",
        "task_id": "task-real",
        "phase": "implementation",
    }

    child = module._automation_children(projection, project_version="0.1.0")[0]

    assert child["task_id"] == "task-real"
    assert child["version"] in child["previewLabel"]
    assert child["version"] != child["source_prototype_version"]
    assert child["source_prototype_version"] == "0.1.0"
    assert child["previewLabel"] == "active: DEV"


def test_preview_display_preserves_runtime_semantic_label(monkeypatch) -> None:
    module = _module()
    binding = {
        "ok": True,
        "runtime_scenario_id": "test04_recipes",
        "preview_target": {
            "stage": "automation",
            "revision": "task-internal-42",
            "label": "active: 0.4.2",
        },
    }
    monkeypatch.setattr(module.preview, "get_binding", lambda *_args: binding)
    monkeypatch.setattr(
        module.preview, "open_workspace", lambda *_args: {"url": "/preview"}
    )

    preview = module.get_preview(webspace_id="desktop")

    assert preview["preview_target"]["label"] == "active: 0.4.2"
    assert preview["viewing"] == "active: 0.4.2"
    assert preview["viewing_revision"] == "task-internal-42"


def test_project_display_preserves_runtime_semantic_preview_label(monkeypatch) -> None:
    module = _module()
    monkeypatch.setattr(
        module,
        "_project_descriptor",
        lambda *_args: {"title": "Recipes", "version": "0.4.2"},
    )
    monkeypatch.setattr(module, "_context", lambda *_args: {})
    monkeypatch.setattr(
        module,
        "_workflow_projection",
        lambda *_args: {
            "active_phase": "automation",
            "automation": {
                "head_task_id": "task-internal-42",
                "result_version": "0.4.2",
            },
            "capabilities": {},
        },
    )
    monkeypatch.setattr(module, "_project_topic", lambda *_args, **_kwargs: {})
    monkeypatch.setattr(
        module.preview,
        "get_binding",
        lambda *_args: {
            "preview_target": {
                "stage": "automation",
                "revision": "task-internal-42",
                "label": "active: 0.4.2",
            }
        },
    )

    project = module.get_project("scenario", "recipes", webspace_id="desktop")

    assert project["viewing_label"] == "active: 0.4.2"
    assert "task-internal-42" not in project["viewing_label"]
    assert "workflow" not in project
    assert "change" not in project


@pytest.mark.parametrize(
    ("object_type", "error_factory", "working_label"),
    [
        (
            "project",
            lambda module: module.compositions.ProjectCompositionNotFound("missing"),
            "Project not found",
        ),
        (
            "scenario",
            lambda module: module.projects.ProjectNotFoundError("missing"),
            "Scenario not found",
        ),
        (
            "skill",
            lambda module: module.projects.ProjectNotFoundError("missing"),
            "Skill not found",
        ),
    ],
)
def test_project_display_returns_terminal_not_found_projection(
    monkeypatch,
    object_type,
    error_factory,
    working_label,
) -> None:
    module = _module()
    monkeypatch.setattr(
        module,
        "_project_descriptor",
        lambda *_args: (_ for _ in ()).throw(error_factory(module)),
    )

    project = module.get_project(object_type, "missing", webspace_id="desktop-dev")

    assert project == {
        "ok": True,
        "status": "not_found",
        "availability_state": "not_found",
        "reason_code": f"{object_type}_not_found",
        "object_type": object_type,
        "object_id": "missing",
        "project_ref": f"{object_type}:missing",
        "source_webspace_id": "desktop-dev",
        "working_label": working_label,
        "change_label": f"{object_type}:missing",
        "viewing_label": "Choose another project",
        "viewing_read_only": True,
        "workflow_active_phase": "unavailable",
        "workflow_generation": 0,
        "can_checkpoint": False,
        "can_edit_prototype": False,
        "can_edit_automation": False,
        "can_return_to_prototype": False,
        "can_prepare_candidate": False,
        "can_decide_candidate": False,
        "can_publish": False,
        "can_start_implementation": False,
    }


@pytest.mark.parametrize(
    ("object_type", "error_factory"),
    [
        (
            "project",
            lambda module: module.compositions.ProjectCompositionNotFound("missing"),
        ),
        ("scenario", lambda module: module.projects.ProjectNotFoundError("missing")),
        ("skill", lambda module: module.projects.ProjectNotFoundError("missing")),
    ],
)
def test_lifecycle_is_empty_when_selected_object_was_removed(
    monkeypatch,
    object_type,
    error_factory,
) -> None:
    module = _module()
    monkeypatch.setattr(
        module,
        "_project_descriptor",
        lambda *_args: (_ for _ in ()).throw(error_factory(module)),
    )

    assert module.get_lifecycle(object_type, "missing", webspace_id="desktop-dev") == []


@pytest.mark.parametrize(
    ("tool_name", "sdk_method"),
    [
        ("get_interaction_frame", "get_interaction_frame"),
        ("get_change_set", "get_state"),
    ],
)
def test_initial_builder_reads_are_terminal_when_selected_object_was_removed(
    monkeypatch,
    tool_name,
    sdk_method,
) -> None:
    module = _module()
    monkeypatch.setattr(
        module.workflow,
        sdk_method,
        lambda *_args: (_ for _ in ()).throw(
            FileNotFoundError("DEV scenario project not found: missing")
        ),
    )

    result = getattr(module, tool_name)("scenario", "missing")

    if tool_name == "get_interaction_frame":
        assert result["context"]["availability_state"] == "not_found"
        assert result["actions"] == []
    else:
        assert result["availability_state"] == "not_found"
        assert result["issues"] == []


def test_transport_guard_accepts_russian_unchanged_and_rejects_lossy_text(
    monkeypatch,
) -> None:
    module = _module()
    request = "Добавить поиск — быстро, точно и без потерь?"
    issue = {"issue_id": "поиск", "title": "Поиск по рецептам!"}
    transitions = []
    evidence = []
    monkeypatch.setattr(
        module.workflow,
        "transition",
        lambda *args, **kwargs: transitions.append(kwargs["metadata"])
        or {"workflow": {"change_set": kwargs["metadata"]}},
    )
    monkeypatch.setattr(
        module,
        "_sync_change_set_record",
        lambda **kwargs: evidence.append(kwargs["change_set"]) or {"ok": True},
    )
    monkeypatch.setattr(
        module.workflow,
        "build_context_packet",
        lambda *args, **kwargs: {
            "schema": "adaos.builder.context_packet.v1",
            "digest": "sha256:" + "b" * 64,
        },
    )

    result = module.plan_change_set(
        request, [issue], object_type="scenario", object_id="recipes"
    )

    assert transitions[0]["request"] == request
    assert transitions[0]["issues"] == [issue]
    assert evidence[0]["request"] == request
    assert result["change_set"]["request"] == request
    for corrupt in ("Исправить \ufffd текст", "????????"):
        with pytest.raises(ValueError, match="transport integrity"):
            module.plan_change_set(
                corrupt, [issue], object_type="scenario", object_id="recipes"
            )


def test_transport_guard_preserves_russian_launch_arguments(monkeypatch) -> None:
    module = _module()
    monkeypatch.setattr(
        module.workflow,
        "require_current_prototype_acceptance",
        lambda *_args: {"revision": "001"},
    )
    profile = {"model": "gpt-5.5", "reasoning_effort": "medium"}
    monkeypatch.setattr(module.prompt_context, "get", lambda *args: {"builder_codex_profile": profile})
    brief = "Реализовать карточки: имя, цена, описание — всё на русском."
    submitted = "Продолжай; проверь кавычки «ёлочки» и вопрос?"
    launched = []
    followups = []
    monkeypatch.setattr(
        module.workflow,
        "get_state",
        lambda *_args: {
            "change_set": {"change_set_id": "change-1", "status": "planned"}
        },
    )
    monkeypatch.setattr(
        module.automation,
        "start",
        lambda **kwargs: launched.append(kwargs) or {"ok": True},
    )
    monkeypatch.setattr(
        module.automation,
        "submit",
        lambda text, **kwargs: followups.append((text, kwargs)) or {"ok": True},
    )

    ui_scope = {"reason": "Complete owner-requested commands", "source_message_ids": ["message-user"]}
    module.start_automation(brief, object_type="scenario", object_id="recipes",
                            development_session_id="research-session", ui_change_authorization=ui_scope)
    budget = {"max_context_tokens": 48_000, "max_model_tokens": 96_000}
    module.submit_automation(
        submitted,
        object_type="scenario",
        object_id="recipes",
        execution_budget=budget,
        development_session_id="research-session",
        ui_change_authorization=ui_scope,
    )

    assert launched[0]["implementation_brief"] == brief
    assert launched[0]["development_session_id"] == "research-session"
    assert launched[0]["ui_change_authorization"] == ui_scope
    assert launched[0]["agent_profile"] == profile
    assert followups[0][0] == submitted
    assert followups[0][1]["agent_profile"] == profile
    assert followups[0][1]["execution_budget"] == budget
    assert followups[0][1]["development_session_id"] == "research-session"
    assert followups[0][1]["ui_change_authorization"] == ui_scope
    with pytest.raises(ValueError, match="transport integrity"):
        module.start_automation(
            "Сломано ???", object_type="scenario", object_id="recipes"
        )


def test_publication_release_children_exclude_dry_runs_and_are_bounded(
    monkeypatch,
) -> None:
    module = _module()
    monkeypatch.setattr(module.prototype, "history", lambda *args, **kwargs: _history_page(['001'], '001'))
    monkeypatch.setattr(
        module.workflow, "get_lifecycle_state", lambda *_args: _idle_builder_workflow()
    )
    monkeypatch.setattr(module.projects, "describe", lambda *args: {"version": "0.2.0"})
    monkeypatch.setattr(module.projects, "list_files", lambda *args, **kwargs: [])
    monkeypatch.setattr(
        module.automation,
        "get_state",
        lambda **kwargs: {"ok": True, "automation": {"status": "idle"}},
    )
    changes = [
        {
            "change_id": "dry",
            "status": "accepted",
            "source_refs": {"action": "publication"},
            "meta": {"dry_run": True, "version": "0.2.1"},
        },
        *[
            {
                "change_id": f"release-{index}",
                "status": "accepted",
                "summary": f"Published v0.2.{index}",
                "updated_at": f"2026-07-23T10:0{index}:00+00:00",
                "source_refs": {"action": "publication"},
                "meta": {"dry_run": False, "version": f"0.2.{index}"},
            }
            for index in range(8)
        ],
        {"change_id": "checkpoint", "source_refs": {"action": "checkpoint"}},
    ]
    monkeypatch.setattr(
        module.conversation, "list_development_changes", lambda **kwargs: changes
    )

    lifecycle = module.get_lifecycle("skill", "builder")
    prototype = lifecycle[0]
    automation_nodes = prototype["children"][0]["children"]
    releases = [
        release
        for automation_node in automation_nodes
        for release in automation_node["children"]
    ]

    assert len(lifecycle) == 1
    assert prototype["publicationStatus"] == "published"
    assert len(releases) == module.MAX_LIFECYCLE_CHILDREN
    assert all(child["kind"] == "publication_release" for child in releases)
    assert all(child["title"].startswith("v ") for child in releases)
    assert all(child["updated_at"] == child["created_at"] for child in releases)
    assert {child["change_id"] for child in releases} == {
        "release-0",
        "release-1",
        "release-2",
        "release-3",
        "release-4",
    }
    assert all(child["updated_at"].endswith("Z") for child in releases)


def test_lifecycle_keeps_selected_legacy_beta_under_its_last_source_prototype(
    monkeypatch,
) -> None:
    module = _module()
    monkeypatch.setattr(
        module.prototype,
        "history",
        lambda *args, **kwargs: _history_page(["003", "002", "001"], "003"),
    )
    monkeypatch.setattr(
        module.workflow,
        "get_lifecycle_state",
        lambda *_args: {
            "active_phase": "prototype",
            "prototype": {"status": "working", "head_revision": "003"},
            "automation": {
                "status": "not_started",
                "source_prototype_revision": "002",
            },
            "publication": {"status": "not_started"},
            "capabilities": {},
        },
    )
    monkeypatch.setattr(
        module.automation,
        "get_state",
        lambda **kwargs: {"ok": True, "automation": {"status": "idle"}},
    )
    monkeypatch.setattr(module.projects, "describe", lambda *args: {"version": "0.1.4"})
    monkeypatch.setattr(
        module.conversation, "list_development_changes", lambda **kwargs: []
    )
    monkeypatch.setattr(
        module.applications,
        "get_runtime_selection",
        lambda webspace_id, application_id: {
            "webspace_id": webspace_id,
            "application_id": application_id,
            "source": "local_trial",
            "release_digest": "sha256:" + "4" * 64,
        },
    )
    monkeypatch.setattr(
        module.applications,
        "list_releases",
        lambda application_id: [
            {
                "application_id": application_id,
                "version": "0.1.4",
                "release_digest": "sha256:" + "4" * 64,
                "accepted_candidate_id": "infra_ops-0-1-4",
                "lifecycle": "trial",
            }
        ],
    )

    lifecycle = module.get_lifecycle(
        "scenario", "infra_ops", webspace_id="desktop"
    )
    revisions = {item["revision"]: item for item in lifecycle[0]["children"]}
    historical_automation = revisions["002"]["children"][0]
    beta = historical_automation["children"][0]

    assert revisions["003"]["children"] == []
    assert historical_automation["lifecycleState"] == "past"
    assert historical_automation["lineageWarning"] == (
        "publication_source_metadata_missing"
    )
    assert beta["version"] == "0.1.4"
    assert beta["status"] == "beta"
    assert beta["lineageInferred"] is True
    assert beta["evidence"]["runtime_selection"]["webspace_id"] == "desktop"


def test_lifecycle_uses_one_stage_contract_and_timestamp_format(monkeypatch) -> None:
    module = _module()
    monkeypatch.setattr(module.prototype, "history", lambda *args, **kwargs: _history_page(['001'], '001'))
    monkeypatch.setattr(
        module.workflow, "get_lifecycle_state", lambda *_args: _idle_builder_workflow()
    )
    monkeypatch.setattr(module.projects, "describe", lambda *args: {"version": "0.2.0"})
    monkeypatch.setattr(
        module.projects,
        "list_files",
        lambda *args, **kwargs: [
            {"path": "skill.yaml", "updated_at": 1784790000},
        ],
    )
    monkeypatch.setattr(
        module.automation,
        "get_state",
        lambda **kwargs: {
            "ok": True,
            "automation": {"status": "idle", "updated_at": 1784790001},
        },
    )
    monkeypatch.setattr(
        module.conversation, "list_development_changes", lambda **kwargs: []
    )
    monkeypatch.setattr(module, "_context", lambda *args: {"updated_at": 1784790002})

    lifecycle = module.get_lifecycle("skill", "builder")

    assert len(lifecycle) == 1
    assert lifecycle[0]["lifecycleStage"] == "prototype"
    assert lifecycle[0]["conversationLabel"] == "Prototype conversation"
    assert lifecycle[0]["dependentStages"] == ["prototype", "automation", "publication"]
    assert lifecycle[0]["updated_at"] == "2026-07-23T10:00:00Z"
    assert lifecycle[0]["automationUpdatedAt"] is None
    assert lifecycle[0]["publicationUpdatedAt"] is None


def test_lifecycle_nests_automation_and_publication_under_source_prototype(
    monkeypatch,
) -> None:
    module = _module()
    monkeypatch.setattr(module.prototype, "history", lambda *args, **kwargs: _history_page(['038', '037'], '038'))
    monkeypatch.setattr(module.projects, "describe", lambda *args: {"version": "0.3.0"})
    monkeypatch.setattr(
        module.projects,
        "list_files",
        lambda *args, **kwargs: [
            {"path": "ui_revisions/037.json", "updated_at": 1784790000},
            {"path": "ui_revisions/038.json", "updated_at": 1784790100},
        ],
    )
    monkeypatch.setattr(
        module.projects,
        "read_file",
        lambda *args, **kwargs: {"content": "038"},
    )
    monkeypatch.setattr(
        module.workflow,
        "get_lifecycle_state",
        lambda *args: {
            "active_phase": "automation",
            "prototype": {"status": "frozen", "head_revision": "037"},
            "automation": {
                "status": "completed",
                "head_task_id": "task-37",
                "snapshot_task_id": "task-37",
                "source_prototype_revision": "037",
                "result_version": "0.3.0",
            },
            "publication": {"status": "published", "current_version": "0.3.1"},
            "capabilities": {
                "can_preview_prototype": True,
                "can_preview_automation": True,
                "can_preview_publication": True,
            },
        },
    )
    monkeypatch.setattr(
        module.automation,
        "get_state",
        lambda **kwargs: {
            "ok": True,
            "automation": {
                "status": "completed",
                "task_id": "task-37",
                "version": "0.9.9",
                "source_prototype_version": "037",
            },
        },
    )
    monkeypatch.setattr(
        module.conversation,
        "list_development_changes",
        lambda **kwargs: [
            {
                "change_id": "publication-031",
                "status": "published",
                "updated_at": "2026-07-28T10:00:00Z",
                "source_refs": {"action": "publication"},
                "meta": {
                    "version": "0.3.1",
                    "source_automation_task": "task-37",
                    "source_automation_version": "0.3.0",
                    "source_prototype_revision": "037",
                },
            }
        ],
    )

    lifecycle = module.get_lifecycle("scenario", "builder")
    revisions = {item["revision"]: item for item in lifecycle[0]["children"]}
    automation_node = revisions["037"]["children"][0]
    publication_node = automation_node["children"][0]

    assert revisions["038"]["children"] == []
    assert automation_node["kind"] == "automation_result"
    assert automation_node["title"] == "v 0.3.0"
    assert all(part.isdigit() for part in automation_node["version"].split("."))
    assert automation_node["title"] == f"v {automation_node['version']}"
    assert automation_node["previewLabel"] == "active: 0.3.0"
    assert automation_node["canPreview"] is True
    assert publication_node["kind"] == "publication_release"
    assert publication_node["title"] == "v 0.3.1"
    assert publication_node["previewLabel"] == "public: 0.3.1"
    assert publication_node["canPreview"] is True


def test_lifecycle_does_not_attach_unproven_old_publication_to_current_automation(
    monkeypatch,
) -> None:
    module = _module()
    monkeypatch.setattr(module.prototype, "history", lambda *args, **kwargs: _history_page(['0.4.0'], '0.4.0'))
    monkeypatch.setattr(module.projects, "describe", lambda *args: {"version": "0.4.0"})
    monkeypatch.setattr(module.projects, "list_files", lambda *args, **kwargs: [])
    monkeypatch.setattr(
        module.workflow,
        "get_lifecycle_state",
        lambda *args: {
            "active_phase": "automation",
            "prototype": {"status": "frozen"},
            "automation": {
                "status": "completed",
                "head_task_id": "task-current",
                "source_prototype_revision": "0.4.0",
                "result_version": "0.4.0",
            },
            "publication": {"status": "published", "current_version": "0.4.0"},
            "capabilities": {
                "can_preview_automation": True,
                "can_preview_publication": True,
            },
        },
    )
    monkeypatch.setattr(
        module.automation,
        "get_state",
        lambda **kwargs: {
            "ok": True,
            "automation": {
                "status": "completed",
                "task_id": "task-current",
                "version": "0.4.1",
            },
        },
    )
    monkeypatch.setattr(
        module.conversation,
        "list_development_changes",
        lambda **kwargs: [
            {
                "change_id": "publication-current",
                "status": "published",
                "source_refs": {"action": "publication"},
                "meta": {"version": "0.4.0"},
            },
            {
                "change_id": "publication-old",
                "status": "published",
                "source_refs": {"action": "publication"},
                "meta": {"version": "0.3.0"},
            },
        ],
    )

    lifecycle = module.get_lifecycle("skill", "builder")
    automation_nodes = lifecycle[0]["children"][0]["children"]
    current = next(
        item
        for item in automation_nodes
        if item["children"][0]["change_id"] == "publication-current"
    )
    historical = next(
        item
        for item in automation_nodes
        if item["children"][0]["change_id"] == "publication-old"
    )

    assert [item["version"] for item in current["children"]] == ["0.4.0"]
    assert [item["version"] for item in historical["children"]] == ["0.3.0"]
    assert historical["canPreview"] is False


def test_lifecycle_treats_explicit_historical_publication_lineage_as_proven(
    monkeypatch,
) -> None:
    module = _module()
    monkeypatch.setattr(module.prototype, "history", lambda *args, **kwargs: _history_page(['0.4.0'], '0.4.0'))
    monkeypatch.setattr(module.projects, "describe", lambda *args: {"version": "0.4.0"})
    monkeypatch.setattr(module.projects, "list_files", lambda *args, **kwargs: [])
    monkeypatch.setattr(
        module.workflow,
        "get_lifecycle_state",
        lambda *args: {
            "active_phase": "automation",
            "automation": {
                "status": "completed",
                "head_task_id": "task-current",
                "source_prototype_revision": "0.4.0",
                "result_version": "0.4.0",
            },
            "publication": {"status": "published", "current_version": "0.4.0"},
            "capabilities": {},
        },
    )
    monkeypatch.setattr(
        module.automation,
        "get_state",
        lambda **kwargs: {
            "ok": True,
            "automation": {
                "status": "completed",
                "task_id": "task-current",
                "version": "0.4.0",
            },
        },
    )
    monkeypatch.setattr(
        module.conversation,
        "list_development_changes",
        lambda **kwargs: [
            {
                "change_id": "publication-historical",
                "status": "published",
                "source_refs": {"action": "publication"},
                "meta": {
                    "version": "0.3.1",
                    "source_automation_task": "task-historical",
                    "source_automation_version": "0.3.0",
                    "source_prototype_revision": "0.2.9",
                },
            },
            {
                "change_id": "publication-legacy",
                "status": "published",
                "source_refs": {"action": "publication"},
                "meta": {"version": "0.2.0"},
            },
        ],
    )

    lifecycle = module.get_lifecycle("skill", "builder")
    automation_nodes = [child for revision in lifecycle[0]["children"] for child in revision["children"]]
    proven = next(
        item for item in automation_nodes if item.get("task_id") == "task-historical"
    )
    inferred = next(
        item
        for item in automation_nodes
        if item.get("lineageWarning") == "publication_source_metadata_missing"
    )

    assert all(part.isdigit() for part in proven["version"].split("."))
    assert proven["title"] == f"v {proven['version']}"
    assert proven["previewLabel"] == f"active: {proven['version']}"
    assert proven["source_prototype_version"] == "0.2.9"
    assert "lineageInferred" not in proven
    assert proven.get("lineageWarning") != "publication_source_metadata_missing"
    assert "lineageInferred" not in proven["children"][0]
    assert inferred["lineageInferred"] is True
    assert inferred["children"][0]["lineageInferred"] is True


def test_publish_records_only_successful_non_dry_run_releases(monkeypatch) -> None:
    module = _module()
    promoted_results = iter(
        [
            {"ok": True, "version": "0.2.1", "release": "builder@0.2.1"},
            {"ok": False, "dry_run": False, "error": "validation failed"},
        ]
    )
    monkeypatch.setattr(
        module.projects,
        "prepare_candidate",
        lambda *args, **kwargs: {
            "ok": True,
            "candidate": {
                "candidate_id": "candidate-21",
                "release_digest": "sha256:" + "1" * 64,
                "package_digest": "sha256:" + "2" * 64,
                "base_release": "builder@0.2.0",
            },
            "release": {
                "project_id": "builder",
                "version": "0.2.1",
                "release_digest": "sha256:" + "1" * 64,
            },
            "trial_workspace": "trials/candidate-21/workspace",
        },
    )
    monkeypatch.setattr(
        module.projects,
        "decide_candidate",
        lambda *args, **kwargs: {"ok": True, "candidate": {"trials": []}},
    )
    monkeypatch.setattr(
        module.projects,
        "promote_candidate",
        lambda *args, **kwargs: next(promoted_results),
    )
    recorded: list[dict] = []
    monkeypatch.setattr(
        module,
        "_record_project_change",
        lambda **kwargs: recorded.append(kwargs)
        or {"change_id": "publication-change", "status": "accepted"},
    )
    workflow_states = iter(
        [
            {
                "capabilities": {"can_prepare_candidate": True},
                "automation": {"head_task_id": "task.21"},
                "delivery": {
                    "status": "checkpoint",
                    "checkpoint_change_id": "checkpoint-change",
                    "package_digest": "sha256:" + "2" * 64,
                    "source_revision": "a" * 40,
                },
            },
            {
                "capabilities": {"can_decide_candidate": True, "can_publish": False},
                "automation": {"head_task_id": "task.21"},
                "delivery": {
                    "status": "trial",
                    "candidate_id": "candidate-21",
                    "package_digest": "sha256:" + "2" * 64,
                },
            },
            {
                "capabilities": {"can_decide_candidate": False, "can_publish": True},
                "automation": {"head_task_id": "task.21"},
                "delivery": {
                    "status": "accepted",
                    "candidate_id": "candidate-21",
                    "package_digest": "sha256:" + "2" * 64,
                },
            },
        ]
    )
    monkeypatch.setattr(
        module.workflow, "get_state", lambda *args: next(workflow_states)
    )
    transitions: list[tuple[tuple, dict]] = []
    monkeypatch.setattr(
        module.workflow,
        "transition",
        lambda *args, **kwargs: transitions.append((args, kwargs))
        or {"ok": True, "workflow": {"publication": {"status": "published"}}},
    )

    dry_run = module.publish_project(dry_run=True, confirmed=True)
    published = module.publish_project(
        dry_run=False, confirmed=True, webspace_id="desktop"
    )
    failed = module.publish_project(dry_run=False, confirmed=True)

    assert dry_run["trial_ready"] is True
    assert published["change_id"] == "publication-change"
    assert "change_id" not in failed
    assert len(recorded) == 1
    assert recorded[0]["action"] == "publication"
    assert recorded[0]["meta"] == {
        "dry_run": False,
        "version": "0.2.1",
        "release": "builder@0.2.1",
        "bump": "patch",
        "source_automation_task": "task.21",
    }
    by_action = {args[2]: kwargs for args, kwargs in transitions}
    assert (
        by_action["candidate_accepted"]["metadata"]["candidate_digest"]
        == "sha256:" + "2" * 64
    )
    assert by_action["publish"]["metadata"]["candidate_digest"] == "sha256:" + "2" * 64


def test_publish_recovers_exact_running_trial_without_repeating_activation(
    monkeypatch,
) -> None:
    module = _module()
    package_digest = "sha256:" + "2" * 64
    source_revision = "a" * 40
    candidate_id = "builder-0-2-1-" + package_digest[-12:]
    checkpoint = {
        "capabilities": {"can_prepare_candidate": True},
        "change_set": {"change_set_id": "change-1", "member_change_ids": ["change-1"]},
        "automation": {"head_task_id": "task.21"},
        "delivery": {
            "status": "checkpoint",
            "checkpoint_change_id": "checkpoint-change",
            "package_digest": package_digest,
            "source_revision": source_revision,
            "version": "0.2.1",
        },
        "governed": {"state": "trial_ready"},
    }
    waiting = {
        **checkpoint,
        "delivery": {**checkpoint["delivery"], "status": "activating"},
        "governed": {"state": "trial_waiting"},
    }
    states = iter([checkpoint, waiting])
    monkeypatch.setattr(module.workflow, "get_state", lambda *args: next(states))
    transitions: list[str] = []
    monkeypatch.setattr(
        module.workflow,
        "transition",
        lambda *args, **kwargs: transitions.append(args[2])
        or {"ok": True, "workflow": {}},
    )
    monkeypatch.setattr(
        module.projects,
        "get_candidate",
        lambda requested: {
            "ok": True,
            "candidate": {
                "candidate_id": requested,
                "project_id": "builder",
                "version": "0.2.1",
                "package_digest": package_digest,
                "release_digest": "sha256:" + "1" * 64,
                "source_ref": {"revision": source_revision},
                "status": "trial",
                "trials": [{"trial_id": "trial-1", "status": "running"}],
            },
            "trial_workspace": "trials/candidate-21/workspace",
        },
    )
    monkeypatch.setattr(
        module.projects,
        "prepare_candidate",
        lambda *args, **kwargs: pytest.fail(
            "external Trial activation must not repeat"
        ),
    )

    result = module.publish_project("scenario", "builder", dry_run=True, confirmed=True)

    assert result["trial_ready"] is True
    assert result["recovered"] is True
    assert result["candidate"]["candidate_id"] == candidate_id
    assert transitions == ["candidate_preparation_started", "candidate_prepared"]


def test_access_preflight_blocks_before_candidate_side_effects(monkeypatch) -> None:
    module = _module()
    monkeypatch.setattr(module, "_identity", lambda *_args: ("project", "access_app"))
    monkeypatch.setattr(
        module, "_execution_identity", lambda *_args: ("scenario", "access_app")
    )
    monkeypatch.setattr(
        module.compositions,
        "get",
        lambda *_args: {
            "id": "access_app",
            "permission_profile": {"required": [], "optional": []},
        },
    )
    monkeypatch.setattr(
        module.workflow,
        "get_state",
        lambda *_args: {
            "capabilities": {"can_prepare_candidate": True},
            "change_set": {"change_set_id": "change-access"},
            "automation": {"head_task_id": "task.access"},
            "delivery": {
                "status": "checkpoint",
                "checkpoint_change_id": "checkpoint-access",
                "package_digest": "sha256:" + "2" * 64,
                "source_revision": "a" * 40,
            },
        },
    )
    monkeypatch.setattr(
        module,
        "get_project_access_contract",
        lambda *_args, **_kwargs: {
            "status": "blocked",
            "declaration_status": "present",
            "verification_reason": "sealed_automation_evidence_missing",
        },
    )
    monkeypatch.setattr(
        module.workflow,
        "transition",
        lambda *_args, **_kwargs: pytest.fail(
            "workflow must not enter candidate preparation after failed preflight"
        ),
    )
    monkeypatch.setattr(
        module.compositions,
        "prepare_candidate",
        lambda *_args, **_kwargs: pytest.fail(
            "immutable Candidate must not be created after failed preflight"
        ),
    )

    with pytest.raises(ValueError, match="preflight is blocked"):
        module.publish_project(
            "project",
            "access_app",
            dry_run=True,
            confirmed=True,
            approve_permissions=True,
        )


def test_trial_result_reconciles_lost_local_waiting_state_without_external_activation(
    monkeypatch,
) -> None:
    module = _module()
    monkeypatch.setattr(
        module.workflow,
        "get_state",
        lambda *args: {
            "delivery": {"status": "checkpoint"},
            "governed": {"state": "trial_ready"},
        },
    )
    calls: list[tuple[tuple, dict]] = []
    monkeypatch.setattr(
        module.workflow,
        "transition",
        lambda *args, **kwargs: calls.append((args, kwargs)) or {"ok": True},
    )

    module._ensure_trial_waiting_before_result(
        "scenario",
        "builder",
        admitted_workflow={"governed": {"state": "trial_waiting"}},
        run_id="candidate:builder:activate",
        canonical_change_id="change-1",
        context_packet_digest="sha256:" + "3" * 64,
        package_digest="sha256:" + "2" * 64,
    )

    assert [args[2] for args, _kwargs in calls] == ["candidate_preparation_started"]
    assert calls[0][1]["metadata"]["reconciliation"] == "external_trial_result_observed"


def test_publication_result_reconciles_lost_local_waiting_state_without_repromotion(
    monkeypatch,
) -> None:
    module = _module()
    monkeypatch.setattr(
        module.workflow,
        "get_state",
        lambda *args: {
            "delivery": {"status": "accepted"},
            "governed": {"state": "publication_ready"},
        },
    )
    calls: list[tuple[tuple, dict]] = []
    monkeypatch.setattr(
        module.workflow,
        "transition",
        lambda *args, **kwargs: calls.append((args, kwargs)) or {"ok": True},
    )

    module._ensure_publication_waiting_before_result(
        "scenario",
        "builder",
        admitted_workflow={"governed": {"state": "publication_waiting"}},
        run_id="candidate:candidate-21:publish",
        candidate_id="candidate-21",
        canonical_change_id="change-1",
        context_packet_digest="sha256:" + "3" * 64,
    )

    assert [args[2] for args, _kwargs in calls] == ["publication_started"]
    assert (
        calls[0][1]["metadata"]["reconciliation"]
        == "external_publication_result_observed"
    )


def test_publication_attempt_identity_advances_after_reconciliation(
    monkeypatch,
) -> None:
    module = _module()
    monkeypatch.setattr(
        module.workflow,
        "get_state",
        lambda *args: {
            "generation": 31,
            "governed": {"state": "publication_ready", "generation": 17},
            "capabilities": {"can_publish": True},
            "automation": {"head_task_id": "task.31"},
            "change_set": {"change_set_id": "change-31"},
            "delivery": {
                "status": "accepted",
                "candidate_id": "candidate-31",
                "package_digest": "sha256:" + "2" * 64,
                "release_digest": "sha256:" + "1" * 64,
                "permission_decision": {
                    "approved": True,
                    "actor": "builder.user",
                    "actor_type": "user",
                    "approval_id": "approval:trial-31",
                },
            },
        },
    )
    calls: list[tuple[tuple, dict]] = []
    monkeypatch.setattr(
        module.workflow,
        "transition",
        lambda *args, **kwargs: calls.append((args, kwargs))
        or {
            "ok": True,
            "workflow": {
                "delivery": {"status": "publication_waiting"},
                "governed": {"state": "publication_waiting"},
            },
        },
    )
    promotions: list[tuple[tuple, dict]] = []
    monkeypatch.setattr(
        module.projects,
        "promote_candidate",
        lambda *args, **kwargs: promotions.append((args, kwargs)) or {
            "ok": False,
            "status": "failed",
            "error": "bounded-test-failure",
        },
    )

    module.publish_project(dry_run=False, confirmed=True)

    started = next(item for item in calls if item[0][2] == "publication_started")
    metadata = started[1]["metadata"]
    assert metadata["run_id"] == "candidate:candidate-31:publish:g17"
    assert metadata["idempotency_key"] == "candidate:candidate-31:publish:g17:start"
    permission = promotions[0][1]["permission_decision"]
    assert permission["approval_id"] == "approval:trial-31"
    assert permission["candidate_id"] == "candidate-31"
    assert permission["release_digest"] == "sha256:" + "1" * 64
    assert permission["scope"] == "stable_activation"


def test_publication_can_finalize_a_partial_local_wait_from_completed_external_result(
    monkeypatch,
) -> None:
    module = _module()
    state = {
        "generation": 32,
        "governed": {"state": "publication_ready", "generation": 18},
        "capabilities": {"can_publish": False},
        "automation": {"head_task_id": "task.32", "result_version": "0.1.2"},
        "change_set": {"change_set_id": "change-32"},
        "delivery": {
            "status": "publication_waiting",
            "candidate_id": "candidate-32",
            "package_digest": "sha256:" + "2" * 64,
        },
    }
    current_state = dict(state)
    monkeypatch.setattr(module.workflow, "get_state", lambda *args: current_state)
    transitions: list[str] = []
    publication_metadata: dict = {}

    def _transition(*args, **kwargs):
        transitions.append(args[2])
        if args[2] == "publication_started":
            current_state["governed"] = {
                "state": "publication_waiting",
                "generation": 19,
            }
        if args[2] == "publish":
            publication_metadata.update(kwargs["metadata"])
        return {
            "ok": True,
            "workflow": {
                **current_state,
            },
        }

    monkeypatch.setattr(module.workflow, "transition", _transition)
    monkeypatch.setattr(
        module.projects,
        "promote_candidate",
        lambda *_args, **_kwargs: {
            "ok": True,
            "candidate_id": "candidate-32",
            "version": "0.1.1",
            "release": "workflow_lab_dashboard@0.1.2",
            "package_digest": "sha256:" + "2" * 64,
            "apply_evidence": {
                "approval": {"actor_id": "builder.user"},
                "activation": {"operation_id": "activation-32"},
                "rollback": {"mode": "workspace_lock_restore"},
            },
        },
    )
    monkeypatch.setattr(
        module,
        "_record_project_change",
        lambda **_kwargs: {"change_id": "publication-change-32"},
    )
    monkeypatch.setattr(module, "_sync_change_set_record", lambda **_kwargs: None)

    result = module.publish_project(dry_run=False, confirmed=True)

    assert result["ok"] is True
    assert transitions == ["publication_started", "publish"]
    assert publication_metadata["version"] == "0.1.2"


def test_publication_recovers_only_missing_stable_placement_after_publish(
    monkeypatch,
) -> None:
    from adaos.sdk.builder import applications

    module = _module()
    release_digest = "sha256:" + "1" * 64
    package_digest = "sha256:" + "2" * 64
    published = {
        "generation": 42,
        "capabilities": {"can_publish": False},
        "automation": {"head_task_id": "task.42"},
        "change_set": {"change_set_id": "change-42"},
        "delivery": {
            "status": "published",
            "candidate_id": "candidate-42",
            "release_digest": release_digest,
            "package_digest": package_digest,
        },
        "publication": {
            "status": "published",
            "release": "workflow_lab_dashboard@0.4.2",
            "release_record": {
                "candidate_id": "candidate-42",
                "release_digest": release_digest,
                "activation": {"operation_id": "activation-42"},
            },
        },
    }
    monkeypatch.setattr(module, "_execution_identity", lambda *_args: ("scenario", "workflow_lab_dashboard"))
    monkeypatch.setattr(module.workflow, "get_state", lambda *_args: published)
    monkeypatch.setattr(
        module.projects,
        "promote_candidate",
        lambda *_args, **_kwargs: pytest.fail("Published release must not be promoted twice"),
    )
    monkeypatch.setattr(
        module.workflow,
        "transition",
        lambda *_args, **_kwargs: pytest.fail("Published workflow must not transition twice"),
    )
    monkeypatch.setattr(
        applications,
        "verify_candidate_access",
        lambda *args, **kwargs: {
            "required": True,
            "status": "passed",
            "application_id": args[0],
        },
    )
    placement_calls: list[dict] = []
    monkeypatch.setattr(
        module,
        "_ensure_stable_placement",
        lambda *args, **kwargs: placement_calls.append(kwargs)
        or ({**published, "generation": 43}, {"ok": True}),
    )

    result = module.publish_project(
        "project",
        "workflow_lab",
        dry_run=False,
        confirmed=True,
        verification_evidence={"source_commit": "abc"},
        webspace_id="desktop-dev",
    )

    assert result["duplicate"] is True
    assert result["recovery_reason"] == "published_stable_placement_reconciled"
    assert result["workflow"]["generation"] == 43
    assert result["application_verification"]["status"] == "passed"
    assert placement_calls[0]["webspace_id"] == "desktop-dev"
    assert placement_calls[0]["result"]["apply_evidence"]["activation"] == {
        "operation_id": "activation-42"
    }


def test_stable_placement_normalizes_builder_host_to_production(monkeypatch) -> None:
    from adaos.sdk.builder import applications

    module = _module()
    release_digest = "sha256:" + "1" * 64
    package_digest = "sha256:" + "2" * 64
    published = {
        "generation": 42,
        "publication": {
            "status": "published",
            "release": "workflow_lab_dashboard@0.4.2",
        },
        "delivery": {
            "status": "published",
            "candidate_id": "candidate-42",
            "release_digest": release_digest,
            "package_digest": package_digest,
        },
        "project": {"placements": []},
    }
    placed_workflow = {
        **published,
        "generation": 43,
        "project": {
            "placements": [
                {
                    "kind": "stable",
                    "status": "active",
                    "result_ref": {"id": "workflow_lab_dashboard@0.4.2"},
                    "target": {"webspace_id": "desktop"},
                }
            ]
        },
    }
    calls: list[dict] = []
    monkeypatch.setattr(module, "_preview_source_webspace_id", lambda *_args: "desktop-dev")
    monkeypatch.setattr(
        applications,
        "production_webspace_id",
        lambda value: value.removesuffix("-dev"),
    )
    monkeypatch.setattr(
        applications,
        "place_local_stable",
        lambda application_id, **kwargs: calls.append(
            {"application_id": application_id, **kwargs}
        )
        or {"workflow": placed_workflow, "runtime_refresh": {"ok": True}},
    )

    workflow_result, materialization = module._ensure_stable_placement(
        "scenario",
        "workflow_lab_dashboard",
        owner_kind="project",
        owner_id="workflow_lab",
        result={"release": "workflow_lab_dashboard@0.4.2"},
        published_workflow=published,
        webspace_id="desktop-dev",
        meta=None,
    )

    assert calls[0]["webspace_id"] == "desktop"
    assert workflow_result["generation"] == 43
    assert materialization["ok"] is True


def test_stable_placement_accepts_durable_async_materialization(monkeypatch) -> None:
    from adaos.sdk.builder import applications

    module = _module()
    release_digest = "sha256:" + "1" * 64
    package_digest = "sha256:" + "2" * 64
    published = {
        "generation": 42,
        "publication": {
            "status": "published",
            "release": "workflow_lab_dashboard@0.4.2",
        },
        "delivery": {
            "status": "published",
            "candidate_id": "candidate-42",
            "release_digest": release_digest,
            "package_digest": package_digest,
        },
        "project": {
            "placements": [
                {
                    "kind": "stable",
                    "status": "active",
                    "result_ref": {"id": "workflow_lab_dashboard@0.4.2"},
                    "target": {"webspace_id": "desktop"},
                }
            ]
        },
    }
    refresh = {
        "ok": False,
        "pending": True,
        "status": "refresh_pending",
        "request_digest": "sha256:" + "3" * 64,
    }
    monkeypatch.setattr(module, "_preview_source_webspace_id", lambda *_args: "desktop")
    monkeypatch.setattr(applications, "production_webspace_id", lambda value: value)
    monkeypatch.setattr(
        applications,
        "place_local_stable",
        lambda *_args, **_kwargs: {
            "workflow": published,
            "runtime_refresh": refresh,
        },
    )

    workflow_result, materialization = module._ensure_stable_placement(
        "scenario",
        "workflow_lab_dashboard",
        owner_kind="project",
        owner_id="workflow_lab",
        result={"release": "workflow_lab_dashboard@0.4.2"},
        published_workflow=published,
        webspace_id="desktop",
        meta=None,
    )

    assert workflow_result == published
    assert materialization == refresh


def test_publish_does_not_bypass_non_promotable_candidate_state(monkeypatch) -> None:
    module = _module()
    promotion_results = iter(
        [
            {"ok": True, "status": "rejected", "candidate_id": "candidate-21"},
            {"ok": True, "status": "stale", "candidate_id": "candidate-21"},
        ]
    )
    monkeypatch.setattr(
        module.workflow,
        "get_state",
        lambda *args: {
            "capabilities": {"can_publish": True},
            "automation": {"head_task_id": "task.21"},
            "delivery": {"status": "accepted", "candidate_id": "candidate-21"},
        },
    )
    transitions: list[str] = []
    monkeypatch.setattr(
        module.workflow,
        "transition",
        lambda *args, **kwargs: transitions.append(args[2]) or {"workflow": {}},
    )
    monkeypatch.setattr(
        module.projects,
        "promote_candidate",
        lambda *args, **kwargs: next(promotion_results),
    )
    recorded: list[dict] = []
    monkeypatch.setattr(
        module,
        "_record_project_change",
        lambda **kwargs: recorded.append(kwargs) or {"change_id": "publication-change"},
    )

    rejected = module.publish_project(dry_run=False, confirmed=True)
    stale = module.publish_project(dry_run=False, confirmed=True)

    assert rejected["ok"] is False
    assert rejected["status"] == "rejected"
    assert "change_id" not in rejected
    assert stale["status"] == "stale"
    assert stale["requires_reapply"] is True
    assert "change_id" not in stale
    assert transitions == [
        "publication_started",
        "publication_failed",
        "publication_started",
        "publication_failed",
        "candidate_stale",
    ]
    assert recorded == []


def test_project_catalog_and_component_files_are_browser_ready(monkeypatch) -> None:
    module = _module()
    monkeypatch.setattr(
        module.project_catalog,
        "list_projects",
        lambda **kwargs: [
            {
                "kind": "project",
                "id": "builder",
                "title": "Builder",
                "description": "Workbench",
                "version": "0.2.0",
                "components": {
                    "owned": [{"ref": "scenario:builder", "role": "primary"}],
                    "dependencies": [],
                },
            },
        ],
    )
    monkeypatch.setattr(
        module.projects,
        "list_files",
        lambda *args, **kwargs: [
            {"path": "scenario.yaml", "editable": True, "size_bytes": 100},
            {"path": "ui_revisions/001.json", "editable": False, "size_bytes": 200},
            {
                "path": "tests/__pycache__/test_builder.pyc",
                "editable": False,
                "size_bytes": 300,
            },
        ],
    )
    monkeypatch.setattr(
        module.projects,
        "read_file",
        lambda *args, **kwargs: {
            "content": "name: builder\ntitle: Builder\ndescription: Workbench\nversion: 0.2.0\n"
        },
    )

    project = module.list_projects()[0]
    files = module.list_project_files("scenario", "builder")

    assert project["id"] == "project:builder"
    assert project["object_id"] == "builder"
    assert project["subtitle"] == "Workbench"
    assert project["type_i18n"] == {"key": "builder.project_type.project"}
    assert project["context_topic_id"] == "prompt-project:project:builder"
    assert project["conversation_topic_id"] == "prompt-project:scenario:builder"
    assert project["stage_i18n"] == {"key": "builder.project_stage.prototype"}
    assert project["sync_i18n"] == {"key": "builder.project_sync.available_dev"}
    assert len(module.list_projects()) == 1
    assert files[0]["title"] == "scenario.yaml"
    assert files[0]["protected"] is False
    assert files[1]["protected"] is True
    assert len(files) == 2


def test_project_collection_default_labels_are_readable(monkeypatch) -> None:
    module = _module()
    monkeypatch.setattr(
        module.project_catalog,
        "list_projects",
        lambda **kwargs: [
            {
                "kind": "project",
                "id": "root_mgmnt",
                "title": "Root Management",
                "components": {"owned": [], "dependencies": []},
            }
        ],
    )
    monkeypatch.setattr(module, "_catalog_state", lambda *_args: {"archived": False})

    project = module.list_projects(
        selected_object_type="project",
        selected_object_id="root_mgmnt",
    )[0]

    assert project["subtitle"] == "project · DEV"
    assert project["stage"] == "Прототип"
    assert project["stable"] == "—"
    assert project["sync"] == "Текущий"


def test_project_collection_rejects_component_catalog_modes(monkeypatch) -> None:
    module = _module()
    monkeypatch.setattr(
        module.project_catalog,
        "list_projects",
        lambda **kwargs: [
            {
                "kind": "project",
                "id": "recipes",
                "title": "Recipes",
                "components": {
                    "owned": [
                        {
                            "ref": "scenario:recipes",
                            "role": "primary",
                        }
                    ]
                },
            }
        ],
    )
    monkeypatch.setattr(module, "_catalog_state", lambda *_args: {"archived": False})

    unfiltered = module.list_projects()

    assert [(item["object_type"], item["object_id"]) for item in unfiltered] == [
        ("project", "recipes")
    ]
    with pytest.raises(ValueError, match="only accepts kind=project"):
        module.list_projects(kind="scenario")


def test_project_collection_hides_archived_projects_by_default(monkeypatch) -> None:
    module = _module()
    def catalog(**kwargs):
        rows = [
            {
                "kind": "project",
                "id": "active",
                "version": "1.0.0",
                "archived": False,
                "components": {"owned": [], "dependencies": []},
            },
            {
                "kind": "project",
                "id": "archived",
                "version": "0.9.0",
                "archived": True,
                "components": {"owned": [], "dependencies": []},
            },
        ]
        return rows if kwargs.get("include_archived") else rows[:1]

    monkeypatch.setattr(module.project_catalog, "list_projects", catalog)

    assert [item["object_id"] for item in module.list_projects()] == ["active"]
    assert [
        item["object_id"] for item in module.list_projects(include_archived=True)
    ] == [
        "active",
        "archived",
    ]


def test_project_catalog_uses_lightweight_state(monkeypatch) -> None:
    module = _module()
    monkeypatch.setattr(
        module.project_catalog,
        "list_projects",
        lambda **kwargs: [
            {
                "kind": "project",
                "id": "builder",
                "title": "Builder",
                "components": {"owned": [], "dependencies": []},
            }
        ],
    )
    monkeypatch.setattr(
        module,
        "_catalog_state",
        lambda _kind, _project_id: {"archived": False, "updated_at": "DEV"},
    )
    monkeypatch.setattr(
        module,
        "_context",
        lambda *_args: (_ for _ in ()).throw(
            AssertionError("catalog should not read prompt context")
        ),
    )

    assert module.list_projects()[0]["object_id"] == "builder"


def test_catalog_updated_uses_core_batch_projection_without_per_component_sdk(monkeypatch) -> None:
    module = _module()
    calls = []
    def state(kind, identifier):
        calls.append((kind, identifier))
        return {"updated_at": "2026-09-11T12:30:00+03:00" if identifier == "primary" else "invalid"}
    monkeypatch.setattr(module, "_catalog_state", state)
    item = {"updated": "2026-09-11T12:30:00+03:00", "created_at": "2026-09-10T00:00:00Z", "component_refs": ["scenario:primary", "skill:helper"], "dependency_refs": ["skill:external"]}
    assert module._catalog_updated(item, {"updated_at": "2026-09-10T23:00:00Z"}) == "2026-09-11T09:30:00Z"
    assert calls == []
    assert module._catalog_updated({}, {"updated_at": "DEV"}) is None


def test_runtime_header_reuses_its_snapshot_for_lifecycle(monkeypatch):
    module = _module()
    revisions = {"status": "aligned", "summary": "same exact snapshot"}
    calls = []
    monkeypatch.setattr(module, "_webspace_id", lambda *_args: "test")
    monkeypatch.setattr(module.applications, "get_runtime_revisions", lambda *_args, **kwargs: calls.append(kwargs) or revisions)

    def lifecycle(_application_id, *, webspace_id, runtime_revisions):
        assert webspace_id == "test"
        assert runtime_revisions is revisions
        return {"runtime": {"admission": "admitted"}}

    monkeypatch.setattr(module.applications, "get_lifecycle", lifecycle)
    assert module.get_runtime_revisions()["lifecycle"]["runtime"]["admission"] == "admitted"
    assert len(calls) == 1


def test_catalog_orders_by_update_before_limit(monkeypatch) -> None:
    module = _module()
    monkeypatch.setattr(module, "_catalog_state", lambda *_args: {})
    monkeypatch.setattr(module.project_catalog, "list_projects", lambda **_kwargs: [
        {"id": "old", "created_at": "2026-09-10T00:00:00Z", "components": {"owned": []}},
        {"id": "new", "created_at": "2026-09-11T00:00:00Z", "components": {"owned": []}},
    ])
    assert module.list_projects(limit=1)[0]["object_id"] == "new"


def test_project_catalog_propagates_sdk_failure(monkeypatch) -> None:
    module = _module()

    def unavailable(**kwargs):
        raise RuntimeError("catalog unavailable")

    monkeypatch.setattr(module.project_catalog, "list_projects", unavailable)
    with pytest.raises(RuntimeError, match="catalog unavailable"):
        module.list_projects(query="test")


def test_project_catalog_search_precedes_limit_and_marks_test_samples(monkeypatch) -> None:
    module = _module()
    calls = []

    def catalog(**kwargs):
        calls.append(kwargs)
        return [{"id": "z_test", "title": "Sample [TEST]-20260911-e2eabc",
                 "components": {"owned": [], "dependencies": []}}]

    monkeypatch.setattr(module.project_catalog, "list_projects", catalog)
    monkeypatch.setattr(module, "_catalog_state", lambda *_args: {"archived": False})
    rows = module.list_projects(query="E2EABC", limit=1)
    assert calls == [
        {
            "kind": "project",
            "query": "e2eabc",
            "limit": 5000,
            "selected_object_type": None,
            "selected_object_id": None,
            "webspace_id": "desktop",
            "include_archived": False,
        }
    ]
    assert rows[0]["test_sample"] == "test"
    assert rows[0]["object_id"] == "z_test"


def test_project_catalog_resolves_dev_space_once(monkeypatch) -> None:
    module = _module()
    calls: list[str] = []
    monkeypatch.setattr(
        module.project_catalog,
        "list_projects",
        lambda **_kwargs: [
            {
                "kind": "project",
                "id": "builder",
                "title": "Builder",
                "components": {"owned": [], "dependencies": []},
            },
            {
                "kind": "project",
                "id": "web_desktop",
                "title": "Web desktop",
                "components": {"owned": [], "dependencies": []},
            },
        ],
    )
    monkeypatch.setattr(module, "_catalog_state", lambda *_args: {"archived": False})
    monkeypatch.setattr(module, "_preview_source_webspace_id", lambda *_args: "desktop")
    monkeypatch.setattr(
        module,
        "_preview_dev_webspace_id",
        lambda source: calls.append(source) or f"{source}-dev",
    )

    items = module.list_projects(limit=10)

    assert [item["object_id"] for item in items] == ["builder", "web_desktop"]
    assert calls == ["desktop"]


@pytest.mark.parametrize("existing", [None, "different", "wanted"])
def test_open_preview_targets_selected_application_and_preserves_pinned_revision(monkeypatch, existing) -> None:
    module = _module()
    calls = []
    monkeypatch.setattr(module, "_preview_source_webspace_id", lambda *args: "host")
    monkeypatch.setattr(module, "_execution_identity", lambda *args: ("scenario", "wanted"))
    target = {"object_type": "scenario", "object_id": existing, "stage": "automation", "revision": "fixed"} if existing else {}
    monkeypatch.setattr(module.preview, "get_binding", lambda source: {"preview_target": target})
    monkeypatch.setattr(module, "select_preview", lambda *args, **kwargs: calls.append((args, kwargs)) or {"ok": True})
    monkeypatch.setattr(module.preview, "navigation_link", lambda source: {"url": "/?expected_scenario_id=wanted"})
    restored = []
    monkeypatch.setattr(module.preview, "ensure_selected_target", lambda source: restored.append(source) or {"ok": True})
    result = module.open_preview("project", "app")
    assert result["preview_url"] == "/?expected_scenario_id=wanted"
    assert len(calls) == (0 if existing == "wanted" else 1)
    assert restored == (["host"] if existing == "wanted" else [])
    if calls:
        assert calls[0] == (("project", "app"), {"webspace_id": None, "_meta": None})


def test_open_preview_does_not_return_a_fallback_link_after_selection_failure(monkeypatch) -> None:
    module = _module()
    monkeypatch.setattr(module, "_preview_source_webspace_id", lambda *args: "host")
    monkeypatch.setattr(module, "_execution_identity", lambda *args: ("scenario", "wanted"))
    monkeypatch.setattr(module.preview, "get_binding", lambda source: {})
    monkeypatch.setattr(module, "select_preview", lambda *args, **kwargs: {"ok": False, "error": "not_ready"})
    monkeypatch.setattr(module.preview, "navigation_link", lambda source: pytest.fail("No fallback navigation on failure"))
    assert module.open_preview("project", "app") == {"ok": False, "error": "not_ready"}


def test_preview_selection_waits_until_materialized(monkeypatch) -> None:
    module = _module()
    captured: dict = {}

    def _select(*args, **kwargs):
        captured.update({"args": args, **kwargs})
        return {"ok": True, "selected": True}

    monkeypatch.setattr(module.preview, "select_target", _select)
    monkeypatch.setattr(
        module.preview,
        "canonical_source_webspace_id",
        lambda source: source.removesuffix("-dev"),
    )
    monkeypatch.setattr(module.workflow, "get_state", lambda *args: {"generation": 4})
    context_updates: list[dict] = []
    monkeypatch.setattr(
        module.workflow,
        "update_interaction_context",
        lambda *args, **kwargs: context_updates.append({"args": args, "kwargs": kwargs})
        or {"workflow": {"interaction": args[2]}},
    )

    result = module.select_preview(
        "scenario", "builder", webspace_id="builder-smoke-dev"
    )

    assert result["selected"] is True
    assert captured["args"] == ("scenario", "builder")
    assert captured["source_webspace_id"] == "builder-smoke"
    assert captured["stage"] == "prototype"
    assert captured["follow_active"] is True
    assert result["interaction_updated"] is True
    assert context_updates[0]["args"][2] == {
        "preview_target": "prototype:builder:current"
    }
    assert context_updates[0]["kwargs"]["expected_generation"] == 4


@pytest.mark.parametrize("tool_name", ["select_preview", "select_preview_target"])
def test_scenario_preview_selection_preserves_atomic_sdk_event_contract(
    monkeypatch, tool_name: str
) -> None:
    module = _module()
    events: list[tuple[str, dict]] = []
    expected = {
        "ok": True,
        "target": {"stage": "automation", "revision": "task.accepted"},
        "binding": {
            "selection": {
                "object_type": "scenario",
                "object_id": "recipes",
                "title": "Рецепты",
                "description": "Русское описание — без потерь",
            }
        },
    }

    def _select_target(*args, **kwargs):
        selection = expected["binding"]["selection"]
        events.append(
            (
                "builder.context.selected",
                {
                    "source_webspace_id": kwargs["source_webspace_id"],
                    "project_kind": selection["object_type"],
                    "project_id": selection["object_id"],
                    "object_type": selection["object_type"],
                    "object_id": selection["object_id"],
                    "title": selection["title"],
                    "description": selection["description"],
                },
            )
        )
        return expected

    monkeypatch.setattr(module.preview, "select_target", _select_target)
    monkeypatch.setattr(
        module.preview,
        "canonical_source_webspace_id",
        lambda source: source.removesuffix("-dev"),
    )

    if tool_name == "select_preview":
        result = module.select_preview(
            "scenario", "recipes", webspace_id="builder-host-dev"
        )
    else:
        result = module.select_preview_target(
            "automation",
            "task.accepted",
            object_type="scenario",
            object_id="recipes",
            webspace_id="builder-host-dev",
        )

    assert result is expected
    assert [topic for topic, _payload in events] == ["builder.context.selected"]
    assert events[0][1] == {
        "source_webspace_id": "builder-host",
        "project_kind": "scenario",
        "project_id": "recipes",
        "object_type": "scenario",
        "object_id": "recipes",
        "title": "Рецепты",
        "description": "Русское описание — без потерь",
    }
    assert all(topic != "builder.preview.desired" for topic, _payload in events)


def test_create_project_selects_preview_and_returns_durable_conversation(
    monkeypatch,
) -> None:
    module = _module()
    selections: list[dict] = []
    monkeypatch.setattr(module, "_execution_identity", lambda *args: ("scenario", "recipes"))
    monkeypatch.setattr(
        module.compositions,
        "create_with_primary_component",
        lambda *args, **kwargs: {
            "ok": True,
            "project": {
                "id": "recipes",
                "catalog": {
                    "title": "Recipes",
                    "description": "Recipe workspace",
                },
            },
            "primary_component": {"kind": "scenario", "id": "recipes"},
        },
    )
    monkeypatch.setattr(
        module,
        "_select_scenario_preview_target",
        lambda *args, **kwargs: selections.append({"args": args, **kwargs})
        or {"ok": True},
    )
    monkeypatch.setattr(
        module.preview, "canonical_source_webspace_id", lambda source: "dev1"
    )
    monkeypatch.setattr(
        module.preview, "dev_webspace_id", lambda source: f"{source}-dev"
    )
    monkeypatch.setattr(
        module.conversation,
        "ensure_builder_topic",
        lambda **kwargs: {
            "conversation_id": "conv.skill.builder_skill.default",
            "topic_id": "prompt-project:scenario:recipes",
            "thread_id": "prompt-project:scenario:recipes",
        },
    )

    result = module.create_project(
        "scenario",
        "recipes",
        template="default",
        webspace_id="dev1-dev",
    )

    assert result["preview_selected"] is True
    assert result["object_type"] == "project"
    assert result["project_ref"] == "project:recipes"
    assert result["primary_ref"] == "scenario:recipes"
    assert result["conversation_id"] == "conv.skill.builder_skill.default"
    assert selections == [
        {
            "args": ("project", "recipes"),
            "source_webspace_id": "dev1",
            "stage": "prototype",
            "follow_active": True,
        }
    ]


def test_create_project_from_builder_preview_keeps_current_webspace_as_host(
    monkeypatch,
) -> None:
    module = _module()
    selections: list[dict] = []
    source_calls: list[tuple[str, str | None]] = []
    monkeypatch.setattr(module, "_execution_identity", lambda *args: ("scenario", "test05_recipes"))
    monkeypatch.setattr(
        module.compositions,
        "create_with_primary_component",
        lambda *args, **kwargs: {
            "ok": True,
            "project": {"id": "test05_recipes", "catalog": {"title": "Recipes"}},
            "primary_component": {"kind": "scenario", "id": "test05_recipes"},
        },
    )
    monkeypatch.setattr(
        module.preview,
        "action_source_webspace_id",
        lambda source, current_scenario_id=None: source_calls.append(
            (source, current_scenario_id)
        )
        or source,
    )
    monkeypatch.setattr(
        module,
        "_select_scenario_preview_target",
        lambda *args, **kwargs: selections.append({"args": args, **kwargs})
        or {"ok": True},
    )
    monkeypatch.setattr(
        module.preview, "dev_webspace_id", lambda source: f"{source}-dev"
    )
    monkeypatch.setattr(
        module.conversation,
        "ensure_builder_topic",
        lambda **kwargs: {
            "conversation_id": "conv.skill.builder_skill.default",
            "topic_id": "prompt-project:scenario:test05_recipes",
            "thread_id": "prompt-project:scenario:test05_recipes",
        },
    )

    result = module.create_project(
        "scenario",
        "test05_recipes",
        template="scenario_default",
        _meta={"webspace_id": "dev1-dev", "scenario_id": "builder"},
    )

    assert result["preview_selected"] is True
    assert source_calls == [
        ("dev1-dev", "builder"),
        ("dev1-dev", "builder"),
    ]
    assert selections == [
        {
            "args": ("project", "test05_recipes"),
            "source_webspace_id": "dev1-dev",
            "stage": "prototype",
            "follow_active": True,
        }
    ]


def test_preview_state_exposes_open_and_qr_targets(monkeypatch) -> None:
    module = _module()
    monkeypatch.setattr(
        module.preview, "canonical_source_webspace_id", lambda source: "dev1"
    )
    monkeypatch.setattr(
        module.preview,
        "get_binding",
        lambda source: {
            "ok": True,
            "runtime_scenario_id": "builder",
            "dev_webspace_id": "dev1-dev",
        },
    )
    monkeypatch.setattr(
        module.preview, "open_workspace", lambda source: {"url": "/?webspace=dev1-dev"}
    )

    result = module.get_preview(webspace_id="dev1-dev")

    assert result["source_webspace_id"] == "dev1"
    assert result["preview_url"] == "/?webspace=dev1-dev"
    assert result["qr_text"] == "/?webspace=dev1-dev"
    assert result["status"] == "ready"


def test_project_lifecycle_tools_stay_behind_sdk(monkeypatch) -> None:
    module = _module()
    calls: list[tuple[str, tuple, dict]] = []
    transitions: list[dict] = []
    run_calls: list[dict] = []
    packet_digest = "sha256:" + "9" * 64
    monkeypatch.setattr(
        module.compositions,
        "create_with_primary_component",
        lambda *args, **kwargs: calls.append(("create", args, kwargs))
        or {
            "ok": True,
            "project": {"id": "demo_skill", "catalog": {"title": "Demo skill"}},
            "primary_component": {"kind": "skill", "id": "demo_skill"},
        },
    )
    monkeypatch.setattr(
        module.projects,
        "push",
        lambda *args, **kwargs: calls.append(("push", args, kwargs))
        or {
            "ok": True,
            "commit": "a" * 40,
            "source_revision": "a" * 40,
            "package_digest": "sha256:" + "2" * 64,
        },
    )
    monkeypatch.setattr(
        module.projects,
        "prepare_candidate",
        lambda *args, **kwargs: calls.append(("prepare_candidate", args, kwargs))
        or {
            "ok": True,
            "candidate": {
                "candidate_id": "candidate-1",
                "release_digest": "sha256:" + "3" * 64,
                "package_digest": "sha256:" + "2" * 64,
            },
            "release": {
                "project_id": "builder",
                "version": "0.2.1",
                "release_digest": "sha256:" + "3" * 64,
            },
            "trial_workspace": "trials/candidate-1/workspace",
        },
    )
    monkeypatch.setattr(
        module.preview, "dev_webspace_id", lambda source: f"{source}-dev"
    )
    monkeypatch.setattr(
        module.conversation,
        "ensure_builder_topic",
        lambda **kwargs: {"conversation_id": "conv", "topic_id": "topic"},
    )
    captured_change: dict = {}

    def _upsert_change(**kwargs):
        captured_change.update(kwargs)
        return {"change_id": kwargs["change_id"], "status": kwargs["status"]}

    monkeypatch.setattr(
        module.conversation, "upsert_development_change", _upsert_change
    )
    monkeypatch.setattr(
        module.conversation,
        "get_development_change",
        lambda change_id: {"change_id": change_id},
    )
    monkeypatch.setattr(
        module.conversation,
        "upsert_development_run",
        lambda **kwargs: run_calls.append(kwargs)
        or {"run_id": kwargs["run_id"], "change_id": kwargs["change_id"]},
    )
    monkeypatch.setattr(
        module.workflow,
        "transition",
        lambda *args, **kwargs: transitions.append(kwargs.get("metadata") or {})
        or {"ok": True, "workflow": {"delivery": {"status": args[2]}}},
    )
    monkeypatch.setattr(
        module.workflow,
        "get_state",
        lambda *args: {
            "governed": {"state": "verification"},
            "workflow_description": {
                "allowed_commands": [{"command": "accept_verification"}],
            },
            "capabilities": {"can_prepare_candidate": True},
            "change": {
                "change_id": "CH-builder",
                "context_packet_digest": packet_digest,
            },
            "change_set": {
                "change_set_id": "CH-builder",
                "member_change_ids": ["CH-builder", captured_change.get("change_id")],
            },
            "context_packet": {"digest": packet_digest},
            "automation": {"head_task_id": "task-1"},
            "delivery": {
                "status": "checkpoint",
                "checkpoint_change_id": captured_change.get("change_id"),
                "package_digest": "sha256:" + "2" * 64,
                "source_revision": "a" * 40,
            },
        },
    )
    monkeypatch.setattr(
        module,
        "get_automation",
        lambda *args, **kwargs: {
            "automation": {
                "status": "completed",
                "task_id": "task-1",
                "project": {"companion_skill_id": "builder_skill"},
            }
        },
    )

    module.create_project("skill", "demo_skill", template="default")
    pushed = module.push_project(
        "scenario",
        "builder",
        message="checkpoint",
        checkpoint_id="checkpoint-change",
        confirmed=True,
        webspace_id="desktop",
    )
    result = module.publish_project("scenario", "builder", dry_run=True, confirmed=True)

    assert calls[0][0:2] == ("create", ("demo_skill",))
    assert calls[0][2]["kind"] == "skill"
    assert calls[0][2]["component_id"] == "demo_skill"
    assert calls[0][2]["template"] == "skill_default"
    assert calls[1][0:2] == ("push", ("skill", "builder_skill"))
    assert calls[2][0:2] == ("push", ("scenario", "builder"))
    assert calls[1][2]["message"] == calls[2][2]["message"] == "checkpoint"
    assert calls[1][2]["metadata"] == calls[2][2]["metadata"]
    assert calls[1][2]["metadata"]["change_id"] == captured_change["change_id"]
    assert calls[1][2]["metadata"]["canonical_change_id"] == "CH-builder"
    assert calls[1][2]["metadata"]["context_packet_digest"] == packet_digest
    assert pushed["change_id"] == "checkpoint-change"
    assert calls[3][0] == "prepare_candidate"
    assert calls[3][2]["change_ids"] == ["CH-builder", captured_change["change_id"]]
    assert calls[3][2]["validation_evidence"]["canonical_change_id"] == "CH-builder"
    assert calls[3][2]["validation_evidence"]["context_packet_digest"] == packet_digest
    assert pushed["evidence"]["status"] == "pushed"
    assert pushed["evidence"]["run_synced"] is True
    assert run_calls[0]["change_id"] == "CH-builder"
    assert transitions[0]["run_id"] == "checkpoint-change"
    assert transitions[0]["context_packet_digest"] == packet_digest
    assert transitions[1]["run_id"] == "candidate:builder:activate"
    assert transitions[2]["run_id"] == "candidate:candidate-1:prepare"
    assert len(pushed["checkpoint_artifacts"]) == 2
    assert captured_change["artifact_refs"] == [{"kind": "scenario", "id": "builder"}]
    assert result["trial_ready"] is True


def test_project_candidate_idempotency_tracks_composed_package_digest() -> None:
    module = _module()
    source_revision = "a" * 40
    first = {
        "source_revision": source_revision,
        "package_digest": "sha256:" + "1" * 64,
    }
    second = {
        "source_revision": source_revision,
        "package_digest": "sha256:" + "2" * 64,
    }

    first_key = module._project_candidate_idempotency_key("builder", first)

    assert module._project_candidate_idempotency_key("builder", first) == first_key
    assert module._project_candidate_idempotency_key("builder", second) != first_key
    assert first_key.endswith(f":sha256:{'1' * 64}:initial")


def test_prompt_ide_compatibility_projections_are_browser_ready(monkeypatch) -> None:
    module = _module()
    monkeypatch.setattr(module.prototype, "history", lambda *args, **kwargs: _history_page(['030', '029'], '030'))
    monkeypatch.setattr(
        module.workflow, "get_lifecycle_state", lambda *_args: _idle_builder_workflow()
    )

    def _describe(kind, object_id):
        return {
            "kind": kind,
            "id": object_id,
            "title": object_id.replace("_", " ").title(),
            "description": "DEV project",
            "version": "0.2.2",
            "depends": ["builder_skill"] if kind == "scenario" else [],
        }

    monkeypatch.setattr(module.projects, "describe", _describe)
    monkeypatch.setattr(
        module.projects,
        "list_files",
        lambda *args, **kwargs: [
            {"path": "builder_memory.md", "editable": True, "size_bytes": 20},
            {"path": "ui_revisions/029.json", "editable": False, "size_bytes": 200},
            {"path": "ui_revisions/030.json", "editable": False, "size_bytes": 300},
            {"path": "ui_revisions/current.txt", "editable": False, "size_bytes": 3},
        ],
    )
    monkeypatch.setattr(
        module.projects,
        "read_file",
        lambda *args, **kwargs: {"ok": True, "content": "030"},
    )
    monkeypatch.setattr(
        module.prompt_context,
        "get",
        lambda *args, **kwargs: {"workflow_state": "prototype", "archived": False},
    )
    monkeypatch.setattr(
        module.automation,
        "get_state",
        lambda **kwargs: {"ok": True, "automation": {"status": "idle"}},
    )

    objects = module.list_project_objects("scenario", "builder")
    tree = module.list_project_file_tree("scenario", "builder")
    lifecycle = module.get_lifecycle("scenario", "builder", webspace_id="desktop")

    assert [item["id"] for item in objects] == [
        "scenario:builder",
        "skill:builder_skill",
    ]
    assert [item["id"] for item in tree] == ["builder_memory.md", "ui_revisions"]
    assert lifecycle[0]["children"][0]["revision"] == "030"
    assert lifecycle[0]["children"][0]["canMakeCurrent"] is False
    assert lifecycle[0]["title_i18n"] == {"key": "builder.lifecycle.stage.prototype"}
    assert lifecycle[0]["children"][0]["status_i18n"] == {
        "key": "builder.lifecycle.status.current"
    }
    assert len(lifecycle) == 1
    assert lifecycle[0]["dependentStages"] == ["prototype", "automation", "publication"]
    assert lifecycle[0]["automationStatus"] == "not_started"
    assert lifecycle[0]["publicationStatus"] == "not_started"
    assert lifecycle[0]["children"][0]["children"] == []


def test_transition_returns_current_frame_for_stale_action(monkeypatch) -> None:
    module = _module()
    monkeypatch.setattr(
        module.workflow,
        "transition",
        lambda *args, **kwargs: (_ for _ in ()).throw(
            ValueError("stale Builder action generation: expected 2, current 3")
        ),
    )
    monkeypatch.setattr(module.workflow, "get_state", lambda *args: {"generation": 3})
    monkeypatch.setattr(
        module.workflow,
        "get_interaction_frame",
        lambda *args: {"schema": "adaos.builder.interaction_frame.v1", "generation": 3},
    )

    result = module.transition_workflow(
        "stabilize_prototype",
        "scenario",
        "builder",
        expected_generation=2,
    )

    assert result["ok"] is False
    assert result["stale"] is True
    assert result["workflow"]["generation"] == 3
    assert result["interaction_frame"]["generation"] == 3


def test_process_inspection_reconciles_stale_view_generation(monkeypatch) -> None:
    module = _module()
    calls: list[dict] = []
    monkeypatch.setattr(
        module,
        "_execution_identity",
        lambda kind, object_id: ("scenario", object_id),
    )
    monkeypatch.setattr(module.workflow, "get_state", lambda *args: {"generation": 11})
    monkeypatch.setattr(
        module.workflow,
        "update_interaction_context",
        lambda *args, **kwargs: calls.append({"args": args, "kwargs": kwargs})
        or {"workflow": {"generation": 12, "interaction": args[2]}},
    )

    result = module.inspect_process_ref(
        "change:builder_change_e1ce73c2",
        expected_generation=0,
        object_type="project",
        object_id="kanban_4ce062f5",
    )

    assert calls == [
        {
            "args": (
                "scenario",
                "kanban_4ce062f5",
                {"inspected_ref": "change:builder_change_e1ce73c2"},
            ),
            "kwargs": {"expected_generation": 11},
        }
    ]
    assert result["requested_generation"] == 0
    assert result["applied_generation"] == 11
    assert result["stale_reconciled"] is True


def test_process_nests_implementation_under_its_source_prototype(monkeypatch) -> None:
    module = _module()
    monkeypatch.setattr(
        module.workflow,
        "get_state",
        lambda *args: {
            "generation": 7,
            "interaction": {
                "inspected_ref": None,
                "preview_target": "prototype:recipes:002",
            },
            "change": {
                "change_id": "CH-recipes",
                "request": "Add recipe search",
                "status": "trial",
                "issues": [],
                "runs": [
                    {"run_id": "RUN-implementation", "activity": "automation_completed"}
                ],
            },
            "prototype": {"head_revision": "003", "status": "frozen"},
            "automation": {
                "status": "completed",
                "source_prototype_revision": "002",
                "head_task_id": "task-1",
            },
            "delivery": {"status": "trial", "candidate_id": "candidate-1"},
            "publication": {"status": "not_started"},
        },
    )
    monkeypatch.setattr(
        module.projects,
        "list_files",
        lambda *args, **kwargs: [
            {"path": "ui_revisions/002.json"},
            {"path": "ui_revisions/003.json"},
        ],
    )

    result = module.get_process("scenario", "recipes")
    revisions = result["tree"][0]["children"][1]["children"]
    source = next(item for item in revisions if item["ref"] == "prototype:recipes:002")
    implementation = source["children"][0]

    assert implementation["kind"] == "implementation"
    assert implementation["source_prototype_revision"] == "002"
    assert implementation["children"][0]["kind"] == "trial"
    assert result["interaction"]["preview_target"] == "prototype:recipes:002"


def test_project_process_exposes_active_trial_placement(monkeypatch) -> None:
    module = _module()
    monkeypatch.setattr(
        module.compositions, "get", lambda *_args: _root_mgmnt_project()
    )
    monkeypatch.setattr(
        module.workflow,
        "get_state",
        lambda *_args: {
            "generation": 18,
            "change": {
                "change_id": "CH-root",
                "request": "Update root UI",
                "issues": [],
            },
            "prototype": {"head_revision": "003", "status": "frozen"},
            "automation": {
                "status": "completed",
                "source_prototype_revision": "003",
                "head_task_id": "task-root",
            },
            "delivery": {"status": "trial", "candidate_id": "candidate-root"},
            "publication": {"status": "not_started"},
            "project": {
                "placements": [
                    {
                        "placement_id": "trial:scenario:root_mgmnt_ops:desktop-dev",
                        "kind": "trial",
                        "status": "active",
                        "result_ref": {"id": "candidate-root", "version": "0.1.1"},
                        "target": {"webspace_id": "desktop-dev"},
                    }
                ]
            },
        },
    )
    monkeypatch.setattr(module.projects, "list_files", lambda *_args, **_kwargs: [])

    result = module.get_process("project", "root_mgmnt")
    prototype = result["tree"][0]["children"][1]["children"][0]
    placement = prototype["children"][0]["children"][0]["children"][0]

    assert placement["kind"] == "placement"
    assert placement["placementKind"] == "trial"
    assert placement["canOpenPlacement"] is True
    assert placement["revision"] == "0.1.1"


def test_project_placement_navigation_uses_workflow_sdk(monkeypatch):
    from adaos.sdk.builder import applications

    module = _module()
    calls = []
    monkeypatch.setattr(module.compositions, "get", lambda *args: _root_mgmnt_project())
    monkeypatch.setattr(module.workflow, "get_project_placement_navigation", lambda *args, **kwargs: {
        "url": "https://inimatic.com/?webspace_id=desktop",
        "placement": {"scenario_id": "root_mgmnt_ops", "target": {"webspace_id": "desktop"},
                      "result_ref": {"id": "candidate-root", "version": "0.1.1"}}})
    monkeypatch.setattr(applications, "open_trial_placement",
        lambda *args, **kwargs: calls.append((args, kwargs)) or {"ok": True})
    monkeypatch.setattr(module.preview, "materialize_revision",
        lambda **kwargs: pytest.fail("Trial must not enter Preview"))
    result = module.get_project_placement_navigation("trial", "project", "root_mgmnt", webspace_id="desktop")
    assert calls == [(("candidate-root",), {"webspace_id": "desktop", "scenario_id": "root_mgmnt_ops"})]
    assert result["preview_url"].endswith("webspace_id=desktop")
    assert result["materialization"]["ok"] is True


def test_project_stable_navigation_recovers_published_placement(monkeypatch) -> None:
    from adaos.sdk.builder import applications
    module = _module()
    calls: list[tuple] = []
    placements: list[tuple] = []
    materializations: list[dict] = []
    release_digest = "sha256:" + "r" * 64
    published = {
        "generation": 21,
        "publication": {
            "status": "published",
            "current_version": "0.4.2",
            "release": "root_mgmnt@0.2.3",
        },
        "delivery": {
            "status": "published",
            "release_digest": release_digest,
            "activation": {"operation_id": "activation-1"},
        },
        "project": {"placements": []},
    }
    monkeypatch.setattr(
        module.compositions, "get", lambda *_args: _root_mgmnt_project()
    )
    monkeypatch.setattr(module, "_preview_source_webspace_id", lambda *_args: "desktop")

    def navigation(*args, **kwargs):
        calls.append((args, kwargs))
        if len(calls) == 1:
            raise ValueError("active stable ProjectPlacement is unavailable")
        return {
            "url": "https://inimatic.com/?preview_stage=publication",
            "placement": placements[0][2],
        }

    monkeypatch.setattr(module.workflow, "get_project_placement_navigation", navigation)
    monkeypatch.setattr(module.workflow, "get_state", lambda *_args: published)
    monkeypatch.setattr(
        module.preview,
        "materialize_revision",
        lambda **kwargs: pytest.fail("Stable must not enter DEV Preview"),
    )
    monkeypatch.setattr(applications, "place_local_stable", lambda application_id, **kwargs:
        materializations.append({"application_id": application_id, **kwargs})
        or {"workflow": published, "runtime_refresh": {"ok": True, "accepted": True}})
    monkeypatch.setattr(
        module.workflow,
        "record_project_placement",
        lambda kind, object_id, placement, *, expected_generation: placements.append(
            (kind, object_id, placement, expected_generation)
        )
        or {
            "ok": True,
            "workflow": {
                **published,
                "generation": expected_generation + 1,
                "project": {"placements": [placement]},
            },
        },
    )

    result = module.get_project_placement_navigation(
        "stable",
        "project",
        "root_mgmnt",
        webspace_id="desktop",
    )

    assert len(calls) == 2
    assert materializations == [
        {
            "application_id": "root_mgmnt",
            "webspace_id": "desktop",
            "candidate_id": "",
            "candidate_digest": release_digest,
            "actor_ref": "builder.workbench.publication",
        }
    ]
    assert placements[0][0:2] == ("scenario", "root_mgmnt_ops")
    assert placements[0][2]["kind"] == "stable"
    assert placements[0][2]["result_ref"] == {
        "kind": "release",
        "id": "root_mgmnt@0.2.3",
        "version": "0.2.3",
        "digest": release_digest,
    }
    assert placements[0][3] == 21
    assert result["materialization"]["accepted"] is True
    assert result["preview_url"].endswith("preview_stage=publication")


def test_icon_generation_is_scoped_explicit_and_never_reads_application_data(monkeypatch):
    module = _module()
    calls = []
    monkeypatch.setattr(module, "_project_descriptor", lambda *args: {"title": "Example"})
    monkeypatch.setattr(module.projects, "read_file", lambda *args, **kwargs: pytest.fail("No files in image context"))
    monkeypatch.setattr(module.documents, "write", lambda *args, **kwargs: pytest.fail("No implicit image apply"))
    monkeypatch.setattr(module.image_generation, "generate", lambda **kwargs: calls.append(kwargs) or {"status": "queued"})
    result = module.generate_icon("Open book", "gpt-image-1", "one", "project", "example")
    assert result["status"] == "queued"
    assert calls[0]["model"] == "gpt-image-1"
    assert calls[0]["request_id"] == "icon:project:example:one"
    assert calls[0]["context"] == {"project_ref": "project:example", "purpose": "application_icon"}
    assert "Example" in calls[0]["prompt"] and "Open book" in calls[0]["prompt"]
    with pytest.raises(ValueError, match="stable request_id"):
        module.generate_icon("Open book", "gpt-image-1")
    with pytest.raises(ValueError, match="1..4000"):
        module.generate_icon(" ", "gpt-image-1", "two", "project", "example")
    monkeypatch.setattr(module.image_generation, "get", lambda request_id: {"request_id": request_id})
    assert module.get_icon_generation("icon:project:example:one", "project", "example")["request_id"] == "icon:project:example:one"
    with pytest.raises(ValueError, match="another application"):
        module.get_icon_generation("icon:project:elsewhere:one", "project", "example")


def test_readme_generation_uses_declared_components_and_never_saves(monkeypatch):
    module = _module()
    calls = []
    monkeypatch.setattr(module, "_project_descriptor", lambda *args: {"title": "Example", "component_refs": ["skill:example"]})
    monkeypatch.setattr(module.documents, "read", lambda *args: {"text": "Existing", "digest": "base"})
    monkeypatch.setattr(module.documents, "write", lambda *args, **kwargs: pytest.fail("Generation must not save"))
    monkeypatch.setattr(module.projects, "read_file", lambda *args, **kwargs: {
        "content": "version: 1.0.0\ntools:\n- name: list_records\n  description: List stored records\n", "truncated": False})
    monkeypatch.setattr(module.content_generation, "generate", lambda **kwargs: calls.append(kwargs) or {"status": "queued"})
    result = module.generate_readme("Write a short README", request_id="one", object_type="project", object_id="example", model="gpt-5")
    assert result["status"] == "queued"
    assert calls[0]["data"]["declared_components"][0]["tools"] == [{"name": "list_records", "description": "List stored records"}]
    assert calls[0]["context"]["base_digest"] == "base"
    assert "Write a short README" not in calls[0]["purpose"]
    with pytest.raises(ValueError, match="requires a stable"):
        module.generate_readme("Write a README", object_type="project", object_id="example")


def test_semantic_ui_tool_forwards_typed_local_reversible_operation(
    monkeypatch,
) -> None:
    module = _module()
    operations: list[dict] = []
    monkeypatch.setattr(
        module.semantic_ui,
        "apply",
        lambda operation: operations.append(operation)
        or {"ok": True, "revision": "055"},
    )

    result = module.apply_semantic_ui_change(
        "RUN-rename",
        "CH-builder",
        "widget:project-header",
        "054",
        "Current project",
        object_type="scenario",
        object_id="builder",
    )

    assert result["revision"] == "055"
    assert operations[0]["project_ref"] == "scenario:builder"
    assert operations[0]["risk"] == "local_reversible"
    assert operations[0]["operation"] == "rename"


def test_review_constraint_tools_forward_structured_review_and_revision(
    monkeypatch,
) -> None:
    module = _module()
    registered: list[dict] = []
    evaluated: list[dict] = []
    monkeypatch.setattr(
        module.review,
        "register_constraint",
        lambda anchor, **kwargs: registered.append({"anchor": anchor, **kwargs})
        or {"ok": True, "constraint": {"constraint_id": "constraint.recipe-label"}},
    )
    monkeypatch.setattr(
        module.review,
        "evaluate_current",
        lambda *args, **kwargs: evaluated.append({"args": args, "kwargs": kwargs})
        or {"ok": True, "evaluations": []},
    )

    created = module.register_review_constraint(
        "review.recipe-label",
        "CH-recipes",
        "field:recipe-form:recipe-name",
        "Use the full label.",
        "label_equals",
        "Recipe name",
        "006",
        object_id="recipes",
        expected_generation=12,
    )
    checked = module.evaluate_review_constraints(
        object_id="recipes",
        revision="007",
        expected_generation=13,
    )

    assert created["ok"] is True
    assert registered[0]["anchor"]["artifact_ref"] == "scenario:recipes@ui_revision:006"
    assert registered[0]["anchor"]["target_ref"] == "field:recipe-form:recipe-name"
    assert registered[0]["kind"] == "label_equals"
    assert registered[0]["expected"] == "Recipe name"
    assert registered[0]["expected_generation"] == 12
    assert checked["ok"] is True
    assert evaluated == [
        {
            "args": ("scenario", "recipes"),
            "kwargs": {"revision": "007", "expected_generation": 13},
        }
    ]


def test_project_context_and_metadata_mutations_stay_behind_sdk(monkeypatch) -> None:
    module = _module()
    calls: list[tuple[str, tuple, dict]] = []
    monkeypatch.setattr(
        module.prompt_context,
        "save_base",
        lambda *args, **kwargs: calls.append(("save_base", args, kwargs))
        or {"ok": True},
    )
    monkeypatch.setattr(
        module.prompt_context,
        "append_addendum",
        lambda *args, **kwargs: calls.append(("append", args, kwargs)) or {"ok": True},
    )
    monkeypatch.setattr(
        module.prompt_context,
        "set_preferences",
        lambda *args, **kwargs: calls.append(("preferences", args, kwargs))
        or {"ok": True},
    )
    monkeypatch.setattr(
        module.projects,
        "update_metadata",
        lambda *args, **kwargs: calls.append(("metadata", args, kwargs))
        or {"ok": True},
    )
    monkeypatch.setattr(
        module,
        "_record_project_change",
        lambda **kwargs: {"change_id": "chg", "status": "recorded"},
    )

    saved = module.save_prompt_context("Base", webspace_id="desktop")
    appended = module.append_prompt_addendum(
        "Delta", iteration_ref="030", webspace_id="desktop"
    )
    module.archive_project(True)
    module.update_project_metadata(title="Builder 2")

    assert calls[0][0] == "save_base"
    assert calls[1][0] == "append"
    assert calls[2] == ("preferences", ("scenario", "builder"), {"archived": True})
    assert calls[3][0] == "metadata"
    assert saved["evidence"]["status"] == "recorded"
    assert appended["change_id"] == "chg"


def test_development_feedback_reads_project_scoped_context_inspector(
    monkeypatch,
) -> None:
    module = _module()
    calls: list[tuple[str, int]] = []
    monkeypatch.setattr(module, "_preview_source_webspace_id", lambda *_args: "desktop")
    monkeypatch.setattr(
        module.preview,
        "context_inspector",
        lambda source, *, limit: calls.append((source, limit))
        or {
            "development_feedback": {
                "items": [
                    {
                        "feedback_id": "devfeedback.1",
                        "summary": "SDK contract is unclear",
                        "details": "The method does not define ordering.",
                        "recommendation": "Document stable ordering.",
                        "category": "ambiguous_contract",
                        "status": "observed",
                        "source": "codex",
                        "blocking": False,
                        "target_refs": ["project:demo_metrics"],
                        "classification": {
                            "application_trace": {
                                "schema": "adaos.development.application_trace.v1",
                                "contract_ref": "sdk:resources.query",
                                "operation_id": "resources.query",
                                "input_summary": "One redacted metric filter.",
                                "expected_behavior": "Return one metric projection.",
                                "observed_behavior": "Returned the full snapshot.",
                                "validation_result": "failed",
                                "user_response": "The result is too broad.",
                                "trace_refs": [],
                            }
                        },
                    },
                    {
                        "feedback_id": "devfeedback.2",
                        "summary": "Missing API",
                        "category": "missing_capability",
                        "status": "accepted",
                        "source": "validator",
                        "blocking": True,
                        "target_refs": ["project:demo_metrics"],
                    },
                    {
                        "feedback_id": "devfeedback.3",
                        "summary": "Builder Trial was rejected",
                        "category": "result_rejected",
                        "status": "observed",
                        "source": "human_review",
                        "blocking": True,
                        "classification": {"rejection_class": "weak_patch"},
                        "target_refs": ["project:demo_metrics"],
                    },
                ]
            }
        },
    )

    rows = module.list_development_feedback(
        "project",
        "demo_metrics",
        status="observed",
        category="ambiguous_contract",
        source="codex",
        contract_ref="sdk:resources.query",
        operation_id="resources.query",
        limit=500,
    )
    detail = module.get_development_feedback(
        "devfeedback.1",
        "project",
        "demo_metrics",
    )
    rejected = module.list_development_feedback(
        "project",
        "demo_metrics",
        rejection_class="weak_patch",
    )

    assert calls == [("desktop", 100), ("desktop", 100), ("desktop", 50)]
    assert [item["feedback_id"] for item in rows] == ["devfeedback.1"]
    assert rows[0]["subtitle"] == "ambiguous_contract · observed"
    assert rows[0]["targets"] == "project:demo_metrics"
    assert rows[0]["blocking_label"] == "non-blocking"
    assert rows[0]["contract_ref"] == "sdk:resources.query"
    assert rows[0]["operation_id"] == "resources.query"
    assert rows[0]["validation_result"] == "failed"
    assert rows[0]["user_response"] == "The result is too broad."
    assert detail["feedback_id"] == "devfeedback.1"
    assert [item["feedback_id"] for item in rejected] == ["devfeedback.3"]
    assert rejected[0]["rejection_class"] == "weak_patch"


def _history_page(revisions, current):
    items = [{"revision": revision, "scenario_id": "builder", "availability": "retained",
              "snapshot_available": True, "source_available": True, "current": revision == current,
              "updated_at": "2026-07-23T10:00:00Z"} for revision in revisions]
    return {"schema": "adaos.builder.prototype_history.v1", "items": items,
            "current_revision": current, "current": next((v for v in items if v["current"]), None),
            "total": len(items), "has_more": False, "next_cursor": None, "missing_revisions": []}


"""Hermetic tests of the actual handler functions with public SDK fakes.

Compile the selected functions without importing the SDK reference's unavailable
Core dependencies. No SDK implementation or service is emulated here.
"""
import ast
from collections.abc import Mapping
from pathlib import Path
from types import SimpleNamespace

import pytest
import yaml


SOURCE = Path(__file__).resolve().parents[1] / "handlers/main.py"


def item(revision, available=True, current=False):
    return dict(revision=revision, scenario_id="presentation", current=current,
                snapshot_available=available, source_available=available,
                availability="retained" if available else "missing",
                updated_at="2026-10-23T05:00:00Z")


@pytest.fixture
def harness():
    calls = []
    page = dict(items=[item(f"{i:03}") for i in range(60, 10, -1)],
                current_revision="001", current=item("001", current=True),
                total=61, has_more=True, next_cursor="page-2")
    lifecycle = dict(active_phase="prototype", capabilities={}, automation={})

    def history(kind, identifier, **kwargs):
        calls.append(("history", kind, identifier, kwargs))
        return page

    def saved_session(**kwargs):
        calls.append(("automation", kwargs))
        return {"ok": True, "automation": {}}

    def compact(kind, identifier):
        calls.append(("workflow", kind, identifier))
        return lifecycle

    def forbidden(*args, **kwargs):
        pytest.fail("No file scan, conversation creation, sender or full workflow read")

    namespace = dict(
        Any=object, Mapping=Mapping, DEFAULT_PROJECT_KIND="scenario", DEFAULT_PROJECT_ID="builder",
        _identity=lambda k, i: (k, i),
        _project_descriptor=lambda *args: {"version": "9.8.7"},
        _execution_identity=lambda k, i: ("scenario", "presentation") if k == "project" else (k, i),
        _execution_scope=lambda *args: {}, _webspace_id=lambda *args: "desktop",
        _datetime_value=lambda value: value, _preview_label=lambda stage, version: version,
        _automation_execution_status=lambda value: value.get("status", "not_started"),
        _automation_children=lambda *args, **kwargs: [],
        _publication_children=lambda *args: [], _version_title=lambda v: f"v {v}",
        prototype=SimpleNamespace(history=history), workflow=SimpleNamespace(get_lifecycle_state=compact, get_state=forbidden,
            project_release_lineage=lambda nodes, **kwargs: nodes),
        applications=SimpleNamespace(get_lifecycle_for_source=lambda *args, **kwargs: {"available": False}),
        automation=SimpleNamespace(get_state=saved_session),
        projects=SimpleNamespace(ProjectNotFoundError=LookupError, list_files=forbidden),
        compositions=SimpleNamespace(ProjectCompositionNotFound=LookupError),
        _context=forbidden, _project_topic=forbidden, list_project_files=forbidden,
        conversation=SimpleNamespace(ensure_builder_topic=forbidden),
    )
    source = ast.parse(SOURCE.read_text(encoding="utf-8"))
    functions = [node for node in source.body if isinstance(node, ast.FunctionDef)
                 and node.name in {"get_lifecycle", "get_automation"}]
    for node in functions:
        node.decorator_list = []
    exec(compile(ast.Module(body=functions, type_ignores=[]), str(SOURCE), "exec"), namespace)
    return SimpleNamespace(ns=namespace, page=page, state=lifecycle, calls=calls,
                           read=namespace["get_lifecycle"])


@pytest.mark.parametrize("kind", ["project", "scenario"])
def test_more_than_five_and_old_explicit_current(harness, kind):
    root = harness.read(kind, "builder")[0]
    revisions = [n for n in root["children"] if n["kind"] == "revision"]
    assert len(revisions) == 51
    assert revisions[-1]["revision"] == "001"
    assert revisions[-1]["lifecycleState"] == "current"
    assert all("9.8.7" not in n["title"] for n in revisions)
    assert all(n["scenario_id"] == "presentation" for n in revisions)
    assert ("history", kind, "builder", {"limit": 50, "cursor": None}) in harness.calls
    assert ("workflow", "scenario", "presentation" if kind == "project" else "builder") in harness.calls


def test_next_end_reset_and_project_identity(harness):
    first = harness.read("scenario", "builder")[0]["children"][-1]
    assert first["canNextPage"] and not first["canResetPage"]
    harness.page.update(items=[item("009")], has_more=False, next_cursor=None)
    end = harness.read("scenario", "builder", cursor=first["cursor"],
                       cursor_project=first["cursorProject"])[0]["children"]
    assert [c for c in harness.calls if c[0] == "history"][-1][3]["cursor"] == "page-2"
    assert end[-1]["canResetPage"] and not end[-1]["canNextPage"]
    assert end[-2]["revision"] == "001"
    for identifier, cursor in [("other", "page-2"), ("builder", "")]:
        harness.read("scenario", identifier, cursor=cursor, cursor_project="scenario:builder")
        history_call = [c for c in harness.calls if c[0] == "history"][-1]
        assert not history_call[3]["cursor"]
    assert harness.page["current_revision"] == "001"


def test_missing_snapshots_are_explicit_and_never_release_fallback(harness):
    harness.page.update(items=[item("008", available=False)], current_revision="008",
                        current=item("008", available=False, current=True), has_more=False)
    nodes = harness.read("scenario", "builder")[0]["children"]
    assert len(nodes) == 1  # Do not infer 001..007.
    node = nodes[0]
    assert node["revision"] == "008" and node["availability"] == "missing"
    assert not any(node[key] for key in ("canPreview", "canMakeCurrent", "canStabilize", "canOpenAutomation"))
    assert node["lineageWarning"] == "prototype_snapshot_missing"
    assert "snapshot unavailable" in node["title_i18n"]["values"]["en"]
    harness.page.update(items=[], current=None, current_revision=None)
    assert harness.read("scenario", "builder")[0]["children"] == []


def test_unavailable_lineage_has_own_gap_not_current_parent(harness):
    harness.page["missing_revisions"] = ["007"]
    harness.state["automation"] = {"status": "completed", "source_prototype_revision": "007"}
    harness.ns["_automation_children"] = lambda *args, **kwargs: [{"version": "1.2.3", "task_id": "task"}]
    nodes = harness.read("scenario", "builder")[0]["children"]
    current = next(n for n in nodes if n.get("revision") == "001")
    gap = next(n for n in nodes if n.get("revision") == "007")
    assert not current["children"]
    assert gap["lineageWarning"] == "source_prototype_revision_not_retained"
    assert gap["snapshot_available"] is False and gap["canPreview"] is False
    assert gap["children"][0]["version"] == "1.2.3"


def test_source_outside_page_is_not_declared_missing(harness):
    harness.state["automation"] = {"status": "completed", "source_prototype_revision": "007"}
    harness.ns["_automation_children"] = lambda *args, **kwargs: [{"version": "1.2.3"}]
    nodes = harness.read("scenario", "builder")[0]["children"]
    gap = next(n for n in nodes if n.get("revision") == "007")
    assert gap["kind"] == "lineage_gap"
    assert "availability" not in gap
    assert gap["lineageWarning"] == "source_prototype_revision_not_in_page"


def test_automation_read_uses_explicit_execution_identity_without_topic(harness):
    harness.ns["get_automation"]("project", "builder", conversation_id="saved")
    assert harness.calls == [("automation", dict(object_type="scenario", object_id="presentation",
                                                webspace_id="desktop", conversation_id="saved"))]


def test_changed_reads_keep_manifest_graph_and_bounded_output(harness):
    manifest = yaml.safe_load((SOURCE.parents[1] / "skill.yaml").read_text(encoding="utf-8"))
    tools = {entry["name"]: entry for entry in manifest["tools"]}
    module = ast.parse(SOURCE.read_text(encoding="utf-8"))
    exports = next(ast.literal_eval(node.value) for node in module.body
                   if isinstance(node, ast.Assign)
                   and any(isinstance(t, ast.Name) and t.id == "__all__" for t in node.targets))
    for name in ("get_lifecycle", "get_automation"):
        assert name in exports
        assert tools[name]["entry"] == "handlers.main:" + name
        assert tools[name]["side_effects"] == "read_only"
        assert tools[name]["input_schema"]["type"] == "object"
        assert tools[name]["output_schema"]["type"] in {"array", "object"}
    assert set(tools["get_lifecycle"]["input_schema"]["properties"]) >= {"cursor", "cursor_project"}
    route = next(r for r in manifest["data_routes"] if r["tool"] == "get_lifecycle")
    assert route["read_policy"]["preserve_last_value"] is True
    assert "state_dependency_changed" in route["read_policy"]["triggers"]
    assert len(harness.read("project", "builder")[0]["children"]) <= tools["get_lifecycle"]["output_schema"]["items"]["properties"]["children"]["maxItems"]


@pytest.mark.parametrize("phase", ["prototype", "automation", "publication"])
def test_archive_preview_and_legacy_source_make_current_guards(harness, phase):
    archive = dict(item("008"), source_available=False)
    legacy = dict(item("007"), availability="legacy", source_available=True)
    harness.page.update(items=[archive, legacy], has_more=False, next_cursor=None)
    harness.state["active_phase"] = phase
    nodes = {node["revision"]: node for node in harness.read("scenario", "builder")[0]["children"] if node["kind"] == "revision"}
    assert nodes["008"]["canPreview"] is True
    assert nodes["008"]["canMakeCurrent"] is False
    assert nodes["007"]["canPreview"] is True
    assert nodes["007"]["canMakeCurrent"] is (phase == "prototype")
    assert nodes["001"]["canMakeCurrent"] is False


def test_trial_placement_forwards_immutable_beta_data_decision(local_trial_sdk, monkeypatch):
    module = _module()
    state = {"generation": 7, "project": {"placements": [{
        "kind": "trial", "status": "active", "result_ref": {"id": "candidate-example"},
        "target": {"webspace_id": "desktop"}}]}, "delivery": {
            "status": "trial", "candidate_id": "candidate-example",
            "package_digest": "sha256:example", "release_digest": "sha256:release"}}
    monkeypatch.setattr(module.workflow, "get_state", lambda *args: state)

    module._ensure_trial_placement(
        "scenario", "example", result={}, candidate_id="candidate-example",
        release_data={"version": "0.1.0"}, package_digest="sha256:example",
        trial_workflow=state, webspace_id="desktop-dev", meta=None,
        beta_data_source="stable_snapshot", acknowledge_beta_data_reset=True,
    )

    assert local_trial_sdk[-1][1]["beta_data_source"] == "stable_snapshot"
    assert local_trial_sdk[-1][1]["acknowledge_beta_data_reset"] is True



def test_prototype_generation_profile_uses_existing_project_primary_and_governed_sdk(monkeypatch):
    module = _module()
    calls = []
    monkeypatch.setattr(module, '_execution_identity', lambda kind, identity: ('scenario', 'primary'))
    monkeypatch.setattr(module.prototype, 'configure_generation_profile', lambda *args, **kwargs:
        calls.append((args, kwargs)) or {'ok': True, 'profile': kwargs['profile']})
    result = module.set_prototype_generation_profile('s2-inline-typed-v1', object_type='project', object_id='owned')
    assert result['ok']
    assert calls == [(('scenario', 'primary'), {'profile': 's2-inline-typed-v1'})]



def test_prototype_generation_profile_is_declared_in_package_permission_contract():
    from adaos.services.applications.access_management import ApplicationAccessManagementService
    from jsonschema import Draft202012Validator

    manifest = yaml.safe_load((Path(__file__).resolve().parents[1] / 'skill.yaml').read_text(encoding='utf-8'))
    tool = next(row for row in manifest['tools'] if row['name'] == 'set_prototype_generation_profile')
    assert tool['entry'] == 'handlers.main:set_prototype_generation_profile'
    assert tool['side_effects'] == 'local_write'
    assert ApplicationAccessManagementService.runtime_permission(side_effects=tool['side_effects'],
        application_access=tool.get('application_access', {}),
        component_capabilities=manifest['capabilities']) == ('workspace.write', 'workspace.write')
    validator = Draft202012Validator(tool['input_schema'])
    for profile in ('default', 's2-inline-typed-v1', 's2-inline-json-envelope-v1'):
        validator.validate({'profile': profile, 'object_type': 'project', 'object_id': 'owned'})
    assert not validator.is_valid({})
    assert not validator.is_valid({'profile': 'automatic-api-fallback'})

