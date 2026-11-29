import json
from pathlib import Path


def test_delivery_observation_uses_the_selected_node_and_keeps_release_stages_visible():
    ui = json.loads((Path(__file__).resolve().parents[1] / 'webui.json').read_text(encoding='utf-8'))
    widgets = {row['id']: row for row in ui['ui']['application']['desktop']['pageSchema']['widgets']}
    panel = widgets['maintenance-delivery']
    assert panel['dataSource']['params'] == {'section': 'delivery', 'target_node_id': '$state.selectedSystemNodeId'}
    assert panel['dataSource']['resultPath'] == 'delivery_rows'
    assert panel['dataSource']['preserveLastValue'] is False
    assert panel['inputs']['pagination'] is False
    assert {'commit', 'version', 'status'} <= {field['key'] for field in panel['inputs']['meta']}


def test_running_intent_is_not_presented_as_proof_of_worker_activity():
    ui=json.loads((Path(__file__).resolve().parents[1]/'webui.json').read_text(encoding='utf-8'))
    widgets={row['id']:row for row in ui['ui']['application']['desktop']['pageSchema']['widgets']}
    jobs=widgets['maintenance-migration-jobs']
    assert jobs['inputs']['subtitleKey']=='execution_status'
    for identity,key in [('maintenance-migration-jobs','meta'),('maintenance-migration-progress','fields')]:
        fields={field['key'] for field in widgets[identity]['inputs'][key]}
        assert {'execution_status','files','bytes_display','pending_directories','updated_at','worker_heartbeat_at'} <= fields
    controls=widgets['maintenance-migration-controls']
    actions={row['params']['action']:row for row in controls['actions']}
    assert set(actions)=={'status','resume','cancel','cleanup_review','cleanup_apply','cleanup_resume'}
    assert all(row['params']['job_id']=='$state.storageMigrationJob.job_id' for row in actions.values())


def test_source_cleanup_is_reviewed_and_digest_bound_with_visible_recovery_inventory():
    ui=json.loads((Path(__file__).resolve().parents[1]/'webui.json').read_text(encoding='utf-8'))
    widgets={row['id']:row for row in ui['ui']['application']['desktop']['pageSchema']['widgets']}
    controls=widgets['maintenance-migration-controls']
    actions={row['params']['action']:row for row in controls['actions']}
    assert actions['cleanup_apply']['params']['plan_digest']=='$state.storageMigrationJob.cleanup_plan_digest'
    button=next(b for b in controls['inputs']['buttons'] if b['id']=='cleanup_apply')
    assert button['enabledIf']=="$state.storageMigrationJob.cleanup_status === 'ready'"
    assert widgets['maintenance-retained-directories']['dataSource']['value']=='$state.storageMigrationJob.retirement.preserved_directories'
