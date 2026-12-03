"""Tool-owned declarations. Existing result fields can be referenced without copying the text."""
from copy import deepcopy


def declare(result, tool, fields, *, identity=()):
    """Attach descriptors only to text leaves. Identity fields must survive serialization."""
    blocks = []
    for path, ref in fields:
        value = result
        try:
            for part in path:
                value = value[part]
        except (KeyError, IndexError, TypeError):
            continue
        if isinstance(value, str) and value:
            blocks.append({'path': list(path), 'ref': ref})
    if not blocks or any(not result.get(key) for key in identity):
        return result
    return {**result, 'content_blocks': blocks, 'content_origin': {
        'tool': tool, 'identity_fields': list(identity)}}


def document_body(result, tool):
    ref = {key: result[key] for key in ('filename', 'source_version', 'document_id', 'version') if result.get(key)}
    return declare(result, tool, [(('content',), ref)], identity=tuple(ref))


def section_bodies(result):
    ref = {key: result.get(key) for key in ('document_id', 'version')}
    fields = [(('sections', i, 'markdown'), {**ref, 'section_id': row['section_id'], 'page': row.get('page')})
              for i, row in enumerate(result['sections']) if row.get('section_id')]
    return declare(result, 'document_read_sections', fields, identity=('document_id', 'version'))


def declared_fields(call, payload):
    if (payload.get('ok') is False or payload.get('status') in ('error','failed','cancelled','unknown')
            or payload.get('query_status', 'found') != 'found' or payload.get('available') is False
            or any(payload.get(k) for k in ('error', 'errors', 'saved', 'deleted'))):
        return
    origin = payload.get('content_origin', {})
    if not isinstance(origin, dict) or origin.get('tool', call['name']) != call['name']:
        return
    identity = origin.get('identity_fields', [])
    if not isinstance(identity, list) or any(not isinstance(k, str) or not isinstance(payload.get(k), str) or not payload[k] for k in identity):
        return
    blocks = payload.get('content_blocks')
    if not isinstance(blocks, list):
        return
    for i, block in enumerate(blocks):
        if not isinstance(block, dict) or not block.get('ref'):
            continue
        ref = block['ref']
        if not isinstance(ref, (str, dict)):
            continue
        path = ('content_blocks', i, 'text')
        if 'path' in block:
            if not origin.get('tool') or not isinstance(block['path'], list):
                continue
            path = tuple(block['path'])
        if not path or any(type(k) not in (str, int) for k in path):
            continue
        value = payload
        try:
            for k in path:
                value = value[k]
        except (KeyError, IndexError, TypeError):
            continue
        if isinstance(value, str):
            yield path, {**(ref if isinstance(ref, dict) else {'ref': ref}),
                         'tool': call['name'], 'arguments': deepcopy(call['args'])}


def model_receipts(messages, *, active_request=''):
    """Canonical JSON at the model boundary. Raw graph messages and business APIs stay readable."""
    import json
    from langchain_core.messages import AIMessage, HumanMessage, ToolMessage
    calls = {}
    delivery_count = 0
    archived_ranges = []
    last_delivery = None
    if active_request:
        last_delivery = next((i for i in range(len(messages)-1,-1,-1)
                              if messages[i].additional_kwargs.get('context_origin',{}).get('kind')=='task_delivery'),None)
    result = []
    for index,message in enumerate(messages):
        origin = message.additional_kwargs.get('context_origin',{})
        if origin.get('kind') == 'event_history':
            through = origin.get('through_delivery',0)
            if through > delivery_count:
                archived_ranges.append([delivery_count+1,through])
                delivery_count = through
        if (isinstance(message,HumanMessage) and origin.get('kind')=='task_delivery'
                and isinstance(message.content,str) and message.content.startswith('后台事件（参考数据）：')):
            prefix,body = message.content.split('：',1)
            delivery = json.loads(body)
            for event in delivery.get('events',[]):
                delivery_count += 1
                event['delivery_ordinal'] = delivery_count
            if index==last_delivery and archived_ranges:
                # The provider receives program notifications in the human role. Distinguish the
                # active user objective from the newest notification after a history segment folds.
                delivery['decision_context'] = {'archived_delivery_ranges':archived_ranges,
                    'delivered_through':delivery_count,
                    'user_request':active_request if len(active_request)<=2000 else '见本轮原始用户消息',
                    'instruction':'结合历史摘要和后续交付处理用户问题。按交付序号定位时，在对应范围中取证；用户所见列表按公开回答的顺序。'}
            result.append(message.model_copy(update={'content':prefix+'：'+json.dumps(delivery,ensure_ascii=False)}))
            continue
        if isinstance(message, AIMessage):
            calls.update({call['id']:call for call in message.tool_calls})
        if not isinstance(message,ToolMessage) or not isinstance(message.content,str):
            result.append(message)
            continue
        try:
            payload = json.loads(message.content)
        except ValueError:
            result.append(message)  # Older checkpoints may carry plain text or provider-specific data.
            continue
        call = calls.get(message.tool_call_id, {'name':message.name or '', 'args':{}})
        if not isinstance(payload,dict):
            wire = {'status':message.status,'facts':{'result':payload},'content_blocks':[]}
        elif set(payload)=={'status','facts','content_blocks'}:
            result.append(message)
            continue
        else:
            # payload was freshly decoded: pointing out the text does not mutate graph state.
            fields = list(declared_fields(call,payload))
            blocks = []
            for path,ref in fields:
                parent = payload
                for part in path[:-1]:
                    parent = parent[part]
                value = parent[path[-1]]
                blocks.append({'ref':ref, 'text':value})
                parent[path[-1]] = {'content_block':len(blocks)-1}
            if fields and 'content_origin' in payload:
                payload.pop('content_origin')
                payload.pop('content_blocks',None)
            status = payload.get('query_status') or payload.get('status') or message.status
            wire = {'status':status,'facts':payload,'content_blocks':blocks}
        result.append(message.model_copy(update={'content':json.dumps(wire,ensure_ascii=False)}))
    return result
