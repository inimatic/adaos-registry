"""Read-only project progress from the authoritative Core operation journal."""
from adaos.sdk import access, applications


def snapshot(application_id=None, limit=40):
    access.require('workspace.read')
    access.require('applications.read')
    page = applications.poll_operation_events(application_id=application_id,
        limit=max(1, min(int(limit), 100)), tail=True)
    items = []
    for event in reversed(page.get('events') or []):
        operation = event.get('operation') or {}
        intent = operation.get('intent') or operation.get('plan') or {}
        source = operation.get('source_checkpoint') or {}
        items.append({'id': event['event_id'], 'application_id': event['application_id'],
            'operation_id': event['operation_id'], 'operation_revision': event['operation_revision'],
            'action': operation.get('action') or operation.get('kind') or intent.get('action'),
            'status': event['status'], 'updated_at': event['occurred_at'],
            'actor_ref': operation.get('actor_ref'),
            'webspace_id': intent.get('source_webspace_id') or intent.get('webspace_id'),
            'release_digest': intent.get('release_digest') or (operation.get('result') or {}).get('release_digest'),
            'source_snapshot_digest': source.get('source_snapshot_digest'),
            'diagnostic_code': operation.get('recovery_code') or (operation.get('result') or {}).get('execution', {}).get('failure', {}).get('code')})
    return {'items': items, 'count': len(items), 'cursor': page.get('cursor'), 'read_only': True}
