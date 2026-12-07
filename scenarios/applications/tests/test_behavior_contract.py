"""Hermetic consumer examples at the admitted Root MCP binding boundary.

Synthetic API records exercise the shipped WebUI declarations. This deliberately
does not emulate the Application service, persist domain state, or qualify browser
command execution / Core authorization. Those checks belong to the worker.
"""
import copy
import json
import re
from pathlib import Path

import jsonschema
import pytest


PACKAGE = Path(__file__).resolve().parents[1]
APP = json.loads((PACKAGE / 'webui.json').read_text(encoding='utf-8'))['ui']['application']
PAGE = APP['desktop']['pageSchema']
WIDGETS = {w['id']: w for w in PAGE['widgets']}
WIDGETS.update({w['id']: w for m in APP['modals'].values() for w in m['schema']['widgets']})
CONTRACTS = {c['id']: c for c in json.loads(
    (PACKAGE / 'tests/fixtures/behavior_root_contracts.json').read_text(encoding='utf-8'))}
DIGEST = 'sha256:' + 'b' * 64


def path(record, dotted):
    for key in dotted.split('.'):
        if not isinstance(record, dict) or key not in record:
            return None
        record = record[key]
    return copy.deepcopy(record)


def resolve(value, state, event=None):
    if isinstance(value, dict):
        return {k: resolve(v, state, event) for k, v in value.items()}
    if isinstance(value, str) and value.startswith(('$state.', '$event.')):
        root, dotted = value.split('.', 1)
        return path(state if root == '$state' else event, dotted)
    return copy.deepcopy(value)


def enabled(action, state, event=None):
    # Only the boolean guard subset used by these declared commands; no service
    # outcomes or command success behavior are implemented by this test helper.
    expression = re.sub(r'\$state\.([\w.]+)',
                        lambda m: repr(path(state, m[1])), action['enabledIf'])
    expression = re.sub(r'\$event\.([\w.]+)', lambda m: repr(path(event, m[1])), expression)
    expression = expression.replace('&&', ' and ').replace('||', ' or ')
    expression = re.sub(r'!(?!=)', ' not ', expression)
    expression = re.sub(r'\btrue\b', 'True', expression)
    expression = re.sub(r'\bfalse\b', 'False', expression)
    return bool(eval(expression.strip(), {'__builtins__': {}}, {}))


def command(widget, on, kind='callMcp'):
    return next(a for a in WIDGETS[widget]['actions']
                if a['on'] == on and a['type'] == kind)


def request(action, state):
    params = resolve(action['params'], state)
    if action.get('idempotencyKey') == 'auto':
        params['idempotency_key'] = 'synthetic-consumer-command'
    jsonschema.validate(params, CONTRACTS[action['target']]['input_schema'])
    return params


@pytest.mark.parametrize('widget,flag', [
    ('applications-list', 'installed_only'),
    ('marketplace-list', 'catalog_only'),
    ('developments-list', 'developed_only'),
])
def test_catalog_response_selects_exact_application_and_discards_previous_context(widget, flag):
    source = WIDGETS[widget]['dataSource']
    jsonschema.validate(source['arguments'], CONTRACTS[source['toolId']]['input_schema'])
    assert source['arguments'][flag] is True
    records = [{'application': {'application_id': name, 'display': {'title': name}}}
               for name in ('consumer-alpha', 'consumer-beta')]
    response = {'response': {'result': {'applications': records}}}
    rendered = path(response, source['resultPath'])
    assert [path(row, WIDGETS[widget]['inputs']['titleKey']) for row in rendered] == [
        'consumer-alpha', 'consumer-beta']
    state = copy.deepcopy(PAGE['initialState'])
    state.update(selectedApplicationId='consumer-alpha', detailApplicationId='consumer-alpha',
                 reviewedPlan={'operation': {'operation_id': 'old'}},
                 accessContext={'grant_id': 'old'}, publicationEvidence=True)
    for action in WIDGETS[widget]['actions']:
        if action['on'] == 'select':
            assert action['type'] == 'updateState'
            state.update(resolve(action['params'], state, rendered[1]))
    assert state['selectedApplicationId'] == 'consumer-beta'
    assert state['detailApplicationId'] == ''
    assert state['reviewedPlan'] == state['accessContext'] == {}
    assert state['publicationEvidence'] is False
    detail = WIDGETS['application-details']['dataSource']
    arguments = resolve(detail['arguments'], state)
    jsonschema.validate(arguments, CONTRACTS[detail['toolId']]['input_schema'])
    assert arguments == {'application_id': 'consumer-beta', 'view': 'dashboard', 'webspace_id': '$client.webspaceId'}
    assert not any(a['on']=='click:install' for a in WIDGETS['lifecycle-actions']['actions'])


