"""本机管理接口：知识、记忆、学习报告和运行轨迹。"""
import base64
import json
from pathlib import Path
from threading import RLock
from uuid import uuid4
from .request_pipeline import harness_root, workspace_for, selected_character
from .documents import safe_name, extract_document


RETIRED_STRATEGY_ACTIONS = frozenset({
    'analyze_pending',
    'analyze_recent',
    'failure',
    'idle_optimization',
    'optimize',
    'rollback',
    'rsi_reports',
    'trace_case_draft',
    'trace_case_read',
    'trace_case_save',
    'trace_case_suggest',
    'train',
})

WORKBENCH_TABS = frozenset({'knowledge', 'shared', 'memory', 'learning', 'trace'})


class HarnessService:
    def __init__(self, runtime, root=None):
        """输入现有AppRuntime；复用其会话身份和忙碌状态，所有管理页面都经过原HTTP认证。"""
        self.runtime = runtime
        self.root = Path(root or harness_root())
        self.lock = RLock()
        self.library_jobs = {}

    def workspace(self, session_id=None):
        return workspace_for(self.runtime.repository, session_id or self.runtime.active_session_id, self.root)

    def project_skills(self, session_id):
        from agent_core.project_skills import ProjectSkills
        from .project_storage import ProjectPaths
        from .request_pipeline import session_project
        repository = self.runtime.repository
        _, project, record = session_project(repository, session_id)
        paths = ProjectPaths.for_project(self.root, repository.user_id, project, project_record=record)
        return ProjectSkills(paths.internal)

    def state(self, session_id=None, tab=None):
        """返回工作台状态；指定页签时只读取该页真正需要的集合。

        ``tab=None`` 保留旧接口的完整返回，避免脚本或旧页面升级后丢字段。客户端不能
        传文件系统根目录，且未知页签不会被降级成一次昂贵的全量读取。
        """
        if tab is not None and tab not in WORKBENCH_TABS:
            raise ValueError('未知工作台页签')
        ws = self.workspace(session_id)
        session = self.runtime.repository.get(session_id or self.runtime.active_session_id)
        project = self.runtime.repository.get_project(session['project_id']) if session.get('project_id') else None
        character_id, character = selected_character()
        result = {'project_id':ws.project_id, 'thread_id':ws.thread_id, 'character_id':character_id,
                  'project_name':project['name'] if project else '未分组', 'session_title':session['title'],
                  'character_name':character['name'], 'backend':'deepagents',
                  'notice':'图片/扫描页须视觉服务；图谱是有出处的文档词项关系。'}
        if tab is None or tab == 'knowledge':
            result.update({
                'notes':[{'id':n.note_id,'title':n.title} for n in ws.notes.list()],
                'knowledge':ws.knowledge.list(),
                'character_knowledge':ws.character_knowledge.list(),
                'outputs':[{'name':p.name,'size':p.stat().st_size} for p in ws.outputs.iterdir() if p.is_file()],
                'assets':ws.asset_catalog(),
                'pdf_documents':ws.documents.catalog(),
            })
        if tab is None or tab == 'shared':
            result['shared_library'] = ws.library.catalog(ws.project_id)
        if tab is None or tab == 'memory':
            result['memory'] = ws.memory.context(ws.project_id, ws.character_id)
            ws.memory.layers.refresh_profiles(ws.project_id,ws.character_id)
            result['memory_layers']=ws.memory.layers.catalog(ws.project_id,ws.character_id)
        if tab is None or tab == 'learning':
            result.update({'report':ws.report(), 'graph':ws.knowledge.graph()})
        return result

    def action(self, data):
        """管理页的显式操作：运行查看、上传、编辑、纠正和删除。"""
        action = data.get('action')
        if action in RETIRED_STRATEGY_ACTIONS:
            raise ValueError('策略迭代功能已移除')
        ws = self.workspace(data.get('session_id'))
        if action in ('run_list', 'run_events'):
            from . import run_view
            if action == 'run_list':
                return run_view.requests(ws, data.get('offset', 0))
            return run_view.events(ws, data.get('request_id'), data.get('cursor', 0))
        if self.runtime.busy:
            raise ValueError('请等待当前回答完成后修改项目资料')
        if isinstance(action, str) and action.startswith('library_'):
            from .library_service import library_action
            return library_action(self, ws, data)
        if action == 'upload':
            raw = base64.b64decode(data['content_base64'], validate=True)
            name = safe_name(data['name'])
            parsed = ws.import_attachment(name, raw, add_knowledge=data.get('knowledge', True), scope='character' if data.get('scope') == 'character' else 'project')
            if parsed['format'] == 'pdf':
                # 后台准备后才能将可靠的结构化正文加入知识库；占位说明不能作为知识索引。
                result = {'saved':True, 'document_id':parsed.get('document_id'), 'parse_status':'registered'}
            elif data.get('scope') == 'character' and parsed['text'].strip():
                result = ws.character_knowledge.add(name, parsed['text'], 'asset:'+parsed['filename'])
            elif data.get('knowledge', True) and parsed['text'].strip():
                result = ws.knowledge.add(name, parsed['text'], 'asset:'+parsed['filename'])
            else:
                result = {'saved':True}
            return {**result, 'filename':parsed['filename'], 'format':parsed['format'], 'notice':parsed['notice'], 'truncated':parsed['truncated']}
        if action == 'document_read':
            return {'outline':ws.documents.outline(data['id']),
                    'markdown':ws.documents.artifact(data['id'], 'document.md').read_text(encoding='utf-8')}
        if action == 'knowledge_read':
            kb = ws.character_knowledge if data.get('scope') == 'character' else ws.knowledge
            return kb.read(data['id'], int(data.get('start',0)))
        if action == 'knowledge_delete':
            kb = ws.character_knowledge if data.get('scope') == 'character' else ws.knowledge
            return kb.delete(data['id'])
        if action == 'note_read':
            return ws.read_note(data['id'])
        if action == 'note_delete':
            return ws.delete_note(data['id'], data['version'])
        if action == 'note_save':
            if data.get('id'):
                return ws.update_note(data['id'], data['content'], data['version'])
            note = ws.notes.save(data['title'], data['content'])
            return {'saved':True, 'id':note.note_id}
        if action == 'memory_save':
            scopes = {'project':'project:'+ws.project_id, 'relationship':'relationship:'+ws.project_id+':'+ws.character_id, 'preferences':'preferences'}
            result=ws.memory.save(scopes[data.get('scope','project')], data['key'], data['content'], 'user', data['content'], 'user-editor',projection=data.get('projection'))
            ws.memory.layers.refresh_profiles(ws.project_id,ws.character_id)
            return result
        if action == 'memory_forget':
            scopes = {'project':'project:'+ws.project_id, 'relationship':'relationship:'+ws.project_id+':'+ws.character_id, 'preferences':'preferences'}
            return ws.memory.revoke(scopes[data['scope']], data['id'])
        if action == 'save_report':
            from .documents import export_document
            filename = '学习回顾-' + uuid4().hex[:8] + '.md'
            text = '# 当前项目学习回顾\n\n```json\n' + json.dumps(ws.report(),ensure_ascii=False,indent=2) + '\n```\n'
            (ws.outputs/filename).write_bytes(export_document(filename, text))
            return {'saved':True, 'filename':filename}
        raise ValueError('未知工作台操作')

    def download(self, name, session_id=None, kind='output'):
        ws = self.workspace(session_id)
        if kind == 'library_asset':
            return ws.library.asset(name)
        if kind == 'library_document':
            document_id, _, filename = name.partition('__')
            item = ws.library.material(document_id)
            if item['format'] != 'pdf':
                raise ValueError('该资料不是PDF')
            return ws.library.documents.artifact(document_id, filename)
        if kind == 'asset':
            return ws.asset(name)
        if kind == 'document':
            document_id, _, filename = name.partition('__')
            return ws.documents.artifact(document_id, filename)
        path = ws.outputs / safe_name(name)
        if not path.resolve().is_relative_to(ws.outputs.resolve()) or not path.is_file():
            raise ValueError('当前项目没有该输出文件')
        return path
