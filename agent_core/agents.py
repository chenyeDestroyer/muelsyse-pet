"""Deep Agents 专业执行器；主循环由 runtime 管理完成事件。"""
from agent_core.context import policy_text
import json
import os
import sys
import copy
import asyncio
from pathlib import PurePosixPath
from httpx import TimeoutException
from openai import APITimeoutError

from deepagents import create_deep_agent
from deepagents.backends import StateBackend
from deepagents.middleware.filesystem import FilesystemMiddleware, FilesystemPermission
from langchain.agents.middleware import AgentMiddleware
from langchain_core.messages import AIMessage, ToolMessage, HumanMessage
from .budget import BudgetedChatOpenAI as ChatOpenAI

from .tools import build_tools
from .roles import ROLE_SPECS  # 子 Agent 的说明和权限来源一致。
from .context import CURRENT_TURN, bind_turn, writes_forbidden, retrieval_policy  # 程序事实按并发任务隔离。
from .evidence import WRITE_ACTIONS, WRITE_TOOLS
from .permissions import TOOL_RESOURCES
from .evidence import query_observation, source_checks as collect_source_checks  # 读取事实由程序收集。
from .results import public_error
from .model_lifecycle import new_http_clients
from .context_assembly import state_message, ContextCapacityError, capacity_result
from .tool_repair import repair_guard, ToolRepairLimit
from .tool_repeat import ToolProgress, ToolStall, stalled_result
from .tool_protocol import ToolFormatFailure, batch_format_issue, replace_rejected_batch
from .write_recovery import practice_write_identity
from .tool_outcomes import classify, observation as operation_observation, goal_result
from .dispatch_recovery import read_only_delegation


PROMPTS = {name: spec['description'] + spec['guidance']  # 新角色不用再手动维护第二份职责文本。
           for name, spec in ROLE_SPECS.items()}


def _skill_graph_payload(manager, skill_ids, *, pin=False):
    """Return an isolated StateBackend payload for exactly these project Skills.

    The helper deliberately returns graph-factory options and invoke state as
    separate dictionaries: ``pinned_skills`` is runtime state in Deep Agents
    0.7.x and must never be passed to ``create_deep_agent``.
    """
    runtime = getattr(manager, 'skill_runtime', None)
    requested = list(dict.fromkeys(skill_ids or ()))
    if runtime is None or not requested:
        return {}, {}
    unknown = sorted(set(requested).difference(runtime.catalog_ids()))
    if unknown:
        raise ValueError('Skill 虚拟文件不在当前项目目录中：' + ','.join(unknown))
    active_versions = runtime.versions()
    inactive = sorted(set(requested).difference(active_versions))
    if pin and inactive:
        raise ValueError('固定到子任务前必须先激活 Skill：' + ','.join(inactive))
    versions = {
        skill_id: active_versions.get(skill_id) or runtime.registry.get(skill_id).content_sha256
        for skill_id in requested
    }
    files = runtime.registry.virtual_files(requested, expected_versions=versions)
    frozen = dict(getattr(manager, 'skill_virtual_hashes', {}))
    for skill_id, content_hash in versions.items():
        previous = frozen.get(skill_id)
        if previous and previous != content_hash:
            from .skill_runtime import SkillDriftError
            raise SkillDriftError(f'Skill 虚拟文件版本已漂移：{skill_id}')
        frozen[skill_id] = content_hash
    manager.skill_virtual_hashes = frozen
    allowed_paths = [f'/skills/project/{skill_id}/**' for skill_id in requested]
    permissions = [
        FilesystemPermission(operations=['read'], paths=allowed_paths, mode='allow'),
        FilesystemPermission(operations=['read'], paths=['/**'], mode='deny'),
        FilesystemPermission(operations=['write'], paths=['/**'], mode='deny'),
    ]
    factory = {
        'skills': ['/skills/project/'],
        'backend': StateBackend(),
        'permissions': permissions,
    }
    initial = {'files': files}
    if pin:
        initial['pinned_skills'] = requested
    return factory, initial


def final_model_message(result):
    response = getattr(result, 'model_response', result)
    messages = [response] if isinstance(response, AIMessage) else getattr(response, 'result', [])
    return next((item for item in reversed(messages) if isinstance(item, AIMessage)), None)


def model_trace_fields(result):
    """输入框架模型返回值；返回日志字段。只提取最终 AI 消息，不修改返回值。

    框架通常返回 ModelResponse，也允许 AIMessage 或 ExtendedModelResponse。
    只展示普通回答文本与工具申请，不展开 reasoning 等内部内容块。
    """
    message = final_model_message(result)
    if message is None:
        return {'response_available': False}  # 未识别不等于“模型没有申请工具”。
    content = message.content
    text = content if isinstance(content, str) else '\n'.join(
        block['text'] for block in content
        if isinstance(block, dict) and block.get('type') == 'text' and isinstance(block.get('text'), str))
    return {
        'response_available': True,
        'tool_calls': [{'id': call.get('id'), 'name': call.get('name'), 'args': call.get('args')}
                       for call in message.tool_calls],  # 申请不是执行；后续 tool_started 才表示执行开始。
        'invalid_tool_call_count': len(message.invalid_tool_calls),
        'response_preview': text[:2000],
        'response_truncated': len(text) > 2000,
        'usage': message.usage_metadata,
        'metadata': {key: value for key, value in message.response_metadata.items()
                     if key in ('model_name', 'model_provider', 'system_fingerprint', 'finish_reason')},
    }


class FrozenSummary(AgentMiddleware):
    @property
    def name(self):
        return 'SummarizationMiddleware'


def graph_middleware(scope, manager, factory=None):
    # Keep long messages inline in the scoped graph. File permissions match the skill backend.
    factory = factory or {}
    filesystem = FilesystemMiddleware(backend=factory.get('backend'), _permissions=factory.get('permissions'),
        tool_token_limit_before_evict=None, human_message_token_limit_before_evict=None)
    return [scope, FrozenSummary(), filesystem]


class DecisionLimit(RuntimeError):
    pass


