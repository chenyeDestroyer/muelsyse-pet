"""Read-only business completion checks shared by both executors."""
from agent_core.context import policy_text
from .context import writes_forbidden
from .results import public_error


def pending_progress(workspace, turn):
    pending = workspace.workflow.pending(turn.thread_id)
    if pending and writes_forbidden(policy_text(turn), 'records', 'sync'):
        return [], [public_error('progress_deferred_read_only')]
    return pending, []


def document_issue(workspace, turn):
    if not turn.document_requirement.get('required'):
        return None
    from companion_harness.document_request import completion_issue
    return completion_issue(workspace, turn)


class DocumentRepairProgress:
    """Offer correction while the current document gains verified source or analysis evidence."""

    def __init__(self, saved=None):
        saved = saved or {}
        self.seen = set(saved.get('seen', []))
        self.stalled = saved.get('stalled', 0)

    def snapshot(self):
        return {'seen': sorted(self.seen), 'stalled': self.stalled}

    def allow(self, workspace, turn, proofs):
        from .operation_progress import digest
        from companion_harness.document_errors import DocumentError

        required = set(turn.document_requirement.get('document_ids', []))
        versions = {}
        evidence = set()
        for proof in proofs:
            source = proof.get('document_evidence') or {}
            doc = source.get('document_id')
            if doc not in required or not proof.get('tool_call_id'):
                continue
            if doc not in versions:
                try:
                    meta = workspace.documents.metadata(doc)
                except DocumentError:
                    meta = {}
                versions[doc] = {meta.get('version'), meta.get('source_sha256')} - {None, ''}
            if source.get('version') in versions[doc]:
                evidence.update(digest([doc, source['version'], unit]) for unit in source['units'])
        self.stalled = 0 if evidence - self.seen else self.stalled + 1
        self.seen.update(evidence)
        return self.stalled <= 2


def unresolved_errors(scope, answer):
    return (list(scope.tool_errors.values())
            + [public_error('write_failed', **item) for item in scope.write_errors]
            + ([] if str(answer).strip() else [public_error('empty_agent_answer')]))


def plan_question_delivery(manager):
    """本轮已成功交付的问题构成等待边界；不把历史问题或失败写入当成交付。"""
    if not manager.workspace or manager.pending():return None
    tasks=[t for t in manager.tasks.values() if t['request_id']==manager.request_id]
    from .role_recovery import task_blocks
    if not tasks or any(task_blocks(manager,t) for t in tasks):return None
    receipts=[r for t in tasks for r in (t.get('result') or {}).get('receipts',[]) if r.get('needs_user_input') and r.get('question')]
    if not receipts:return None
    plan=manager.workspace.plan_service.snapshot(manager.turn.thread_id)['plan']
    q=plan.get('question') if plan else None
    if not q or not any(r['plan_id']==plan['plan_id'] and r['question']['id']==q['id'] for r in receipts):return None
    manager.log('plan_waiting_for_user',plan_id=plan['plan_id'],question_id=q['id'])
    return q['text']+'\n\n请选择页面上的选项，或在“自己填写”中描述你的情况。回答后再继续完善计划。'


def confirmed_plan_delivery(manager):
    """Finish a confirmation-only turn against its actual confirmation event and current plan."""
    from study_plan_service import confirmation_only_turn
    from .task_dependencies import dependency_ready
    turn, workspace = manager.turn, manager.workspace
    if (not workspace or not turn or manager.pending() or turn.document_requirement.get('required')
            or not confirmation_only_turn(turn)):
        return None
    tasks = [task for task in manager.tasks.values() if task['request_id'] == manager.request_id]
    if not tasks or not all(dependency_ready(manager, task) for task in tasks):
        return None
    receipts = [r for task in tasks for r in (task.get('result') or {}).get('receipts', [])]
    if not receipts:
        return None
    confirmed = workspace.plans.cached(turn.thread_id, f'lab-plan:confirm:message:{turn.message_id}')
    original = turn.user_plan_version or {}
    if (not confirmed or not confirmed.get('saved') or confirmed.get('status') != 'active'
            or original.get('status') != 'draft' or original.get('plan_id') != confirmed['plan_id']
            or any(receipt != confirmed for receipt in receipts)):
        return None
    plan = workspace.plan_service.snapshot(turn.thread_id)['plan']
    if (not plan or any(plan.get(k) != confirmed.get(k) for k in ('plan_id', 'status', 'revision', 'current_stage'))
            or workspace.workflow.pending(turn.thread_id)):
        return None
    index = plan['current_stage']
    if not 0 <= index < len(plan['stages']):
        return None
    stage = plan['stages'][index]
    answer = f'《{plan["title"]}》已生效。当前是第 {index + 1} 阶段「{stage["title"]}」。'
    if stage.get('objective'):
        answer += '\n\n本阶段的目标是' + stage['objective']
    if stage.get('activity'):
        answer += '\n\n' + stage['activity']
    manager.log('plan_confirmation_delivered', plan_id=plan['plan_id'], revision=plan['revision'], stage_index=index)
    return answer
