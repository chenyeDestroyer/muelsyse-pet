"""任务依赖边、等待与有界交接。模型决定语义依赖，程序执行已声明的约束。"""
import asyncio
import json
import time
from copy import deepcopy
from dataclasses import replace


class TaskDependencyError(ValueError):
    code = 'dependency_not_ready'


def parent_ids(item):
    return sorted(set(item.get('depends_on', [])) | ({item['after_task_id']} if item.get('after_task_id') else set()))


def dependency_ready(manager, task):
    """输入任务记录，返回能否交付给依赖者；原始执行状态不被审核覆盖。"""
    from .task_gaps import reported_only, task_blocks
    return bool(task and task.get('request_id') == manager.request_id
                and not task.get('explicit_cancel') and (not task_blocks(manager, task)
                or (reported_only(task) and task['task_id'] in getattr(manager, 'consumed', ())
                    and task['result'].get('successful_operations'))))


def reviewed_parent(manager, child, key):
    from .task_gaps import reported_only, task_blocks
    parent = manager.tasks.get(key)
    return dependency_ready(manager, parent) and (
        not reported_only(parent) or not task_blocks(manager, parent) or key in child.get('accepted_partial_parents', []))


def accept_available_parents(manager, child):
    from .task_gaps import reported_only
    child['accepted_partial_parents'] = [key for key in parent_ids(child)
        if reported_only(manager.tasks[key]) and dependency_ready(manager, manager.tasks[key])]


def resume_ready_dependents(manager):
    """恢复原先声明但尚未执行的依赖任务；不创建新委派，不重放任何业务操作。"""
    resumed = []
    if getattr(manager, '_closing', False):
        return resumed
    for identifier, item in manager.tasks.items():
        result = item.get('result') or {}
        errors = result.get('errors', [])
        parents = parent_ids(item)
        handle = manager.handles.get(identifier)
        if (item.get('request_id') != manager.request_id or item.get('status') != 'incomplete'
                or item.get('explicit_cancel') or item.get('execution_started') or 'execution_ms' in item
                or result.get('receipts') or result.get('successful_operations') or item.get('partial_result')
                or not parents or not errors or any(e.get('code') != 'dependency_not_succeeded' for e in errors)
                or (handle is not None and not handle.done())):
            continue
        if not all(reviewed_parent(manager, item, key) for key in parents):
            continue
        validate_graph(manager, identifier)
        item.setdefault('dependency_history', []).append(deepcopy(result))  # 原阻塞原因留档。
        item.update(status='queued', result=None)
        manager.persist()  # 先保存可恢复状态，再启动，避免恢复时丢失已声明任务。
        manager.handles[identifier] = asyncio.create_task(manager._execute(identifier))
        resumed.append(identifier)
        manager.log('task_dependency_resumed', task_id=identifier, depends_on=parents,
                    reason='prerequisites_reviewed', original_task_reused=True)
    return resumed


def normalize(manager, depends_on):
    if depends_on is None:
        return []
    if not isinstance(depends_on, list):
        raise TaskDependencyError('depends_on须为已登记任务编号的列表')
    if any(not isinstance(key, str) or not key for key in depends_on):
        raise TaskDependencyError('depends_on每项须为非空任务编号')
    keys = sorted(set(depends_on))
    for key in keys:
        item = manager.tasks.get(key)
        if not item or item.get('request_id') != manager.request_id:
            raise TaskDependencyError('前置任务不存在或不属于本轮；先登记前置任务，取得真实task_id再引用')
    return keys


def validate_graph(manager, task_id):
    """正常新建只能引用旧节点；仍检查恢复记录，避免损坏快照造成永久等待。"""
    visited, active = set(), set()

    def visit(key):
        if key in active:
            raise TaskDependencyError('依赖图存在循环，任务未执行；须重新安排依赖')
        if key in visited:
            return
        item = manager.tasks.get(key)
        if not item or item.get('request_id') != manager.request_id:
            raise TaskDependencyError('依赖图包含不存在或跨请求的任务，任务未执行')
        if key != task_id and dependency_ready(manager, item):
            return  # 已核对复用的成功产物无需重新启动其历史祖先。
        active.add(key)
        for parent in parent_ids(item):
            visit(parent)
        active.remove(key)
        visited.add(key)
    visit(task_id)


