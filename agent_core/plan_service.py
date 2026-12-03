"""实验长期计划适配器：复用正式仓库，草案与真实用户确认分开。"""
import copy
import hashlib
import json
import re
from uuid import uuid4

from notes_repository import NoteReferenceError
from study_plan_service import plan_action, requested_plan_title
from .evidence import query_result
from .plan_schema import DocumentStage, PlanValidationError


def _text(value, field, limit=None, *, required=False):
    """输入：值、字段名和长度上限；返回：干净字符串；作用：阻止无效计划数据进入仓库。"""
    if not isinstance(value, str) or (required and not value.strip()):
        raise ValueError(f'{field} 需要有效文字')
    if limit is not None and len(value)>limit:
        raise ValueError(f'{field} 最多 {limit} 字符')
    return value.strip()


def _stages(values):
    """输入：字符串或结构化阶段列表；返回：规范阶段；作用：兼容旧格式并补齐可执行说明。"""
    if not isinstance(values, list) or not 1 <= len(values) <= 12:
        raise ValueError('需要 1～12 个阶段')
    result, used_ids = [], set()
    for index, value in enumerate(values):
        item = (value.model_dump(exclude_none=True) if isinstance(value, DocumentStage)
                else {'title': value} if isinstance(value, str) else copy.deepcopy(value))
        if not isinstance(item, dict):
            raise ValueError('阶段必须为文字或结构化对象')
        title = _text(item.get('title', ''), '阶段标题', 200, required=True)
        identifier = _text(item.get('id', f'stage-{index}'), '阶段编号', 100, required=True)
        if identifier in used_ids:
            raise ValueError('阶段编号不能重复')
        used_ids.add(identifier)
        sources = item.get('source_note_ids', [])
        if not isinstance(sources, list):
            raise ValueError('阶段笔记来源必须是字符串编号列表')
        result.append({
            'id': identifier, 'title': title,
            'objective': _text(item.get('objective', f'通过讲解与练习理解“{title}”，实际掌握仍待检查。'), '阶段目标'),
            'activity': _text(item.get('activity', f'围绕“{title}”看一个例子，再亲自完成一个小练习。'), '阶段活动'),
            'check': _text(item.get('check', '用自己的话解释结果并完成练习；AI 反馈作为证据，不自动认证掌握。'), '阶段检查'),
            'source_note_ids': [_text(source, '笔记编号', 200, required=True) for source in sources],
        })
        if not all(result[-1][key] for key in ('objective', 'activity', 'check')):
            raise ValueError('阶段目标、活动和检查方法不能为空')
        # 读取旧记录时不补造文档依据；已有的天数与章节编号必须原样保留。
        for field in ('day', 'source_sections'):
            if field in item:
                result[-1][field] = copy.deepcopy(item[field])
    return result


def _normalize(raw):
    """输入：仓库中的新旧计划；返回：规范化副本；作用：读取兼容不修改历史原件。"""
    if raw is None:
        return None
    plan = copy.deepcopy(raw)
    goal = str(plan.get('overall_goal') or plan.get('goal') or plan.get('intake', {}).get('goal') or '')
    plan['title'] = str(plan.get('title') or goal or '学习计划')
    plan['overall_goal'] = goal
    plan['intake'] = copy.deepcopy(plan.get('intake') or {})
    if goal:
        plan['intake'].setdefault('goal', goal)
    plan['status'] = plan.get('status') or ('completed' if plan.get('complete') else 'active')
    values = plan.get('stages') or []
    plan['stages'] = _stages(values) if values else []
    index = plan.get('current_stage', plan.get('stage_index', 0))
    if type(index) is not int or index < 0 or index > len(plan['stages']):
        raise ValueError('历史计划阶段编号无效')
    plan['current_stage'] = index
    plan['track_progress'] = bool(plan.get('track_progress', True))
    plan['goal'], plan['stage_index'] = goal, index  # 旧工具仍可读取这两个别名。
    plan.setdefault('revision', 0)
    from .plan_changes import completed_ids
    plan['completed_stage_ids'] = completed_ids(plan)
    return plan


