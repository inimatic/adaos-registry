import importlib.util
import json
from pathlib import Path
from types import SimpleNamespace

import pytest

from adaos.services.applications.development import ApplicationDevelopmentCoordinator
from adaos.services.applications.store import ApplicationStore


@pytest.fixture
def journal(tmp_path, monkeypatch):
    path=Path(__file__).resolve().parents[1]/'handlers/development_journal.py'
    spec=importlib.util.spec_from_file_location('management_private_journal',path)
    module=importlib.util.module_from_spec(spec);spec.loader.exec_module(module)
    required=[]
    monkeypatch.setattr(module.access,'require',lambda capability:required.append(capability))
    monkeypatch.setattr(module.applications,'_service',lambda:SimpleNamespace(store=ApplicationStore(tmp_path)))
    return module,ApplicationDevelopmentCoordinator(tmp_path),required


def test_management_journal_reads_authoritative_attempts_and_exact_references_without_private_payloads(journal):
    module,coordinator,required=journal
    with pytest.raises(TimeoutError):
        coordinator.execute('create_trial','mail',actor_ref='user:owner',subnet_ref='subnet:home',
            capability='applications.develop',expected_revision=1,idempotency_key='one',
            intent={'source_webspace_id':'desktop','prompt':'private research input',
                'source_checkpoint':{'operation_id':'source-1','source_snapshot_digest':'sha256:exact'}},
            callback=lambda:(_ for _ in ()).throw(TimeoutError('private provider response')))
    current=coordinator.list()[0]
    coordinator.recover(current['operation_id'],actor_ref='user:owner',subnet_ref='subnet:home',
        capability='applications.recover',callback=lambda _: {'ok':True,'release_digest':'sha256:release','payload':'private image'})
    result=module.snapshot('mail',2)
    assert required==['workspace.read','applications.read']
    assert result['read_only'] and result['count']==2
    assert [item['status'] for item in result['items']]==['succeeded','applying']
    assert result['items'][0]['release_digest']=='sha256:release'
    assert result['items'][0]['source_snapshot_digest']=='sha256:exact'
    assert result['items'][0]['operation_id']==current['operation_id']
    assert result['items'][0]['webspace_id']=='desktop'
    assert 'private research' not in json.dumps(result)
    assert 'private provider' not in json.dumps(result)
    assert 'private image' not in json.dumps(result)
    assert module.snapshot('another-app')['items']==[]


def test_management_journal_rejects_missing_read_authority_before_observing_any_event(journal,monkeypatch):
    module,_,_=journal
    monkeypatch.setattr(module.access,'require',lambda capability:(_ for _ in ()).throw(PermissionError(capability)))
    monkeypatch.setattr(module.applications,'poll_operation_events',lambda **kwargs:pytest.fail('unauthorized observation'))
    with pytest.raises(PermissionError):module.snapshot()
