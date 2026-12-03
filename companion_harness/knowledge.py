"""项目/角色知识库：内容哈希分块、词项检索、可选向量融合与可追溯来源。"""
import hashlib
import json
import math
import re
from companion_harness import store_backend as storage
from collections import Counter
from contextlib import closing
from pathlib import Path
from uuid import uuid4

from .knowledge_chunking import CHUNKER_VERSION, build_index, read_window
from .knowledge_scoring import bm25_scores, selected_scorer


class IndexChanged(RuntimeError):
    """向量请求期间发生重新入库；旧向量不得覆盖新分块。"""


def tokens(text):
    words = re.findall(r'[a-z0-9_]+', text.casefold())
    for run in re.findall(r'[\u4e00-\u9fff]+', text):
        words.extend(run[i:i+2] for i in range(max(1, len(run)-1)))
    return words


class KnowledgeStore:
    def __init__(self, root):
        """输入已经限定范围的目录；知识库本身不接受任意项目编号或路径。"""
        self.root = Path(root).resolve()
        self.root.mkdir(parents=True, exist_ok=True)
        self.path = self.root / 'knowledge.sqlite'
        if storage.initialize(self.path, 'documents', 'chunks', 'knowledge_contexts', 'knowledge_imports'):
            return
        with closing(self.connect()) as db, db:
            db.executescript('CREATE TABLE IF NOT EXISTS documents(id TEXT PRIMARY KEY,title TEXT,content TEXT,source TEXT,digest TEXT); CREATE TABLE IF NOT EXISTS chunks(document_id TEXT,part INTEGER,text TEXT,vector TEXT DEFAULT NULL,signature TEXT DEFAULT NULL,PRIMARY KEY(document_id,part));')
            # 表结构读取与迁移必须串行；executescript会提交旧事务，故在它之后获取写锁。
            db.execute('BEGIN IMMEDIATE')
            existing = {r['name'] for r in db.execute('PRAGMA table_info(chunks)')}
            for name, declaration in {
                'parent_id': 'TEXT', 'page_start': 'INTEGER', 'page_end': 'INTEGER',
                'char_start': 'INTEGER', 'char_end': 'INTEGER', 'heading_path': 'TEXT',
                'kind': 'TEXT', 'chunker_version': 'TEXT', 'warnings': "TEXT DEFAULT '[]'",
                'source_spans': "TEXT DEFAULT '[]'", 'heading_sources': "TEXT DEFAULT '[]'",
                'summary_title':'TEXT', 'previous_chunk':'TEXT', 'next_chunk':'TEXT',
            }.items():
                if name not in existing:
                    db.execute(f'ALTER TABLE chunks ADD COLUMN {name} {declaration}')
            db.execute('CREATE TABLE IF NOT EXISTS knowledge_contexts('
                       'id TEXT PRIMARY KEY,document_id TEXT,title TEXT,content TEXT,page_start INTEGER,'
                       'page_end INTEGER,heading_path TEXT,kind TEXT,source_spans TEXT,chunker_version TEXT)')
            db.execute('CREATE INDEX IF NOT EXISTS knowledge_contexts_document ON knowledge_contexts(document_id)')
            db.execute('CREATE INDEX IF NOT EXISTS chunks_parent ON chunks(parent_id)')
            db.execute('CREATE TABLE IF NOT EXISTS knowledge_imports(document_id TEXT PRIMARY KEY,fingerprint TEXT,version TEXT,state TEXT,error TEXT)')

    def connect(self):
        db = storage.connect(self.path, timeout=10)
        db.row_factory = storage.Row
        return db

    def add(self, title, content, source='import', document_id=None):
        """输入标题、提取文本和来源；返回ID。相同来源和内容幂等，内容更新同步替换全部旧分块。"""
        if not isinstance(content, str) or not content.strip():
            raise ValueError('知识正文不能为空；图片请用视觉工具')
        digest = hashlib.sha256(content.encode()).hexdigest()
        with closing(self.connect()) as db, db:
            old = db.execute('SELECT id,digest FROM documents WHERE source=? AND title=?', (source, title)).fetchone()
            identifier = document_id or (old['id'] if old else uuid4().hex)
            if old and old['digest'] == digest and old['id'] == identifier and self._indexed(db, identifier):
                return {'saved': True, 'id': old['id'], 'duplicate': True}
            parents, chunks = build_index(identifier, title, [{'document_id': identifier,
                'page': None, 'text': content, 'offset': 0}])
            db.execute('INSERT INTO documents VALUES(?,?,?,?,?) ON CONFLICT(id) DO UPDATE SET title=excluded.title,content=excluded.content,source=excluded.source,digest=excluded.digest', (identifier, title, content, source, digest))
            db.execute('DELETE FROM chunks WHERE document_id=?', (identifier,))
            db.execute('DELETE FROM knowledge_contexts WHERE document_id=?', (identifier,))
            self._write_index(db, parents, chunks)
        return {'saved': True, 'id': identifier, 'digest': digest, 'chunks': len(chunks),
                'chunker_version': CHUNKER_VERSION}

    @staticmethod
    def _indexed(db, identifier):
        row = db.execute('SELECT count(*) AS n,sum(chunker_version=?) AS current FROM chunks WHERE document_id=?',
                         (CHUNKER_VERSION, identifier)).fetchone()
        return bool(row['n'] and row['current'] == row['n'])

    @staticmethod
    def _write_index(db, parents, chunks):
        for parent in parents:
            db.execute('INSERT INTO knowledge_contexts VALUES(?,?,?,?,?,?,?,?,?,?)',
                (parent['id'], parent['document_id'], parent['title'], parent['content'], parent['page_start'],
                 parent['page_end'], parent['heading_path'], parent['kind'],
                 json.dumps(parent['source_spans'], ensure_ascii=False), parent.get('chunker_version',CHUNKER_VERSION)))
        columns = ('document_id', 'part', 'text', 'parent_id', 'page_start', 'page_end',
                   'char_start', 'char_end', 'heading_path', 'kind', 'chunker_version', 'warnings',
                   'source_spans','heading_sources','summary_title','previous_chunk','next_chunk')
        for chunk in chunks:
            values = {**chunk, 'warnings': json.dumps(chunk['warnings']),
                      'source_spans':json.dumps(chunk.get('source_spans',[]),ensure_ascii=False),
                      'heading_sources':json.dumps(chunk.get('heading_sources',[]),ensure_ascii=False)}
            db.execute(f'INSERT INTO chunks({",".join(columns)}) VALUES({",".join("?" for _ in columns)})',
                       tuple(values.get(name) for name in columns))

    def list(self):
        with closing(self.connect()) as db:
            return [dict(r) for r in db.execute('SELECT id,title,source,digest,length(content) AS chars FROM documents ORDER BY rowid DESC LIMIT 500')]

    def replace_pdf(self,document_id,title,version,pages):
        """原子按物理页保存PDF，父条目是目录；不把长书截为50万字符，不自动核对公式。"""
        if not re.fullmatch(r'doc-[a-f0-9]{24}',document_id) or not isinstance(version,str) or not version:
            raise ValueError('PDF需要真实资料编号和解析版本')
        if not isinstance(pages,list) or not 1<=len(pages)<=1000:
            raise ValueError('PDF入库需要1～1000个完整物理页')
        if [p.get('page') for p in pages]!=list(range(1,len(pages)+1)):
            raise ValueError('PDF物理页必须完整且按顺序，不能将片段当整书入库')
        items=[]; inputs=[]
        for page in pages:
            text=page.get('markdown','')
            if not isinstance(text,str) or not text.strip():
                raise ValueError('PDF单页正文不能为空')
            from .pdf_transcription import has_bad_glyphs
            if has_bad_glyphs(text):
                raise ValueError(f'物理页{page["page"]}正文存在乱码，请先完成视觉转写后再入库；原知识库未更新')
            number=page['page'];identifier=f'{document_id}:p{number:04d}'
            prefix=f'# {title} · 物理页 {number}\n\n资料编号：{document_id}\n解析版本：{version}\n公式以原页为准，自动文字和草稿未经核对。\n\n'
            content=prefix+text
            items.append((identifier,f'{title} · 物理页 {number}',content,f'document:{document_id}:page:{number}'))
            inputs.append({'document_id':identifier,'page':number,'text':text,'offset':len(prefix)})
        overview=f'# {title}\n\n资料编号：{document_id}\n物理页数：{len(pages)}\n解析版本：{version}\n正文按物理页存储和检索。公式未逐式核对。'
        items.append((document_id,title,overview,'document:'+document_id))
        parents, index_chunks = build_index(document_id, title, inputs)
        overview_parents, overview_chunks = build_index(document_id + ':overview', title,
            [{'document_id':document_id,'page':None,'text':overview,'offset':0}])
        # 目录父级与页面父级由同一资料拥有，删除/重建可以一起处理。
        for parent in overview_parents:parent['document_id']=document_id
        parents += overview_parents; index_chunks += overview_chunks
        changed=0
        with closing(self.connect()) as db,db:
            db.execute('BEGIN IMMEDIATE')
            # 兼容旧的整书单条入库编号，避免同一本书的新旧全文重复参与召回。
            legacy=db.execute('SELECT id FROM documents WHERE source=? AND id<>?',
                              ('document:'+document_id,document_id)).fetchall()
            for row in legacy:
                db.execute('DELETE FROM chunks WHERE document_id=?',(row['id'],))
                db.execute('DELETE FROM knowledge_contexts WHERE document_id=?',(row['id'],))
                db.execute('DELETE FROM documents WHERE id=?',(row['id'],))
                changed+=1
            wanted={item[0] for item in items}
            prefix=document_id+':p'
            old=db.execute('SELECT id FROM documents WHERE substr(id,1,?)=?',(len(prefix),prefix)).fetchall()
            for row in old:
                if row['id'] not in wanted:
                    db.execute('DELETE FROM chunks WHERE document_id=?',(row['id'],))
                    db.execute('DELETE FROM documents WHERE id=?',(row['id'],))
                    changed+=1
            if not changed:
                for identifier,name,content,source in items:
                    old=db.execute('SELECT digest FROM documents WHERE id=?',(identifier,)).fetchone()
                    if (old is None or old['digest'] != hashlib.sha256(content.encode()).hexdigest()
                            or not self._indexed(db,identifier)):
                        changed=1;break
            if changed:
                # 同一题可能跨页；重建这一份资料的父级与小块，禁止只更新半道题。
                db.execute('DELETE FROM knowledge_imports WHERE document_id=?',(document_id,))
                db.execute('DELETE FROM chunks WHERE document_id=? OR substr(document_id,1,?)=?',
                           (document_id,len(prefix),prefix))
                db.execute('DELETE FROM knowledge_contexts WHERE document_id=?',(document_id,))
            for identifier,name,content,source in items:
                digest=hashlib.sha256(content.encode()).hexdigest()
                old=db.execute('SELECT digest FROM documents WHERE id=?',(identifier,)).fetchone()
                if old and old['digest']==digest:continue
                db.execute('INSERT INTO documents VALUES(?,?,?,?,?) ON CONFLICT(id) DO UPDATE SET '
                           'title=excluded.title,content=excluded.content,source=excluded.source,digest=excluded.digest',
                           (identifier,name,content,source,digest))
            if changed:self._write_index(db,parents,index_chunks)
            chunks=db.execute('SELECT count(*) FROM chunks WHERE document_id=? OR substr(document_id,1,?)=?',
                              (document_id,len(prefix),prefix)).fetchone()[0]
        return {'saved':True,'id':document_id,'document_id':document_id,'pages':len(pages),'chunks':chunks,
                'version':version,'duplicate':changed==0,'index_mode':'structured_physical_pages',
                'contexts':len(parents),'chunker_version':CHUNKER_VERSION,
                'notice':'完整页已保存；按题目、段落和公式边界分块，父级可跨页；公式未逐式核对；向量在语义检索时生成。'}

    def read(self, identifier, start=0, length=None):
        with closing(self.connect()) as db:
            row = db.execute('SELECT * FROM documents WHERE id=?', (identifier,)).fetchone()
            parent = self._parent(db,identifier) if row is None else None
        if parent is not None:
            return {**parent, **read_window(parent['content'], start, length), 'source':'knowledge_context',
                    'source_version': hashlib.sha256(parent['content'].encode()).hexdigest(), 'read_kind': 'context',
                    'notice':'完整性指已保存的父级正文是否完整返回，不证明原资料题干或数学结论正确。'}
        if row is None:
            raise ValueError('当前知识库没有该编号')
        start = max(0, int(start))
        text = row['content']
        return {'id': identifier, 'document_id': identifier, 'title': row['title'], 'source': row['source'],
                'source_version': hashlib.sha256(text.encode()).hexdigest(), 'read_kind': 'document',
                **read_window(text,start,length)}

    def revision(self, identifier, *, part=None, kind='document'):
        """Read only one source's content fingerprint; no retrieval, embedding or model call."""
        with closing(self.connect()) as db:
            if kind == 'chunk':
                row = db.execute('SELECT text FROM chunks WHERE document_id=? AND part=?', (identifier,part)).fetchone()
            elif kind == 'context':
                row = db.execute('SELECT content FROM knowledge_contexts WHERE id=?', (identifier,)).fetchone()
            elif kind == 'document':
                row = db.execute('SELECT content FROM documents WHERE id=?', (identifier,)).fetchone()
            else:
                raise ValueError('未知知识范围')
        return hashlib.sha256(row[0].encode()).hexdigest() if row else None

    @staticmethod
    def _parent(db, identifier):
        # 只读检查器也能读取尚未迁移的老数据库。
        if not db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='knowledge_contexts'").fetchone():
            return None
        row=db.execute('SELECT * FROM knowledge_contexts WHERE id=?',(identifier,)).fetchone()
        if row is None:return None
        value=dict(row);value['source_spans']=json.loads(value['source_spans'])
        return value

    def delete(self, identifier):
        with closing(self.connect()) as db, db:
            # AI块可能跨页：删除任一源页时一并移除依赖该页的块，禁止残留旧正文。
            ai_rows=db.execute("SELECT document_id,part,parent_id,source_spans FROM chunks WHERE chunker_version='ai-boundaries-v1'").fetchall()
            for row in ai_rows:
                if any(s.get('document_id')==identifier for s in json.loads(row['source_spans'] or '[]')):
                    db.execute('DELETE FROM chunks WHERE document_id=? AND part=?',(row['document_id'],row['part']))
                    db.execute('DELETE FROM knowledge_contexts WHERE id=?',(row['parent_id'],))
            db.execute("UPDATE knowledge_imports SET state='invalidated' WHERE document_id=?",(identifier.split(':p')[0],))
            parents={r['parent_id'] for r in db.execute(
                'SELECT DISTINCT parent_id FROM chunks WHERE document_id=? AND parent_id IS NOT NULL',
                (identifier,))}
            parents.update(r['id'] for r in db.execute(
                'SELECT id FROM knowledge_contexts WHERE document_id=?',(identifier,)))
            # 删除单页时，其他页不能再通过旧父级读到已删除的条件；剩余小块仍可搜索。
            for parent_id in parents:
                db.execute('DELETE FROM knowledge_contexts WHERE id=?',(parent_id,))
                db.execute('UPDATE chunks SET parent_id=NULL WHERE parent_id=?',(parent_id,))
            db.execute('DELETE FROM chunks WHERE document_id=?', (identifier,))
            db.execute('DELETE FROM documents WHERE id=?', (identifier,))
            db.execute('DELETE FROM knowledge_contexts WHERE document_id=?', (identifier,))
            if re.fullmatch(r'doc-[a-f0-9]{24}',identifier):
                prefix=identifier+':p'
                db.execute('DELETE FROM chunks WHERE substr(document_id,1,?)=?',(len(prefix),prefix))
                db.execute('DELETE FROM documents WHERE substr(id,1,?)=?',(len(prefix),prefix))
        return {'saved': True, 'deleted': identifier}

    def search(self, query, limit=6, embeddings=None, signature='', context='auto', context_budget=None, *, document_ids=None, rerank=False):
        """输入问题；返回有引用编号的真实分块。可选向量与词项排名RRF融合，向量失败明确降级。"""
        if not isinstance(query, str) or not query.strip():
            raise ValueError('知识查询不能为空')
        if context not in ('auto','none'):raise ValueError('context须为auto或none')
        context_budget = None if context_budget is None else max(0, int(context_budget))
        with closing(self.connect()) as db:
            sql = 'SELECT c.*,d.title,d.source FROM chunks c JOIN documents d ON d.id=c.document_id'
            arguments = ()
            if document_ids is not None:
                sql += ' WHERE c.document_id IN (SELECT value FROM json_each(?))'
                arguments = (json.dumps(list(document_ids)),)
            rows = [dict(r) for r in db.execute(sql, arguments)]
        q = set(tokens(query))
        lexical_scorer = selected_scorer()
        bm25 = bm25_scores([tokens(row['title']+' '+row['text']) for row in rows], q) if lexical_scorer == 'bm25' else None
        lexical = []
        for i, row in enumerate(rows):
            if bm25 is not None:
                score = bm25[i]
            else:
                counts = Counter(tokens(row['title']+' '+row['text']))
                score = sum(math.log1p(counts[t]) for t in q if counts[t]) / (1 + len(row['text']) / 1600)
            if score > 0:
                lexical.append((i, score))
        lexical.sort(key=lambda x: -x[1])
        ranks = {i: 1 / (60 + rank) for rank, (i, _) in enumerate(lexical, 1)}
        mode, warning = 'lexical', ''
        if embeddings is not None and rows:
            try:
                missing = [i for i,r in enumerate(rows) if not r['vector'] or r['signature'] != signature]
                for offset in range(0, len(missing), 24):
                    group = missing[offset:offset+24]
                    from record_embeddings import embed
                    vectors = embed(embeddings,[rows[i]['text'] for i in group],phase='knowledge_embedding')
                    if len(vectors) != len(group):
                        raise ValueError('向量数量不匹配')
                    with closing(self.connect()) as db, db:
                        for i, vector in zip(group, vectors):
                            if not vector or any(not math.isfinite(float(x)) for x in vector):
                                raise ValueError('无效向量')
                            rows[i]['vector'] = json.dumps(vector)
                            updated=db.execute('UPDATE chunks SET vector=?,signature=? WHERE document_id=? AND part=? AND text=?',
                                (rows[i]['vector'],signature,rows[i]['document_id'],rows[i]['part'],rows[i]['text']))
                            if updated.rowcount!=1:raise IndexChanged()
                from record_embeddings import embed
                vector = embed(embeddings,[query],query=True,phase='knowledge_embedding')[0]
                qnorm = math.sqrt(sum(x*x for x in vector))
                semantic = []
                for i, row in enumerate(rows):
                    v = json.loads(row['vector'])
                    if len(v) != len(vector) or not qnorm:
                        raise ValueError('向量维度发生变化')
                    norm = math.sqrt(sum(x*x for x in v))
                    score = sum(a*b for a,b in zip(v, vector)) / (norm*qnorm) if norm else 0
                    if score >= .3:
                        semantic.append((i, score))
                semantic.sort(key=lambda x: -x[1])
                for rank, (i, _) in enumerate(semantic, 1):
                    ranks[i] = ranks.get(i, 0) + 1 / (60 + rank)
                mode = 'hybrid_rrf'
            except IndexChanged:
                return {'query_status':'retry','count':0,'matches':[],'mode':'retry',
                    'lexical_scorer': lexical_scorer,
                    'warning':'知识库在向量请求期间更新，请重新检索；旧向量未写入新分块。',
                    'context_mode':context,'context_chars':0,'context_budget':context_budget,'context_truncated':False}
            except Exception as error:
                warning = '向量检索失败，降级词项检索：' + type(error).__name__
        wanted = max(1, min(12, limit))
        from .knowledge_reranking import enabled, rerank as rerank_candidates
        candidate_count = 12 if rerank and enabled() else wanted
        best = sorted(ranks, key=lambda i: -ranks[i])[:candidate_count]
        reranking = None
        rerank_scores = {}
        if rerank:
            reranking = rerank_candidates(query, [rows[i] for i in best])
            if reranking['status'] == 'completed':
                rerank_scores = {best[position]: score for position, score in reranking.pop('scores').items()}
                best = [best[position] for position in reranking.pop('order')]
            elif reranking['status'] in ('fallback', 'not_configured'):
                warning = '；'.join(filter(None, [warning, '知识库重排未完成，保留原检索顺序']))
        best = best[:wanted]
        hits=[];used=0;expanded=set();context_truncated=False
        with closing(self.connect()) as db:
            for i in best:
                row=rows[i]
                validated=row.get('chunker_version') in (CHUNKER_VERSION,'ai-boundaries-v1')
                excerpt = {'content': row['text'], 'complete': True, 'required_chars': 0}
                hit={'document_id':row['document_id'],'part':row['part'],
                     'source_version':hashlib.sha256(row['text'].encode()).hexdigest(),
                     'citation':f"{row['document_id']}:{row['part']}",'title':row['title'],
                     'source':row['source'],'excerpt':excerpt['content'],'score':ranks[i],
                     'excerpt_complete':excerpt['complete'],'excerpt_required_chars':excerpt['required_chars']}
                if i in rerank_scores:
                    hit['rerank_score'] = rerank_scores[i]
                for name in ('parent_id','page_start','page_end','char_start','char_end','heading_path','kind','chunker_version'):
                    hit[name]=row.get(name)
                hit['warnings']=json.loads(row.get('warnings') or '[]')
                for name in ('source_spans','heading_sources'):hit[name]=json.loads(row.get(name) or '[]')
                for name in ('summary_title','previous_chunk','next_chunk'):hit[name]=row.get(name)
                if not validated:hit['warnings'].append('legacy_unvalidated_chunk_reimport_recommended')
                parent_id=hit['parent_id']
                if context=='auto' and parent_id:
                    if parent_id in expanded:
                        hit['context_ref']=parent_id
                    else:
                        expanded.add(parent_id)
                        parent=self._parent(db,parent_id)
                        if parent:
                            window=read_window(parent['content'], 0, None if context_budget is None else context_budget-used)
                            used+=len(window['content'])
                            hit['context']={**parent,**window,
                                'source_version':hashlib.sha256(parent['content'].encode()).hexdigest()}
                            context_truncated |= not window['complete']
                hits.append(hit)
        return {'query_status': 'found' if hits else 'empty', 'count': len(hits), 'matches': hits,
                'mode': mode, 'lexical_scorer': lexical_scorer, 'warning': warning,'context_mode':context,'context_chars':used,
                'context_budget':context_budget,'context_truncated':context_truncated,
                'context_notice':'context仅指已保存的题目/章节范围；truncated时用knowledge_read读取parent_id并按next_start继续。',
                **({'rerank': reranking} if reranking is not None else {})}

    def graph(self):
        """返回可验证的文档—主题词关系图；不是模型猜测的学科因果图。每条边含实际来源。"""
        with closing(self.connect()) as db:
            rows = [dict(r) for r in db.execute('SELECT id,title,content FROM documents ORDER BY rowid DESC LIMIT 100')]
        nodes, edges, seen = [], [], set()
        for row in rows:
            nodes.append({'id': row['id'], 'label': row['title'], 'type': 'document'})
            topics = [x for x,_ in Counter(tokens(row['title']+' '+row['content'])).most_common(8) if len(x)>1][:5]
            for topic in topics:
                key = 'term:' + topic
                if key not in seen:
                    nodes.append({'id': key, 'label': topic, 'type': 'term'}); seen.add(key)
                edges.append({'source': row['id'], 'target': key, 'relation': '包含词项', 'evidence_id': row['id']})
        return {'nodes': nodes, 'edges': edges, 'kind': 'document_term_graph', 'notice': '由当前知识正文重新生成；表示词项共现，不证明知识掌握或语义因果。'}
