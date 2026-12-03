"""聊天、学习视图和工作台：HTTP 接单，长任务交给共享运行时。"""
from fastapi import APIRouter, Depends, Request, HTTPException

from .dependencies import get_service, query_value
from .files import file_response
from .schemas import (SkillSave, ChatRequest, ExecutorPreference, HarnessAction, RemoveQuoteRequest, RunAccepted,
                      SideChatRequest, SideQuoteRequest, StopRequest, InputQueueRequest, InputCancelRequest,
                      ReviewReminderCreate, ReviewReminderComplete)

router = APIRouter(tags=['聊天与学习'])


@router.get('/api/state')
def state(service=Depends(get_service)):
    return service.runtime.snapshot()


@router.post('/api/chat/executor')
def set_chat_executor(body: ExecutorPreference, service=Depends(get_service)):
    return {'executor': service.runtime.repository.set_executor(body.session_id, body.executor)}


@router.post('/api/chat', status_code=202, response_model=RunAccepted)
def chat(body: ChatRequest, service=Depends(get_service)):
    """接受一轮任务；应用通过 RPC run.event 订阅回答，兼容入口保留 SSE。"""
    data = body.model_dump()
    run_id = service.runtime.submit(data['session_id'], data['message'], data['image'], data['attachments'],
        task_action=data['task_action'], job_id=data['job_id'], expected_revision=data['expected_revision'],
        command_id=data['command_id'], input_mode=data['input_mode'], expected_run_id=data['expected_run_id'], executor=body.executor, **({'selected_skill_ids':body.selected_skill_ids} if body.selected_skill_ids else {}))
    return {'run_id': run_id}


@router.get('/api/skills')
def get_skills(session_id: str, name: str | None = None, service=Depends(get_service)):
    registry = service.runtime.harness.project_skills(session_id)
    if name:
        return {'markdown': registry.read_resource(name, 'SKILL.md')}
    return {'skills': [{**item, 'editable':item['name'] in registry.custom} for item in registry.catalog()]}


@router.post('/api/skills/preview')
def preview_skill(body: SkillSave, service=Depends(get_service)):
    return service.runtime.harness.project_skills(body.session_id).preview(body.markdown, body.roles)


@router.post('/api/skills')
def save_skill(body: SkillSave, service=Depends(get_service)):
    return service.runtime.harness.project_skills(body.session_id).save(body.markdown, body.roles, expected_hash=body.expected_hash)


@router.get('/api/chat/inputs')
def pending_inputs(request: Request, service=Depends(get_service)):
    session = query_value(request, 'session_id', service.runtime.active_session_id)
    return {'inputs': service.runtime.pending_inputs(session)}


@router.post('/api/chat/inputs/resume', status_code=202)
def resume_inputs(body: InputQueueRequest, service=Depends(get_service)):
    return {'run_id': service.runtime.resume_queue(body.session_id)}


@router.post('/api/chat/inputs/cancel')
def cancel_input(body: InputCancelRequest, service=Depends(get_service)):
    return service.runtime.cancel_input(body.session_id, body.input_id)


@router.post('/api/chat/stop', status_code=202)
def stop_chat(body: StopRequest, service=Depends(get_service)):
    return service.runtime.stop_run(body.session_id, body.run_id)


@router.get('/api/study')
def study(request: Request, service=Depends(get_service)):
    target = query_value(request, 'session', service.runtime.active_session_id)
    return {**service.runtime.study_view(target), 'preview': bool(getattr(service.runtime, 'study_preview', False))}


@router.get('/api/study/reminders')
def review_reminders(request: Request, service=Depends(get_service)):
    session = query_value(request, 'session', service.runtime.active_session_id)
    return {'reminders': service.runtime.harness.workspace(session).learning.review_reminders()}


@router.post('/api/study/reminders')
def create_review_reminder(body: ReviewReminderCreate, service=Depends(get_service)):
    try:
        reminder = service.runtime.harness.workspace(body.session_id).learning.create_review_reminder(
            body.topic, body.due_at, body.operation_key)
    except ValueError as error:
        raise HTTPException(status_code=400, detail=str(error)) from error
    return {'reminder': reminder}


@router.post('/api/study/reminders/complete')
def complete_review_reminder(body: ReviewReminderComplete, service=Depends(get_service)):
    completed = service.runtime.harness.workspace(body.session_id).learning.complete_review_reminder(body.reminder_id)
    if not completed:
        raise HTTPException(status_code=404, detail='当前项目没有这个待处理提醒')
    return {'completed': True}


@router.get('/api/harness/state', tags=['工作台'])
def harness_state(request: Request, service=Depends(get_service)):
    session = query_value(request, 'session')
    tab = query_value(request, 'tab')
    # 保留旧调用的一参数形态；只有新版工作台声明页签时才启用按需读取。
    return service.runtime.harness.state(session, tab) if tab is not None else service.runtime.harness.state(session)


@router.get('/api/harness/download', tags=['工作台'])
def download(request: Request, service=Depends(get_service)):
    target = service.runtime.harness.download(query_value(request, 'name', ''),
        query_value(request, 'session'), query_value(request, 'kind', 'output'))
    return file_response(service, target, download=True)


@router.post('/api/harness/action', tags=['工作台'])
def harness_action(body: HarnessAction, service=Depends(get_service)):
    return service.runtime.harness.action(body.model_dump())


@router.get('/api/side/{session_id}')
def side_state(session_id: str, service=Depends(get_service)):
    return service.runtime.side_snapshot(session_id)


@router.post('/api/side/quotes', status_code=201)
def side_quote(body: SideQuoteRequest, service=Depends(get_service)):
    return {'quote': service.runtime.side_quote(body.session_id, body.source_position, body.quote)}


@router.delete('/api/side/quotes')
def remove_quote(body: RemoveQuoteRequest, service=Depends(get_service)):
    service.runtime.side_remove_quote(body.session_id, body.quote_id)
    return {'removed': True}


@router.post('/api/side/chat', status_code=202, response_model=RunAccepted)
def side_chat(body: SideChatRequest, service=Depends(get_service)):
    return {'run_id': service.runtime.side_submit(body.session_id, body.message, body.quote_ids)}
