"""Published supervisor turns. Prior tool calls are presented as inert background data."""
import json
from copy import deepcopy
from dataclasses import replace

from .budget import local_token_count
from .context_compaction import CompactionPolicy


def _excerpt(value, limit=240):
    return value if len(value) <= limit else value[:limit] + '…'


def _receipt_facts(value):
    """Keep identifiers with their surrounding record and preserve candidate order."""
    if isinstance(value, list):
        return [part for item in value if (part := _receipt_facts(item))]
    if not isinstance(value, dict):
        return None
    facts = {}
    for key, item in value.items():
        if key in ('task', 'objective', 'summary', 'requirement', 'description', 'topic', 'message') and isinstance(item, str):
            facts[key] = _excerpt(item)
        elif key in ('facts', 'gaps', 'error', 'errors'):
            facts[key] = item
        elif (key.endswith(('_id', '_ids', '_version')) or key in
              ('id', 'name', 'tool', 'agent', 'status', 'query_status', 'code', 'saved', 'completion', 'citation')):
            if isinstance(item, (str, bool, int)) or (isinstance(item, list) and all(isinstance(x, str) for x in item)):
                facts[key] = item
        elif isinstance(item, (dict, list)) and (nested := _receipt_facts(item)):
            facts[key] = nested
    return facts


def _published_facts(event):
    """Retain typed business fields of new receipts. Old event formats still have an exact SQLite ref."""
    from .content_blocks import declared_fields
    body = deepcopy(event)
    body.pop('receipt_ref',None)
    def shorten(call, payload):
        if not isinstance(payload,dict):
            return False
        for path,_ in declared_fields(call,payload):
            parent = payload
            for part in path[:-1]:
                parent = parent[part]
            parent[path[-1]] = _excerpt(parent[path[-1]])
        return 'content_blocks' in payload
    if body.get('kind') == 'task_delivery':
        if shorten({'name':'task_delivery','args':{}},body.get('delivery')):
            return body
    elif body.get('kind') == 'tool_batch':
        calls = {c['id']:c for c in body.get('calls',[]) if c.get('id')}
        marked = False
        for reply in body.get('replies',[]):
            call = calls.get(reply.get('tool_call_id'))
            if call:
                marked |= shorten(call,reply.get('result'))
        if marked:
            return body
    return _receipt_facts(body)


def event_view(message_id, events, *, compact):
    view = []
    for index, event in enumerate(events):
        ref = {'message_id': message_id, 'event_index': index}
        if compact:
            view.append({'kind': event['kind'], 'receipt_ref': ref, 'facts': _published_facts(event)})
        else:
            view.append({**event, 'receipt_ref': ref})
    return view


def write_turn(db, user_id, thread_id, speaker_id, reply_seq, message_id, history):
    """Called inside the same transaction as the assistant reply."""
    scope = (user_id, history['project_id'], thread_id, speaker_id)
    db.execute('''INSERT INTO supervisor_turn_history
        (user_id,project_id,thread_id,speaker_id,reply_seq,message_id,events)
        VALUES (?,?,?,?,?,?,?)''', (*scope, reply_seq, message_id, json.dumps(history['events'], ensure_ascii=False)))


def _scope(store, scope):
    return store.user_id, scope['project_id'], scope['thread_id'], scope['character_id']


def read_turns(store, scope, exclude_message_id, *, policy=None, exchanges=()):
    """Project published history by volume. Always use originals, including pre-upgrade rows."""
    policy = policy or CompactionPolicy()
    with store._connection() as db:
        rows = db.execute("""SELECT message_id,reply_seq,events FROM supervisor_turn_history
            WHERE user_id=? AND project_id=? AND thread_id=? AND speaker_id=? AND message_id != ?
            ORDER BY reply_seq""", (*_scope(store, scope), exclude_message_id or '')).fetchall()
    history = {}
    for row in rows:
        key = row['message_id']
        history[key] = {'events':event_view(key,json.loads(row['events']),compact=False),
                        'seq':row['reply_seq'],'compacted':False}
    return project_volume(history,exchanges,policy)


def project_volume(history, exchanges, policy, *, pressure=None):
    """An assembled call may need more room than the history alone would suggest."""
    public_sizes = {}
    public_short = {}
    for row in exchanges:
        key = row.get('in_reply_to') or row['message_id']
        public_sizes[key] = public_sizes.get(key, 0) + local_token_count(row['content'])
        public_short[key] = public_short.get(key, 0) + local_token_count(_excerpt(row['content']))
    sizes = {key:local_token_count(json.dumps(turn['events'],ensure_ascii=False)) + public_sizes.get(key,0)
             for key,turn in history.items()}
    total = sum(sizes.values()) if pressure is None else pressure
    history = dict(history)
    if policy.enabled and total >= policy.soft_input_tokens * policy.trigger_ratio:
        for key, turn in history.items():
            if total <= policy.soft_input_tokens * policy.target_ratio:break
            if turn['compacted']:continue
            events = event_view(key,turn['events'],compact=True)
            size = local_token_count(json.dumps(events,ensure_ascii=False)) + public_short.get(key,0)
            if size < sizes[key]:
                history[key] = {**turn,'events':events,'compacted':True}
                total -= sizes[key] - size
    return history


def read_event(store, scope, message_id, event_index):
    with store._connection() as db:
        row = db.execute('''SELECT events FROM supervisor_turn_history WHERE user_id=? AND project_id=?
            AND thread_id=? AND speaker_id=? AND message_id=?''', (*_scope(store, scope), message_id)).fetchone()
    if row and event_index is None:
        exchange = store.read_exchange(scope['thread_id'], message_id)
        return {'exchange': [{'role': m['role'], 'text': m['content']} for m in exchange], 'reference_only': True}
    events = json.loads(row['events']) if row else []
    if event_index is None or not 0 <= event_index < len(events):
        return {'ok': False, 'error': {'code': 'historical_event_not_found'}}
    return {'event': events[event_index], 'reference_only': True}


def project_pair(pair, turn):
    """One group contains the user's words, runtime evidence, and the actual displayed answer."""
    content = [dict(message) for message in pair.content]
    compacted = turn['compacted']
    if compacted and not (pair.origin or {}).get('linked_search_history'):
        for message in content:
            message['text'] = _excerpt(message['text'])
    events = [{'role': 'program', 'source_id': pair.source_id, 'event': event} for event in turn['events']]
    content[1:1] = events
    return replace(pair, content=content, version=str(turn['seq']),
                   representation='supervisor_event_summary' if compacted else 'supervisor_events',
                   truncated=compacted or any('facts' in e for e in turn['events']),
                   origin={**pair.origin, 'reference_only': True})
