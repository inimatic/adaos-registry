import json
from pathlib import Path
D=json.loads((Path(__file__).resolve().parents[1]/'webui.json').read_text(encoding='utf-8'))
P=D['ui']['application']['desktop']['pageSchema']
W={w['id']:w for w in P['widgets']}
def find(x,identity):
    if isinstance(x,dict):
        if x.get('id')==identity:return x
        for child in x.values():
            hit=find(child,identity)
            if hit:return hit
    elif isinstance(x,list):
        for child in x:
            hit=find(child,identity)
            if hit:return hit
def test_header_preserves_installed_and_selected_version_independently_of_public_position():
    fields={f['path'] for f in W['application-header']['inputs']['fields']}
    assert {'dashboard.runtime.installed_version','dashboard.runtime.selected_version'}<=fields
def test_runtime_commands_use_the_existing_adaptive_toolbar():
    assert W['dashboard-runtime-actions']['inputs']['variant']=='autoOverflow'
    assert W['dashboard-runtime-actions']['inputs']['compactIconOnly'] is True
def test_operation_check_opens_progress_surface_before_transport_and_retains_receipt():
    actions=W['shared-dev-tickets']['actions']
    selected=[a for a in actions if a['on']=='click:review-operation']
    assert [a['type'] for a in selected]==['updateState','openModal','callMcp']
    assert selected[-1]['target']=='applications.get_operation'
    assert selected[-1]['pendingStateKey']=='positionRequestPending'
    assert selected[-1]['errorStateKey']=='positionError'
    progress = find(D,'position-request-progress')
    assert progress['type'] == 'feedback.taskProgress'
    assert '$state.positionRequestPending == true' in progress['visibleIf']
    assert '$state.positionReview.operation.task.id' in progress['visibleIf']
    assert progress['dataSource']['value']['then'] == {'id':'position-request','status':'running'}
    assert progress['dataSource']['value']['else'] == '$state.positionReview.operation.task'
def test_blocked_plan_cannot_apply_and_remains_cancellable():
    menu=find(D,'position-menu-actions')
    for b in menu['inputs']['buttons']:
        if b['id'] in ('confirm-apply','confirm-install-position'):
            assert 'plan.conflicts.length > 0' in b['enabledIf']
            assert 'positionRequestPending' in b['enabledIf']
        if b['id']=='cancel-plan':assert b['visibleIf']=="$state.positionReview.operation.status == 'planned'"
    for a in menu['actions']:
        if a.get('target') in ('applications.apply','applications.lifecycle.apply'):
            assert 'plan.conflicts.length > 0' in a['enabledIf']
def test_repair_retry_uses_captured_arguments_and_retained_intent():
    menu=find(D,'position-menu-actions')
    retry=next(a for a in menu['actions'] if a.get('on')=='click:retry-plan-repair')
    assert retry['idempotencyKeyStateKey']=='positionIntentKey'
    assert retry['params']['release_digest']=='$state.positionPlanArgs.release_digest'
    assert 'positionApplicationId == $state.selectedApplicationId' in retry['enabledIf']
def test_same_digest_is_a_restoration_review_and_component_details_are_separate():
    review=find(D,'position-restore-review')
    assert 'plan.release_digest == $state.runtimeInstalledDigest' in review['visibleIf']
    assert not any(f['path']=='plan.source_version' for f in review['inputs']['fields'])
    assert "dashboardSection == 'details'" in W['dashboard-runtime-issues']['visibleIf']


def test_versions_activity_stays_mounted_during_detail_refresh():
    progress = W['finalize-dashboard-progress']
    assert progress['area'] == 'workspace'
    assert progress['title'] == 'Publication and finalization'
    assert progress['type'] == 'feedback.taskProgress'
    assert progress['inputs']['collection'] is True
    assert progress['visibleIf'] == '$state.selectedApplicationId'
    assert progress['dataSource'] == {
        'kind': 'stream',
        'receiver': 'applications.operation_activity',
        'params': {'application_id': '$state.selectedApplicationId'},
    }
    assert not progress.get('actions')

    receiver = D['webio']['receivers']['applications.operation_activity']
    assert receiver['snapshotPolicy'] == 'on_subscribe'
    assert receiver['mode'] == 'replace'


def test_versions_alpha_shows_confirmed_newer_public_stable_and_keeps_builder_route():
    positions = W['dashboard-positions']
    source = positions['dataSource']
    assert source['toolId'] == 'applications.show'
    assert source['resultPath'] == 'response.result.application.dashboard.positions'

    working = {'id': 'private-alpha', 'stage': 'alpha', 'version': '0.3.49'}
    stable = {'id': 'public-stable', 'stage': 'stable', 'version': '0.3.51'}
    behind = {
        **working,
        'development_notice': {
            'code': 'DevelopmentVersionBehindPublicStable',
            'public_stable_version': stable['version'],
            'public_stable_digest': 'sha256:' + 'a' * 64,
            'action': 'builder',
        },
        'actions': {'builder': {'eligible': True}},
    }

    def resolve(record, path):
        for key in path.split('.'):
            record = record.get(key, {})
        return record or None

    metadata = {entry['key']: entry for entry in positions['inputs']['meta']}
    notice_path = 'development_notice.public_stable_version'
    assert metadata[notice_path]['label_i18n'] == 'view.public_stable.title'
    assert (resolve(behind, metadata['version']['key']), resolve(behind, notice_path)) == (
        '0.3.49', '0.3.51',
    )
    for row_without_notice in (
        {**working, 'version': '0.3.51'},
        {**working, 'version': '0.3.52'},
        working,
        stable,
    ):
        assert resolve(row_without_notice, notice_path) is None

    builder = next(button for button in positions['inputs']['buttons'] if button['id'] == 'alpha-builder')
    assert resolve(behind, builder['whenKey']) is builder['whenEquals'] is True
    assert resolve(stable, builder['whenKey']) is None
    actions = [action for action in positions['actions'] if action['on'] == 'click:alpha-builder']
    assert [action['type'] for action in actions] == ['updateState', 'openWorkspace']
    assert actions[0]['params']['positionApplicationId'] == '$state.selectedApplicationId'
    assert actions[1]['params']['sourceWebspaceId'] == '$client.webspaceId'
    assert actions[1]['params']['selectedObjectId'] == '$state.developmentObjectId'
