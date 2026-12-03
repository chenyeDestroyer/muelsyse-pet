"""Current-session, actually-read knowledge; source-validated reuse before model decisions."""
from contextlib import contextmanager
from copy import deepcopy
from datetime import datetime, timezone
import hashlib
import json
from companion_harness import store_backend as storage
import time

from .knowledge_scoring import bm25_scores
from agent_core.material_catalog import words
from agent_core.search_history import mentioned
from record_embeddings import embed
from record_search import vector_value


def encoded(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True)


def fingerprint(value):
    return hashlib.sha256(encoded(value).encode()).hexdigest()


class KnowledgeSnapshots:
    def __init__(self, workspace):
        self.ws = workspace
        self.identity = (workspace.user_id, workspace.project_id, workspace.thread_id)
        with self.connect() as db:
            db.execute('CREATE TABLE IF NOT EXISTS knowledge_read_snapshots('
                       'user_id TEXT,project_id TEXT,thread_id TEXT,character_id TEXT,snapshot_id TEXT,'
                       'payload TEXT,vector TEXT,signature TEXT,'
                       'PRIMARY KEY(user_id,project_id,thread_id,character_id,snapshot_id))')

    @contextmanager
    def connect(self):
        db = storage.connect(self.ws.learning.database, timeout=10)
        db.row_factory = storage.Row
        try:
            yield db
            db.commit()
        finally:
            db.close()

    def remember(self, call, payload, *, message_id='', task_id=''):
        if call['name'] not in ('knowledge_search', 'knowledge_read') or payload.get('query_status') != 'found':
            return 0
        entries = []
        if call['name'] == 'knowledge_read':
            entries.append((payload, call.get('args', {}).get('source', 'project'),
                            payload.get('read_kind', ''), payload.get('id', ''), None))
        else:
            for hit in payload.get('matches', []):
                scope = hit.get('knowledge_scope', '')
                context = hit.get('context') or {}
                if context.get('content'):
                    entries.append((context, scope, 'context', context.get('id', ''), None))
                if hit.get('excerpt') and hit['excerpt'] not in context.get('content', ''):
                    entries.append(({**hit, 'content': hit['excerpt'], 'complete': hit.get('excerpt_complete', False),
                                     'start': 0, 'truncated': not hit.get('excerpt_complete', False)},
                                    scope, 'chunk', hit.get('document_id', ''), hit.get('part')))
        written = 0
        for raw, scope, kind, identifier, part in entries:
            if (scope not in ('project', 'character', 'shared') or kind not in ('document', 'context', 'chunk')
                or not identifier or not raw.get('source_version') or not raw.get('content')):
                continue
            key = fingerprint([scope,kind,identifier,part,raw.get('start', 0)])
            body = {k: raw[k] for k in ('title','content','start','next_start','total_chars','complete','truncated',
                    'source_version','page_start','page_end','heading_path','citation','warnings','source_spans') if k in raw}
            body.update(snapshot_id=key,knowledge_scope=scope,read_kind=kind,read_id=identifier,part=part,
                        document_id=raw.get('document_id') or identifier,
                        completeness_scope=kind,read_at=datetime.now(timezone.utc).isoformat(),
                        source_tool=call['name'],tool_call_id=call.get('id',''),message_id=message_id,
                        producer_task=task_id,result_digest=fingerprint(payload))
            character = self.ws.character_id if scope == 'character' else ''
            with self.connect() as db:
                old = db.execute('SELECT payload,vector,signature FROM knowledge_read_snapshots WHERE '
                    'user_id=? AND project_id=? AND thread_id=? AND character_id=? AND snapshot_id=?',
                    (*self.identity,character,key)).fetchone()
                previous = json.loads(old['payload']) if old else {}
                same = old and all(previous.get(k) == body.get(k) for k in ('content', 'title'))
                db.execute('INSERT OR REPLACE INTO knowledge_read_snapshots VALUES(?,?,?,?,?,?,?,?)',
                           (*self.identity,character,key,encoded(body),old['vector'] if same else None,
                            old['signature'] if same else None))
            written += 1
        return written

    def valid_rows(self):
        with self.connect() as db:
            rows = [dict(r) for r in db.execute('SELECT * FROM knowledge_read_snapshots WHERE '
                'user_id=? AND project_id=? AND thread_id=? AND character_id IN (?,?) ORDER BY rowid',
                (*self.identity,'',self.ws.character_id))]
        valid, invalid = [], []
        for row in rows:
            item = json.loads(row['payload'])
            store = getattr(self.ws, {'project':'knowledge','character':'character_knowledge','shared':'shared_knowledge'}[item['knowledge_scope']], None)
            try:
                version = store.revision(item['read_id'], part=item['part'], kind=item['read_kind']) if store else None
                reason = 'source_missing' if version is None else 'source_changed' if version != item['source_version'] else ''
            except ValueError:
                reason = 'source_not_authorized'
            except (OSError, *storage.Error):
                reason = 'source_unavailable'
            if reason:
                invalid.append({'snapshot_id': item['snapshot_id'], 'reason':reason})
            else:
                valid.append({**row, 'body': item})
        return valid, invalid

    def select(self, query, *, cache=None, limit=6, index_limit=32):
        rows, invalid = self.valid_rows()
        stats = {'available_count':len(rows)+len(invalid),'valid_count':len(rows),'invalid':invalid,
                 'selected_count':0,'method':'bm25','warnings':[], 'pending_index_count':0}
        cache_key = fingerprint([query, [(r['snapshot_id'],r['payload']) for r in rows],
                                 getattr(self.ws,'embedding_signature','')])
        if cache is not None and cache_key in cache:
            selected, old_stats = deepcopy(cache[cache_key])
            return selected, {**old_stats, 'invalid':invalid, 'available_count':len(rows)+len(invalid), 'selection_cached':True}
        texts = [r['body'].get('title','')+'\n'+r['body']['content'] for r in rows]
        q = words(query)
        lexical_scores = bm25_scores([words(t) for t in texts], q)
        lexical = sorted((i for i,v in enumerate(lexical_scores) if v>0), key=lambda i:-lexical_scores[i])
        backend = getattr(self.ws,'embeddings',None)
        signature = getattr(self.ws,'embedding_signature','') or type(backend).__name__+':'+str(getattr(backend,'model',''))
        vectors, semantic_scores, semantic = {}, {}, []
        if backend is not None and rows:
            try:
                for i,row in enumerate(rows):
                    if row['signature'] == signature and row['vector']:
                        try: vectors[i] = vector_value(json.loads(row['vector']))
                        except (ValueError,TypeError): pass
                pending = [i for i in dict.fromkeys([*lexical,*range(len(rows))]) if i not in vectors][:index_limit]
                deadline = time.monotonic()+8
                for start in range(0,len(pending),16):
                    if time.monotonic()>deadline:
                        stats['warnings'].append('index_time_limit');break
                    batch=pending[start:start+16]
                    values=[vector_value(v) for v in embed(backend,[texts[i] for i in batch],phase='knowledge_reuse_embedding')]
                    with self.connect() as db:
                        for i,value in zip(batch,values):
                            row=rows[i];vectors[i]=value
                            db.execute('UPDATE knowledge_read_snapshots SET vector=?,signature=? WHERE '
                                'user_id=? AND project_id=? AND thread_id=? AND character_id=? AND snapshot_id=? AND payload=?',
                                (encoded(value),signature,*self.identity,row['character_id'],row['snapshot_id'],row['payload']))
                if vectors and query.strip():
                    qv=vector_value(embed(backend,[query],query=True,phase='knowledge_reuse_embedding')[0])
                    for i,value in vectors.items():
                        score=sum(a*b for a,b in zip(qv,vector_value(value,len(qv))))
                        if score>=.45:semantic_scores[i]=score
                    semantic=sorted(semantic_scores,key=lambda i:-semantic_scores[i])
                    stats['method']='hybrid_rrf'
            except Exception as error:
                semantic,semantic_scores=[],{}
                stats['warnings'].append('embedding_failed:'+type(error).__name__)
        elif rows:
            stats['warnings'].append('embedding_not_configured')
        stats['pending_index_count']=len(rows)-len(vectors)
        scores,reasons={},{}
        for label,ranking in (('keyword_match',lexical),('semantic_match',semantic)):
            for rank,i in enumerate(ranking,1):
                scores[i]=scores.get(i,0)+1/(60+rank)
                reasons.setdefault(i,[]).append(label)
        for i,row in enumerate(rows):
            item=row['body']
            if any(mentioned(item[key],query) for key in ('document_id','read_id')):
                scores[i]=scores.get(i,0)+1;reasons.setdefault(i,[]).append('explicit_id')
        selected=[]
        for i in sorted(scores,key=lambda i:(-scores[i],-len(rows[i]['body']['content']))):
            body=deepcopy(rows[i]['body'])
            if any(body['knowledge_scope']==s['knowledge_scope'] and body['document_id']==s['document_id']
                   and body['content'] in s['content'] for s in selected):
                continue
            body['selection']={'method':stats['method'],'reasons':reasons[i],
                               'matched_terms':sorted(q & words(texts[i])), 'semantic_score':semantic_scores.get(i)}
            selected.append(body)
            if len(selected)>=limit:break
        stats['selected_count']=len(selected)
        # Validate again after any external embedding call; permissions/versions can change while waiting.
        valid_now, invalid_now=self.valid_rows()
        keys={r['snapshot_id']:r['body']['source_version'] for r in valid_now}
        selected=[s for s in selected if keys.get(s['snapshot_id'])==s['source_version']]
        stats.update(selected_count=len(selected),invalid=invalid_now)
        if cache is not None:
            if len(cache)>=32:cache.clear()
            cache[cache_key]=deepcopy((selected,stats))
        return selected,stats
