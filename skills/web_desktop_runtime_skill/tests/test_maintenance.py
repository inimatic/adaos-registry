"""New maintenance requirements against the real persistent Core service."""
import importlib.util
import sys
from types import ModuleType
from pathlib import Path

import pytest

from adaos.sdk import maintenance as sdk
from adaos.services.node_maintenance import NodeMaintenanceService


@pytest.fixture
def maintenance(tmp_path, monkeypatch):
    service = NodeMaintenanceService(workspace=tmp_path / 'workspace',
        base=tmp_path / 'runtime', node_id='owner-node')
    monkeypatch.setattr(sdk, '_authorize', lambda write=False: None)
    monkeypatch.setattr(sdk, 'from_context', lambda: service)
    path = Path(__file__).resolve().parents[1] / 'handlers/maintenance.py'
    package = ModuleType('management_maintenance_contract')
    package.__path__ = [str(path.parent)]
    monkeypatch.setitem(sys.modules, package.__name__, package)
    spec = importlib.util.spec_from_file_location(package.__name__ + '.maintenance', path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module, service


def test_review_has_no_storage_effect_and_unknown_size_stays_unknown(maintenance, tmp_path):
    handler, service = maintenance
    destination = tmp_path / 'separate-storage/evidence'
    before = service.locations.settings()
    review = handler.plan_location('owner-node', role='e2e_evidence',
        desired_path=str(destination), expected_revision=0, min_free_bytes=0)
    assert review['target_node_id'] == 'owner-node'
    assert review['moves_data'] is review['switches_writers'] is False
    assert service.locations.settings() == before
    assert not destination.exists()
    row = next(row for row in handler.snapshot('storage', 'owner-node')['locations']
               if row['id'] == 'e2e_evidence')
    assert row['measured_bytes'] is None
    assert row['measured_display'] == 'Not measured'


def test_successive_saves_reopen_and_exact_acknowledgement(maintenance, tmp_path):
    handler, service = maintenance
    first = handler.plan_location('owner-node', role='e2e_evidence',
        desired_path=str(tmp_path / 'first'), expected_revision=0, min_free_bytes=0)
    receipt = handler.apply_location('owner-node', first['plan_digest'])
    assert receipt['revision'] == 1
    second = handler.plan_location('owner-node', role='e2e_evidence',
        desired_path=str(tmp_path / 'second'), expected_revision=receipt['revision'], min_free_bytes=0)
    assert handler.apply_location('owner-node', second['plan_digest'])['revision'] == 2
    replay = handler.apply_location('owner-node', first['plan_digest'])
    assert replay['replayed'] and replay['revision'] == 1
    reopened = NodeMaintenanceService(workspace=service.locations.workspace,
        base=service.locations.base, node_id='owner-node')
    row = next(row for row in reopened.snapshot()['locations'] if row['id'] == 'e2e_evidence')
    assert row['desired_path'] == str(tmp_path / 'second')
    assert row['active_path'] == first['active_path']
    assert reopened.locations.settings()['revision'] == 2


def test_outdated_editor_cannot_replace_acknowledged_setting(maintenance, tmp_path):
    handler, service = maintenance
    old = handler.plan_location('owner-node', role='e2e_evidence',
        desired_path=str(tmp_path / 'old-editor'), expected_revision=0, min_free_bytes=0)
    current = handler.plan_location('owner-node', role='e2e_evidence',
        desired_path=str(tmp_path / 'current-editor'), expected_revision=0, min_free_bytes=0)
    handler.apply_location('owner-node', current['plan_digest'])
    with pytest.raises(ValueError, match='stale'):
        handler.apply_location('owner-node', old['plan_digest'])
    assert service.locations.settings()['roles']['e2e_evidence']['desired_path'] == str(tmp_path / 'current-editor')


def test_delivery_distinguishes_configured_desired_prepared_and_active_sources(maintenance, tmp_path, monkeypatch):
    from types import SimpleNamespace
    from adaos.services import source_policy, core_slots, core_update
    from adaos import build_info
    from adaos.sdk import system
    handler, service = maintenance
    monkeypatch.setenv('ADAOS_BASE_DIR', str(tmp_path / 'runtime'))
    monkeypatch.setenv('ENV_TYPE', 'prod')
    monkeypatch.setenv('SRC_BRANCH', 'dev2027')
    monkeypatch.setattr(source_policy, '_config', lambda conf=None: SimpleNamespace(role='hub', subnet_id='sn_test'))
    selected = source_policy.source_policy()
    source_policy.remember_desired_release({'branch': 'dev2027', 'head_sha': 'b' * 40}, policy=selected)
    monkeypatch.setattr(system, '_get_local_admin', lambda path: service.snapshot(section='delivery'))
    monkeypatch.setattr(build_info, 'runtime_source_identity', lambda: {
        'branch': 'main', 'commit': 'a' * 40, 'version': '1.0.0', 'slot': 'A', 'mode': 'managed_slot'})
    monkeypatch.setattr(core_slots, 'active_slot_manifest', lambda: {'source_branch': 'main', 'git_commit': 'a' * 40})
    monkeypatch.setattr(core_slots, 'slot_status', lambda: {'active_slot': 'A', 'slots': {'B': {
        'manifest': {'source_branch': 'dev2027', 'git_commit': 'b' * 40}}}})
    monkeypatch.setattr(core_update, 'read_status', lambda: {
        'state': 'prepared', 'target_slot': 'B', 'target_version': 'b' * 40})
    result = handler.snapshot('delivery', 'owner-node')
    rows = {row['id']: row for row in result['delivery_rows']}
    assert result['reconciliation_required'] is True
    assert rows['configured']['branch'] == rows['desired']['branch'] == rows['prepared']['branch'] == 'dev2027'
    assert rows['active']['branch'] == 'main'
    assert rows['active']['commit'] != rows['desired']['commit']
    assert result['target_node_id'] == 'owner-node'
    assert rows['confirmed']['status'] == 'Current runtime not confirmed'
    assert rows['compatibility']['status'] == 'Not verified'
    assert rows['rollback']['status'] == 'No rollback observed'


def test_old_confirmation_is_visible_without_confirming_the_current_runtime(maintenance,monkeypatch):
    from adaos.sdk import maintenance as sdk
    handler,_ = maintenance
    value={'policy':{'branch':'main'},'confirmed':{'branch':'main','commit':'a'*40},
           'confirmed_current':False,'update':{'action':'rollback','state':'failed','message':'Data schema incompatible'}}
    monkeypatch.setattr(sdk,'snapshot',lambda section:value)
    rows={row['id']:row for row in handler.snapshot('delivery','owner-node')['delivery_rows']}
    assert rows['confirmed']['commit'] == 'a'*40
    assert rows['confirmed']['status'] == 'Current runtime not confirmed; historical receipt'
    assert rows['rollback']['status'] == 'failed; Data schema incompatible'