@pytest.mark.parametrize('status,reason,message', [
    ('blocked', 'setup', 'Configure the required provider'),
    ('unavailable', 'node_unavailable', 'Reconnect the selected node'),
    ('degraded', 'revision_conflict', 'Refresh and review the current revision'),
])
def test_application_failure_reason_is_visible_from_public_detail(status, reason, message):
    widget = WIDGETS['application-health-summary']
    response = {'response': {'result': {'application': {
        'attention': {'status': status, 'reason': reason, 'message': message}}}}}
    record = path(response, widget['dataSource']['resultPath'])
    assert [path(record, field['path']) for field in widget['inputs']['fields']] == [
        status, reason, message]


@pytest.mark.parametrize('kind,on', [('install', 'confirm-install'), ('update', 'confirm-update'),
                                   ('remove', 'confirm-remove'), ('select_track', 'confirm-select-track')])
@pytest.mark.parametrize('status', ['planned', 'pending', 'failed', 'conflict', 'succeeded'])
def test_only_reviewable_plan_can_submit_exact_digest(kind, on, status):
    operation = {'kind': kind, 'operation_id': 'appop.consumer', 'plan_digest': DIGEST,
                 'idempotency_key': 'review.consumer', 'status': status,
                 'plan': {'permission_review': {'approval_required': True}}}
    state = {'reviewedPlan': {'operation': operation}, 'permissionApproved': True,
             'selectedApplicationId': 'app', 'detailApplicationId': 'app',
             'subscriptionIntent': {'application_id': 'app'}}
    action = command('modal-review-actions', 'click:' + on)
    assert enabled(action, state) is (status == 'planned')
    if status == 'planned':
        first = request(action, state)
        assert first == request(action, state) == {
            'operation_id': 'appop.consumer', 'plan_digest': DIGEST,
            'idempotency_key': 'review.consumer'}
        if kind in ('install', 'update'):
            state['permissionApproved'] = False
            assert not enabled(action, state)
        state['permissionApproved'] = True
        operation['plan_digest'] = ''
        assert not enabled(action, state)


def test_pending_remove_and_cancel_do_not_apply_or_keep_a_review():
    state = copy.deepcopy(PAGE['initialState'])
    state.update(selectedApplicationId='consumer-alpha', detailApplicationId='consumer-alpha',
                 installationRevision=9, reviewedPlan={'operation': {'operation_id': 'old'}})
    steps = [a for a in WIDGETS['lifecycle-actions']['actions'] if a['on'] == 'click:remove']
    assert [a['type'] for a in steps] == ['updateState', 'openModal']
    state.update(resolve(steps[0]['params'], state))
    assert state['reviewedPlan'] == {}
    assert not enabled(command('modal-review-actions', 'click:confirm-remove'), state)
    review = command('modal-review-actions', 'click:review-remove')
    assert enabled(review, state)
    payload = request(review, state)
    assert payload['application_id'] == 'consumer-alpha'
    assert payload['expected_revision'] == 9
    assert payload['kind'] == 'remove'
    assert review['target'] == 'applications.plan'
    cancel = command('modal-review-actions', 'click:cancel-review', 'callMcp')
    assert cancel['target']=='applications.cancel_operation'
    assert not enabled(cancel,state)  # No durable plan has been prepared yet.
    close=command('modal-review-actions','click:cancel-review','closeModal')
    assert enabled(close,state)


