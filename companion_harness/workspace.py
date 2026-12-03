"""正式数据适配器：复用学习业务，不实例化会播种演示数据的实验构造器。"""
import hashlib
import json
import threading
from contextvars import ContextVar
from pathlib import Path
from uuid import uuid4

from agent_core.workspace import Workspace
from agent_core.conversation_store import ConversationStore
from agent_core.plan_service import PlanService
from agent_core.practice_workflow import PracticeWorkflow
from notes_repository import NotesRepository
from practice_repository import PracticeRepository
from learning_repository import LearningRepository
from study_plan_repository import StudyPlanRepository
from .knowledge import KnowledgeStore
from .memory import MemoryStore
from .document_store import DocumentStore
from .project_storage import ProjectPaths, identity
from .blob_store import BlobStore

_LOCKS = {}
_LOCKS_GUARD = threading.Lock()
DOCUMENT_EVENTS = ContextVar('document_events', default=None)


class ProjectWorkspace(Workspace):
    def __init__(self, base, user_id, project_id, thread_id, character_id='muelsyse', project_record=None):
        """绑定用户、项目、会话、角色；项目为空时调用者传 session:ID 以隔离未分组会话。"""
        self.base = Path(base).resolve()
        self.user_id, self.project_id = str(user_id), str(project_id)
        self.thread_id, self.character_id = str(thread_id), str(character_id)
        self.paths = ProjectPaths.for_project(self.base, user_id, project_id, character_id, project_record)
        self.user_root, self.root, self.storage_root = self.paths.user, self.paths.internal, self.paths.storage
        self.root.mkdir(parents=True, exist_ok=True)
        with _LOCKS_GUARD:
            self.lock = _LOCKS.setdefault(str(self.root), threading.RLock())
        self.notes = NotesRepository(self.paths.notes)
        self.notes.root.mkdir(exist_ok=True)
        self.practice = PracticeRepository(self.paths.learning, user_id)
        self.learning = LearningRepository(self.paths.learning, user_id)
        self.plans = StudyPlanRepository(self.paths.learning, user_id)
        self.assets = self.paths.assets; self.assets.mkdir(exist_ok=True)
        self.outputs = self.paths.outputs; self.outputs.mkdir(exist_ok=True)
        self.blobs = BlobStore(self.storage_root,self.paths.learning,self.assets/'.objects')
        self.character_blobs = BlobStore(self.paths.character,
            self.paths.character_knowledge/'knowledge.sqlite',self.paths.character_assets/'.objects')
        self.documents = DocumentStore(self.root,blobs=self.blobs)
        self.document_requirement = {}  # 正式入口从用户原文与本轮附件确定，不能由子模型改写。
        self.request_document_ids = []
        self.request_material_ids = []
        self.conversation = ConversationStore(self.paths.learning, user_id)
        self.plan_service = PlanService(self)
        self.workflow = PracticeWorkflow(self)
        self.knowledge = KnowledgeStore(self.paths.knowledge)
        self.character_knowledge = KnowledgeStore(self.paths.character_knowledge)
        from .shared_library import SharedLibrary
        self.library = SharedLibrary(self.paths.library)
        self.shared_knowledge = self.library.for_project(self.project_id)
        self.character_assets = self.paths.character_assets
        self.character_assets.mkdir(parents=True, exist_ok=True)
        self.memory = MemoryStore(self.paths.memory)
        self.receipts_path = self.paths.receipts
        self.receipts = {}
        self.attachments = self.asset_catalog()  # 上传到工作台的原件也可被后续会话按需读取。
        self.embeddings = None
        self.embedding_signature = ''
        # 新会话可以接续本项目唯一的活动计划；不会跨项目读取计划库。
        with self.plans.connect() as db:
            current = db.execute('SELECT plan_id FROM study_plan_sessions WHERE user_id=? AND thread_id=?', (user_id, thread_id)).fetchone()
            if current is None:
                active = [p for p in self.plans.recent() if p.get('status') == 'active']
                if len(active) == 1:
                    db.execute('INSERT INTO study_plan_sessions(user_id,thread_id,plan_id) VALUES(?,?,?)', (user_id, thread_id, active[0]['plan_id']))

    def once(self, kind, key, arguments, action):
        """每次在项目锁内重读回执，避免新建workspace对象的旧缓存覆盖另一会话写入。"""
        with self.lock:
            self.receipts = json.loads(self.receipts_path.read_text(encoding='utf-8')) if self.receipts_path.exists() else {}
            return super().once(kind, key, arguments, action)

    def shared_document_store(self, document_id):
        """按项目引用核对共享PDF，搜索命中不是绕过读取范围的凭证。"""
        item = self.shared_knowledge.authorize(document_id)
        if item['id'] != document_id or item['format'] != 'pdf':
            raise ValueError('请提供已引用共用PDF的真实资料编号')
        return self.library.documents

    def asset_catalog(self, limit=None, *, strict=False):
        """只列当前项目和当前角色的原件元数据；不把文件全文塞入模型上下文。"""
        items = []
        for scope, folder in [('project',self.assets),('character',self.character_assets)]:
            paths = (p for p in folder.iterdir() if p.name.endswith('.meta.json')) if strict else folder.glob('*.meta.json')
            for path in sorted(paths, key=lambda p:p.stat().st_mtime, reverse=True)[:limit]:
                try:
                    if strict and not path.resolve().is_relative_to(folder.resolve()):
                        raise ValueError('附件元数据路径无效')
                    data = json.loads(path.read_text(encoding='utf-8'))
                    items.append({k:v for k,v in {**data,'scope':scope}.items() if k not in ('text','knowledge')})
                except (OSError,ValueError):
                    if strict:
                        from .document_errors import DocumentError
                        raise DocumentError('source_unavailable', '附件目录无法完整读取，请核对登记信息后重试。') from None
                    continue
        return items

    def asset(self, name):
        """按已公开文件名读取当前项目或当前角色原件；其他角色、绝对路径与越界链接均不可访问。"""
        from agent_core.workspace import find_attachment
        from .document_errors import DocumentError
        path = find_attachment(name, (self.assets, self.character_assets))
        if path is not None:
            return path
        raise DocumentError('resource_not_found', '当前项目和角色没有该附件。',
                            field='filename', execution_state='not_started',
                            query_status='empty', scope='当前项目和当前角色的指定附件')

    def text_attachment(self, name):
        """Resolve a visible file or an exact registered display name for a text read."""
        from .document_errors import DocumentError
        try:
            return self.asset(name)
        except DocumentError as error:
            if error.code != 'resource_not_found':
                raise
        # Session-only aliases also occur on imported legacy text attachments. Multiple catalogue
        # records for the same snapshot denote one candidate.
        matches = list(dict.fromkeys(item['filename'] for item in [*self.asset_catalog(strict=True), *self.attachments]
                                     if item.get('name') == name and item.get('filename')))
        if len(matches) > 1:
            raise DocumentError('invalid_reference', '同名附件有多个候选，请按资料目录中的 filename 选择。',
                                field='filename', candidates=matches, execution_state='not_started')
        return self.asset(matches[0]) if matches else None

    def local_file_asset(self, file_ref):
        """输入文件编号；返回当前项目快照文件名。拒绝其他项目编号和内容被改动的副本。

        此处不打开原始宿主路径；导入时的一次授权不会变成永久磁盘访问权限。
        """
        import re
        from .document_errors import DocumentError
        if not isinstance(file_ref, str) or not re.fullmatch(r'file-[0-9a-f]{32}', file_ref):
            raise DocumentError('invalid_reference', '本地文件编号无效，请使用导入结果中的file_ref；真实资产名称应填filename。',
                                field='file_ref', execution_state='not_started')
        # 不使用有40条上限的展示目录查找权限，较早导入的文件也应能按编号读取。
        for path in self.assets.glob('*.meta.json'):
            data = json.loads(path.read_text(encoding='utf-8'))
            if data.get('file_ref') != file_ref:
                continue
            asset = self.asset(data['filename'])
            if hashlib.sha256(asset.read_bytes()).hexdigest() != data['sha256']:
                raise DocumentError('source_changed', '项目内文件副本已变化，请重新导入后读取。',
                                    field='file_ref', execution_state='not_started')
            return data['filename']
        raise DocumentError('resource_not_found', '当前项目没有这个文件编号；不能引用其他项目的文件。',
                            field='file_ref', execution_state='not_started', scope='当前项目登记的file_ref')

    def import_attachment(self, name, raw, add_knowledge=False, scope='project'):
        """保存原件及提取结果，返回实际资产编号；是否加入长期知识库由显式操作指定。"""
        from .documents import extract_document, safe_name
        name = safe_name(name)
        parsed = extract_document(name, raw)
        asset_name = uuid4().hex[:12] + '-' + name
        folder = self.character_assets if scope == 'character' else self.assets
        stored=(self.character_blobs if scope=='character' else self.blobs).bind(raw,folder/asset_name)
        metadata = {'filename': asset_name, 'name': name, 'scope':scope, 'size': len(raw), **parsed,
                    'source_sha256':stored['sha256'],'storage_mode':stored['storage_mode']}
        metadata['index_requested'] = bool(add_knowledge)
        if parsed['format'] == 'pdf' and scope == 'project':
            metadata['document_id'] = self.documents.register(name, raw)['document_id']
        (folder / (asset_name + '.meta.json')).write_text(json.dumps(metadata, ensure_ascii=False), encoding='utf-8')
        if add_knowledge and parsed['text'].strip() and parsed['format'] != 'pdf':
            target_knowledge = self.character_knowledge if scope=='character' else self.knowledge
            metadata['knowledge'] = target_knowledge.add(name, parsed['text'], 'asset:' + asset_name)
        return metadata

    def prepare_document(self, document_id, *, progress=None, check=None, force=False, transcribe_all=False):
        """输入项目资料编号；解析后兑现工作台显式的入库选择，聊天附件不会自动成为长期知识。"""
        if check is None:
            from agent_core.durable import CURRENT_JOB
            job=CURRENT_JOB.get()
            check=job.control.check if job else None
        event = DOCUMENT_EVENTS.get()
        if event:
            event('document_parse_started', document_id=document_id)
        def report(state):
            if event:
                event('document_parse_progress', document_id=document_id, **state)
            if progress:
                progress(state)
        try:
            outline = self.documents.prepare(document_id,progress=report,check=check,force=force,transcribe_all=transcribe_all)
        except Exception as error:
            if event:
                from .document_errors import DocumentError
                feedback = error.as_tool_error() if isinstance(error, DocumentError) else {
                    'ok': False, 'error': {'error_type': type(error).__name__}}
                event('document_parse_failed', document_id=document_id, status='error', feedback=feedback)
            raise
        if event:
            event('document_parse_finished', document_id=document_id, status=outline['status'],
                  pages=outline.get('pages'), sections=len(outline.get('sections', [])), version=outline.get('version'))
        if check:check()
        requested = [a for a in self.asset_catalog() if a.get('document_id')==document_id and a.get('index_requested')]
        if requested and outline['status']=='ready':
            outline['knowledge']=self.index_document(document_id,check=check,progress=progress)
        return outline

    def index_document(self, document_id, *, check=None, progress=None):
        """已获用户入库要求后调用；不将文档正文放入主/子Agent对话。"""
        from .knowledge_ingestion import index_prepared
        if check is None:
            from agent_core.durable import CURRENT_JOB
            job=CURRENT_JOB.get()
            check=job.control.check if job else None
        return index_prepared(self.documents,self.knowledge,document_id,check=check,progress=progress)

    def import_text(self, name, text):
        """旧附件已在SessionRepository提取为文本时，保留原名并存为可按需读取的文本。"""
        metadata = self.import_attachment(Path(name).stem + '.txt', text.encode('utf-8'))
        metadata['name'] = name
        self.attachments.append({k:v for k,v in metadata.items() if k != 'text'})
        return metadata

    def delete_note(self, note_id, expected_version):
        """输入笔记编号和读取时的哈希；移入项目回收目录，保留恢复原件。"""
        with self.lock:
            note = self.notes.read(note_id)
            if hashlib.sha256(note.path.read_bytes()).hexdigest() != expected_version:
                raise ValueError('笔记已变化，请重新读取再删除')
            trash = self.root / 'trash'
            trash.mkdir(exist_ok=True)
            target = trash / (uuid4().hex[:8] + '-' + note.path.name)
            note.path.replace(target)
            return {'saved':True, 'deleted':True, 'note_id':note_id, 'recoverable_file':target.name}

    def report(self):
        """返回当前项目真实计划、练习、复习状态和用户事实，供日报/项目总结引用。"""
        from dataclasses import asdict
        return {'project_id': self.project_id, 'plans': self.plans.recent(),
                'current_plan': self.plan_service.context(self.thread_id),
                'practice': self.practice.recent(),
                'review': [asdict(x) for x in self.learning.pending_review()],
                'profile': self.memory.context(self.project_id, self.character_id)['project'],
                'knowledge_documents': self.knowledge.list(),
                'notice': '最近记录有数量上限；用户自述与批改证据不是掌握认证。生成报告须另存，不能覆盖笔记。'}