class PlanService:
    def __init__(self, workspace):
        """输入：隔离 Workspace；返回：无；作用：只复用实验用户的持久化仓库。"""
        self.workspace = workspace
        self.repo = workspace.plans

    def snapshot(self, thread_id='lab-thread'):
        """输入：会话编号；返回：session/plan；作用：恢复该会话绑定，兼容历史计划格式。"""
        with self.workspace.lock:
            before = self.repo.snapshot(thread_id)
            return {'session': copy.deepcopy(before['session']), 'plan': _normalize(before['plan'])}

    def _verify_new_note_links(self, plan, previous, action):
        """Verify newly introduced references in the current project before committing a plan revision."""
        previous = previous or {}
        old = {}
        if previous.get('plan_id') == plan['plan_id']:
            old = {stage.get('id',f'stage-{index}'):set(stage.get('source_note_ids') or [])
                   for index,stage in enumerate(previous.get('stages',[])) if isinstance(stage,dict)}
        verified = set()
        for index,stage in enumerate(plan['stages']):
            for slot,source in enumerate(stage.get('source_note_ids',[])):
                if source in verified or source in old.get(stage['id'],()):
                    continue
                try:
                    with self.workspace.notes.path_for(source).open('rb'):
                        pass
                except (NoteReferenceError,FileNotFoundError,NotADirectoryError,IsADirectoryError):
                    prefix='stage' if action in ('edit_stage','insert_stage') else f'stages[{index}]'
                    raise PlanValidationError('invalid_reference',
                        '当前项目无法核实这个来源。请用 list_notes 或 search_notes 查到真实笔记编号后重试。',
                        f'{prefix}.source_note_ids[{slot}]') from None
                verified.add(source)

    def context(self, thread_id='lab-thread'):
        """向当前会话提供所绑定计划的完整阶段、采集对话和当前范围的学习证据。"""
        plan = self.snapshot(thread_id)['plan']
        if not plan:
            return {}
        result = {key: plan[key] for key in ('plan_id', 'status', 'revision', 'current_stage', 'stage_index', 'track_progress')}
        result.update(goal=plan['goal'], title=plan['title'], stages=plan['stages'])
        result.update(question=copy.deepcopy(plan.get('question')),
                      dialogue=plan.get('dialogue', []),
                      completed_stage_ids=plan['completed_stage_ids'],
                      intake_verified=bool(plan.get('intake_verified')))
        result['stage_catalog'] = [{'id':s['id'],'index':i,'title':s['title']} for i,s in enumerate(plan['stages'])]
        if plan.get('grounding'):
            result['grounding'] = copy.deepcopy(plan['grounding'])
            result['duration_days'] = plan['duration_days']
        result['self_report'] = {key: str(plan['intake'].get(key, ''))
                                 for key in ('goal', 'background', 'schedule')}
        has_stage = plan['status'] == 'active' and plan['current_stage'] < len(plan['stages'])
        if has_stage:
            result['stage'] = plan['stages'][plan['current_stage']]
        scope = 'current_stage' if has_stage else 'plan' if plan['status'] == 'completed' else 'none'
        result['progress'] = {'scope': scope, 'count': 0, 'recent': []}
        workflow = getattr(self.workspace, 'workflow', None)  # Workspace 初始化时，工作流可能尚未装配。
        if workflow is not None and (has_stage or plan['status'] == 'completed'):
            evidence = (workflow.evidence(plan['plan_id'], plan['current_stage']) if has_stage
                        else workflow.evidence(plan['plan_id']))
            recent = []
            for item in evidence['items']:
                assessment = item.get('assessment', {})
                recent.append({**item, 'verdict': assessment.get('verdict', 'uncertain'),
                               'score': assessment.get('score'), 'next_step': item.get('next_step', '')})
            result['progress'].update(count=evidence['count'], recent=recent)
        elif scope == 'none':
            result['progress']['notice'] = '尚无活动阶段，未查询阶段证据；这里的零不代表全计划没有学习进展。'
        else:
            result['progress']['notice'] = '学习证据工作流尚未装配，未查询进度。'
        result['notice'] = '用户自述和确认进度不等于已验证掌握；AI 批改通过不自动推进阶段。'
        return result

    def _thread(self, turn):
        """输入：可选真实请求；返回：会话编号；作用：拒绝跨用户传入并避免硬编码会话绑定。"""
        if turn is None:
            return 'lab-thread'
        if getattr(turn, 'user_id', '') != self.repo.user_id:
            raise ValueError('请求用户与当前工作区仓库不一致')
        return _text(getattr(turn, 'thread_id', ''), '会话编号', 200, required=True)

    def _authorize(self, action, turn, before, plan):
        """输入：操作、不可变请求及最新计划；返回：无；作用：真实原文授权不能由模型 task 替代。"""
        if turn is None or not getattr(turn, 'message_id', ''):
            raise ValueError('此操作需要真实用户请求与原文确认')
        text = getattr(turn, 'original_text', '')
        if not isinstance(text, str) or not text.strip():
            raise ValueError('缺少真实用户原文确认')
        actual = plan_action(text, {'session': before['session'], 'plan': plan})
        if action == 'use':
            identifier = plan['plan_id']
            explicit = re.fullmatch(r'(?:请)?(?:选择|继续|使用|切换到)(?:学习)?计划(?:编号)?[：:\s]*' + re.escape(identifier), text.strip().rstrip('。！？!?'))
            if actual != ('use', identifier) and not explicit:
                raise PlanValidationError('intent_needs_clarification',
                    '尚未切换计划。切换需要用户在本轮明确选择计划编号，例如 /plan-use 编号。'
                    'current 可查当前绑定；确认回执中的 session_plan_id 已指明正在使用的计划。', 'plan_id')
            return
        wanted = 'confirm' if action == 'confirm' else 'next'
        if actual and actual[0] == 'action':
            # 正式界面的按钮也会生成真实 /plan-action 原文；仍核对其中版本和阶段。
            try:
                payload = json.loads(actual[1])
                valid = (isinstance(payload, dict) and payload.get('operation') == wanted
                         and payload.get('plan_id') == plan['plan_id']
                         and type(payload.get('revision')) is int and payload['revision'] == plan['revision']
                         and type(payload.get('stage_index')) is int and payload['stage_index'] == plan['current_stage'])
            except (ValueError, TypeError):
                valid = False
            actual = (wanted, '') if valid else None
        if actual != (wanted, ''):
            raise PlanValidationError('intent_needs_clarification','真实用户原文未明确授权此操作，请澄清意图或使用路线按钮。','action')
        version = turn.user_plan_version
        if ((turn.request_message_id and not version)
                or any(plan[key] != value for key, value in version.items())):
            raise PlanValidationError('stale_plan',
                '当前版本并非用户发出确认时的计划版本。请展示当前计划并等待用户在新消息中确认；本轮重读或重新委派不能代替确认。', 'expected_revision')

    def _version(self, plan, expected, *, grounded=False):
        """输入：当前计划与可选期望版本；返回：无；作用：传入版本时严格检测过期写入。"""
        if expected is not None and (type(expected) is not int or expected != plan['revision']):
            if grounded:
                raise PlanValidationError('stale_plan', '计划版本已变化，请重新读取后填写 expected_revision。', 'expected_revision')
            raise PlanValidationError('stale_plan','计划版本已变化，请重新读取。','expected_revision')

    def _ground(self, plan, arguments, turn, requirement):
        """输入：候选草案与受信任需求；返回：无；作用：先核验完整阶段和来源，再允许保存。"""
        previous = plan.get('grounding') or {}
        analysis_id = arguments.get('analysis_id') or previous.get('analysis_id', '')
        if not analysis_id:
            raise PlanValidationError('analysis_required', '请先委派 research 读取资料并提交分析，再填写 analysis_id。', 'analysis_id')
        if not isinstance(analysis_id, str) or not analysis_id.strip() or len(analysis_id) > 200:
            raise PlanValidationError('invalid_analysis_id', 'analysis_id 分析编号需要 1～200 字符。', 'analysis_id')
        analysis_id = analysis_id.strip()
        duration = arguments.get('duration_days')
        if duration is None:
            duration = requirement.get('duration_days') or plan.get('duration_days') or previous.get('duration_days')
        if type(duration) is not int or not 1 <= duration <= 365:
            raise PlanValidationError('invalid_duration', 'duration_days 必须为 1～365 的整数，不能使用布尔值、字符串或小数。', 'duration_days')
        if duration > 12:
            raise PlanValidationError('unsupported_duration', 'duration_days 目前最多 12 天：计划最多 12 个阶段，每天需要至少一个阶段。', 'duration_days')
        requested_duration = requirement.get('duration_days')
        if requested_duration is not None and duration != requested_duration:
            raise PlanValidationError('duration_mismatch', 'duration_days 必须符合用户本轮明确要求的天数。', 'duration_days')
        documents = getattr(self.workspace, 'documents', None)
        if documents is None or not callable(getattr(documents, 'validate_plan', None)):
            raise PlanValidationError('documents_unavailable', '当前工作区尚未启用文档分析，不能保存有文档依据的计划。', 'analysis_id')
        values = arguments.get('stages', plan.get('stages'))
        if not isinstance(values, list) or not 1 <= len(values) <= 12:
            raise PlanValidationError('invalid_stages', 'stages 需要 1～12 个完整文档阶段。', 'stages')
        stages = [DocumentStage.model_validate(value, strict=True).model_dump(exclude_none=True)
                  for value in values]
        # 文档仓库核验分析归属、已读章节、最新版本和日程覆盖，失败时不会进入 commit。
        grounding = documents.validate_plan(analysis_id, stages, duration, turn, requirement)
        plan.update(stages=_stages(stages), duration_days=duration, grounding=copy.deepcopy(grounding))

    def operate(self, action, turn=None, **arguments):
        """输入：动作、可选真实请求及工具参数；返回：查询证据或保存回执；作用：统一计划边界。"""
        thread_id = self._thread(turn)
        if action == 'list':
            # recent() 不带数据库 revision，因此再按真实编号读取，避免列表给出旧版本。
            plans = [_normalize(self.repo.read(item['plan_id'])) for item in self.repo.recent()]
            return query_result('study_plans', '当前工作区用户最近20份学习计划', len(plans), plans=plans)
        if action in ('read', 'current'):
            plan = (_normalize(self.repo.read(arguments.get('plan_id', ''))) if action == 'read'
                    else self.snapshot(thread_id)['plan'])
            scope = '指定编号的长期学习计划及阶段进度' if action == 'read' else '当前会话绑定的学习计划'
            return query_result('study_plans', scope, int(plan is not None), **(plan or {}))
        if action not in ('begin', 'update_intake', 'create', 'revise', 'confirm', 'use', 'advance', 'link_practice',
                          'ask','answer','jump','edit_stage','insert_stage'):
            raise ValueError('不支持的学习计划操作')
        from .context import policy_text
        from .permissions import ensure_write_allowed
        ensure_write_allowed(policy_text(turn), 'plans', action)  # 服务直接被调用时也不能绕过本轮计划禁令。
        from .plan_schema import validate_stage_arguments
        arguments = validate_stage_arguments(arguments)  # 不为形状错误调用意图模型；尚未提交任何计划写入。
        # 对本次暴露的入门咨询做确定性兜底；这里只看真实用户原文，不接受子任务新增授权。
        # 这是有限语句规则，并非覆盖所有自然语言的权限判断；其他情况仍受角色提示和确认流程约束。
        if turn is not None and action in ('begin', 'create'):
            text = turn.original_text
            advice = any(word in text for word in ('如何开始', '怎么开始', '如何入门', '怎么入门'))
            planning = any(word in text for word in ('计划', '规划', '/plan-', '学习安排'))
            current = self.snapshot(thread_id)['plan']
            collecting = current is not None and current['status'] == 'collecting'
            if advice and not planning and not collecting:
                raise PlanValidationError('plan_not_requested',
                    '用户本轮只问如何入门，尚未请求保存计划。不要调用 begin/create；先回答入门建议并询问基础、目标和可用时间。', 'action')
        key = arguments.get('operation_key', '')
        if not isinstance(key, str) or not key.strip():
            # 在任何写入发生前检查；模型可据此补参数，程序也能确认这次失败没有副作用。
            raise PlanValidationError('operation_key_required',
                '计划写入尚未执行：operation_key 必须是非空字符串。为这一次写入填写稳定编号；相同操作重试复用编号，不同写入使用不同编号。', 'operation_key')
        message_id=getattr(turn,'message_id','') if turn else ''
        operation_fingerprint=hashlib.sha256(json.dumps({'action':action,'instruction':policy_text(turn),
            'arguments':{k:v for k,v in arguments.items() if k not in ('operation_key','expected_revision')}},
            ensure_ascii=False,sort_keys=True).encode()).hexdigest()
        once_per_message=action in ('confirm','advance','use','jump','answer')
        event_id=f'lab-plan:{action}:message:{message_id}' if message_id and once_per_message else f'lab-plan:{action}:key:{key}'
        cached=self.repo.cached(thread_id,event_id)
        if cached:
            if cached.get('operation_fingerprint',operation_fingerprint)!=operation_fingerprint:
                raise PlanValidationError('operation_key_conflict','同一操作或消息不能改变写入参数；新操作需要新的消息与编号。','operation_key')
            return cached
        # 获取操作前快照；提交时仍核对请求携带的版本。
        before_semantic=self.snapshot(thread_id)
        candidate=before_semantic['plan']
        if action == 'use' and message_id and candidate and candidate['status'] == 'active':
            session = before_semantic['session']
            target = arguments.get('plan_id') or candidate['plan_id']
            confirmed = self.repo.cached(thread_id, f'lab-plan:confirm:message:{message_id}')
            if (confirmed and confirmed.get('saved') is True and confirmed.get('status') == 'active'
                    and session.get('mode') == 'study' and session.get('plan_id') == target == candidate['plan_id']
                    and confirmed.get('plan_id') == target and confirmed.get('revision') == candidate['revision']):
                self._version(candidate, arguments.get('expected_revision'))
                return query_result('study_plans', '本消息已确认且当前会话已绑定的学习计划', 1,
                    already_current=True, plan_id=target, status='active', revision=candidate['revision'],
                    current_stage=candidate['current_stage'], session_mode=session['mode'])
        from .plan_ui import trusted_action
        trusted=trusted_action(action,turn,candidate)
        if trusted:
            payload=json.loads(turn.original_text.partition(' ')[2])
            if action=='edit_stage' and (arguments.get('stage_index')!=payload.get('index') or arguments.get('stage')!=payload.get('stage')):
                raise PlanValidationError('ui_payload_mismatch','修改内容必须与用户提交的表单一致。','stage')
        # 操作由上层Agent解释；服务不再额外调用意图模型。
        # 版本、真实阶段编号、用户确认和来源仍由下方程序检查。
        if action in ('jump','edit_stage','insert_stage','ask','answer') and arguments.get('expected_revision') is None:
            raise PlanValidationError('revision_required','请先读取计划，填写 expected_revision。','expected_revision')
        identity = {'action': action, 'thread_id': thread_id, 'arguments': arguments}
        # 请求快照优先于工作区属性，防止其他会话准备资料时替换本轮依据要求。
        requirement = copy.deepcopy(dict(getattr(turn, 'document_requirement',
                                                 getattr(self.workspace, 'document_requirement', {})) or {}))
        if requirement:
            identity['document_requirement'] = requirement
        if turn is not None:
            identity['turn'] = {name: getattr(turn, name, '') for name in ('user_id', 'thread_id', 'message_id', 'original_text')}

        def save():
            """输入：闭包中的参数；返回：真实仓库回执；作用：在 once 锁内做版本检查与幂等提交。"""
            cached = self.repo.cached(thread_id, event_id)
            if cached:
                return cached  # 同一真实确认换工具调用键重试，仍不能多推进一个阶段。
            before = self.repo.snapshot(thread_id)
            session = copy.deepcopy(before['session'])
            current = _normalize(before['plan'])
            requested_id = arguments.get('plan_id', '')
            plan = _normalize(self.repo.read(requested_id)) if requested_id else current
            expected = arguments.get('expected_revision')
            grounded = (requirement.get('required') or arguments.get('analysis_id')
                        or (plan or {}).get('grounding') or (current or {}).get('grounding'))
            if action in ('begin', 'create') and not (current and current['status']=='collecting'):
                # 新计划有自己的依据；已有PDF计划不能迫使新的无关学习目标继续使用旧论文。
                grounded = requirement.get('required') or arguments.get('analysis_id')
            changed = True
            practice_link=None
            if action in ('begin', 'create'):
                reuse = action == 'create' and current and current['status'] == 'collecting'
                if requested_id and (not reuse or requested_id != current['plan_id']):
                    raise PlanValidationError('plan_already_exists',
                        'create 仅创建新草案或完成当前 collecting 计划。已有草案请按用户请求 revise 或 confirm。', 'plan_id')
                if reuse:
                    plan = current
                    self._version(plan, expected, grounded=bool(grounded))
                else:
                    self._version({'revision': 0}, expected, grounded=bool(grounded))
                    plan = {'plan_id': uuid4().hex, 'title': '', 'overall_goal': '', 'intake': {},
                            'status': 'collecting', 'stages': [], 'current_stage': 0, 'revision': 0, 'track_progress': True}
                for field in ('goal', 'background', 'schedule'):
                    if field in arguments and arguments[field] != '':
                        plan['intake'][field] = _text(arguments[field], field)
                plan.setdefault('completed_stage_ids',[])
                goal = _text(arguments.get('goal') or plan['intake'].get('goal', ''), '学习目标', required=action == 'create')
                named = requested_plan_title(policy_text(turn)) or plan.get('user_title', '')
                if named:
                    plan['user_title'] = named
                plan['overall_goal'], plan['title'] = goal, _text(named or arguments.get('title') or goal or '学习计划', '计划标题')
                tracking = arguments.get('track_progress')
                if tracking is not None:
                    if type(tracking) is not bool:
                        raise ValueError('track_progress 必须为 true 或 false')
                    plan['track_progress'] = tracking
                # 省略选项表示沿用收集时的偏好；只有全新计划才使用初始化的 True。
                if action == 'create':
                    if plan.get('question'):
                        raise PlanValidationError('question_pending','请先记录用户对当前问题的回答，再生成草案。','question_id')
                    if grounded:
                        self._ground(plan, arguments, turn, requirement)
                    else:
                        plan['stages'] = _stages(arguments.get('stages'))
                    plan.update(status='draft', current_stage=0,question=None)
            else:
                if not plan:
                    raise ValueError('当前没有学习计划，请先创建草案')
                self._version(plan, expected, grounded=bool(grounded))
                if action in ('confirm', 'advance', 'revise', 'update_intake','ask','answer','jump','edit_stage','insert_stage'):
                    if not current or current['plan_id'] != plan['plan_id']:
                        raise ValueError('请先用真实原文选择该计划，再修改或确认当前会话计划')
                if action in ('confirm', 'advance'):
                    self._authorize(action, turn, before, plan)
                if action in ('revise', 'update_intake') and grounded and expected is None:
                    raise PlanValidationError('revision_required', '修改文档计划需要 expected_revision，请先读取当前版本。', 'expected_revision')
                if action == 'update_intake':
                    if plan['status'] not in ('collecting', 'draft'):
                        raise ValueError('仅收集阶段或草案允许更新自述')
                    for field in ('goal', 'background', 'schedule'):
                        if field in arguments:
                            plan['intake'][field] = _text(arguments[field], field)
                    if 'goal' in arguments:
                        plan['overall_goal'] = plan['intake']['goal']
                elif action == 'revise':
                    if plan['status'] != 'draft':
                        raise ValueError('仅待确认草案可以修订，已执行计划保留历史')
                    if arguments.get('goal'):
                        plan['overall_goal'] = _text(arguments['goal'], '学习目标', required=True)
                        plan['intake']['goal'] = plan['overall_goal']
                    if arguments.get('title'):
                        plan['title'] = _text(arguments['title'], '计划标题', required=True)
                    if grounded:
                        self._ground(plan, arguments, turn, requirement)
                    elif 'stages' in arguments:
                        plan['stages'] = _stages(arguments['stages'])
                elif action == 'confirm':
                    if plan.get('question'):
                        raise PlanValidationError('question_pending','还有待澄清的问题，请先回答再确认计划。','question_id')
                    if plan['status'] != 'draft':
                        raise ValueError('只有待确认草案可以确认')
                    plan['status'] = 'active'
                elif action == 'use':
                    self._authorize(action, turn, before, plan)
                    changed = False
                elif action == 'advance':
                    if plan['status'] != 'active':
                        raise ValueError('请先确认计划草案，再确认完成阶段')
                    done=plan['completed_stage_ids']
                    identifier=plan['stages'][plan['current_stage']]['id']
                    if identifier not in done:done.append(identifier)
                    pending=[i for i,s in enumerate(plan['stages']) if s['id'] not in done]
                    forward=[i for i in pending if i>plan['current_stage']]
                    plan['current_stage'] = (forward or pending or [len(plan['stages'])])[0]
                    plan.pop('current_focus', None)
                    if plan['current_stage'] >= len(plan['stages']):
                        plan['status'] = 'completed'
                elif action in ('ask','answer'):
                    from .plan_changes import interview
                    interview(plan,session,action,arguments,turn)
                elif action in ('jump','edit_stage','insert_stage'):
                    from .plan_changes import mutate_stage
                    mutate_stage(plan,action,arguments,_stages)
                    if grounded and action in ('edit_stage','insert_stage'):
                        if action=='insert_stage':
                            for i,s in enumerate(plan['stages']):s['day']=i+1
                            plan['duration_days']=len(plan['stages'])
                        self.workspace.documents.validate_plan(plan['grounding']['analysis_id'],plan['stages'],plan['duration_days'],turn,{})
                        plan['grounding']['human_edited']=True
                elif action == 'link_practice':
                    practice_link=self._link(plan, arguments,turn)
                    changed = False
            if action in ('create','revise','edit_stage','insert_stage'):
                self._verify_new_note_links(plan,before.get('plan'),action)
            plan['goal'], plan['stage_index'] = plan['overall_goal'], plan['current_stage']
            if action != 'link_practice':
                session.update(plan_id=plan['plan_id'], mode='study', intake_active=int(bool(plan.get('question')) or plan['status'] == 'collecting'))
            result = {'saved': True, 'plan_id': plan['plan_id'], 'status': plan['status'], 'operation_fingerprint':operation_fingerprint,
                      'revision': plan['revision'] + int(changed), 'stage_index': plan['current_stage'],
                      'current_stage': plan['current_stage']}
            if action == 'confirm':
                result.update(session_plan_id=session['plan_id'], session_mode=session['mode'])
            if action in ('ask','answer'):result.update(question=copy.deepcopy(plan.get('question')),needs_user_input=action=='ask')
            if plan.get('grounding'):
                result.update(grounding=copy.deepcopy(plan['grounding']), duration_days=plan['duration_days'])
            if action == 'link_practice':
                result.update(archive_id=arguments.get('archive_id'), stage_id=plan['stages'][arguments['stage_index']]['id'])
            return self.repo.commit(thread_id, event_id, before, session, plan, result, changed=changed,practice_link=practice_link)

        # 会话编号可能自带冒号。先编码完整身份再哈希，不能让 thread/key 的分隔符发生碰撞。
        thread_scope = hashlib.sha256(json.dumps([thread_id], ensure_ascii=False).encode('utf-8')).hexdigest()
        return self.workspace.once('plan:' + thread_scope, key, identity, save)

    def _link(self, plan, arguments,turn):
        """输入：计划及显式练习/阶段编号；返回：无；作用：兼容旧关联，拒绝静默改写历史归属。"""
        index, archive_id = arguments.get('stage_index'), arguments.get('archive_id', '')
        if type(index) is not int or not 0 <= index < len(plan['stages']):
            raise ValueError('关联练习须提供有效的显式 stage_index 阶段编号')
        if plan['status'] not in ('active', 'completed'):
            raise ValueError('请先确认计划草案，再关联阶段练习')
        record=self.workspace.practice.read(archive_id)
        if not turn or record['thread_id']!=turn.thread_id:
            raise PlanValidationError('practice_scope','请在习题所属会话关联，不能替其他会话改写归属。','archive_id')
        with self.repo.connect() as db:
            existing = db.execute('SELECT plan_id,stage_index FROM study_plan_practices WHERE user_id=? AND archive_id=?',
                                  (self.repo.user_id, archive_id)).fetchone()
        if existing and (existing['plan_id'] != plan['plan_id'] or existing['stage_index'] != index):
            raise ValueError('练习已经绑定其他计划或阶段，不能重新关联')
        return {'archive_id':archive_id,'stage_index':index,'stage_id':plan['stages'][index]['id'],'message_id':turn.message_id}
