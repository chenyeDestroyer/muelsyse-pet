"""查询证据：区分实际查到、实际为空、未启用、失败，以及根本没有查询。"""
import json  # 证据按实际序列化字符长度控制体积，不把长备注无限复制给主模型。
import hashlib
from .tool_policy import WRITE_ACTIONS,WRITE_TOOLS  # 保留旧导入路径，定义只维护一份。


SOURCE_TOOLS = {  # 这里只列读取入口；写入回执仍由原来的 receipts 单独保存。
    'notes': ('list_notes', 'search_notes', 'read_note'),
    'learning_records': ('learning_records',),
    'practice_records': ('practice_records',),
    'record_candidates': ('record_search',),
    'study_plans': ('study_plan', 'learning_progress'),
    'attachments': ('read_attachment', 'document_read', 'document_catalog', 'document_outline', 'document_read_sections', 'document_page_source', 'document_analysis_read', 'document_formula_read'),
    'knowledge': ('knowledge_search', 'knowledge_read', 'knowledge_manage'),
    'tasks': ('task_board',),
    'web': ('web_search',),
    'images': ('inspect_image',),
}
SOURCE_OWNERS = {  # 当前角色查不了时，主 Agent 可以依据此表补派。
    'notes': 'research', 'learning_records': 'learning', 'practice_records': 'practice',
    'study_plans': 'learning', 'attachments': 'research', 'web': 'research', 'images': 'research',
    'knowledge': 'research', 'tasks': 'learning',
    'record_candidates': {'learning_record':'learning','practice_archive':'practice','practice_attempt':'practice'},
}
TOOL_SOURCES = {tool: source for source, names in SOURCE_TOOLS.items() for tool in names}


def query_result(source, scope, count, *, available=True, **data):
    """传入：真实来源、查询范围、结果数、服务可用性及原业务数据。返回：带查询状态的字典。

    作用：只有真实执行的工具才能产生 found/empty；服务未启用返回 unavailable，不能当成空。
    """
    status = ('found' if count else 'empty') if available else 'unavailable'  # 数量来自工具结果。
    return {**data, 'source': source, 'scope': scope, 'count': count, 'query_status': status, 'available': available}


def bounded_records(records):
    """交接学习记录全量结果；嵌套的历史作答只转交定位和成绩字段。"""
    from copy import deepcopy
    forwarded = deepcopy(records)
    attempt_fields = {'archive_id', 'attempt_id', 'source_key', 'attempt_number', 'created_at',
                      'assessment', 'practice_topic', 'topic_match'}
    for row in forwarded:
        for attempt in row.get('practice_evidence', []):
            for key in attempt.keys() - attempt_fields:
                del attempt[key]
            grade = attempt.pop('assessment', None)
            if isinstance(grade, dict):
                attempt['assessment'] = {k: grade[k] for k in ('source', 'verdict', 'score', 'message_id', 'notice') if k in grade}
        if 'observation_history' in row:
            row['observation_history'] = [{k: event[k] for k in ('id', 'kind', 'message_id', 'created_at') if k in event}
                                          for event in row['observation_history']]
    return forwarded, False


def query_observation(tool_name, arguments, payload, tool_status='success'):
    """传入：实际执行的工具名、参数、工具结果及执行状态。返回：查询证据字典或 None。

    作用：采集确定的读取事实，不从模型摘要推断；正文留在子上下文，小型记录保留给主模型。
    """
    source = TOOL_SOURCES.get(tool_name)  # 非查询入口（例如 write_note）没有读取来源。
    if not source or arguments.get('action') in WRITE_ACTIONS:
        return None  # 创建记录不能冒充已经查询过已有记录。
    payload = payload if isinstance(payload, dict) else {}  # 非字典结果也不能产生“空”的证据。
    status = payload.get('query_status')
    if tool_status == 'error':
        from .tool_outcomes import classify
        category = classify({'name':tool_name, 'args':arguments}, payload, True)['outcome']
        status = ('empty' if category == 'not_found' else 'unavailable' if category in
                  ('denied','invalid_reference','rejected','unavailable') else 'failed')
    if status not in ('found', 'empty', 'failed', 'unavailable'):
        status = 'failed'  # 无法解析状态时不猜测“为空”。
    detail = payload.get('error', {}) if isinstance(payload.get('error'), dict) else {}
    item = {'source': source, 'tool': tool_name, 'query_status': status,
            'action': arguments.get('action', ''), 'scope': payload.get('scope', detail.get('scope', '查询未取得有效结果'))}
    for key in ('count', 'query', 'filename', 'title', 'truncated', 'reason_code', 'note_id'):  # 只复制有用途的短证据字段。
        if key in payload:
            item[key] = payload[key]
    if tool_name == 'record_search':
        item.update(candidate_only=True, resource_type=arguments.get('resource_type'),
                    search_id=payload.get('search_id'), warning=payload.get('warning',''),
                    semantic_complete=payload.get('semantic_complete',False))
        item['candidates'] = payload.get('candidates',[])
    if tool_name == 'read_note' and status == 'found':
        item['note_id'] = arguments.get('note_id', '')  # 关联实际调用的笔记编号。
    if source == 'learning_records' and status in ('found', 'empty'):
        item['records'], _ = bounded_records(payload.get('records', []))
    return item


