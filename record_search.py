"""可重建的业务候选索引。候选不代表用户已选择，也不代表全库统计事实。"""
from contextlib import contextmanager
from datetime import datetime, timezone
import json
import math
from pathlib import Path
import re
from companion_harness import store_backend as storage
import threading
from uuid import uuid4

from record_sources import KINDS, OWNERS, RecordSearchError, source_rows
from record_embeddings import embed

_INDEX_LOCKS = {}
_INDEX_LOCK_GUARD = threading.Lock()


def index_lock(database, user_id, kind):
    with _INDEX_LOCK_GUARD:
        return _INDEX_LOCKS.setdefault((str(Path(database).resolve()),user_id,kind), threading.RLock())


def terms(text):
    result = re.findall(r'[a-z0-9_]+', text.casefold())
    for run in re.findall(r'[\u4e00-\u9fff]+', text):
        result.extend(run[i:i+2] for i in range(max(1,len(run)-1)))
    return set(result)


def vector_value(vector, dimension=None):
    if (not isinstance(vector, (list,tuple)) or not vector
        or any(type(v) not in (int,float) or not math.isfinite(v) for v in vector)
        or (dimension is not None and len(vector) != dimension)):
        raise ValueError('向量维度或数值无效')
    norm = math.sqrt(sum(v*v for v in vector))
    if not math.isfinite(norm) or norm <= 0:
        raise ValueError('向量范数无效')
    return [v/norm for v in vector]