class ScopedTools(AgentMiddleware): # 作用域空间管理器
    """输入允许的工具及日志回调；限制框架默认能力并记录每次实际执行。"""

    def __init__(self, tools, manager, task_id, actor=None, max_decisions=None):
        self.menu = None
        self.actor, self.max_decisions = actor, max_decisions
        self.allowed = {item.name for item in tools}
        self.skill_file_ids = set()
        self.skill_catalog_access = False
        self.tool_schemas = {item.name: item.get_input_schema() for item in tools if hasattr(item, 'get_input_schema')}
        self.turn_excluded_actions = {item.name: (getattr(item, 'metadata', None) or {}).get('turn_excluded_actions', ())
                                      for item in tools}
        self.role_actions = {item.name: item.metadata['role_actions'] for item in tools
                             if (getattr(item, 'metadata', None) or {}).get('role_actions')}
        from .tool_repeat import ExactReadRepeatGuard
        from .search_progress import SEARCH_RESULT_FIELDS, SearchProgress
        self.repeat_guard = ExactReadRepeatGuard()  # 每个子Agent执行作用域独立，其他任务不清空这里的计数。
        self.search_progress = {name: SearchProgress(name) for name in SEARCH_RESULT_FIELDS if name in self.allowed}
        self.manager, self.task_id = manager, task_id
        self.receipts = []
        self.observations = []  # 每次真实读取的来源和状态；不从最终摘要补造证据。
        self.write_errors = []  # 尚未被同类实际成功写入修复的错误，不能被最终摘要掩盖。
        self.tool_errors = {}  # 同一读取参数或同一写入目标成功重试可解除；摘要不能解除错误。
        self.operation_outcomes = {}  # 调用事实与异常账本分开；预期否定结果不自动生成修复义务。
        self.role_routes = []  # 兼容历史错误字段；现在只作反馈，程序不再据此自动改派。
        self.gap_attempts = {}  # 真实工具失败请求，保留参数和结构化原因。
        self.successful_operations = {}  # 真实成功操作，用于核验主模型补派结果。
        self.reported_gaps = {}  # 子模型主动报告未完成项，不需要故意调用无权限工具。
        self.submitted_result = None  # 真实调用submit_task_result后才产生，不从自然语言猜测。
        self.handoff_nudged = False  # 未交卷时仅提醒一次，避免为格式无限调用模型。
        self.recovered_errors = []  # 兼容旧结果字段；预期拒绝不再建立或清除修复义务。
        self.progress = ToolProgress()
        self.model_step = 0  # 本子任务内的模型调用次数，与主 Agent 的 step 分开计数。
        from .durable import CURRENT_JOB
        self.durable = CURRENT_JOB.get()
        self.lane = task_id or actor or 'single'
        revision = getattr(manager, 'tasks', {}).get(task_id, {}).get('revision', 1)
        if revision > 1:
            # The worker can see historical receipts, but only this revision may satisfy its new assignment.
            self.lane = f'{self.lane}/revision/{revision}'
        if self.durable:
            for item in self.durable.lane_receipts(self.lane):
                try:
                    from langchain_core.messages import messages_from_dict
                    message = messages_from_dict([item['message']])[0]
                    payload = json.loads(message.content)
                except (ValueError, TypeError):
                    continue
                from .tool_policy import result_failure
                failed, _ = result_failure(message)
                call = {'name':item['name'], 'args':item.get('original_args', item['args']), 'id':message.tool_call_id}
                failed = failed or classify(call, payload, failed)['blocks_completion']
                if item['name'] in self.search_progress and not failed:
                    self.search_progress[item['name']].observe_receipt(payload)
                saved = isinstance(payload, dict) and payload.get('saved') is True and not failed
                if saved:
                    self.receipts.append(payload)
                self._observe(item['name'], item['args'], payload, getattr(message, 'status', 'success'))
                call = {'name': item['name'], 'args': item.get('original_args', item['args']),
                        'id': message.tool_call_id}
                self._tool_outcome(call, failed, payload)
                self._write_outcome(call, failed, payload)

    def enable_skill_files(self, skill_ids, *, catalog=False):
        """Expose only Deep Agents' read_file tool for validated virtual Skills."""
        runtime = getattr(self.manager, 'skill_runtime', None)
        if runtime is None:
            raise ValueError('当前请求未启用 Agent Skills')
        requested = set(skill_ids or ())
        if not requested or not requested.issubset(set(runtime.catalog_ids())):
            raise ValueError('Skill 文件范围不属于当前项目目录')
        self.skill_file_ids = requested
        self.skill_catalog_access = bool(catalog)
        self.allowed.add('read_file')
        if self.menu is not None:
            self.menu.active.add('read_file')

    def authorize_skill_read(self, file_path):
        """Validate a virtual read and activate single-Agent Skills on first use."""
        if not isinstance(file_path, str) or not file_path.startswith('/'):
            raise ValueError('read_file 只允许绝对的 Skill 虚拟路径')
        normalized = PurePosixPath(file_path.replace('\\', '/'))
        parts = normalized.parts
        if '..' in parts or len(parts) < 5 or parts[:3] != ('/', 'skills', 'project'):
            raise ValueError('read_file 只允许当前 Skill 虚拟目录')
        skill_id = parts[3]
        if skill_id not in self.skill_file_ids:
            raise ValueError('read_file 路径不在本任务允许的 Skill 中')
        relative = PurePosixPath(*parts[4:]).as_posix()
        if not relative or relative == '.':
            raise ValueError('read_file 必须指向 Skill 文件')
        runtime = getattr(self.manager, 'skill_runtime', None)
        if runtime is None:
            raise ValueError('当前请求未启用 Agent Skills')
        if skill_id not in runtime.active_ids():
            if not self.skill_catalog_access or relative != 'SKILL.md':
                raise ValueError('读取 Skill 资源前必须先读取并激活 SKILL.md')
            expected = getattr(self.manager, 'skill_virtual_hashes', {}).get(skill_id)
            receipt = runtime.activate(skill_id, 'catalog_read', expected_hash=expected)
            self.manager.log('skill_activated', skill_id=receipt['skill_id'], version=receipt['version'],
                             content_sha256=receipt['content_sha256'], activated_step=receipt['activated_step'],
                             reason='catalog_read')
        elif relative != 'SKILL.md':
            runtime.read_resource(skill_id, relative)  # Recheck ownership and active package hash.
        expected = getattr(self.manager, 'skill_virtual_hashes', {}).get(skill_id)
        current = runtime.versions().get(skill_id)
        if expected and current != expected:
            from .skill_runtime import SkillDriftError
            raise SkillDriftError(f'Skill 虚拟文件版本已漂移：{skill_id}')
        return {'skill_id': skill_id, 'path': relative, 'content_sha256': current}

    def _tool_outcome(self, call, failed, payload=None):
        """输入真实调用和错误标记；维护未修复工具错误，不把无结果等同于执行失败。"""
        from .task_gaps import remember_attempt
        failed = failed or classify(call, payload, failed)['blocks_completion']
        remember_attempt(self, call, failed, payload)
        if call['name'] == 'submit_task_result':
            if failed:
                self.tool_errors['submit_task_result'] = public_error('invalid_task_report', tool='submit_task_result')
            else:
                self.tool_errors.pop('submit_task_result', None)
            return  # 交卷格式修正不代表业务操作被重做。
        outcome = operation_observation(call, payload, failed)
        if outcome['outcome']=='saved' or outcome.get('reason_code') in ('intent_needs_clarification','write_forbidden'):
            from .dispatch_recovery import authorization_key
            outcome['authorization_key']=authorization_key(call,CURRENT_TURN.get())
        if payload is not None or failed:
            # 兼容写入恢复器清理状态的内部调用；它没有实际执行，不能改写原调用事实。
            self.operation_outcomes[call.get('id') or json.dumps(call, ensure_ascii=False, sort_keys=True)] = {
                **{key:value for key,value in outcome.items() if key != 'blocks_completion'},
                'task_id':self.task_id}
        if failed and not outcome['blocks_completion']:
            # 保留真实否定反馈；它不是一项必须通过重试消除的用户要求。
            self.manager.log('tool_observation', task_id=self.task_id,
                agent=self.actor or self.manager.tasks.get(self.task_id, {}).get('agent', 'specialist'), **outcome)
            return
        arguments = call.get('args', {})
        if call['name'] in WRITE_TOOLS or arguments.get('action') in WRITE_ACTIONS:
            # 修正正文、阶段字段或版本后仍是同一次写入，不能把已修复错误永久留在状态里。
            arguments = {key: arguments.get(key, '') for key in
                         ('action', 'archive_id', 'plan_id', 'note_id', 'event_id',
                          'filename', 'document_id', 'memory_id', 'task_id', 'key', 'operation_key')}
            if call['name']=='study_plan' and call.get('args',{}).get('action')=='ask':
                arguments.update({k:call['args'].get(k) for k in ('field','question','options')})
            if call['name']=='study_plan' and call.get('args',{}).get('action') in ('edit_stage','insert_stage','jump'):
                arguments.update({k:call['args'].get(k) for k in ('stage_id','stage_index')})
            if call['name']=='learning_records' and call.get('args',{}).get('action')=='record':
                arguments.update({k:call['args'].get(k, default) for k,default in (('topic',''),('status','learning'),('detail',''))})
            if call['name'] == 'practice_records' and call.get('args', {}).get('action') == 'create':
                arguments.update(practice_write_identity(call['args']))
        identity = json.dumps({'name': call['name'], 'args': arguments},
                              ensure_ascii=False, sort_keys=True)
        if failed:
            self.tool_errors[identity] = public_error('tool_failed', tool=call['name'])
            from .role_recovery import route_request
            actor = self.actor or self.manager.tasks.get(self.task_id,{}).get('agent')
            route = route_request(call,payload,actor)
            if route:
                if route not in self.role_routes:
                    self.role_routes.append(route)
                self.tool_errors[identity] = public_error('record_role_mismatch',tool=call['name'],
                    route_id=route['route_id'],required_owner=route['required_owner'],
                    resource_type=route['arguments']['resource_type'])
            from .task_gaps import request_of, fingerprint
            request = request_of(call['name'], call.get('args', {}))
            self.tool_errors[identity].update(self.gap_attempts.get(fingerprint(request), {}))
            self.tool_errors[identity]['request'] = request
        else:
            self.tool_errors.pop(identity, None)

    def _write_outcome(self, call, failed, payload=None):
        """输入：工具调用与失败标记。返回：无。作用：记录未解决写错误，成功重试清除同业务目标错误。"""
        arguments = call.get('args', {})
        if call['name'] not in WRITE_TOOLS and arguments.get('action') not in WRITE_ACTIONS:
            return
        if failed and payload is not None and not classify(call, payload, True)['blocks_completion']:
            return  # 已确认写前拒绝无副作用；结果另列，不冒充已保存。
        identity = {key: arguments.get(key, '') for key in ('action', 'archive_id', 'plan_id', 'note_id', 'event_id', 'filename', 'document_id', 'memory_id', 'task_id', 'key')}
        if call['name']=='study_plan' and arguments.get('action')=='ask':
            identity.update({k:arguments.get(k) for k in ('field','question','options')})
        if call['name']=='study_plan' and arguments.get('action') in ('edit_stage','insert_stage','jump'):
            identity.update({k:arguments.get(k) for k in ('stage_id','stage_index')})
        if call['name'] == 'practice_records' and arguments.get('action') == 'create':
            identity.update(practice_write_identity(arguments))
        if call['name']=='learning_records' and arguments.get('action')=='record':
            identity.update({k:arguments.get(k, default) for k,default in (('topic',''),('status','learning'),('detail',''))})
        item = {'tool': call['name'], **identity}
        self.write_errors = [old for old in self.write_errors if old != item]
        if failed:
            self.write_errors.append(item)

    def source_checks(self):
        """传入：无。返回：本子任务对各数据源的实际查询状态。

        作用：让主 Agent 看到未查询、未启用、失败和成功查询的区别，而非只接收摘要。
        """
        checks = collect_source_checks(self.allowed, self.observations)
        context = getattr(self.manager, 'context', None)
        reused = context.reused_knowledge(self.task_id) if hasattr(context, 'reused_knowledge') else []
        if reused:
            checks['knowledge']['reused_sources'] = reused
            if checks['knowledge']['status'] == 'not_queried':
                checks['knowledge']['status'] = 'reused'
        for receipt in context.reused_tool_bodies(self.task_id) if hasattr(context, 'reused_tool_bodies') else []:
            check = checks[receipt['source']]
            check.setdefault('reused_sources', []).append(receipt)
            if check['status'] == 'not_queried':
                check['status'] = 'reused'
        return checks

    def _observe(self, name, arguments, payload, status='success', tool_call_id=''):
        """传入：工具名、真实参数、结果、执行状态。返回：新增的读取证据或 None。

        作用：写入留在 receipts；查询证据单独收集，笔记搜索不影响学习库是否被查询。
        """
        observation = query_observation(name, arguments, payload, status)  # 仅接受实际工具结果。
        if observation is not None:
            self.observations.append(observation)  # 保留 action/scope，防止把局部空查询说成整个来源为空。
            if getattr(self.manager, 'context', None):
                self.manager.context.tool_result({'name': name, 'args': arguments, 'id': tool_call_id},
                    payload if isinstance(payload, dict) else {}, status, self.task_id)
        task = self.manager.tasks.get(self.task_id)
        if task is not None:
            # 子循环之后超时/异常时，任务管理器仍可带回已提交回执和已查询证据。
            task['partial_result'] = {'receipts':copy.deepcopy(self.receipts),
                'source_checks':self.source_checks(), 'write_errors':copy.deepcopy(self.write_errors),
                'successful_operations':list(self.successful_operations.values()),
                'operation_outcomes':list(self.operation_outcomes.values())}
        return observation

    async def awrap_model_call(self, request, handler, *, format_retry=False):
        """调用模型前仅保留本 Agent 的业务工具，隐藏默认文件系统及递归委派。"""
        repair_guard(self.manager).check()
        if self.durable:
            await self.durable.control.boundary()
        if self.submitted_result is not None:
            from langchain.agents.middleware.types import ModelResponse
            return ModelResponse(result=[AIMessage(content=self.submitted_result['summary'])])
        waiting=next((r for r in reversed(self.receipts) if r.get('needs_user_input') and r.get('question')),None)
        if waiting:
            # 已保存问题就是本子任务的交付；无需再花一次模型调用决定是否等待。
            from langchain.agents.middleware.types import ModelResponse
            question=waiting['question']
            self.submitted_result = {'summary':'问题与选项已保存，等待用户回答。', 'completion':'awaiting_user', 'gaps':[]}
            self.manager.log('plan_question_waiting',task_id=self.task_id,plan_id=waiting['plan_id'],question_id=question['id'])
            return ModelResponse(result=[AIMessage(content='问题与选项已保存，等待用户回答。请向用户展示问题，不再推进计划：\n'+
                json.dumps(question,ensure_ascii=False))])
        self.progress.observe_messages(request.messages)
        tools = [item for item in request.tools if getattr(item, 'name', None) in self.allowed]
        closing = ('submit_task_result' in self.allowed and (
            any(e.get('code') in ('record_role_mismatch', 'tool_not_allowed') for e in self.tool_errors.values())
            or (self.max_decisions is not None and self.model_step >= self.max_decisions - 1)))
        if closing:
            # 已碰到明确能力边界或只剩最后一次调用：留出交卷机会，交主模型重新分工。
            # 不替主模型选角色、不生成业务工具调用。
            tools = [item for item in tools if item.name == 'submit_task_result']
            request = request.override(messages=[*request.messages, HumanMessage(content=
                '程序交接边界：本角色遇到能力限制或已到最后一次决策。请仅用submit_task_result交卷，'
                '保留已经完成的事实，逐项报告尚未完成部分；由主Agent决定后续，不再尝试新的业务调用。')])
        turn = CURRENT_TURN.get()
        policy = retrieval_policy(policy_text(turn))
        web_progress = self.search_progress.get('web_search')
        if not policy['web_search_allowed'] or (web_progress and web_progress.stopped):
            tools = [item for item in tools if item.name != 'web_search']  # 本轮不给菜单；工具本身仍会再次检查。
        if self.menu:
            tools = self.menu.select(tools)
        role = self.actor or getattr(self.manager, 'tasks', {}).get(self.task_id, {}).get('agent', 'specialist')
        if self.max_decisions is not None and self.model_step >= self.max_decisions:
            raise DecisionLimit('Agent decision limit reached')
        self.model_step += 1
        identity = {'agent': role, 'actor_kind': self.actor or 'specialist', 'task_id': self.task_id,
                    'step': self.model_step}  # 先固定本次编号，开始与结束使用同一个编号。
        self.manager.log('model_started', **identity, message_count=len(getattr(request, 'messages', [])),
                         available_tools=sorted(item.name for item in tools),
                         retrieval_policy=policy)  # 实际提供的工具目录，不是角色可能拥有的全部权限。
        from .skill_metrics import CURRENT_MODEL_SKILL_METADATA, model_skill_metadata
        frozen_skill_metadata = model_skill_metadata(
            self.manager, phase='single' if self.actor == 'single' else role,
            task_id=None if self.actor == 'single' else self.task_id)
        skill_token = CURRENT_MODEL_SKILL_METADATA.set(frozen_skill_metadata)
        try:
            model_messages = request.messages
            if getattr(self.manager, 'context', None):
                model_messages = await self.manager.context.prepare_model_input(request.messages, model=request.model,
                    actor=role, step=self.model_step,
                    task_id=self.task_id, tools=tools, system=request.system_message,
                    query=getattr(self.manager, 'tasks', {}).get(self.task_id, {}).get('task', ''))
            prepared = request.override(tools=tools, messages=model_messages)
            try:
                result = await handler(prepared)
            except (APITimeoutError, TimeoutException, TimeoutError) as error:
                task = getattr(self.manager, 'tasks', {}).get(self.task_id, {})
                if (self.model_step != 1 or self.actor == 'single' or self.operation_outcomes
                        or self.receipts or task.get('partial_result') or not read_only_delegation(task)):
                    raise
                if self.durable:
                    await self.durable.control.boundary()
                self.manager.log('model_inference_retry', **identity, attempt=2, error_type=type(error).__name__,
                                 reason='first_read_inference_timed_out')
                result = await handler(prepared)
            if self.durable:
                await self.durable.control.boundary()
        except asyncio.CancelledError:
            self.manager.log('model_cancelled', **identity)
            raise
        except Exception as error:
            self.manager.log('model_failed', **identity, error_type=type(error).__name__)
            raise  # 记录不吞掉失败，仍交给任务管理器处理。
        finally:
            CURRENT_MODEL_SKILL_METADATA.reset(skill_token)
        fields = model_trace_fields(result)
        self.manager.log('model_finished', **identity, **fields)
        reply = final_model_message(result)
        issue = batch_format_issue(reply) if reply is not None else None
        if format_retry and (issue or reply is None or not reply.tool_calls):
            reason = issue or 'no_corrected_call'
            self.manager.log('tool_call_repair_exhausted', **identity, reason=reason)
            raise ToolFormatFailure(reason)
        if issue:
            follow = list(request.messages)
            replace_rejected_batch(follow, reply, issue)
            self.manager.log('tool_call_repair_requested', **identity, reason=issue,
                             rejected_calls=len(reply.tool_calls) + len(reply.invalid_tool_calls))
            return await self.awrap_model_call(request.override(messages=follow), handler, format_retry=True)
        self.submit_allowed = len(fields.get('tool_calls', [])) == 1
        if ('submit_task_result' in self.allowed and fields.get('response_available')
                and not fields.get('tool_calls') and self.submitted_result is None and not self.handoff_nudged):
            self.handoff_nudged = True
            # 本次正文没有正式交卷。让真实模型补一次结构化提交；每次调用仍单独记账。
            follow = list(request.messages) + [reply,
                HumanMessage(content='程序尚未收到结构化交卷。请调用submit_task_result，summary保留已完成成果，'
                    'completion说明是否完成当前委派，gaps列出尚未完成部分。不能只在文字里声称报告过；不得重做已完成操作。')]
            return await self.awrap_model_call(request.override(messages=follow), handler)
        return result

    async def awrap_tool_call(self, request, handler):
        if self.durable:
            await self.durable.control.boundary()
        """执行前再次白名单检查；返回安全错误回执或真实工具结果。"""
        repair_guard(self.manager).check()
        call = request.tool_call
        name = call['name']
        from .tool_contracts import normalize_model_tool_call
        normalized = normalize_model_tool_call(call)
        if normalized is not call:
            for field, value in call['args'].items():
                if field not in normalized['args'] or normalized['args'][field] != value:
                    self.manager.log('tool_argument_normalized', task_id=self.task_id, tool=name,
                                     tool_call_id=call.get('id'), field=field,
                                     conversion='numeric_string' if field in normalized['args'] else 'omit_empty_filter')
            call = normalized
            request = request.override(tool_call=call)
        identity = {'task_id': self.task_id, 'tool_call_id': call.get('id'),
                    'agent': self.actor or getattr(self.manager, 'tasks', {}).get(self.task_id, {}).get('agent', 'specialist')}
        from companion_harness.document_errors import error_feedback
        if name == 'read_file':
            try:
                skill_read = self.authorize_skill_read(call.get('args', {}).get('file_path'))
            except (ValueError, TypeError) as error:
                payload = error_feedback({'code':'skill_file_forbidden', 'message':str(error)},
                                         tool=name, execution_state='not_started')
                self._tool_outcome(call, True, payload)
                self.manager.log('tool_blocked', **identity, tool=name, status='blocked',
                                 reason='skill_file_forbidden', feedback=payload,
                                 operation_outcome=self.operation_outcomes.get(call.get('id')))
                return ToolMessage(content=json.dumps(payload, ensure_ascii=False),
                                   tool_call_id=call['id'], status='error')
        turn = CURRENT_TURN.get()
        action = call.get('args', {}).get('action', 'delete' if name == 'note_delete' else 'create')
        resource = TOOL_RESOURCES.get(name, '*')
        if turn is not None and writes_forbidden(policy_text(turn), resource, action) and (name in WRITE_TOOLS or call.get('args', {}).get('action') in WRITE_ACTIONS):
            payload = error_feedback({'code': 'write_forbidden',
                'message': f'用户本轮限制了{resource}/{action}写入，未执行；不要将该限制扩大到其他资源。',
                'resource': resource, 'action': action}, tool=name, execution_state='not_started')
            self._tool_outcome(call, True, payload)
            self._write_outcome(call, True, payload)
            self.manager.log('tool_blocked', **identity, tool=name, arguments=call.get('args', {}),
                status='blocked', resource=resource, action=action, operation_outcome=self.operation_outcomes.get(call.get('id')))
            return ToolMessage(content=json.dumps(payload, ensure_ascii=False), tool_call_id=call['id'], status='error')
        if self.menu and name not in self.menu.offered:
            payload = error_feedback({'code':'tool_not_visible',
                'message':'本轮未展示此工具。请先用 activate_tools 选择有权限的能力组。'},
                tool=name, execution_state='not_started')
            self._tool_outcome(call, True, payload)
            self.manager.log('tool_blocked', **identity, tool=name, status='blocked',
                             reason='tool_not_visible', feedback=payload,
                             operation_outcome=self.operation_outcomes.get(call.get('id')))
            return ToolMessage(content=json.dumps(payload, ensure_ascii=False), tool_call_id=call['id'], status='error')
        if name not in self.allowed:
            payload = {'query_status': 'unavailable', 'error': {'code':'tool_not_allowed',
                'message': '当前角色没有该工具；尚未查询该数据源，请主 Agent 按角色目录重新委派'}}
            payload = error_feedback(payload['error'], tool=name, execution_state='not_started', query_status='unavailable')
            self._tool_outcome(call, True, payload)
            self.manager.log('tool_blocked', **identity, tool=name, status='blocked', reason='tool_not_allowed',
                             operation_outcome=self.operation_outcomes.get(call.get('id')))
            self._observe(name, call.get('args', {}), payload)  # 能力不足不产生 empty 查询结果。
            return ToolMessage(content=json.dumps(payload, ensure_ascii=False), tool_call_id=call['id'], status='error')
        self.manager.log('tool_started', **identity, tool=name, arguments=call.get('args', {}))
        pre_execution = True
        try:
            if name == 'record_search' and identity['agent'] in ('learning', 'practice'):
                from record_sources import RecordSearchError, OWNERS
                resource_type = call.get('args', {}).get('resource_type')
                if isinstance(resource_type, str) and resource_type in OWNERS and OWNERS[resource_type] != identity['agent']:
                    # 即使模型绕过收窄后的schema，仍返回可交给现有角色恢复器的结构化错误。
                    raise RecordSearchError('record_role_mismatch', '当前角色不能查询此类型；交由required_owner处理。',
                        resource_type=resource_type, required_owner=OWNERS[resource_type])
            if name in self.tool_schemas:
                # 框架默认会把ValidationError转成含原始参数的文本；先校验以走安全结构化反馈。
                schema = self.tool_schemas[name]
                if action in self.turn_excluded_actions.get(name, ()):
                    from typing import get_args
                    from companion_harness.document_errors import DocumentError
                    raise DocumentError('task_tool_not_granted', '本轮用户指令未授权这个动作。按真实回执报告授权范围内的工作；此动作无需补派。',
                                        field='action', allowed_actions=list(get_args(schema.model_fields['action'].annotation)),
                                        restriction='current_user_request', excluded_actions=[action], execution_state='not_started')
                if name in self.role_actions and call.get('args', {}).get('action') in self.role_actions[name]:
                    from typing import get_args
                    allowed = get_args(schema.model_fields['action'].annotation)
                    if action not in allowed:
                        from companion_harness.document_errors import DocumentError
                        raise DocumentError('task_tool_not_granted',
                            '本次委派的工具菜单不包含该动作。若交付确实依赖它，向主 Agent 交回所需动作和原因。',
                            field='action', allowed_actions=list(allowed), execution_state='not_started')
                schema.model_validate(call.get('args', {}))
            repeat_feedback = self.repeat_guard.admit(name, call.get('args', {}))
            if repeat_feedback is not None:
                self._tool_outcome(call, True, repeat_feedback)
                self.manager.log('tool_blocked', **identity, tool=name, status='blocked',
                                 reason='exact_tool_repeat_limit', feedback=repeat_feedback,
                                 operation_outcome=self.operation_outcomes.get(call.get('id')))
                # 拦截的是新请求，不抹掉之前已经取得的读取证据，也不假装查到空结果。
                return ToolMessage(content=json.dumps(repeat_feedback, ensure_ascii=False),
                                   tool_call_id=call['id'], status='error')
            if name == 'save_practice_note':
                dependency = self.manager.resolve_copy_dependency(self.task_id, call.get('args', {}).get('archive_id'))
                if dependency:
                    sources = {r.get('archive_id') for r in self.manager.dependency(dependency) if r.get('archive_id')}
                    if call.get('args', {}).get('archive_id') not in sources:
                        raise ValueError('复制来源不属于前置任务的真实保存回执；请使用程序提供的archive_id')
            from .tool_catalog import CURRENT_ACTOR
            token = CURRENT_ACTOR.set(identity['agent'])
            from .skill_metrics import CURRENT_MODEL_SKILL_METADATA, model_skill_metadata
            tool_skill_metadata = model_skill_metadata(
                self.manager, phase='single' if self.actor == 'single' else identity['agent'],
                task_id=None if self.actor == 'single' else self.task_id)
            skill_token = CURRENT_MODEL_SKILL_METADATA.set(tool_skill_metadata)
            try:
                from .tool_policy import execute_tool
                def retry(event):self.manager.log('tool_retry',agent=identity['agent'],task_id=self.task_id,**event)
                async def invoke_handler(req):
                    if name.startswith(('mcp_r_', 'mcp_w_')):
                        from .mcp_tools import executing
                        with executing(self.manager, identity['agent'], self.task_id, call['id']):
                            return await handler(req)
                    if name in self.search_progress:
                        return await self.search_progress[name].run(req, handler)
                    # 仅合并同轮相同笔记的重叠读取；各调用仍先经过角色菜单和参数校验。
                    flight = getattr(self.manager, 'read_flights', None)
                    if name != 'read_note' or flight is None:
                        return await handler(req)
                    from .tool_repeat import note_stamp
                    workspace = getattr(self.manager, 'workspace', None)
                    note_id = call.get('args', {}).get('note_id')
                    stamp = note_stamp(workspace, note_id)
                    if stamp is None:
                        return await handler(req)
                    key = (getattr(self.manager, 'request_id', ''), self.manager.read_generation,
                           stamp, json.dumps(call.get('args', {}), sort_keys=True, ensure_ascii=False))
                    message, shared = await flight.run(key, lambda: handler(req))
                    if shared:
                        if note_stamp(workspace, note_id) != stamp:
                            return await handler(req)
                        self.manager.log('tool_read_shared', **identity, tool=name)
                        message = message.model_copy(update={'tool_call_id': call['id']})
                    return message
                pre_execution = False
                result = (await self.durable.tool(request,invoke_handler,self.lane,on_retry=retry) if self.durable
                          else await execute_tool(call,lambda:invoke_handler(request),on_retry=retry))
            finally:
                try:
                    CURRENT_MODEL_SKILL_METADATA.reset(skill_token)
                finally:
                    CURRENT_ACTOR.reset(token)
            content = getattr(result, 'content', '')
            try:
                payload = json.loads(content) if isinstance(content, str) else content
            except (TypeError, ValueError):
                payload = {'text': str(content)}
            from .tool_policy import result_failure
            failed, _ = result_failure(result)
            if failed:
                # 工具也可能直接返回不可用/失败而不抛异常，统一进入相同回执协议。
                original = dict(payload) if isinstance(payload, dict) else {}
                detail = original.pop('error', None)
                state = original.pop('execution_state', 'unknown')
                original.pop('tool', None)
                if not isinstance(detail, dict):
                    original.pop('text', None)
                    original.pop('message', None)
                    detail = {'code': 'tool_unavailable' if original.get('query_status') == 'unavailable' else 'tool_execution_failed',
                              'message': '当前工具未取得可用结果，请检查能力与来源状态；不要冒称完成或盲目重复写入。'}
                payload = error_feedback(detail, tool=name, execution_state=state, **original)
                content = json.dumps(payload, ensure_ascii=False)
                result = result.model_copy(update={'content': content, 'status': 'error'}) if hasattr(result, 'model_copy') else ToolMessage(
                    content=content, tool_call_id=call['id'], status='error')
            failed = failed or classify(call, payload, failed)['blocks_completion']
            if name == 'read_file' and not failed:
                item = getattr(self.manager, 'tasks', {}).get(self.task_id, {})
                if skill_read['path'] == 'SKILL.md':
                    item.setdefault('read_skill_versions', {})[skill_read['skill_id']] = skill_read['content_sha256']
                self.manager.log('skill_file_read', **identity, **skill_read)
            saved = isinstance(payload, dict) and payload.get('saved') is True and not failed
            # 保存真实工具回执而不是只相信模型最终声称；正文仍留在子上下文。
            if saved:
                self.receipts.append(payload)
            # 评测只额外记录成功读取的笔记编号；不写正文、提示词或模型密钥。
            status = getattr(result, 'status', 'success')
            repair_guard(self.manager).observe(call, payload, failed)
            self._tool_outcome(call, failed, payload)
            is_write = name in WRITE_TOOLS or call.get('args', {}).get('action') in WRITE_ACTIONS
            self._write_outcome(call, failed or (is_write and not saved), payload)
            observation = self._observe(name, call.get('args', {}), payload, status, call.get('id', ''))  # 真记录可随证据返回。
            source_id = (call.get('args', {}).get('note_id')
                         if name == 'read_note' and status == 'success' else None)
            self.manager.log('tool_finished', **identity, tool=name,
                             status=status,
                             **({'search_progress': payload['search_progress']} if name in self.search_progress and 'search_progress' in payload else {}),
                             result_preview=str(content)[:2500],
                             operation_outcome=self.operation_outcomes.get(call.get('id')),
                             source_ids=([str(hit.get('document_id')) for hit in payload.get('matches', []) if isinstance(hit, dict) and hit.get('document_id')] if isinstance(payload, dict) else []),
                             **({key: observation[key] for key in ('source', 'action', 'query_status', 'count')
                                 if key in observation} if observation else {}),  # 控制台直接显示来源和命中数。
                             **({'source_id': source_id} if source_id else {}))
            return result
        except Exception as error:
            from companion_harness.jobs import JobConflict
            from .budget import BudgetExceeded
            if isinstance(error, (JobConflict, ToolRepairLimit, BudgetExceeded)):
                raise  # Unknown effects/conflicts must stop the graph, not become a model retry loop.
            from companion_harness.document_errors import tool_error
            feedback = tool_error(error, tool=name, pre_execution=pre_execution)
            from pydantic import ValidationError
            if isinstance(error, ValidationError) and not pre_execution:
                # 工具已进入执行：内部数据校验失败属于执行故障，不能伪装成模型输入被入口拒绝。
                feedback = error_feedback({'code':'tool_execution_failed',
                    'message':'工具内部数据校验失败，执行结果尚未确认；写入须核对实际成果。'},
                    tool=name, execution_state='unknown', error_type='ValidationError')
            from .tool_policy import known_rejection
            if known_rejection(name, error=error):
                feedback['execution_state'] = 'not_started'
                feedback['error']['category'] = 'rejected'  # 已有明确写前校验契约，任意ValueError不走此分支。
            self._tool_outcome(call,True,feedback)  # 保留 required_owner 等结构字段，不能降成通用失败。
            self._write_outcome(call, True, feedback)
            self._observe(name, call.get('args', {}), feedback, 'error', call.get('id', ''))
            category = classify(call, feedback, True)
            self.manager.log('tool_failed' if category['blocks_completion'] else 'tool_rejected',
                             **identity, tool=name, error_type=type(error).__name__, **category,
                             operation_outcome=self.operation_outcomes.get(call.get('id')))
            repair_guard(self.manager).observe(call, feedback, True)
            self.manager.log('tool_error_feedback', **identity, tool=name, feedback=feedback)
            message = ToolMessage(content=json.dumps(feedback, ensure_ascii=False),
                tool_call_id=call['id'], status='error')
            if self.durable:
                from .tool_policy import known_rejection
                self.durable.tool_error(call, self.lane, message,rejected=known_rejection(name,error=error))
            return message


