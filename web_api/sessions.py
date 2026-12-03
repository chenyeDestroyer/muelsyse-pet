"""项目与会话路由；业务与 SQLite 事务仍由 AppRuntime/Repository 管理。"""
from fastapi import APIRouter, Depends, Query

from .dependencies import get_service
from .schemas import CreateProject, CreateSession, EmptyRequest, PatchSession, RenameProject

router = APIRouter(tags=['项目与会话'])


@router.get('/api/sessions/{session_id}/model-inputs')
def model_inputs(session_id: str, offset: int = Query(0, ge=0), limit: int = Query(100, ge=1, le=200), service=Depends(get_service)):
    from agent_core.context_inspector import list_inputs
    workspace = service.runtime.harness.workspace(session_id)
    return list_inputs(workspace, offset=offset, limit=limit)


@router.get('/api/sessions/{session_id}/model-inputs/{request_id}/{call_id}')
def model_input_detail(session_id: str, request_id: str, call_id: str, service=Depends(get_service)):
    from agent_core.context_inspector import read_input
    workspace = service.runtime.harness.workspace(session_id)
    return read_input(workspace, request_id, call_id, student_view=True)


@router.post('/api/sessions/{session_id}/model-inputs/{request_id}/{call_id}/sources/{block}/{material}/{target}/open')
def model_input_source_open(session_id: str, request_id: str, call_id: str, block:int, material:int, target:int,
                            body:EmptyRequest, service=Depends(get_service)):
    from agent_core.context_inspector import read_input
    from agent_core.context_sources import open_source
    if not getattr(service,'desktop_mode',False):raise ValueError('请在本机桌面应用中打开来源')
    workspace=service.runtime.harness.workspace(session_id)
    snapshot=read_input(workspace,request_id,call_id,student_view=True)
    if snapshot.get('answer_disclosure') == 'withheld':
        raise ValueError('本轮练习按要求暂缓揭晓，内部来源不对学习视图开放。')
    return open_source(workspace,snapshot,block,material,target)


@router.get('/api/catalog')
def catalog(service=Depends(get_service)):
    return service.runtime.catalog()


@router.post('/api/project-folder-picker')
def folder_picker(body: EmptyRequest, service=Depends(get_service)):
    from companion_harness.folder_picker import choose_directory
    return {'parent_dir': choose_directory()}


@router.post('/api/projects', status_code=201)
def create_project(body: CreateProject, service=Depends(get_service)):
    return service.runtime.create_project(body.name, body.parent_dir)


@router.patch('/api/projects/{project_id}')
def rename_project(project_id: str, body: RenameProject, service=Depends(get_service)):
    return service.runtime.rename_project(project_id, body.name)


@router.delete('/api/projects/{project_id}')
def dissolve_project(project_id: str, body: EmptyRequest, service=Depends(get_service)):
    return service.runtime.dissolve_project(project_id)


@router.post('/api/sessions', status_code=201)
def create_session(body: CreateSession, service=Depends(get_service)):
    return {'session': service.runtime.create(body.title, body.project_id)}


@router.get('/api/sessions/{session_id}')
def get_session(session_id: str, service=Depends(get_service)):
    return service.runtime.get_session(session_id)


@router.patch('/api/sessions/{session_id}')
def update_session(session_id: str, body: PatchSession, service=Depends(get_service)):
    data = body.model_dump(exclude_unset=True)
    runtime = service.runtime
    if 'project_id' in data:
        if set(data) != {'project_id'}:
            raise ValueError('移动会话请单独提交')
        return runtime.move_session(session_id, data['project_id'])
    if 'archived' in data:
        if set(data) != {'archived'}:
            raise ValueError('归档操作请单独提交')
        session = runtime.archive(session_id, data['archived'])
        return {'session': session, 'active_session_id': runtime.active_session_id}
    session = runtime.rename(session_id, data['title']) if 'title' in data else runtime.repository.get(session_id)
    if data.get('active') is True:
        session = runtime.set_active(session_id)
    elif 'title' not in data:
        raise ValueError('请提供会话名称或切换标记')
    return {'session': runtime._public_session(session), 'active_session_id': runtime.active_session_id}