def source_checks(available_tools, observations):
    """传入：当前角色工具名集合及实际观测列表。返回：所有来源的查询状态报告。

    作用：not_queried 只表示没取得该来源的查询证据；queried 中各条 observation 才说明何范围为空。
    """
    checks = {}  # 每个来源单独核对，笔记没命中不会改变学习记录来源的状态。
    for source, tools in SOURCE_TOOLS.items():
        items = [item for item in observations if item['source'] == source]
        states = {item['query_status'] for item in items}
        status = ('queried' if states & {'found', 'empty'} else  # 有真实查询才允许解释查询结果。
                  'failed' if 'failed' in states else
                  'unavailable' if 'unavailable' in states else 'not_queried')
        checks[source] = {'status': status, 'can_query': bool(set(tools) & set(available_tools)),
                          'owner': SOURCE_OWNERS[source], 'observations': items}
    return checks


def _body_hash(value):
    return hashlib.sha256(json.dumps(value, ensure_ascii=False, sort_keys=True, default=str).encode()).hexdigest()


def _practice_body(payload):
    # Fingerprint the full detail, including attempts/assessments; archive version alone misses new answers.
    return {k:v for k,v in payload.items() if k not in
            ('source', 'scope', 'count', 'query_status', 'available', 'source_version', 'records')}


def body_reference(call, payload):
    """Allowlisted bodies only. Search candidates, write receipts and failed reads have separate owners."""
    name, args = call['name'], call.get('args', {})
    kind = identifier = version = ''
    if name == 'read_note' and payload.get('content'):
        kind, identifier, version = 'note', args.get('note_id'), payload.get('version')
    elif name in ('read_attachment', 'document_read', 'inspect_image') and (payload.get('content') or payload.get('answer')):
        kind, identifier, version = 'asset', payload.get('filename'), payload.get('source_version')
    elif name == 'document_read_sections' and payload.get('sections'):
        kind, identifier, version = 'document', payload.get('document_id'), payload.get('version')
    elif name == 'practice_records' and args.get('action') == 'read':
        kind = 'practice_attempt' if args.get('record_type') == 'attempts' else 'practice_archive'
        identifier = payload.get('attempt_id') if kind == 'practice_attempt' else payload.get('archive_id')
        version = _body_hash(_practice_body(payload))
    elif name == 'web_search' and payload.get('sources'):
        kind, identifier, version = 'web', str(args.get('query', '')), _body_hash(payload)
    if not kind or not identifier or not version:
        return None
    return {'selector':'dependency_body', 'resource_type':kind, 'resource_id':str(identifier),
            'source_version':str(version), 'read_arguments':dict(args),
            'freshness':'request_snapshot' if kind == 'web' else 'source_version_checked'}


def current_body_version(workspace, reference):
    """Read local version only; never trigger another tool, network request or model call."""
    kind, identifier = reference['resource_type'], reference['resource_id']
    if kind == 'note':
        return workspace.read_note(identifier)['version']
    if kind == 'asset':
        return hashlib.sha256(workspace.asset(identifier).read_bytes()).hexdigest()
    if kind == 'document':
        return workspace.documents.manifest(identifier)['version']
    if kind == 'practice_archive':
        return _body_hash(_practice_body(workspace.workflow.read(identifier)))
    if kind == 'practice_attempt':
        from record_search import RecordSearch
        record = RecordSearch(workspace.practice.path, workspace.practice.user_id).read(kind, identifier)
        return _body_hash(_practice_body(record))
    if kind == 'web':
        return reference['source_version']  # A dated result of this request, not a claim of live web freshness.
    raise ValueError('Unsupported shared body')


def body_identity(reference, payload):
    """Same resource/version/range/body can arrive through different read tools."""
    args = reference['read_arguments']
    body = {k:payload[k] for k in ('content','answer','sections','sources') if k in payload}
    return (reference['resource_type'], reference['resource_id'], reference['source_version'],
            args.get('start', 0), args.get('question', ''), _body_hash(body or _practice_body(payload)))


def body_recipient(manager, producer_id, actor, task_id):
    """Reuse declared direct dependencies; no inference from shared keywords or tool permissions."""
    from .task_dependencies import parent_ids, dependency_ready
    tasks = getattr(manager, 'tasks', {})
    producer = tasks.get(producer_id)
    request_id = getattr(manager, 'request_id', None)
    if not producer or producer.get('request_id') != request_id:
        return False, 'producer_request_mismatch'
    if actor == 'supervisor' and not task_id:
        return True, 'supervisor_body'
    recipient = tasks.get(task_id)
    if not recipient or recipient.get('request_id') != request_id:
        return False, 'recipient_request_mismatch'
    if recipient.get('agent') != actor:
        return False, 'recipient_role_mismatch'
    if task_id == producer_id:
        return True, 'own_body'
    if producer_id not in parent_ids(recipient):
        return False, 'no_task_dependency'
    if not dependency_ready(manager, producer):
        return False, 'dependency_not_ready'
    return True, 'dependency_body'