class RecordSearch:
    def __init__(self, database, user_id):
        self.database, self.user_id = Path(database), user_id
        if not isinstance(user_id,str) or not user_id.strip():
            raise ValueError('需要绑定的用户编号')
        with self.connect() as db:
            db.executescript('''
                CREATE TABLE IF NOT EXISTS record_search_chunks (
                    user_id TEXT NOT NULL, resource_type TEXT NOT NULL, resource_id TEXT NOT NULL,
                    part INTEGER NOT NULL, text TEXT NOT NULL, source_version TEXT NOT NULL,
                    vector TEXT, signature TEXT,
                    PRIMARY KEY(user_id,resource_type,resource_id,part));
                CREATE TABLE IF NOT EXISTS record_search_runs (
                    seq INTEGER PRIMARY KEY AUTOINCREMENT, user_id TEXT NOT NULL, thread_id TEXT NOT NULL,
                    search_id TEXT NOT NULL UNIQUE, resource_type TEXT NOT NULL, created_at TEXT NOT NULL,
                    payload TEXT NOT NULL);
                CREATE INDEX IF NOT EXISTS record_search_scope ON record_search_runs(user_id,thread_id,seq);
            ''')

    @contextmanager
    def connect(self):
        db = storage.connect(self.database, timeout=10)
        db.row_factory = storage.Row
        try:
            yield db
            db.commit()
        except BaseException:
            db.rollback()
            raise
        finally:
            db.close()

    def read(self, resource_type, resource_id, expected_version=''):
        """从原表读取，编号与版本校验失败时要求重新定位，不回退到旧候选。"""
        with self.connect() as db:
            rows = source_rows(db, self.user_id, resource_type, resource_id)
        if not rows:
            raise RecordSearchError('record_not_visible','记录不存在或不属于当前用户/项目，请重新定位')
        item = rows[0]
        if expected_version and expected_version != item['source_version']:
            raise RecordSearchError('record_version_changed','候选对应的原记录已变化，请重新搜索并核对')
        return {**item['record'], 'source_version':item['source_version']}

    def _sync(self, kind):
        """先在短事务内对账全文；不依赖最近20条，不在事务中调用网络。"""
        with self.connect() as db:
            db.execute('BEGIN IMMEDIATE')
            sources = source_rows(db, self.user_id, kind)
            current = {item['resource_id']:item for item in sources}
            old = db.execute('SELECT DISTINCT resource_id,source_version FROM record_search_chunks '
                             'WHERE user_id=? AND resource_type=?', (self.user_id,kind)).fetchall()
            versions = {r['resource_id']:r['source_version'] for r in old}
            for identifier in set(versions)-set(current):
                db.execute('DELETE FROM record_search_chunks WHERE user_id=? AND resource_type=? AND resource_id=?',
                           (self.user_id,kind,identifier))
            for identifier, item in current.items():
                if versions.get(identifier) == item['source_version']:
                    continue
                db.execute('DELETE FROM record_search_chunks WHERE user_id=? AND resource_type=? AND resource_id=?',
                           (self.user_id,kind,identifier))
                # 短记录一片；长题干/答案确定性切片，编号仍指向原记录，计数不会按片段增加。
                for part, start in enumerate(range(0,len(item['text']),1400)):
                    db.execute('INSERT INTO record_search_chunks VALUES(?,?,?,?,?,?,NULL,NULL)',
                        (self.user_id,kind,identifier,part,item['text'][start:start+1600],item['source_version']))
            rows = [dict(r) for r in db.execute('SELECT * FROM record_search_chunks WHERE user_id=? AND resource_type=? '
                                               'ORDER BY resource_id,part', (self.user_id,kind))]
        return current, rows

    def _fill_vectors(self, rows, kind, backend, signature, limit):
        """同一进程并发子任务共享补建锁；取得锁后重读缓存，网络调用不占SQLite事务。"""
        with index_lock(self.database,self.user_id,kind):
            with self.connect() as db:
                cached = {(r['resource_id'],r['part'],r['source_version']):(r['vector'],r['signature'])
                    for r in db.execute('SELECT * FROM record_search_chunks WHERE user_id=? AND resource_type=?',
                                        (self.user_id,kind))}
            missing = []
            for index,row in enumerate(rows):
                key = (row['resource_id'],row['part'],row['source_version'])
                if key not in cached:
                    continue  # 并发源更新：不为已失效片段付费；回读检查将拒绝旧候选。
                row['vector'],row['signature'] = cached[key]
                if not row['vector'] or row['signature']!=signature:
                    missing.append(index)
            for offset in range(0,min(len(missing),limit),16):
                group = missing[offset:min(offset+16,limit)]
                vectors = embed(backend,[rows[i]['text'] for i in group])
                normalized = [vector_value(v) for v in vectors]
                if len({len(v) for v in normalized})!=1:
                    raise ValueError('批内向量维度不一致')
                with self.connect() as db:
                    for index,vector in zip(group,normalized):
                        encoded = json.dumps(vector,allow_nan=False)
                        db.execute('UPDATE record_search_chunks SET vector=?,signature=? WHERE user_id=? '
                                   'AND resource_type=? AND resource_id=? AND part=? AND source_version=?',
                            (encoded,signature,self.user_id,kind,rows[index]['resource_id'],
                             rows[index]['part'],rows[index]['source_version']))
                        rows[index].update(vector=encoded,signature=signature)

    def search(self, query, resource_type, *, limit=5, embeddings=None, signature='', thread_id='', original_text='', embedding_limit=32, trigger_message_id=''):
        if not isinstance(query, str) or not query.strip():
            raise ValueError('搜索描述须为非空文本')
        if resource_type not in KINDS:
            raise ValueError('不支持的业务记录类型')
        if type(limit) is not int or not 1 <= limit <= 10:
            raise ValueError('候选数须为1～10的整数')
        if type(embedding_limit) is not int or not 0 <= embedding_limit <= 128:
            raise ValueError('向量补建预算须为0～128的整数')
        if not isinstance(original_text, str) or any(not isinstance(v,str) or len(v)>4000 for v in (thread_id,signature,trigger_message_id)):
            raise ValueError('搜索上下文或模型签名无效')
        sources, rows = self._sync(resource_type)
        query_terms = terms(query)
        lexical = []
        for index, row in enumerate(rows):
            overlap = query_terms & terms(row['text'])
            if overlap:
                lexical.append((index, len(overlap)/math.sqrt(max(1,len(terms(row['text']))))))
        lexical.sort(key=lambda v:(-v[1],v[0]))
        semantic, warning, mode = [], '', 'lexical'
        signature = signature or (type(embeddings).__name__ if embeddings else '')
        semantic_complete = False
        if embeddings is not None and rows:
            try:
                self._fill_vectors(rows,resource_type,embeddings,signature,embedding_limit)
                valid = [(i,row) for i,row in enumerate(rows) if row['vector'] and row['signature']==signature]
                if valid:
                    query_vector = vector_value(embed(embeddings,[query],query=True)[0])
                    for index,row in valid:
                        vector = vector_value(json.loads(row['vector']),len(query_vector))
                        score = sum(a*b for a,b in zip(vector,query_vector))
                        # 起始召回门槛，不是正确率/概率；真实评测需继续校准。
                        if score >= .45:
                            semantic.append((index,score))
                    semantic.sort(key=lambda v:(-v[1],v[0]))
                    mode = 'hybrid_rrf'
                semantic_complete = len(valid)==len(rows)
            except Exception as error:
                semantic = []
                mode = 'lexical'
                warning = '语义检索失败，已保留词项搜索；原因类型：'+type(error).__name__
        pending = sum(not r['vector'] or r['signature']!=signature for r in rows)
        if embeddings is not None and pending:
            warning += ('；' if warning else '') + f'尚有{pending}个片段未完成当前模型的向量索引'
        ranks = {}
        for ranking in (lexical,semantic):
            for rank,(index,_) in enumerate(ranking,1):
                ranks[index] = ranks.get(index,0.) + 1/(60+rank)
        cosine = dict(semantic)
        candidates, seen = [], set()
        for index in sorted(ranks,key=lambda i:(-ranks[i],i)):
            row = rows[index]
            identifier = row['resource_id']
            if identifier in seen:
                continue
            seen.add(identifier)
            try:
                actual = self.read(resource_type,identifier,row['source_version'])
            except ValueError:
                warning += '；搜索期间源记录变化，请重新搜索'
                continue
            item = sources[identifier]
            candidates.append({'resource_type':resource_type,'resource_id':identifier,'owner':OWNERS[resource_type],'topic':item['topic'],
                'archive_id':item['archive_id'],'created_at':item['created_at'],
                'source_version':row['source_version'],'excerpt':row['text'],
                'excerpt_truncated':len(row['text']) < len(item['text']),'matched_part':row['part'],
                'rank_score':round(ranks[index],6),'cosine':cosine.get(index),
                'matched_terms':sorted(query_terms & terms(row['text'])),
                'searched_fields':{'learning_record':['topic','detail'],'practice_archive':['topic','question'],
                                  'practice_attempt':['topic','question','answer','feedback']}[resource_type]})
            if len(candidates)>=limit:
                break
        result = {'query':query,'resource_type':resource_type,'owner':OWNERS[resource_type],'candidate_only':True,'candidates':candidates,
            'candidate_limit':limit,'mode':mode,'semantic_available':mode=='hybrid_rrf',
            'semantic_configured':embeddings is not None,
            'semantic_complete':semantic_complete,'indexed_records':len(sources),'indexed_chunks':len(rows),
            'pending_embedding_chunks':pending,'warning':warning,
            'coverage':'all_authorized_source_rows_at_sync; candidate_top_k_is_not_complete_scope',
            'resolution':'结合用户原话与上下文确定对象；候选多且影响答案时澄清；精确统计须回原表',
            'searched_fields':{'learning_record':['topic','detail'],'practice_archive':['topic','question'],
                               'practice_attempt':['topic','question','answer','feedback']}[resource_type]}
        if thread_id:
            search_id = uuid4().hex
            result['search_id'] = search_id
            snapshot = {**result,'original_text':original_text, 'trigger_message_id': trigger_message_id,
                        'created_at':datetime.now(timezone.utc).isoformat(), 'reference_only':True}
            with self.connect() as db:
                db.execute('INSERT INTO record_search_runs(user_id,thread_id,search_id,resource_type,created_at,payload) '
                           'VALUES(?,?,?,?,?,?)', (self.user_id,thread_id,search_id,resource_type,snapshot['created_at'],
                                                 json.dumps(snapshot,ensure_ascii=False,allow_nan=False)))
        return result

    def history(self, thread_id):
        """Current user's current-thread search snapshots, including older searches; no model input yet."""
        if not isinstance(thread_id, str) or not thread_id:
            raise ValueError('候选回忆范围无效')
        with self.connect() as db:
            rows = db.execute('SELECT seq,payload FROM record_search_runs WHERE user_id=? AND thread_id=? '
                              'ORDER BY seq', (self.user_id, thread_id)).fetchall()
        return [{**json.loads(row['payload']), 'search_seq': row['seq']} for row in rows]

    def recent(self, thread_id, resource_types=KINDS):
        """有界持久化候选；不是新的用户指令，不跨会话，也不自动表示已选中。"""
        if not isinstance(thread_id,str) or not thread_id or any(k not in KINDS for k in resource_types):
            raise ValueError('候选回忆范围无效')
        placeholders = ','.join('?' for _ in resource_types)
        with self.connect() as db:
            rows = db.execute('SELECT payload FROM record_search_runs WHERE user_id=? AND thread_id=? '
                              f'AND resource_type IN ({placeholders}) ORDER BY seq DESC LIMIT 2',
                              (self.user_id,thread_id,*resource_types)).fetchall()
        snapshots = [json.loads(r['payload']) for r in rows]
        return snapshots
