"""Common original-message persistence, history restoration, replay and reply storage."""
import json
from conversation_service import AgentConversation
from .context import TurnContext
from .results import execution_result, public_error, task_outcomes
from .delivery import delivered_result


async def run_saved_turn(model, manager, question, history, max_decisions, message_id, request_id=None, *, execute):
    """输入：被串行锁保护的一轮请求。返回：旧回执或新回复。作用：已完成消息重放不再次执行工具。"""
    workspace = manager.workspace
    if workspace is None:
        result = await execute(model, manager, question, history, max_decisions, request_id)
        return {**delivered_result(manager, result), 'request_id': manager.request_id, 'tasks': task_outcomes(manager)}
    thread_id = workspace.thread_id
    conversation = AgentConversation(workspace.conversation)
    from .durable import CURRENT_JOB
    durable = CURRENT_JOB.get()
    message = conversation.user(thread_id, durable.intent_text if durable else question, message_id=message_id)
    manager.log('user_message_saved', message_id=message['message_id'], thread_id=thread_id,
                question_preview=question[:600])
    previous = workspace.conversation.reply_for(thread_id, message['message_id'])
    from .practice_delivery import disclosure_mode, project_question, publish_receipt
    disclosure_request = durable.instruction_text if durable else question
    protected = disclosure_mode(disclosure_request)
    manager.defer_practice_answers = protected
    if previous is not None:
        manager.log('response_replayed', message_id=message['message_id'])
        saved = workspace.conversation.result_for(thread_id, message['message_id'])
        if saved is None:  # 老版本只保存文字，无法证明当时成功，不能通过关键词猜测。
            saved = execution_result(previous['content'], 'incomplete', 'historical_status_unknown',
                                     warnings=[public_error('historical_status_unknown')])
        if protected and not saved.get('practice_delivery'):
            origin = durable.job['origin_message_id'] if durable else message['message_id']
            saved = project_question(workspace, TurnContext(workspace.practice.user_id, thread_id, origin,
                disclosure_request, request_message_id=message['message_id']), saved, disclosure_request)
        if protected:
            publish_receipt(manager, saved)
        return {**saved, 'replayed': True}  # 复用状态和回执，不重新运行可能已经写入的工具。
    if durable:
        conversation.user(thread_id, durable.job['original_text'], message_id=durable.job['origin_message_id'])
    manager.turn = TurnContext(workspace.practice.user_id, thread_id,
                               durable.job['origin_message_id'] if durable else message['message_id'],
                               durable.job['original_text'] if durable else question,
                               workspace.plan_service.context(thread_id),
                               dict(getattr(workspace, 'document_requirement', {})),
                               durable.instruction_text if durable else question,
                               request_message_id=message['message_id'])
    context = getattr(manager, 'context', None)
    current_speaker = getattr(workspace, 'character_id', '')
    if context is None or getattr(context, '_history_excluded_id', None) not in (None, message['message_id']):
        from .context_assembly import RequestContext
        references = json.loads(getattr(manager, 'reference_context', '') or '{}')
        context = manager.context = RequestContext(workspace, question, references, manager)
    memory = context.load_history(exclude_message_id=message['message_id'])
    manager.log('history_loaded', thread_id=thread_id, truncated=bool(memory.get('truncated')),
                component='RequestContext.load_history')
    restored = []  # Historical candidates are loaded once by RequestContext.
    try:
        await context.prepare_search_history()
        await context.prepare_memory(model)
        from .mcp_client import turn_sessions
        async with turn_sessions():
            result = await execute(model, manager, question, restored, max_decisions, request_id)
        result = delivered_result(manager, result)
        result.update(request_id=manager.request_id, tasks=task_outcomes(manager))
        if not result.get('goal_results'):
            result['goal_results'] = [{'goal':task['goal'], 'task_id':task['task_id'],
                'operation_outcomes':task['operation_outcomes']} for task in result['tasks']]
        if protected:
            task_checks = ((item.get('result') or {}).get('source_checks', {}) for item in manager.tasks.values()
                           if item.get('request_id') == manager.request_id)
            result = project_question(workspace, manager.turn, result, disclosure_request, task_checks)
            from .practice_guidance import attach_public_guidance
            result = await attach_public_guidance(model,result,disclosure_request)
        if getattr(manager, 'expression_prompt', None) and not protected:
            from .final_response import render_final
            result = await render_final(model, manager, disclosure_request, result)
            if durable:
                await durable.control.boundary(model)
        if getattr(manager, 'context', None):
            result['context_manifest_ids'] = [m['manifest_id'] for m in manager.context.manifests]
        # 正文和结构化结果同一 SQLite 事务保存，重启不会把失败回答重新当作成功。
        events = getattr(context, 'supervisor_events', None)
        history = None if events is None else {'project_id': context.scope['project_id'],
                                               'events': [] if protected else events}
        conversation.reply(thread_id, message['message_id'], result['answer'],
                           speaker_id=current_speaker, execution_result=result, supervisor_history=history)
        if protected:
            publish_receipt(manager, result)
        manager.log('reply_saved', message_id=message['message_id'], thread_id=thread_id,
                    status=result['status'], answer_preview=result['answer'][:600])
        return result
    finally:
        manager.turn = None  # 不让下一请求误用本轮原文。