def load_model(vision=False): # 把模型理解成人，与人远程对话还要装配电话配件，比如电话号码等，这就是客户端
    """读取项目现有配置创建客户端；不输出密钥，不在此发起模型请求。"""
    from settings_store import load_settings_environment # settings_store 保存了大量本地内容
    load_settings_environment()
    if vision:
        from vision_config import resolve_vision_config
        config=resolve_vision_config()
        name,key,base=config['model'],config['api_key'],config['base_url']
    else:
        name,key,base=(os.getenv('OPENAI_MODEL'),os.getenv('OPENAI_API_KEY'),os.getenv('OPENAI_BASE_URL'))
    if not name or not key:
        raise ValueError('请在项目设置或 .env 中配置模型名和密钥')
    http_client, http_async_client = new_http_clients()  # 不借用依赖库跨 asyncio.run 缓存的连接池。
    from .usage import UsageCallback
    from .model_fallback import ServiceFallbackChatOpenAI,configure_fallback
    client=ChatOpenAI if vision else ServiceFallbackChatOpenAI
    model=client(model=name, api_key=key, base_url=base or None, timeout=25, max_retries=0,
                      callbacks=[UsageCallback(model=name, provider='openai_compatible')], stream_usage=True,
                      http_client=http_client, http_async_client=http_async_client,
                      openai_proxy='',  # 代理已在上面的客户端处理，避免重复注入。
                      default_headers={'Accept-Encoding': 'identity'}) # 返回客户端对象
    return model if vision else configure_fallback(model)