async def wait_for_parents(manager, task_id):
    """不占执行槽、不启动子模型计时；取消等待者不传播至前置协程。"""
    item = manager.tasks[task_id]
    parents = parent_ids(item)
    if not parents:
        return True
    started = time.monotonic()
    try:
        validate_graph(manager, task_id)
        announced = False
        while True:
            failed = [{'task_id': key, 'status': manager.tasks[key]['status']}
                      for key in parents if manager.tasks[key]['status'] not in ('queued', 'running')
                      and not reviewed_parent(manager, item, key)]
            pending = [key for key in parents if manager.tasks[key]['status'] in ('queued', 'running')]
            if failed:
                item['dependency_wait_ms'] = round((time.monotonic() - started) * 1000, 3)
                manager._finish(task_id, 'incomplete', {'status': 'incomplete', 'errors': [{
                    'code': 'dependency_not_succeeded', 'dependencies': failed,
                    'message': '前置任务未成功，本任务未调用子Agent；由主Agent核对成果并修复或报告，不能删除依赖绕过。'}]})
                return False
            if not pending:
                return True
            item['waiting_for'] = pending
            manager.persist()
            if not announced:
                manager.log('task_waiting_dependencies', task_id=task_id, agent=item['agent'], depends_on=parents)
                announced = True
            handles = [manager.handles.get(key) for key in pending]
            if any(handle is None or handle.done() for handle in handles):
                raise TaskDependencyError('前置任务没有可等待的执行器；保留记录，需核对恢复状态')
            await asyncio.wait(handles, return_when=asyncio.FIRST_COMPLETED)
    finally:
        item.pop('waiting_for', None)
        item['dependency_wait_ms'] = round((time.monotonic() - started) * 1000, 3)
        manager.persist()


def bind_dependency_context(manager, task_id):
    """计划事实在依赖完成后首次冻结；恢复已经开工的子任务不更换其写入快照。"""
    item = manager.tasks[task_id]
    if not item.get('depends_on') or item.get('dependency_context_bound'):
        return
    turn = manager.task_turns.get(task_id)
    if turn is not None and manager.workspace is not None:
        manager.task_turns[task_id] = replace(turn, plan_context=manager.workspace.plan_service.context(turn.thread_id))
    item['dependency_context_bound'] = True
    manager.persist()


def dependency_context(manager, task_id):
    """保留完整前置成果与真实编号；摘要只是模型解释，不用于逐字复制或写入证明。"""
    keys = parent_ids(manager.tasks[task_id])
    packets = []
    for key in keys:
        item = manager.tasks[key]
        artifacts = manager.dependency(key)  # 再次核对当前请求和成功状态。
        summary = str((item.get('result') or {}).get('summary', ''))
        packet = {'task_id': key, 'agent': item['agent'], 'status': item['status'], 'dependency_ready': True,
                  'gaps': ((item.get('result') or {}).get('handoff') or {}).get('gaps', []),
                  'expected_output': item.get('expected_output'),
                  'artifacts': artifacts, 'artifacts_truncated': False,
                  'summary': summary, 'summary_truncated': False,
                  'summary_is_model_generated': True}
        mcp_sources = [{k:p[k] for k in ('owner_task_id','server','remote_tool','receipt_ref')}
                       for p in (item.get('result') or {}).get('successful_operations',[])
                       if p.get('receipt_ref') and p.get('owner_task_id') and p.get('remote_tool')]
        if mcp_sources:
            packet['mcp_sources'] = mcp_sources
        packets.append(packet)
    return json.dumps(packets, ensure_ascii=False)
