import importlib.util
from pathlib import Path

import pytest
import yaml


SKILL = Path(__file__).resolve().parents[1]


def test_production_provider_metadata():
    from adaos.sdk.web import implementation_binding_contract

    guide = implementation_binding_contract(include_owned_records_cbs=True)
    contract = guide["contracts"]["owned_records_cbs"]
    provider = yaml.safe_load((SKILL / contract["path"]).read_text(encoding="utf-8"))
    manifest = yaml.safe_load((SKILL / "skill.yaml").read_text(encoding="utf-8"))
    tools = {tool["name"]: tool for tool in manifest["tools"]}
    capability = provider["capability"]
    binding = provider["binding"]
    assert provider["schema"] == contract["schema"]
    assert capability["ref"] == "capability:applications.records.manage"
    assert contract["capability_ref"] == "capability:resource.records.manage"
    assert capability["version"] == binding["version"] == "1.0.0"
    assert binding["modes"] == ["production"]
    assert binding["profile_classes"] == ["local"]
    assert binding["entry_protocol"] == "adaos.skill.tools.v1"
    assert binding["conformance_obligations"] == ["capability_conformance"]
    assert binding["physical_member"] == manifest["entry"]
    assert (SKILL / binding["physical_member"]).is_file()
    operations = {op["operation_id"]: op["tool"] for op in capability["operations"]}
    assert operations == {
        "query_records": "list_application_tickets",
        "mutate_records": "comment_application_ticket",
        "list_dashboard_positions": "list_dashboard_positions",
        "show_application_ticket": "show_application_ticket",
        "create_application_ticket": "create_application_ticket",
    }
    assert set(operations.values()) <= set(manifest["exports"]["tools"])
    permissions = {permission for name in operations.values() for permission in tools[name]["permissions"]}
    assert permissions == set(capability["authority_requirements"]) == set(binding["authority_requirements"])
    assert tools[operations["query_records"]]["side_effects"] == "read_only"
    assert tools[operations["mutate_records"]]["side_effects"] == "runtime_write"


def test_provider_entrypoints_use_scoped_core_records(monkeypatch):
    provider = yaml.safe_load((SKILL / "contracts/provider.cbs.yaml").read_text(encoding="utf-8"))
    spec = importlib.util.spec_from_file_location("applications_cbs_provider", SKILL / provider["binding"]["physical_member"])
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    invoke = {op["operation_id"]: getattr(module, op["tool"]) for op in provider["capability"]["operations"]}

    app_id = "application:test"
    grants = {"applications.read", "development.read.tickets", "development.write.tickets"}
    positions = [{"id": "test-position"}]
    records = {
        ticket_id: {
            "ticket_id": ticket_id, "target_scope": {"type": "project", "id": project},
            "component_ref": f"project:{project}", "revision": 1, "summary": ticket_id,
        }
        for ticket_id, project in (("local", "test"), ("foreign", "other"))
    }

    def require(permission):
        if permission not in grants:
            raise PermissionError(permission)

    def get_application(application_id):
        if application_id != app_id:
            raise PermissionError(application_id)
        return {
            "application": {"application_id": app_id, "legacy_project_id": "project:test"},
            "dashboard": {"positions": positions},
            "component_inventory": [{"component_ref": "scenario:test", "ownership": "owned"}],
        }

    writes = []

    def operate_ticket(ticket_id, operation, *, actor, payload, expected_revision):
        record = records[ticket_id]
        assert operation == "comment" and actor == "user:owner"
        assert expected_revision == record["revision"]
        writes.append((ticket_id, payload))
        record["revision"] += 1
        return {"ticket": record}

    monkeypatch.setattr(module.access, "require", require)
    monkeypatch.setattr(module.access, "caller", lambda: {"id": "user:owner"})
    monkeypatch.setattr(module.applications, "get_application", get_application)
    monkeypatch.setattr(module.development_tickets, "list_tickets", lambda **_: list(records.values()))
    monkeypatch.setattr(module.development_tickets, "get_ticket", records.get)
    monkeypatch.setattr(module.development_tickets, "operate_ticket", operate_ticket)

    assert invoke["list_dashboard_positions"](app_id) == {"items": positions}
    assert [row["ticket_id"] for row in invoke["query_records"](app_id)["items"]] == ["local"]
    with pytest.raises(PermissionError):
        invoke["query_records"]("application:other")
    with pytest.raises(ValueError, match="unavailable in this Application"):
        invoke["show_application_ticket"](app_id, "foreign")
    with pytest.raises(ValueError, match="unavailable in this Application"):
        invoke["mutate_records"](app_id, "foreign", "Denied", 1)
    assert writes == []

    assert invoke["mutate_records"](app_id, "local", "Acknowledged", 1) == {
        "ok": True, "ticket_id": "local", "revision": 2,
    }
    assert invoke["query_records"](app_id)["items"][0]["revision"] == 2
    grants.remove("development.write.tickets")
    with pytest.raises(PermissionError, match="development.write.tickets"):
        invoke["mutate_records"](app_id, "local", "Denied", 2)
    assert writes == [("local", {"body": "Acknowledged"})]
