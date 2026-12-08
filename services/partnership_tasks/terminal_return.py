"""Journal-owned factual terminal returns; no review, artifact or inference authority.

The canonical source selects the destination. Text is fixed from recorded status,
never supplied by a worker. Delivery reuses the existing publication outbox.
"""
from core.canonical_json import digest

STORES = {'mc-floor': 'mc', 'cos-history': 'cos'}
STATES = ('completed', 'failed', 'canceled', 'rejected')


def text(status):
    return (f"Task {status['task_id']} was recorded as {status['state']} "
            f"at revision {status['revision']} ({status['recorded_at']}). "
            "This is a status report, not artifact publication or review approval. "
            "Previously dispatched effects may remain uncertain; this report does not confirm they stopped.")


def intent(planner, task):
    """Called under the task journal writer lock, for a new terminal transition. Nothing is queued for a lead without a
    receiver (TaskService ``terminal_returns``): a message no one can take would wait forever."""
    from services.partnership_tasks.service import SCHEMAS, path_of
    if task['data_scope'] != 'personal' or task['state'] not in STATES:
        return []
    # Reviewed helper success keeps its established exact-result return route.
    if task['state'] == 'completed' and (task.get('charter_ref') or planner.cmd['kind'] == 'task.commit_helper_return'):
        return []
    request = planner.load('request', task['request_ref'])
    source = planner.load('source_event', request['source_event_id'])
    ref = source['source']
    lead = STORES.get(ref['store'])
    parts = ref['id'].split(':')
    if (lead not in planner.svc.terminal_returns or source['provenance']['origin'] != 'platform'
            or request['data_scope'] != 'personal' or source['data_scope'] != 'personal'
            or len(parts) != 2 or not all(parts)):
        return []
    status = dict(task_id=task['task_id'], state=task['state'], revision=task['revision'],
                  fence_generation=task['fence_generation'], recorded_at=task['updated_at'])
    binding = dict(status=status, source_event_id=source['source_event_id'], source_ref=ref,
                   principal=planner.b.principal, environment=planner.svc.environment, data_scope='personal')
    op = 'OB-publish-' + digest(binding)[7:47]
    packet = dict(binding, kind='task_terminal_status', task_id=task['task_id'], lead=lead,
                  conversation_id=parts[0], source_turn_id=parts[1], store=ref['store'],
                  id='consult:'+op, created_at=task['updated_at'], result_digest=digest(status),
                  fence_generation=task['fence_generation'], text=text(status))
    previous = planner.svc.journal.read(path_of('outbox', op))
    if previous is not None:
        if (previous.get('operation') != 'publish_return' or previous.get('destination') != 'lead_publication'
                or previous.get('packet') != packet):
            from services.partnership_tasks.journal import Refused
            raise Refused('id_taken', 'terminal_return_identity_conflict')
        return []
    row = dict(schema=SCHEMAS['outbox'], operation_id=op, task_id=task['task_id'],
               destination='lead_publication', operation='publish_return', bundle_digest=digest(packet),
               packet=packet, bundle_ref=dict(store='task_service', id=task['task_id'],
               edition=str(task['revision']), digest=digest(status)), fence_generation=task['fence_generation'],
               interpretation_ref=task['interpretation_ref'], state='pending', attempts=[],
               destination_receipt=None, reason='task_terminal_status')
    return [(path_of('outbox', op), planner.checked('outbox', planner.stamp(row, None)))]


def valid(packet, operation_id):
    """Exact wire shape; refuse text, destination, bool/int or digest substitution."""
    try:
        status = packet['status']
        if (set(status) != {'task_id', 'state', 'revision', 'fence_generation', 'recorded_at'}
                or status['state'] not in STATES or type(status['revision']) is not int
                or status['revision'] < 1 or type(status['fence_generation']) is not int
                or status['fence_generation'] < 0):
            return False
        binding = {k:packet[k] for k in ('status','source_event_id','source_ref','principal','environment','data_scope')}
        ref = packet['source_ref']
        parts = ref['id'].split(':')
        if len(parts) != 2 or not all(parts) or ref['store'] not in STORES:
            return False
        expected = dict(binding, kind='task_terminal_status', task_id=status['task_id'], lead=STORES[ref['store']],
                        conversation_id=parts[0], source_turn_id=parts[1], store=ref['store'],
                        id='consult:'+operation_id, created_at=status['recorded_at'], result_digest=digest(status),
                        fence_generation=status['fence_generation'], text=text(status))
        return (operation_id == 'OB-publish-'+digest(binding)[7:47]
                and digest(packet) == digest(expected))
    except (KeyError, TypeError, ValueError):
        return False
