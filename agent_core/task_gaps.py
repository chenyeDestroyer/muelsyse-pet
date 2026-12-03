"""子任务部分成果与缺口协议。只记录和验收，不调用模型、不自动创建任务。"""
from copy import deepcopy
import re
from typing import Literal
from pydantic import BaseModel, ConfigDict, Field, JsonValue

from .tool_policy import tool_policy
from .operation_progress import digest, document_evidence, observe_operations, progress_fields


class GapValidationError(ValueError):
    """只包含本协议生成的公开纠正信息，可直接反馈给主模型。"""
    code = 'task_gap_validation'


class ReportedGap(BaseModel):
    model_config = ConfigDict(extra='forbid', strict=True, allow_inf_nan=False)
    description: str = Field(min_length=1, description='当前委派还缺什么、原因是什么')
    requirement: str = Field(default='', description='逐字引用当前expected_output中受影响的交付要求；新委派必须填写')
    impact: str = Field(default='', description='说明缺失如何阻碍该交付；新委派必须填写，不列其他角色的后续工作')
    tool_name: str = Field(default='', description='如知道所需工具则填写，否则留空，不编造')
    arguments: dict[str, JsonValue] = Field(default_factory=dict, description='未执行的工具参数建议，可不完整；只能包含JSON值，未知时留空，执行时仍须通过目标工具契约')


def request_of(name, arguments):
    """输入工具和参数，返回可比对的请求。补齐已知搜索默认值，其他参数保持原样。"""
    args = deepcopy(arguments or {})
    if name == 'record_search':
        args = {'query':'', 'action':'search', 'limit':5, **args}
    return {'tool':name, 'arguments':args}


def fingerprint(value):
    return digest(value)[:20]


def candidates(manager, request):
    """候选来自真实能力目录，模型报告中的 owner 不构成授权。多个候选由主模型选择。"""
    if not request:
        return []
    name, args = request['tool'], request['arguments']
    if name == 'record_search':
        from record_sources import OWNERS
        owner = OWNERS.get(args.get('resource_type')) if isinstance(args.get('resource_type'), str) else None
        return [owner] if owner else []
    return [role for role, names in getattr(manager, 'tool_catalog', {}).items() if name in names]


def remember_attempt(scope, call, failed, payload):
    """输入真实工具回执；保留失败请求或成功证据，供主任务验收。模型不能直接写本账本。"""
    if call['name'] == 'submit_task_result':
        if not failed and isinstance(payload, dict) and payload.get('submitted') is True:
            scope.submitted_result = deepcopy(payload)
            for gap in payload.get('gaps', []):
                scope.reported_gaps[fingerprint(gap)] = deepcopy(gap)
        return  # 报告本身不是完成业务的证据。
    request = request_of(call['name'], call.get('args', {}))
    key = fingerprint(request)
    from .tool_outcomes import classify
    if failed and not classify(call, payload, failed)['blocks_completion']:
        return  # 预期拒绝/无效引用只留操作记录；不是自动补派的业务缺口。
    if failed:
        detail = payload.get('error', {}) if isinstance(payload, dict) else {}
        detail = detail if isinstance(detail, dict) else {}
        scope.gap_attempts[key] = {'request':request, 'tool':call['name'],
            'code':str(detail.get('code') or 'tool_failed'),
            'message':str(detail.get('message') or '该操作没有取得成功回执')}
        return
    scope.gap_attempts.pop(key, None)
    if not isinstance(payload, dict) or not payload or payload.get('available') is False:
        return
    if payload.get('query_status') in ('failed', 'unavailable', 'not_queried'):
        return
    write = tool_policy(call['name'], call.get('args', {})).is_write
    if call['name'].startswith(('mcp_r_', 'mcp_w_')) and payload.get('status') == 'success':
        facts = payload['facts']
        scope.successful_operations[key] = {'request':request,'request_digest':key,'tool_call_id':call['id'],
            'server':facts['server'],'remote_tool':facts['tool'],'receipt_ref':facts['receipt_ref'],
            'owner_task_id':scope.task_id,'saved':False}
        return
    if write and payload.get('saved') is not True:
        return
    proof = {'request':request if not write else {'tool':call['name'], 'arguments':{'operation_key':call.get('args', {}).get('operation_key', '')}},
             'request_digest':key, 'tool_call_id':call.get('id', ''), 'saved':payload.get('saved') is True}
    proof.update(query_status=payload.get('query_status'), count=payload.get('count'))
    proof.update(progress_fields(call['name'], request['arguments'], payload))
    proof.update(document_evidence(call['name'], payload))
    scope.successful_operations[key] = proof