##  创建一个工人对象，包含给工人的工具以及派单操作app，以及工作地点等等，但需要注意，最终返回的是打工这个动作的函数
def make_runner(model, workspace, manager, web=False, vision=False, semantic=False, extra_tools=None, instructions='', role_policies=None):
    """创建子任务执行函数；每次委派创建独立图状态与 middleware，模型客户端可复用。"""
    manager.workspace = workspace  # 主循环据此自动读取计划、原文、会话及待同步事件。
    if getattr(workspace, 'project_id', None) and getattr(workspace, 'thread_id', None):
        from .task_threads import TaskThreads
        manager.task_threads = TaskThreads(workspace)
    from .tool_catalog import build_tool_catalog
    groups = build_tool_catalog(workspace, web=web, vision=vision, semantic=semantic, extra_tools=extra_tools)
    from .mcp_tools import role_tools
    remote = role_tools(workspace)
    manager.supervisor_mcp = remote['supervisor']
    for role, group in groups.items():
        group.extend(remote.get(role, ()))
    manager.tool_groups = groups
    manager.tool_catalog = {role: [t.name for t in group] for role, group in groups.items()}

    async def execute(agent, task, task_id):
        """输入角色、委派文本和任务 ID；返回模型摘要及独立收集的真实写入回执。"""
        decision_limit = getattr(manager, 'specialist_max_decisions', None)
        from .tool_catalog import task_tools as select_task_tools
        task_tools = select_task_tools(groups[agent], agent, manager.tasks.get(task_id, {}).get('tool_scope'))
        from .tool_catalog import turn_tools
        task_tools = turn_tools(task_tools, manager.task_turns.get(task_id, manager.turn))
        manager.log('task_tool_scope', task_id=task_id, agent=agent,
                    tools=[{'name':tool.name, 'action_schema':tool.get_input_schema().model_json_schema().get('properties', {}).get('action')}
                           for tool in task_tools])
        if getattr(manager, 'context', None):
            from .context_compaction import history_reader
            task_tools = [*task_tools, history_reader(manager.context, agent, task_id)]
        scope = ScopedTools(task_tools, manager, task_id, max_decisions=decision_limit)
        from .task_gaps import report_tool
        submission = report_tool(scope)
        task_tools = [*task_tools, submission]
        scope.tool_schemas[submission.name] = submission.get_input_schema()
        scope.allowed.add('submit_task_result')  # 控制工具只提交交接单，不获得其他角色业务权限。
        graph_options = dict(model=model, tools=task_tools, # 构建深度智能体 create_deep_agent是对langgraph的高层封装
                                  # groups[agent]动态获取的工具列表
            system_prompt=PROMPTS[agent] + ('\n所有工具已由程序绑定当前项目数据。' if instructions else '\n所有工具已绑定隔离实验数据；self 等词是主题，不是空间名称，不需要另加 scope。') +
                '\n只用本角色工具。缺少对应来源的查询工具时，报告“未查询/当前角色无法查询”，让主 Agent 重新委派。'
                '\n当前菜单仅含本任务声明的能力，动作也已收窄。未命中、无效引用、权限拒绝是调用事实，不是自动待修任务。'
                '如已据真实结果说明限制，可正常交卷；没有读到不能说读完，没有保存回执不能说已保存。当前委派仍缺必要步骤时才提交partial与gaps。'
                '\n最后必须单独调用submit_task_result正式交卷。真实查询确认当前范围未找到、权限拒绝或能力不可用，且已如实说明限制时，允许completed和空gaps；它表示处理完本委派，不代表读到了正文或完成了写入。'
                '根据用户原话、主管委派和本角色可用工具共同判断交付范围；主管多要的内容不执行，也不列为缺口。'
                '只有用户所需且属于本角色分工的必要步骤尚未完成时，才以partial提交已有成果和gaps。不得隐藏真实故障和未知写入。'
                '\n只有实际工具 query_status=empty 才能说该 scope 内为空；笔记搜索无匹配不能证明学习记录库为空。'
                '\n查询未命中只能说“在本次查询范围和条件下未找到”，不要断言资料全局不存在；未查询的附件和来源不作结论。'
                '\n返回简洁结论、依据、实际完成操作与未解决问题；写入成功须有真实回执。' + '\n' + instructions +
                ('\n本角色补充策略：' + role_policies[agent] if role_policies and role_policies.get(agent) else ''),
            name=agent)
        item = manager.tasks.get(task_id, {})
        bound = item.get('skill_ids') or ([item['skill_id']] if item.get('skill_id') else [])
        runtime = getattr(manager, 'skill_runtime', None)
        visible = list(bound)
        if runtime and not bound:
            requested_tools = runtime._tool_names(item.get('tool_scope'))
            visible = [r['name'] for r in runtime.registry.catalog() if agent in r['roles']
                       and (not r['allowed_tools'] or requested_tools.issubset(r['allowed_tools']))]
        skill_factory, skill_initial = _skill_graph_payload(manager, visible, pin=bool(bound))
        graph_options['middleware'] = graph_middleware(scope, manager, skill_factory)
        if skill_factory:
            graph_options.update(skill_factory)
            scope.enable_skill_files(visible, catalog=not bound)
            if not bound:
                graph_options['system_prompt'] += '\n按需自行选择匹配的技能，先用 read_file 读取对应 SKILL.md，再按正文执行。'
        if runtime:
            item['skill_catalog_ids'] = list(visible)
            manager.log('task_skill_scope', task_id=task_id, agent=agent, bound=bound, catalog=visible)
        turn = manager.task_turns.get(task_id)  # 每个 start_task 启动时冻结，避免两个子 Agent 共用可变请求。
        task_messages = []
        if turn is not None:
            task_messages.append(state_message(workspace, turn, frozen_plan=True, include_original=True))
        from .task_contract import delegation_message
        task_messages.append(delegation_message(manager.tasks.get(task_id, {}), task, task_id))
        # 原文/计划仍是上一条背景消息；此处明确本次做什么和交付什么，不改工具授权。
        from .budget import BudgetExceeded, budget_stop_result
        try:
            with bind_turn(turn):  # 绑定进入 graph 的工具调用，退出和失败都会恢复上下文。
                from .skill_metrics import model_skill_metadata
                config = {'tags': ['usage:' + agent], 'recursion_limit': sys.maxsize,
                          'metadata': model_skill_metadata(manager, phase=agent, task_id=task_id)}
                if decision_limit is not None:
                    config['recursion_limit'] = decision_limit * 4 + 10
                initial = {'messages': task_messages, **skill_initial}
                item = manager.tasks.get(task_id, {})
                if 'revision' in item and manager.task_threads.get(task_id)['revision'] != item['revision']:
                    from .task_threads import rejected
                    raise rejected('task_changed', '此执行快照已有后续委派，请使用最新任务状态。')
                if 'revision' in item and (not scope.durable or item['revision'] > 1):
                    from .task_threads import run_thread
                    result = await run_thread(lambda saver: create_deep_agent(**graph_options, checkpointer=saver),
                                              initial, config, item, manager)
                elif scope.durable:
                    from functools import partial
                    location = {'checkpoint_path': manager.task_threads.graphs,
                                'on_open': partial(manager.thread_opened, item)} if 'revision' in item else {}
                    result = await scope.durable.graph_run(lambda saver: create_deep_agent(**graph_options, checkpointer=saver),
                        initial, config, task_id, retry_completed=bool(scope.tool_errors or scope.write_errors), **location)
                    if 'revision' in item:
                        item['graph_thread'] = scope.durable.load('graph-thread:' + task_id)['thread_id']
                else:
                    result = await create_deep_agent(**graph_options).ainvoke(initial, config=config)
        except ToolFormatFailure as error:
            return error.result(scope)
        except ToolStall:
            manager.log('tool_no_progress', agent=agent, task_id=task_id, stalled_rounds=scope.progress.stalled_rounds)
            return stalled_result(scope)
        except ToolRepairLimit:
            stopped = repair_guard(manager).result()
            return {**stopped, 'summary': stopped['answer'], 'receipts': scope.receipts,
                    'source_checks': scope.source_checks(), 'write_errors': scope.write_errors}
        except DecisionLimit:
            from .task_gaps import scope_result
            return {'status': 'incomplete', 'summary': '达到子Agent模型调用上限；已保存成果保留。',
                    'errors': scope_result(scope, [*scope.tool_errors.values(), public_error('decision_limit')]),
                    'successful_operations':list(scope.successful_operations.values()), 'receipts': scope.receipts,
                    'source_checks': scope.source_checks(), 'write_errors': scope.write_errors}
        except ContextCapacityError as error:
            manager.log('context_capacity_exceeded',agent=agent,task_id=task_id,**error.details)
            return {**capacity_result(error), 'summary': capacity_result(error)['answer'],
                    'receipts': scope.receipts, 'source_checks': scope.source_checks(), 'write_errors': scope.write_errors}
        except BudgetExceeded as error:
            stopped = budget_stop_result(error, manager, receipts=scope.receipts,
                                         include_tasks=False, actor=agent, task_id=task_id)
            return {**stopped, 'summary': stopped['answer'], 'write_errors': scope.write_errors,
                    'source_checks': scope.source_checks()}
        messages = result['messages']
        from .delivery import text_content
        summary = text_content(messages[-1].content) if messages and isinstance(messages[-1], AIMessage) and not messages[-1].tool_calls else ''
        # 图运行结束只是执行器返回；未修复的写错误和空摘要都不能标成业务完成。
        from .completion import unresolved_errors
        errors = unresolved_errors(scope, summary)
        from .task_gaps import scope_result
        errors = scope_result(scope, errors)
        return {'status': 'incomplete' if errors else 'completed', 'errors': errors,
                'completion': (scope.submitted_result or {}).get('completion', ''),
                'successful_operations': list(scope.successful_operations.values()),
                'operation_outcomes': list(scope.operation_outcomes.values()),
                'goal_results': [goal_result(task, scope.operation_outcomes.values())],
                'role_routes': scope.role_routes,
                'recovered_errors': scope.recovered_errors,
                'summary': summary, 'receipts': scope.receipts,
                'write_errors': scope.write_errors,  # 主 Agent 结束检查使用实际未解决的写错误。
                'source_checks': scope.source_checks(),  # 程序事实与摘要并列，主 Agent 可据此纠正错误结论。
                'message_count': len(messages)} # 第一个参数是返回最后一个信息。也就是只需要传回子agent的最终回复，第三个参数是记录消息长度的
    return execute # 这是真正的执行函数
