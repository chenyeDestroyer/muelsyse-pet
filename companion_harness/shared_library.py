"""个人书架保存一份资料；项目只保存引用关系，模型只能读取已选资料。"""
import asyncio
from contextlib import closing
import hashlib
import json
from pathlib import Path
import threading
import time
from uuid import uuid4

from .blob_store import BlobStore, checked_path
from .document_store import DocumentStore
from .documents import extract_document, safe_name
from .knowledge import KnowledgeStore

_PROCESS = uuid4().hex
_LOCKS, _GUARD = {}, threading.Lock()


class SharedLibrary:
    def __init__(self, root):
        self.root = Path(root).resolve()
        self.knowledge = KnowledgeStore(self.root / 'knowledge')
        self.assets = self.root / 'assets'
        self.blobs = BlobStore(self.root, self.knowledge.path, self.assets / '.objects')
        self.documents = DocumentStore(self.root, blobs=self.blobs)
        with _GUARD:
            self.lock = _LOCKS.setdefault(str(self.root), threading.RLock())
        with closing(self.knowledge.connect()) as db, db:
            db.executescript('''
                CREATE TABLE IF NOT EXISTS library_materials(
                    id TEXT PRIMARY KEY,name TEXT NOT NULL,filename TEXT NOT NULL,
                    format TEXT NOT NULL,source_sha256 TEXT NOT NULL UNIQUE,
                    status TEXT NOT NULL,error TEXT NOT NULL DEFAULT '',
                    progress TEXT NOT NULL DEFAULT '{}',receipt TEXT NOT NULL DEFAULT '{}',
                    run_id TEXT NOT NULL DEFAULT '',run_owner TEXT NOT NULL DEFAULT '',
                    archived INTEGER NOT NULL DEFAULT 0,created REAL NOT NULL,updated REAL NOT NULL);
                CREATE TABLE IF NOT EXISTS library_references(
                    project_id TEXT NOT NULL,material_id TEXT NOT NULL,created REAL NOT NULL,
                    PRIMARY KEY(project_id,material_id));
                CREATE INDEX IF NOT EXISTS library_references_material ON library_references(material_id);
            ''')

    def material(self, identifier):
        with closing(self.knowledge.connect()) as db:
            row = db.execute('SELECT * FROM library_materials WHERE id=? AND archived=0', (identifier,)).fetchone()
        if row is None:
            raise ValueError('个人共用资料库没有这份资料，或资料已被移除')
        return dict(row)

    def _update(self, identifier, **values):
        values['updated'] = time.time()
        with closing(self.knowledge.connect()) as db, db:
            db.execute('UPDATE library_materials SET ' + ','.join(k + '=?' for k in values) + ' WHERE id=?',
                       (*values.values(), identifier))

    def upload(self, name, raw):
        """显式上传：原件去重；普通文本立即入库，PDF先登记，不在上传请求内调用模型。"""
        name = safe_name(name)
        parsed = extract_document(name, raw)
        sha = hashlib.sha256(raw).hexdigest()
        identifier = ('doc-' if parsed['format'] == 'pdf' else 'lib-') + sha[:24]
        with self.lock:
            with closing(self.knowledge.connect()) as db:
                old = db.execute('SELECT * FROM library_materials WHERE source_sha256=?', (sha,)).fetchone()
            if old:
                self._update(old['id'], archived=0)
                return {'saved': True, 'material_id': old['id'], 'filename': old['filename'],
                        'format': old['format'], 'status': old['status'], 'duplicate': True}
            filename = sha + Path(name).suffix.lower()
            self.blobs.bind(raw, self.assets / filename)
            receipt = {}
            status = 'asset_only'
            if parsed['format'] == 'pdf':
                self.documents.register(name, raw)
                status = 'registered'
            elif parsed['text'].strip():
                receipt = self.knowledge.add(name, parsed['text'], 'library:' + sha, document_id=identifier)
                status = 'ready'
            now = time.time()
            with closing(self.knowledge.connect()) as db, db:
                db.execute('INSERT INTO library_materials(id,name,filename,format,source_sha256,status,receipt,created,updated) '
                           'VALUES(?,?,?,?,?,?,?,?,?)', (identifier, name, filename, parsed['format'], sha, status,
                            json.dumps(receipt, ensure_ascii=False), now, now))
            return {'saved': True, 'material_id': identifier, 'filename': filename, 'format': parsed['format'],
                    'status': status, 'duplicate': False, 'truncated': parsed['truncated'], 'notice': parsed['notice']}

    def catalog(self, project_id):
        with closing(self.knowledge.connect()) as db:
            rows = db.execute('SELECT m.*,EXISTS(SELECT 1 FROM library_references r '
                'WHERE r.material_id=m.id AND r.project_id=?) AS selected,'
                '(SELECT count(*) FROM library_references r WHERE r.material_id=m.id) AS reference_count '
                'FROM library_materials m WHERE archived=0 ORDER BY m.created DESC', (project_id,)).fetchall()
            result = []
            for row in rows:
                item = dict(row)
                item['material_id'] = item.pop('id')
                item['selected'] = bool(item['selected'])
                if item['status'] == 'processing' and item['run_owner'] != _PROCESS:
                    item['status'] = 'interrupted'
                    item['error'] = '上次处理已中断，可以重新处理并复用已完成的缓存。'
                for key in ('progress', 'receipt'):
                    item[key] = json.loads(item[key])
                item.pop('run_owner')
                result.append(item)
        return result

    def reference(self, project_id, identifier, selected):
        if type(selected) is not bool:
            raise ValueError('selected必须是真正的布尔值')
        with self.lock:
            self.material(identifier)
            with closing(self.knowledge.connect()) as db, db:
                if selected:
                    db.execute('INSERT OR IGNORE INTO library_references VALUES(?,?,?)',
                               (project_id, identifier, time.time()))
                else:
                    db.execute('DELETE FROM library_references WHERE project_id=? AND material_id=?',
                               (project_id, identifier))
        return {'saved': True, 'material_id': identifier, 'selected': selected}

    def archive(self, identifier):
        """管理页移除：撤销全部引用，保留原件/解析/向量以便重新导入恢复。"""
        with self.lock:
            item = self.material(identifier)
            if item['status'] == 'processing' and item['run_owner'] == _PROCESS:
                raise ValueError('资料正在处理中，请等本次处理结束后再移除')
            with closing(self.knowledge.connect()) as db, db:
                db.execute('DELETE FROM library_references WHERE material_id=?', (identifier,))
                db.execute('UPDATE library_materials SET archived=1,updated=? WHERE id=?', (time.time(), identifier))
        return {'saved': True, 'archived': identifier, 'source_retained': True}

    def asset(self, identifier):
        item = self.material(identifier)
        path = checked_path(self.root, self.assets / item['filename'])
        if not path.is_file():
            raise ValueError('共用资料原件缺失，请重新导入')
        return path

    def read(self, identifier, start=0):
        item = self.material(identifier)
        if item['status'] != 'ready':
            raise ValueError('该资料尚未完成入库，请先解析并入库')
        if item['format'] == 'pdf':
            from .knowledge_chunking import read_window
            text = self.documents.artifact(identifier, 'document.md').read_text(encoding='utf-8')
            return {'title': item['name'], **read_window(text, max(0, int(start)))}
        return self.knowledge.read(identifier, start)

    def prepare(self, identifier):
        """后台调用现有PDF解析/AI边界/向量服务；状态和用量持久化，失败保留源文件。"""
        from agent_core.usage import CURRENT_USAGE, UsageLedger
        from .knowledge_ingestion import index_prepared
        with self.documents._lock(identifier):
            item = self.material(identifier)
            if item['format'] != 'pdf':
                raise ValueError('只有PDF需要单独执行解析入库')
            run_id = uuid4().hex
            folder = self.root / 'imports' / run_id
            folder.mkdir(parents=True)
            self._update(identifier, status='processing', error='', progress='{}', run_id=run_id, run_owner=_PROCESS)
            ledger, token = None, None
            try:
                ledger = UsageLedger(journal_path=folder / 'usage.jsonl', request_id=run_id)
                token = CURRENT_USAGE.set(ledger)
                def progress(value):
                    self._update(identifier, progress=json.dumps(value, ensure_ascii=False))
                outline = self.documents.prepare(identifier, progress=progress)
                if outline['status'] != 'ready':
                    raise ValueError('PDF未完整解析，暂未发布为可检索资料')
                receipt = index_prepared(self.documents, self.knowledge, identifier, progress=progress)
                ledger.close('completed')
                result = {**receipt, 'status': 'ready', 'run_id': run_id, 'usage': ledger.snapshot()}
                self._update(identifier, status='ready', error='', receipt=json.dumps(result, ensure_ascii=False))
                return result
            except BaseException as error:
                status = 'cancelled' if isinstance(error, asyncio.CancelledError) else 'failed'
                if ledger:
                    from agent_core.usage_journal import UsagePersistenceError
                    try:
                        ledger.close(status)
                    except UsagePersistenceError:
                        # 账本损坏不能阻止业务状态落盘，否则网页会永远停在“处理中”。
                        ledger.issue('journal_finalize_failed')
                result = {'status': status, 'run_id': run_id, 'error_type': type(error).__name__,
                          'usage': ledger.snapshot() if ledger else None}
                self._update(identifier, status=status, error=type(error).__name__ + '：处理未完成；原件和缓存保留，可重试。',
                             receipt=json.dumps(result, ensure_ascii=False))
                raise
            finally:
                if token is not None:
                    CURRENT_USAGE.reset(token)

    def for_project(self, project_id):
        return SelectedKnowledge(self, project_id)