def scope_result(scope, errors):
    """将尚未修复的实际错误和主动报告缺口合并；不把已在子循环修复的旧尝试再次挂起。"""
    decorated = []
    for error in errors:
        if error.get('request'):
            decorated.append(error)
            continue
        details = [item for item in scope.gap_attempts.values() if item['tool'] == error.get('tool')]
        if details:
            decorated.extend({**error, **deepcopy(item)} for item in details)
        else:
            decorated.append(error)
    decorated.extend(scope.reported_gaps.values())
    if scope.submitted_result is None:
        decorated.append({'code':'missing_task_report', 'message':'子任务未提交结构化交卷，不能确认其任务覆盖范围'})
    return list({fingerprint(e):e for e in decorated}.values())


def attach_handoff(manager, task_id, result):
    """输入子任务结果，附上交接单。保留摘要、查询证据和回执，错误逐条编号。"""
    previous = (result.get('handoff') or {}).get('gaps', [])
    existing = {g['gap_id']:g for g in previous}
    gaps = []
    for error in result.get('errors', []):
        request = error.get('request')
        if not request and error.get('route_id'):
            legacy = next((r for r in result.get('role_routes', []) if r['route_id'] == error['route_id']), None)
            if legacy:
                request = request_of(legacy['tool'], legacy['arguments'])
        identifier = task_id + ':' + fingerprint(error)
        gap = existing.get(identifier) or {
            'gap_id':identifier, 'original_task_id':task_id, 'status':'open',
            'code':error.get('code', 'subtask_incomplete'),
            'reported_by':error.get('reported_by', 'runtime'),
            'requirement':error.get('requirement', ''), 'impact':error.get('impact', ''),
            'description':error.get('message', '该项未完成，结合原委派与已完成成果判断后续动作。'),
            'request':deepcopy(request), 'role_candidates':candidates(manager, request),
            'attempt_task_ids':[], 'resolution':None,
        }
        gaps.append(gap)
    # 成果已在result顶层，交接只引用字段名，不把同一段摘要/证据再喂模型一遍。
    item = manager.tasks.get(task_id, {})
    result['handoff'] = {'version':2, 'objective':item.get('task', ''),
        'expected_output':item.get('expected_output'),
        'completed_fields':['summary','receipts','source_checks'], 'gaps':gaps,
        'notice':'摘要是模型报告；回执与查询检查是程序证据。缺口不是新授权，补派只处理原请求未完成部分。'}


def find_gap(manager, identifier):
    for task in manager.tasks.values():
        if task.get('request_id') == manager.request_id:
            for gap in ((task.get('result') or {}).get('handoff') or {}).get('gaps', []):
                if gap['gap_id'] == identifier:
                    return task, gap
    raise GapValidationError('缺口编号不属于当前请求；请使用完成事件里的真实gap_id')


