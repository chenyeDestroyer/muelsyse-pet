"""Explicit task continuation, graph checkpoints, and verified tool receipts."""
import asyncio
from contextlib import contextmanager
from contextvars import ContextVar
import hashlib
import json
from langchain_core.messages import messages_from_dict, messages_to_dict
from companion_harness.jobs import JobConflict
from .tool_policy import tool_policy,execute_tool,result_failure,known_rejection

CURRENT_JOB = ContextVar('companion_durable_job', default=None)


def compatible_configuration(previous, current):
    """Compare checkpoint configuration without breaking pre-Skill jobs.

    Jobs created before the Skill runtime did not store the two Skill keys.
    They may resume only with Skills disabled; every other configuration field
    remains subject to the original exact comparison.
    """
    if not previous or previous == current:
        return True
    if not isinstance(previous, dict) or not isinstance(current, dict):
        return previous == current
    normalized = dict(previous)
    if 'skills_enabled' not in normalized and 'skill_runtime_schema' not in normalized:
        normalized.update(skills_enabled=False, skill_runtime_schema=1)
    return normalized == current


class DurableContext:
    def __init__(self, claim, control, action='new', intent_text=''):
        self.claim, self.control, self.action = claim, control, action
        self.store, self.job = claim.store, claim.job
        self.job_id = self.job['job_id']
        self.intent_text = intent_text or self.job['original_text']
        self.workspace = None
        self.graph_invocations = set()
        self.fresh_continuation = False
        self.recovery_context = ''
        self.instruction_text = self.job['original_text']
        updates = self.load('user_updates', [])
        if updates:
            self.instruction_text += '\n后续真实用户消息：\n' + '\n'.join(item['text'] for item in updates)
        self.response_only = False

    def load(self, key, default=None):
        return self.store.load(self.job_id, key, default)

    def save(self, key, value):
        self.store.put(self.job_id, key, value)

    @property
    def requirements(self):
        return hashlib.sha256(self.instruction_text.encode()).hexdigest()

    def prepare_resume(self, executor):
        """接受的更新可能先于执行快照落盘；旧权限/旧批次不能跨要求恢复。"""
        if self.action != 'resume' or self.fresh_continuation or not self.load('user_updates', []):
            return
        snapshot = self.load('supervisor' if executor == 'multi' else 'graph-thread:single', {})
        if snapshot.get('requirements') == self.requirements:
            if executor != 'multi' or self.load('manager',{}).get('requirements') == self.requirements:
                return
        from .continuation import recovery_record, serialize_recovery_record
        self.fresh_continuation = True
        self.resume_replan = True
        self.recovery_context = serialize_recovery_record(recovery_record(self.store,self.job,self.workspace,exclude_attempt_id=self.claim.attempt_id))
        self.control.input_goal = self.instruction_text

    @contextmanager
    def bind(self):
        token = CURRENT_JOB.set(self)
        try:
            yield self
        finally:
            CURRENT_JOB.reset(token)

    def configure(self, workspace, signature):
        self.control.check()
        if (str(workspace.user_id), str(workspace.project_id), str(workspace.thread_id)) != (
                self.job['user_id'], self.job['project_id'], self.job['thread_id']):
            raise JobConflict('检查点不属于当前用户、项目和会话')
        self.workspace = workspace
        previous = self.load('configuration')
        if not compatible_configuration(previous, signature):
            raise JobConflict('模型执行策略或角色已变化，请选择修改后重新执行')
        self.save('configuration', signature)
        current_plan = workspace.plan_service.snapshot(workspace.thread_id)
        previous_plan = self.load('guard:plan')
        if previous_plan is not None and previous_plan != current_plan:
            raise JobConflict('学习计划状态已变化，请核对进度后修改重跑')
        self.save('guard:plan', current_plan)
        # Reconcile committed file effects before trusting any graph state.
        from companion_harness.note_commit import commit_note
        for _, item in self.store.items(self.job_id, 'tool:'):
            if (item.get('is_write') and item.get('status') in ('dispatched', 'unknown')
                    and not tool_policy(item.get('name'),item.get('args',{})).reconcilable):
                raise JobConflict('有写操作结果未知，请核对实际成果；不能自动继续重放')
            if item.get('name') == 'write_note' and self.load('note:' + item['operation_id']):
                receipt = commit_note(self.store, self.job_id, workspace, item['operation_id'], item['args'])
                self.save('guard:note:' + receipt['note_id'], {'id': receipt['note_id'], 'version': receipt['version']})
        for key, guard in self.store.items(self.job_id, 'guard:note:'):
            try:
                actual = workspace.read_note(guard['id'])['version']
            except (OSError, ValueError):
                raise JobConflict('任务所用笔记已删除，不能继续旧检查点') from None
            if actual != guard['version']:
                raise JobConflict('任务所用笔记已变化，请选择修改后重新执行')

    def lane_receipts(self, lane):
        records = [item for _, item in self.store.items(self.job_id, 'tool:' + lane + ':') if item.get('message')]
        def order(item):
            sequence = item.get('receipt_order')
            if type(sequence) is int and sequence > 0:
                return (1, sequence)
            # 旧回执没有可靠时间顺序，先成功后失败作保守重建，不能靠字母排序解除故障。
            try:
                failed, _ = result_failure(messages_from_dict([item['message']])[0])
            except (KeyError, TypeError, ValueError):
                failed = True
            return (0, int(failed))
        return sorted(records, key=order)

    def save_tool_receipt(self, key, record):
        # 同一claim只有一个执行者；无await的事件循环段先预留序号，再提交回执。
        # 中断最多留下序号间隙，不会让后来失败排在先前成功之前。
        sequence = self.load('tool_receipt_order', 0) + 1
        self.save('tool_receipt_order', sequence)
        record['receipt_order'] = sequence
        self.save(key, record)

    def tool_error(self, call, lane, message, *, rejected=False):
        key = 'tool:' + lane + ':' + call['id']
        record = self.load(key)
        if record:
            unknown = (record['is_write'] and not rejected
                       and not tool_policy(record['name'],record.get('args',{})).reconcilable)
            record.update(status='unknown' if unknown else 'error', message=messages_to_dict([message])[0])
            self.save_tool_receipt(key, record)

    async def graph_run(self, factory, initial, config, lane, retry_completed=False, *, checkpoint_path=None, on_open=None):
        from companion_harness.graph_storage import open_graph
        from companion_harness.project_storage import graph_database
        path = str(checkpoint_path or graph_database(self.store.path))
        suffix = ':input:' + self.claim.attempt_id if self.fresh_continuation else ''
        identity_key = 'graph-thread:' + lane
        previous = self.load(identity_key, {})
        requirements = self.requirements
        if self.fresh_continuation:
            graph_thread = self.job_id + ':' + lane + suffix
        else:
            graph_thread = previous.get('thread_id') or self.job_id + ':' + lane
            if previous.get('requirements') and previous['requirements'] != requirements:
                raise JobConflict('检查点对应的要求与当前已保存补充不一致，请按最新要求续聊，不能恢复旧图')
        base_thread = self.job_id + ':' + lane
        if graph_thread != base_thread and not graph_thread.startswith(base_thread + ':input:'):
            raise JobConflict('图检查点不属于当前工作与执行通道')
        self.save(identity_key, {'thread_id':graph_thread,'requirements':requirements})
        async with open_graph(path, config, graph_thread) as (saver, config):
            graph = factory(saver)
            state = await graph.aget_state(config)
            if on_open:
                on_open(graph_thread, len((state.values or {}).get('messages', [])))
            self.control.check()
            if state.values:
                if state.next:
                    result = await graph.ainvoke(None, config=config)
                elif lane not in self.graph_invocations:
                    if retry_completed:
                        from langchain_core.messages import HumanMessage
                        result = await graph.ainvoke({'messages':[HumanMessage(content='用户明确要求继续原任务。根据真实失败回执修正剩余步骤，复用已经成功的写入，不扩大原要求。')]}, config=config)
                    else:
                        result = state.values
                else:
                    previous = len(state.values.get('messages', []))
                    result = await graph.ainvoke({'messages': initial['messages'][previous:]}, config=config)
                self.graph_invocations.add(lane)
                return result
            self.graph_invocations.add(lane)
            return await graph.ainvoke(initial, config=config)

    async def tool(self, request, handler, lane, *, on_retry=None):
        from langchain_core.messages import ToolMessage
        self.control.check()
        call = request.tool_call
        name, args = call['name'], dict(call.get('args', {}))
        policy=tool_policy(name,args);is_write=policy.is_write
        if name == 'write_note':
            args = {'note_id': '', 'expected_version': '', **args}
            # 新增参数的默认值与旧调用等价，保持相同操作身份与历史回执。
            if args.get('preserve_title') is False: args.pop('preserve_title')
            if args.get('append_only') is False: args.pop('append_only')
        identity_args = {key: value for key, value in args.items() if key != 'operation_key'}
        # Within one immutable task, repeated identical writes share an operation even if a model changes call IDs.
        identity = json.dumps([self.job_id, name, identity_args] if is_write else [self.job_id, lane, call['id']],
                              sort_keys=True, ensure_ascii=False)
        operation_id = hashlib.sha256(identity.encode()).hexdigest()[:36]
        if is_write and 'operation_key' in args:
            args['operation_key'] = operation_id
        key = 'tool:' + lane + ':' + call['id']
        existing = self.load(key)
        fingerprint = hashlib.sha256(json.dumps([name, args], sort_keys=True, ensure_ascii=False).encode()).hexdigest()
        if existing and existing['fingerprint'] != fingerprint:
            raise JobConflict('同一工具步骤参数发生变化，请修改重跑')
        if existing and existing['status'] == 'done':
            if name == 'write_note':
                from companion_harness.note_commit import commit_note
                commit_note(self.store, self.job_id, self.workspace, operation_id, args)
            if name == 'save_practice_note':
                from .practice_notes import save_practice_note
                from .context import CURRENT_TURN
                await asyncio.to_thread(save_practice_note, self.workspace, CURRENT_TURN.get(),
                                        args['archive_id'], args['operation_key'])
            message=messages_from_dict([existing['message']])[0]
            if not (policy.retryable and result_failure(message)[0]):return message
        if existing and is_write and not policy.reconcilable and existing['status'] in ('unknown','dispatched'):
            raise JobConflict('该写工具中断后结果未知，须核对业务回执，不能自动重试')
        if name.startswith('mcp_w_') and any(
                item.get('name') == name and item.get('operation_id') == operation_id
                and item.get('status') in ('dispatched','unknown')
                for _, item in self.store.items(self.job_id,'tool:')):
            raise JobConflict('相同 MCP 操作已派发但结果未确认，不能换调用编号重放')
        # 模型可能换call_id或重新委派子任务；防重边界必须覆盖同一个业务任务。
        # dispatched也可能是另一lane正在执行的合法工作，本轮不能把它一概当未知。
        if is_write and any(item.get('is_write') and item.get('status')=='unknown'
                            and not tool_policy(item.get('name'),item.get('args',{})).reconcilable
                            for _,item in self.store.items(self.job_id,'tool:')):
            raise JobConflict('本任务有写操作结果未知；先核对实际成果，不能换调用编号继续写入')
        record = dict(name=name, args=args, original_args=call.get('args', {}), fingerprint=fingerprint, operation_id=operation_id,
                      status='dispatched', is_write=is_write)
        self.save(key, record)

        async def execute():
            if name == 'write_note':
                from companion_harness.note_commit import commit_note
                payload = await asyncio.to_thread(commit_note, self.store, self.job_id, self.workspace, operation_id, args)
                return ToolMessage(content=json.dumps(payload, ensure_ascii=False), tool_call_id=call['id'])
            changed = {**call, 'args': args}
            return await handler(request.override(tool_call=changed))

        cancelled = False
        def check_attempt():
            self.control.check()
            if cancelled:raise asyncio.CancelledError()
        # 外层子任务超时/取消不一定设置全局stop；shield只保护已开始的工作，不授权下一次重试。
        task = asyncio.create_task(execute_tool(call,execute,check=check_attempt,on_retry=on_retry))
        while True:
            try:
                result = await asyncio.shield(task)
                break
            except asyncio.CancelledError:
                # Repeated stop/timeouts must not detach a synchronous writer from its ownership lock.
                cancelled = True
                if task.done():
                    result = task.result()
                    break
        failed,payload=result_failure(result)
        rejected=known_rejection(name,payload=payload)
        uncertain=is_write and not policy.reconcilable and failed and not rejected
        record.update(status='unknown' if uncertain else ('error' if rejected else 'done'),
                      message=messages_to_dict([result])[0])
        self.save_tool_receipt(key, record)
        self.save('guard:plan', self.workspace.plan_service.snapshot(self.workspace.thread_id))
        if name == 'read_note' and payload.get('version'):
            self.save('guard:note:' + args['note_id'], {'id': args['note_id'], 'version': payload['version']})
        if name == 'write_note' and payload.get('version'):
            self.save('guard:note:' + payload['note_id'], {'id': payload['note_id'], 'version': payload['version']})
        self.save('progress', {'last_tool': name, 'status': 'failed' if failed else
                              ('committed' if is_write else 'read'), 'operation_id': operation_id})
        if cancelled:
            raise asyncio.CancelledError()
        return result