class SelectedKnowledge:
    """程序生成的项目读取视图；不信任模型传入的项目编号，也不复制向量。"""
    def __init__(self, library, project_id):
        self.library, self.project_id = library, project_id

    def _materials(self):
        with closing(self.library.knowledge.connect()) as db:
            return {r['id']: dict(r) for r in db.execute('SELECT m.* FROM library_materials m '
                'JOIN library_references r ON r.material_id=m.id WHERE r.project_id=? AND m.archived=0 AND m.status=\'ready\'',
                (self.project_id,))}

    def _document_ids(self, materials):
        with closing(self.library.knowledge.connect()) as db:
            return [r['id'] for r in db.execute('SELECT id FROM documents')
                    if r['id'] in materials or r['id'].split(':p', 1)[0] in materials]

    def authorize(self, identifier):
        materials = self._materials()
        root = identifier if identifier in materials else identifier.split(':p', 1)[0]
        if root not in materials:
            with closing(self.library.knowledge.connect()) as db:
                row = db.execute('SELECT document_id FROM knowledge_contexts WHERE id=?', (identifier,)).fetchone()
            root = row['document_id'] if row else ''
        if root not in materials:
            raise ValueError('当前项目未引用这份共用资料，或资料尚未入库；请到工作台勾选引用')
        return materials[root]

    def search(self, query, **kwargs):
        materials = self._materials()
        result = self.library.knowledge.search(query, document_ids=self._document_ids(materials), **kwargs)
        # 读取最新引用，避免长向量调用期间被取消的引用继续作为结果返回。
        allowed = self._materials()
        matches = []
        for hit in result['matches']:
            root = hit['document_id'].split(':p', 1)[0]
            if root in allowed:
                matches.append({**hit, 'material_id': root, 'material_name': allowed[root]['name'],
                                'citation': 'shared:' + hit['citation'], 'knowledge_scope': 'shared'})
        return {**result, 'matches': matches, 'count': len(matches),
                'query_status': result['query_status'] if matches or result['query_status'] == 'retry' else 'empty'}

    def read(self, identifier, start=0):
        with self.library.lock:
            item = self.authorize(identifier)
            return {**self.library.knowledge.read(identifier, start), 'material_id': item['id'],
                    'material_name': item['name'], 'knowledge_scope': 'shared'}

    def revision(self, identifier, *, part=None, kind='document'):
        with self.library.lock:
            self.authorize(identifier)
            return self.library.knowledge.revision(identifier, part=part, kind=kind)

    def list(self):
        materials = self._materials()
        return [{'id': r['id'], 'title': r['name'], 'source': 'shared', 'format': r['format']} for r in materials.values()]