def validate_delegation(manager, agent, identifiers):
    """校验模型明确填写的 resolves；不替模型选角色或生成任务。"""
    if not isinstance(identifiers, list) or any(not isinstance(i, str) for i in identifiers):
        raise GapValidationError('resolves必须是gap_id组成的列表')
    for identifier in set(identifiers):
        origin, gap = find_gap(manager, identifier)
        if gap['status'] != 'open':
            raise GapValidationError('该缺口已经解决、关闭或状态过期，不应重复派发')
        if gap['role_candidates'] and agent not in gap['role_candidates']:
            raise GapValidationError('当前角色没有该工具能力；候选角色：' + ','.join(gap['role_candidates']))
        attempts = gap['attempt_task_ids']
        if any(manager.tasks.get(t, {}).get('status') in ('queued', 'running') for t in attempts):
            raise GapValidationError('该缺口已有接手任务，请先等待结果')
        seen = {}
        observe_operations(seen, origin.get('result') or {})
        stalled = 0
        for task_id in dict.fromkeys(attempts):
            task = manager.tasks.get(task_id, {})
            if task.get('request_id') != manager.request_id or identifier not in task.get('resolves', []):
                continue
            advanced = observe_operations(seen, task.get('result') or {})
            stalled = 0 if advanced else stalled + 1
        if stalled >= 2:
            raise GapValidationError('该缺口最近连续两次补派没有新增已核验的业务证据。复用已有回执或报告未完成原因。')


def register_delegation(manager, task_id, identifiers):
    """仅在 start_task 真实创建之后登记关联；旧任务状态和回执不被覆盖。"""
    manager.tasks[task_id]['resolves'] = list(dict.fromkeys(identifiers))
    for identifier in identifiers:
        origin, gap = find_gap(manager, identifier)
        if task_id not in gap['attempt_task_ids']:
            gap['attempt_task_ids'].append(task_id)
        manager.log('task_gap_delegated', task_id=task_id, original_task_id=origin['task_id'],
                    gap_id=identifier, agent=manager.tasks[task_id]['agent'], decision_source='supervisor_tool_call')


def replacement_context(manager, task):
    """接手者获得缺口与已有成果，而非重新执行原来的整张任务单。"""
    items = []
    for identifier in task.get('resolves', []):
        origin, gap = find_gap(manager, identifier)
        result = origin.get('result') or {}
        items.append({'gap':gap, 'completed_summary':result.get('summary', ''),
                      'receipts':result.get('receipts', []), 'source_checks':result.get('source_checks', [])})
    return items


def reconcile(manager, task_id):
    """只验收主模型已补派任务；没有任何 manager.start 或人工生成工具调用。"""
    task = manager.tasks[task_id]
    if task.get('request_id') != manager.request_id:
        return
    result = task.get('result') or {}
    for identifier in task.get('resolves', []):
        _, gap = find_gap(manager, identifier)
        if gap['status'] != 'open':
            continue  # 晚到的补派不能覆盖已有审核记录。
        required = gap.get('request') or {}
        needs_save = tool_policy(required.get('tool'), required.get('arguments') or {}).is_write
        proof = next((p for p in result.get('successful_operations', []) if required
                      and (not needs_save or p.get('saved') is True)
                      and (p.get('request_digest') == fingerprint(required) or p.get('request') == required)), None)
        valid = (task.get('status') == 'success' and result.get('status') == 'completed'
                 and not result.get('errors') and not result.get('write_errors') and proof)
        if valid:
            gap.update(status='resolved', resolution={'task_id':task_id, 'evidence':deepcopy(proof)})
        manager.log('task_gap_resolved' if valid else 'task_gap_unresolved', task_id=task_id,
                    gap_id=identifier, reason='verified_operation' if valid else 'missing_matching_evidence')
    manager.persist()
    from .task_dependencies import resume_ready_dependents
    resume_ready_dependents(manager)


def reported_only(task):
    result = task.get('result') or {}
    gaps = (result.get('handoff') or {}).get('gaps') or []
    errors = result.get('errors') or []
    return (task.get('status') == 'incomplete' and not task.get('explicit_cancel') and not result.get('write_errors')
            and not any(row.get('blocks_completion') or row.get('outcome') in ('unknown_write', 'fault')
                        for row in result.get('operation_outcomes', []))
            and bool(errors) and all(e.get('code') == 'reported_gap' for e in errors)
            and bool(gaps) and all(g.get('reported_by') == 'specialist' and g.get('code') == 'reported_gap' for g in gaps))