def test_changing_removal_policy_invalidates_previously_reviewed_digest():
    state = {'reviewedPlan': {'operation': {'operation_id': 'appop.consumer', 'plan_digest': DIGEST}},
             'removeDataPolicy': 'retain'}
    change = command('review-remove-data-policy', 'change', 'updateState')
    state.update(resolve(change['params'], state, {'value': 'snapshot_then_delete'}))
    assert state['removeDataPolicy'] == 'snapshot_then_delete'
    assert state['reviewedPlan'] == {}
    assert not enabled(command('modal-review-actions', 'click:confirm-remove'), state)


def test_row_event_is_guarded_before_and_during_chain_with_old_capture():
    state = copy.deepcopy(PAGE['initialState'])
    state.update(selectedApplicationId='app', detailApplicationId='app',
                 dashboardLifecycleRevision='revision-2', positionRow={'id': 'stale', 'actions': {}},
                 positionApplicationId='old-app')
    row = {'id': 'private_beta', 'release_digest': DIGEST, 'scope': 'private', 'stage': 'beta',
           'version': '2', 'actions': {'update': {'eligible': True, 'tool_id': 'applications.lifecycle.plan',
           'arguments': {'action': 'update', 'candidate_id': 'candidate-2', 'release_digest': DIGEST,
                         'target_position_id': 'private_beta'}}}}
    steps = [a for a in WIDGETS['dashboard-positions']['actions'] if a['on'] == 'click:update']
    assert all(enabled(a, state, row) for a in steps[:2])
    assert not any(enabled(a,state,row) for a in steps[2:])  # Private Candidates use lifecycle.plan.
    state.update(resolve(steps[0]['params'], state, row))
    assert state['positionRow']['id'] == 'private_beta'
    assert state['positionRow']['actions']['update']['arguments']['candidate_id'] == 'candidate-2'
    assert state['positionLifecycleRevision'] == 'revision-2'
    assert steps[1]['type'] == 'navigateModal' and enabled(steps[1], state, row)
    state['positionPlanning'] = True
    assert not enabled(steps[1], state, row)
    state['positionPlanning'] = False
    row['actions']['update']['eligible'] = False
    assert not enabled(steps[0], state, row)


def test_subscription_review_rejects_another_selected_application():
    action = command('modal-review-actions', 'click:confirm-select-track')
    state = {'selectedApplicationId': 'app-b', 'detailApplicationId': 'app-b',
             'subscriptionIntent': {'application_id': 'app-a', 'revision': 4},
             'reviewedPlan': {'operation': {'kind': 'select_track', 'operation_id': 'op',
                                             'plan_digest': DIGEST, 'status': 'planned'}}}
    assert not enabled(action, state)
    state['selectedApplicationId'] = state['detailApplicationId'] = 'app-a'
    assert enabled(action, state)


def intake_contract(tool):
    with (PACKAGE / 'tests/fixtures/root_contracts.json').open(encoding='utf-8') as fixture:
        return next(item for item in json.load(fixture) if item['id'] == tool)


