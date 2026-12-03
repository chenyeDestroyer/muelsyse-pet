"""把公开事件整理成任务顺序和并发证据；不展示隐藏推理，不从排队推测已执行。"""

LABELS = {'execution_config': '冻结本组配置', 'request_context': '准备本轮背景',
          'budget_stopped': '预算保护停止（保留已交付成果）',
          'model_started': '开始调用模型', 'model_finished': '模型返回', 'main_decision': '主Agent作出决策',
          'task_started': '登记子任务（排队）', 'task_running': '子任务实际开始',
          'task_completed': '子任务返回', 'tool_started': '执行工具', 'tool_finished': '工具返回',
          'task_tool_scope':'本任务工具范围', 'tool_observation':'调用实际结果', 'tool_rejected':'预期业务拒绝',
          'dispatch_rejected':'调度请求未执行', 'dispatch_history_observation':'历史辅助查询记录',
          'task_gap_delegated':'主模型补派缺口', 'task_gap_resolved':'缺口已关联证据',
          'task_gap_unresolved':'缺口尚未解决', 'task_gap_review_requested':'主模型重新检查未完成项',
          'task_gap_dismissed':'主模型审核无关缺口', 'task_dependency_resumed':'前置审核后恢复依赖任务',
          'tool_failed': '工具失败', 'tool_recovered': '读取或操作已恢复', 'tool_blocked': '执行前拒绝',
          'role_route_started':'按权限改派查询','role_route_resolved':'对应查询已恢复','role_route_failed':'查询纠正未完成',
          'role_query_replayed':'程序复用原参数执行只读查询',
          'request_finished': '本轮执行结束',
          'response_stage': '公开答复阶段', 'quality_judge_started': '开始独立评分',
          'quality_judge_finished': '评分返回'}


def execution_view(events):
    """输入同一组按接收顺序的事件；返回时间线、任务表和实际并发峰值，旧日志不足则标未知。"""
    tasks, timeline, active = {}, [], set()
    peak, has_running = 0, False
    origin = next((e.get('at') for e in events if isinstance(e.get('at'), (int, float))), None)
    for index, event in enumerate(events):
        kind = event.get('event', '')
        if kind not in LABELS:
            continue
        elapsed = event.get('elapsed_ms')
        if elapsed is None and origin is not None and isinstance(event.get('at'), (int, float)):
            elapsed = max(0, round((event['at'] - origin) * 1000))
        task_id = event.get('task_id', '')
        detail = event.get('tool') or ''
        if kind == 'main_decision':
            detail = ' → '.join(event.get('tools', [])) or '直接给出回答'
        if kind == 'tool_recovered':
            detail = (event.get('filename') or event.get('archive_id') or event.get('plan_id') or '') + ' · ' + event.get('code', '')
        if kind.startswith('role_route_'):
            detail = ' → '.join(filter(None,(event.get('original_task_id'),event.get('replacement_task_id'))))
        if kind == 'model_finished':
            names = [c.get('name', '') for c in event.get('tool_calls', [])]
            detail = '请求：' + '、'.join(names) if names else '返回正文或结束本次模型请求'
        status = event.get('status') or {'model_started': 'running', 'model_finished': 'success',
                  'tool_started': 'running', 'task_started': 'queued', 'task_running': 'running'}.get(kind, '')
        if kind.startswith('role_route_'):
            status = {'role_route_started':'running','role_route_resolved':'success','role_route_failed':'incomplete'}[kind]
        if kind == 'tool_recovered':
            status = 'success'  # 该事件只由程序取得真实恢复证据后发出，不能显示成仍在执行。
        timeline.append({'sequence': event.get('sequence', index + 1), 'elapsed_ms': elapsed,
                         'event': kind, 'title': LABELS[kind], 'agent': event.get('agent', 'supervisor'),
                         'task_id': task_id, 'status': status, 'detail': detail,
                         'raw_index': index})
        if task_id and kind.startswith('task_'):
            task = tasks.setdefault(task_id, {'task_id': task_id, 'agent': event.get('agent', ''),
                                              'task': '', 'queued_ms': None, 'started_ms': None,
                                              'finished_ms': None, 'status': 'queued'})
            if kind == 'task_started':
                task.update(task=event.get('task', ''), queued_ms=elapsed)
            elif kind == 'task_running':
                has_running = True
                active.add(task_id)
                peak = max(peak, len(active))
                task.update(started_ms=elapsed, status='running')
            elif kind == 'task_completed':
                active.discard(task_id)
                task.update(finished_ms=elapsed, status=event.get('status', 'unknown'),
                            summary=(event.get('result') or {}).get('summary', ''))
    for task in tasks.values():
        task['duration_ms'] = (max(0, task['finished_ms'] - task['started_ms'])
                               if task['finished_ms'] is not None and task['started_ms'] is not None else None)
    return {'timeline': timeline, 'tasks': list(tasks.values()),
            'max_parallel_tasks': peak if has_running else (None if tasks else 0),
            'parallel_evidence': 'task_running至task_completed的观测重叠；不等于独立证明性能更优。'}


def present_report(report):
    """输入新或历史报告副本；补齐展示字段，保留原指标与实际组别，不替旧报告伪造第三组。"""
    if not report.get('arm_specs'):
        labels = {'single': 'A · 单 Agent', 'multi_serial': 'B · 多 Agent 串行', 'multi': '多 Agent（历史配置）'}
        report['arm_specs'] = [{'id': key, 'label': labels.get(key, key)} for key in report.get('arms', {})]
    for row in report.get('arms', {}).values():
        row.update(execution_view(row.get('events', [])))
    return report
