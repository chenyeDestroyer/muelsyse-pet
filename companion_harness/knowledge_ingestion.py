"""显式入库服务：AI分块缓存、原子正文索引、可重试向量与小回执。"""
from contextlib import closing
import json
import math
import os
from .ai_chunking import plan_chunks
from .knowledge_ai_index import publish_ai_index
from agent_core.usage_journal import UsagePersistenceError


def embedding_backend(*, request_timeout=90):
    from settings_store import load_settings_environment
    load_settings_environment()
    if not os.getenv('EMBEDDING_MODEL') or not os.getenv('EMBEDDING_API_KEY'):return None,''
    from langchain_openai import OpenAIEmbeddings
    from agent_core.agents import new_http_clients
    client,async_client=new_http_clients()
    model=os.environ['EMBEDDING_MODEL'];base=os.getenv('EMBEDDING_BASE_URL')
    backend=OpenAIEmbeddings(model=model,api_key=os.environ['EMBEDDING_API_KEY'],base_url=base,
        check_embedding_ctx_length=False,max_retries=0,request_timeout=request_timeout,http_client=client,http_async_client=async_client)
    return backend,model+':'+(base or '')


def build_vectors(store,book,backend,signature,*,check=None,progress=None):
    from record_embeddings import embed
    prefix=book+':p'
    with closing(store.connect()) as db:
        rows=[dict(r) for r in db.execute('SELECT * FROM chunks WHERE substr(document_id,1,?)=? ORDER BY document_id,part',(len(prefix),prefix))]
        receipt=db.execute('SELECT fingerprint FROM knowledge_imports WHERE document_id=?',(book,)).fetchone()
    fingerprint=receipt['fingerprint'];missing=[r for r in rows if not r['vector'] or r['signature']!=signature]
    for start in range(0,len(missing),16):
        if check:check()
        batch=missing[start:start+16]
        vectors=embed(backend,[r['text'] for r in batch],phase='knowledge_embedding')
        if len(vectors)!=len(batch):raise ValueError('向量数量不完整')
        with closing(store.connect()) as db,db:
            current=db.execute('SELECT fingerprint,state FROM knowledge_imports WHERE document_id=?',(book,)).fetchone()
            if not current or current['fingerprint']!=fingerprint or current['state']=='invalidated':raise ValueError('向量生成期间资料已更新，请重试')
            for row,v in zip(batch,vectors):
                if not v or any(not math.isfinite(float(x)) for x in v):raise ValueError('向量无效')
                changed=db.execute('UPDATE chunks SET vector=?,signature=? WHERE document_id=? AND part=? AND text=?',
                    (json.dumps(v),signature,row['document_id'],row['part'],row['text']))
                if changed.rowcount!=1:raise ValueError('索引内容已变化')
        if progress:progress({'phase':'knowledge_embedding','completed':min(start+16,len(missing)),'total':len(missing)})
    return len(rows)


def index_prepared(documents,store,document_id,*,planner=None,profile=None,config=None,backend=None,signature='',check=None,progress=None):
    with documents._lock(document_id):
        manifest=documents.manifest(document_id)
        plan=plan_chunks(manifest['pages'],documents._folder(document_id)/'chunk-cache',planner=planner,
                         profile=profile,config=config,check=check,progress=progress)
        if check:check()
        receipt=publish_ai_index(store,manifest,plan)
        if backend is None:backend,signature=embedding_backend()
        status='not_configured';error=''
        if backend is not None:
            try:
                receipt['vectors']=build_vectors(store,document_id,backend,signature,check=check,progress=progress)
                status='ready'
            except UsagePersistenceError:
                raise
            except Exception as exc:
                status='partial';error=type(exc).__name__
        with closing(store.connect()) as db,db:
            updated=db.execute("UPDATE knowledge_imports SET state=?,error=? WHERE document_id=? AND fingerprint=? AND state<>'invalidated'",
                               (status,error,document_id,receipt['fingerprint']))
            if updated.rowcount!=1:raise ValueError('入库期间索引发生变化，请重新核对资料')
        return {**receipt,'vector_status':status,'vector_error':error,'batch_count':len(plan['batches']),
                'cached_batches':sum(b['cache_reused'] for b in plan['batches'])}