def test_publisher_review_replays_frozen_request_after_partial_result():
    intake = WIDGETS['publisher-intake']
    assert intake['inputs']['selectionIndicator'] == 'checkbox'
    assert intake['inputs']['maxSelected'] == 50
    select = command('publisher-intake', 'select', 'mutateState')
    editor = command('publisher-intake-editor', 'submit', 'mutateState')
    assert editor['id'] == WIDGETS['publisher-intake-editor']['inputs']['buttons'][0]['id']

    def decision_row(report_id, revision, decision, reason):
        row = resolve(select['params']['operations'][1]['value'], {}, {
            'id': report_id, 'revision': revision})
        patch = editor['params']['operations'][0]
        state = {'intakeReport': report_id, 'intakeRevision': revision}
        assert resolve(patch['match'], state) == {
            'report_id': row['report_id'], 'expected_revision': row['expected_revision']}
        row.update(resolve(patch['changes'], state, {
            'values': {'decision': decision, 'reason_code': reason}}))
        return row

    rows = [decision_row('r1', 2, 'accept', 'confirmed'),
            decision_row('r2', 4, 'declined', 'out_of_scope'),
            decision_row('r3', 1, 'duplicate', 'known')]
    state = {'selectedApplicationId': 'example', 'intakeRows': rows}
    freeze = command('publisher-intake-review', 'click:review', 'updateState')
    state.update(resolve(freeze['params'], state))
    submit = command('publisher-intake-review', 'click:review')
    retry = command('publisher-intake-review', 'click:retry')
    assert submit['target'] == retry['target'] == 'applications.review_development_reports'
    assert submit['idempotencyKey'] == retry['idempotencyKey'] == 'auto'
    assert submit['idempotencyKeyStateKey'] == retry['idempotencyKeyStateKey'] == 'intakeKey'
    state['intakeKey'] = 'review-123'
    payload = resolve(submit['params'], state) | {'idempotency_key': state['intakeKey']}
    contract = intake_contract(submit['target'])
    jsonschema.validate(payload, contract['input_schema'])

    partial = {'batch_id': 'batch-123', 'complete': False, 'results': [
        {'report_id': 'r1', 'ok': True, 'status': 'accepted', 'revision': 3,
         'ticket_refs': ['ticket-1']},
        {'report_id': 'r2', 'ok': False, 'code': 'revision_conflict', 'current_revision': 5},
        {'report_id': 'r3', 'ok': True, 'status': 'duplicate', 'revision': 2},
    ]}
    jsonschema.validate(partial, contract['output_schema']['properties']['result'])
    state[submit['resultStateKey']] = partial
    state['intakeRows'][1]['expected_revision'] = 5
    replayed = resolve(retry['params'], state) | {'idempotency_key': state['intakeKey']}
    assert replayed == payload
    assert replayed['decisions'][1]['expected_revision'] == 4

    outcomes = WIDGETS['publisher-intake-results']
    rendered = resolve(outcomes['dataSource']['value'], state)
    assert [(row['report_id'], row.get('status') or row.get('code')) for row in rendered] == [
        ('r1', 'accepted'), ('r2', 'revision_conflict'), ('r3', 'duplicate')]
    assert intake['inputs']['refresh'] is True

    history = WIDGETS['publisher-intake-history']['dataSource']
    assert resolve(history['arguments'], state) == {'application_id': 'example'}
    assert history['resultPath'] == 'response.result.review_batches'
    saved = partial | payload
    restore = command('publisher-intake-history', 'click:show', 'updateState')
    state.update(resolve(restore['params'], state, saved))
    recover = command('publisher-intake-recovery', 'click:replay')
    assert recover['target'] == submit['target']
    assert resolve(recover['params'], state) == payload


def test_publisher_draft_command_only_adds_accepted_tickets_at_observed_revision():
    read = command('publisher-intake-plan', 'click:refresh')
    write = command('publisher-intake-results', 'click:add')
    assert read['target'] == 'applications.development.work_plan'
    assert read['dryRun'] is True
    assert write['target'] == 'applications.development.change_work_plan'
    assert WIDGETS['publisher-intake-results']['actions'] == [write]
    assert WIDGETS['publisher-intake-results']['inputs']['buttons'][0]['whenEquals'] == 'accepted'
    state = {'selectedApplicationId': 'example'}
    jsonschema.validate(resolve(read['params'], state), intake_contract(read['target'])['input_schema'])
    state[read['resultStateKey']] = {'application_id': 'example', 'tracks': {
        'development': {'revision': 0}, 'maintenance': {'revision': 8}}}
    accepted = {'status': 'accepted', 'ticket_refs': ['ticket-1', 'ticket-2']}
    payload = resolve(write['params'], state, accepted) | {'idempotency_key': 'add-123'}
    jsonschema.validate(payload, intake_contract(write['target'])['input_schema'])
    assert payload == {'application_id': 'example', 'track': 'development', 'action': 'add',
                       'expected_revision': 0, 'idempotency_key': 'add-123',
                       'data': {'ticket_ids': ['ticket-1', 'ticket-2']}}
    assert write['errorStateKey'] == 'intakePlanError'
    assert write['followups'] == [{'type': 'updateState', 'params': {'intakePlan': {}}}]
    assert 'Only an explicit enqueue' in intake_contract(write['target'])['summary']