def task_blocks(manager, task):
    """未解决缺口继续阻断成功。写失败、未知状态等没有对应证据时不允许口头豁免。"""
    if task.get('request_id') != manager.request_id:
        return True
    result = task.get('result') or {}
    if task.get('status') == 'success' and not result.get('errors') and not result.get('write_errors'):
        return False
    gaps = (result.get('handoff') or {}).get('gaps', [])
    if task.get('status') != 'incomplete' or not gaps:
        return True
    if len(gaps) != len(result.get('errors', [])):
        return True
    if {g['gap_id'] for g in gaps} != {task['task_id'] + ':' + fingerprint(e) for e in result.get('errors', [])}:
        return True
    if result.get('write_errors') and not any(g.get('request') and
            tool_policy(g['request']['tool'], g['request']['arguments']).is_write for g in gaps):
        return True
    for gap in gaps:
        if gap['status'] == 'not_applicable':
            review = gap.get('resolution') or {}
            proofs = {p.get('tool_call_id') for p in result.get('successful_operations', [])}
            if (gap.get('code') != 'reported_gap' or gap.get('reported_by') != 'specialist'
                    or review.get('verification') != 'supervisor_scope_review_with_evidence'
                    or not task.get('expected_output') or review.get('expected_output') != task['expected_output']
                    or not review.get('tool_call_ids') or not set(review['tool_call_ids']) <= proofs):
                return True  # 损坏/过期快照不能仅凭一个status字符串放行。
    return any(g['status'] not in ('resolved', 'not_applicable') for g in gaps)


def requested_source_reads(turn, gap, proofs):
    """A real read of the user's sole named collection can supersede a worker's unsuccessful discovery route."""
    from .permissions import instruction_text
    if not turn or gap.get('code')!='reported_gap' or gap.get('reported_by')!='specialist' or not proofs:
        return False
    route = gap.get('request') or {}
    discovery = route.get('tool') in ('search_notes','list_notes','knowledge_search','document_catalog','record_search')
    if not discovery:
        return False
    text = instruction_text(getattr(turn,'instruction_text','') or getattr(turn,'original_text',''))
    collections = {'learning_records':r'学习记录|复习记录|学习进度记录', 'read_note':r'笔记',
                   'practice_records':r'练习档案|作答记录|错题档案', 'read_attachment':r'附件|文件|文档'}
    requested = [tool for tool, pattern in collections.items() if re.search(pattern,text)]
    if len(requested)!=1:
        return False
    tool = requested[0]
    pattern = collections[tool]
    clauses = re.split(r'[。！？；;，,\n]', text)
    if not any(re.search(r'查|读|核对|回顾|检索|搜索|翻看',clause) and re.search(pattern,clause)
               and not re.search(r'(?:不要|别|禁止|不许|不必|不用).*(?:查|读|看|检索|搜)',clause) for clause in clauses):
        return False
    for proof in proofs:
        request = proof.get('request') or {}
        count = proof.get('count')
        if (request.get('tool') != tool or proof.get('saved') or proof.get('query_status') != 'found'
                or not proof.get('evidence_digest') or type(count) is not int or count<=0):
            return False
        if tool in ('learning_records','practice_records') and request.get('arguments',{}).get('action')!='read':
            return False
    return True


