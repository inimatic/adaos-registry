"""NM-08 changed requirements; exercise the exact shipped presentation module."""
import importlib.util
from pathlib import Path
import sys
from types import ModuleType

import pytest


@pytest.fixture
def presentation(monkeypatch):
    root = Path(__file__).resolve().parents[1]
    package = ModuleType('management_progress_contract')
    package.__path__ = [str(root / 'handlers')]
    monkeypatch.setitem(sys.modules, package.__name__, package)
    spec = importlib.util.spec_from_file_location(package.__name__ + '.maintenance', root / 'handlers/maintenance.py')
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


@pytest.mark.parametrize('phase', ['scan', 'verify_source', 'verify_destination', 'verify_recovery', 'seal', 'commit'])
def test_unknown_stage_totals_are_never_fabricated(presentation, phase):
    value = {'job_id': 'exact-job', 'phase': phase, 'bytes': 1000, 'copied_bytes': 1000,
             'verified_bytes': 1000, 'execution_status': 'orphaned', 'revision': 7}
    result = presentation.project_migration(value, 'selected-node')
    assert result['stage_progress_display'] is None
    assert result['execution_status'] == 'orphaned'
    assert result['revision'] == 7 and result['job_id'] == 'exact-job'
    assert value == {k: v for k, v in result.items() if k in value}


@pytest.mark.parametrize('phase,counter', [('copy', 'copied_bytes'), ('verify_copy', 'verified_bytes')])
def test_stage_percentage_uses_only_its_known_counter(presentation, phase, counter):
    row = presentation.project_migration({'phase': phase, 'bytes': 2000, counter: 500}, 'selected-node')
    assert row['stage_progress_display'] == '25.0% (500 B / 2.0 kB)'
    assert row['bytes_display'] == '2.0 kB'
    assert row['target_node_id'] == 'selected-node'


@pytest.mark.parametrize('total,done', [(None, 0), (0, 0), (100, 200), (-1, 0), (100, True)])
def test_missing_zero_invalid_or_drifting_measurements_do_not_claim_progress(presentation, total, done):
    assert presentation.project_migration({'phase': 'copy', 'bytes': total, 'copied_bytes': done}, 'node')['stage_progress_display'] is None


def test_snapshot_uses_same_projection_without_a_migration_effect(presentation, monkeypatch):
    observed = {'migrations': [{'phase': 'copy', 'bytes': 2000, 'copied_bytes': 500}], 'locations': [], 'volumes': []}
    monkeypatch.setattr(presentation.maintenance, 'snapshot', lambda section: observed)
    monkeypatch.setattr(presentation.maintenance, 'control_migration', lambda *args: pytest.fail('read must have no effect'))
    result = presentation.snapshot('storage', 'node')
    assert result['migrations'][0]['stage_progress_display'].startswith('25.0%')