def resolve_with_evidence(manager, gap_id, task_id, tool_call_ids, explanation):
    """主模型判断替代读取是否补足缺口；程序验证证据真实、同请求、来自成功任务。

    这是有证据的模型判断，不是程序证明语义等价。写入与未知副作用不走此通道。
    """
    _, gap = find_gap(manager, gap_id)
    task = manager.tasks.get(task_id, {})
    request = gap.get('request')
    if gap['status'] in ('resolved', 'not_applicable'):
        return {'status':gap['status'], 'resolution':gap['resolution'], 'duplicate':True}
    if (task.get('request_id') != manager.request_id or task.get('status') not in ('success', 'incomplete')):
        raise GapValidationError('只能使用本轮已返回的任务；部分完成任务中的实际成功读取也可复用')
    if (request and tool_policy(request['tool'], request['arguments']).is_write) or gap['code'] in (
            'unknown_write_state', 'write_failed', 'subtask_failed', 'subtask_timeout', 'subtask_cancelled',
            'dependency_not_succeeded', 'dependency_invalid'):
        raise GapValidationError('写入或执行状态未知不能靠模型解释解除；须实际回执与专用核验')
    if not explanation.strip() or not tool_call_ids:
        raise GapValidationError('需要真实工具调用编号及非空的补足依据')
    proofs = {p['tool_call_id']:p for p in task['result'].get('successful_operations', [])}
    if any(i not in proofs or proofs[i].get('saved') for i in tool_call_ids):
        raise GapValidationError('证据必须是该任务实际成功的只读工具调用；其他失败部分仍保持未完成')
    if (gap['role_candidates'] and task.get('agent') not in gap['role_candidates']
            and not requested_source_reads(getattr(manager,'turn',None),gap,[proofs[i] for i in tool_call_ids])):
        raise GapValidationError('证据任务须属于可处理该缺口的角色，或逐项引用本人指定的唯一资料库里的真实正文读取。')
    gap.update(status='resolved', resolution={'task_id':task_id,
        'verification':'supervisor_assessment_with_tool_evidence',
        'tool_call_ids':list(dict.fromkeys(tool_call_ids)), 'explanation':explanation})
    manager.log('task_gap_resolved', task_id=task_id, gap_id=gap_id,
                reason='supervisor_assessment_with_tool_evidence')
    manager.persist()
    from .task_dependencies import resume_ready_dependents
    resume_ready_dependents(manager)
    return {'status':'resolved', 'resolution':gap['resolution'],
            'notice':'实际执行已核验；是否语义充分由主模型判断，仍需质量评测。'}


def dismiss_irrelevant_gap(manager, gap_id, requirement, tool_call_ids, explanation):
    """输入缺口、交付要求原文及本任务真实证据；返回不适用审核，不删除原始错误。

    只审核子模型自报缺口。程序确认引用与执行事实，主模型负责语义相关性；
    不提供对实际工具失败、权限拒绝、未知写入或未交卷的通用豁免。
    """
    task, gap = find_gap(manager, gap_id)
    result = task.get('result') or {}
    output = task.get('expected_output')
    if (task.get('status') not in ('success', 'incomplete') or task.get('explicit_cancel')
            or gap.get('code') != 'reported_gap' or gap.get('reported_by') != 'specialist'):
        raise GapValidationError('仅可审核已返回任务中子模型自报的缺口；实际执行错误不可豁免')
    if not output or not requirement.strip() or requirement.strip() not in output:
        raise GapValidationError('requirement须逐字引用该任务expected_output，旧任务无明确交付要求不能豁免')
    if result.get('write_errors'):
        raise GapValidationError('该任务仍有真实写入错误，须先核实写入状态')
    if not explanation.strip() or not tool_call_ids:
        raise GapValidationError('须提供真实证据编号及非空审核理由')
    proofs = {p.get('tool_call_id'): p for p in result.get('successful_operations', [])}
    for identifier in tool_call_ids:
        proof = proofs.get(identifier)
        if not proof or proof.get('query_status') in ('empty', 'unavailable', 'failed', 'not_queried'):
            raise GapValidationError('证据须来自本任务实际成功的交付，未命中不能冒充已取得资料')
        request = proof.get('request') or {}
        if not proof.get('saved') and tool_policy(request.get('tool'), request.get('arguments', {})).kind != 'read':
            raise GapValidationError('须引用已登记的成功读取或已保存回执，不能使用摘要/报告作为证据')
    if gap['status'] != 'open':
        return {'status':gap['status'], 'resolution':gap['resolution'], 'duplicate':True}
    gap.update(status='not_applicable', resolution={
        'verification':'supervisor_scope_review_with_evidence', 'task_id':task['task_id'],
        'requirement':requirement.strip(), 'expected_output':output,
        'tool_call_ids':list(dict.fromkeys(tool_call_ids)), 'explanation':explanation})
    manager.log('task_gap_dismissed', task_id=task['task_id'], gap_id=gap_id, resolution=gap['resolution'])
    manager.persist()
    from .task_dependencies import resume_ready_dependents
    resumed = resume_ready_dependents(manager)
    return {'status':'not_applicable', 'resolution':gap['resolution'], 'resumed_task_ids':resumed,
            'notice':'原始报告保留；审核相关性由主模型负责，未清除任何其他缺口或实际执行错误。'}


def report_tool(scope):
    """子 Agent 的统一交卷入口：提交部分成果与缺口，不查库、不派任务。"""
    from agent_core.tool_contracts import tool
    from companion_harness.document_errors import DocumentError

    def reject(field, hint):
        return DocumentError('task_gap_validation',hint,field=field,execution_state='not_started')

    @tool
    def submit_task_result(summary: str, completion: Literal['completed', 'partial'], gaps: list[ReportedGap]) -> dict:
        """必须用此工具最终交卷，单独调用，不与业务工具同批。summary对照本委派objective与expected_output写实际成果/依据；partial的每项gap必须用requirement逐字引用expected_output中受影响的要求，impact解释缺失如何阻碍交付，并提供description及可选工具参数。完成则completed且gaps=[]。其他角色后续工作不属于本委派缺口；不能漏报真实失败。提交后结束子循环，实际工具错误/回执仍由程序核验，不能靠报告冒称已执行。"""
        if not getattr(scope, 'submit_allowed', True):
            raise reject('submit_task_result','交卷必须单独调用。先取得本批工具回执，再提交已有成果。')
        if not summary.strip():
            raise reject('summary','请说明本委派实际取得的结果、来源或已核验的限制。')
        if (completion == 'partial') != bool(gaps):
            raise reject('gaps','partial 需要至少一个仍阻碍本委派的缺口；completed 应传空列表。')
        items = []
        for index, gap in enumerate(gaps):
            output = scope.manager.tasks.get(scope.task_id, {}).get('expected_output')
            if output and (not gap.requirement.strip() or gap.requirement.strip() not in output):
                raise reject(f'gaps[{index}].requirement','逐字引用本次委派 expected_output 中受影响的要求。'
                             '若该事项属于其他角色且本委派已完成，请用现有成果回执完成交卷。')
            if output and not gap.impact.strip():
                raise reject(f'gaps[{index}].impact','说明该缺口如何阻碍引用的交付要求。')
            request = request_of(gap.tool_name, gap.arguments) if gap.tool_name else None
            if request and not candidates(scope.manager, request):
                raise reject(f'gaps[{index}].tool_name','当前能力目录没有能处理此请求的工具。'
                             '不确定所需工具时留空，说明缺少的实际资料。')
            items.append({'code':'reported_gap', 'message':gap.description,
                          'requirement':gap.requirement.strip(), 'impact':gap.impact.strip(),
                          'request':request, 'reported_by':'specialist'})
        result = {'submitted':True, 'summary':summary, 'completion':completion, 'gaps':items}
        scope.submitted_result = result
        scope.reported_gaps = {fingerprint(item):item for item in items}
        return result

    if scope.manager.tasks.get(scope.task_id, {}).get('expected_output'):
        from pydantic import create_model
        # 新委派的模型可见Schema直接声明必填，旧Python调用/历史任务保持兼容。
        linked_gap = create_model('LinkedReportedGap', __base__=ReportedGap,
            requirement=(str, Field(min_length=1, description='逐字引用当前expected_output的受影响要求')),
            impact=(str, Field(min_length=1, description='解释缺失如何阻碍该项交付')))
        submit_task_result.args_schema = create_model('LinkedTaskResult', __base__=submit_task_result.get_input_schema(),
            gaps=(list[linked_gap], Field()))
    return submit_task_result
