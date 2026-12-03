"""将已验证的 AI 边界计划原子发布到现有知识库，保留每页原文。"""
from contextlib import closing
import hashlib
import json
from .ai_chunking import AI_CHUNKER_VERSION
from .document_store import digest
from .document_fragments import make_fragments


def publish_ai_index(store, manifest, plan):
    book=manifest['document_id'];pages=manifest['pages'];title=manifest['name']
    if [p['page'] for p in pages]!=list(range(1,len(pages)+1)):raise ValueError('入库物理页不完整')
    source={p['page']:p['markdown'] for p in pages}
    expected=make_fragments(pages)
    if [i for c in plan['chunks'] for i in c['fragment_ids']]!=[f['id'] for f in expected]:
        raise ValueError('分块片段覆盖不完整')
    offsets={p['page']:0 for p in pages}
    for c in plan['chunks']:
        text=[]
        for s in c['source_spans']:
            p=s['page'];a=s['start'];b=s['end']
            if p not in source or a!=offsets[p] or not a<b<=len(source[p]):raise ValueError('分块来源区间无效')
            text.append(source[p][a:b]);offsets[p]=b
        if '\n\n'.join(text)!=c['text']:raise ValueError('正文与原文位置不一致')
    if any(offsets[p]!=len(t) for p,t in source.items()):raise ValueError('正文未完整覆盖')
    fingerprint=digest([manifest['version'],plan['version'],plan['chunks']])
    prefix=book+':p';parents=[];chunks=[];parts={}
    for i,c in enumerate(plan['chunks']):
        owner=f'{book}:p{c["page_start"]:04d}';part=parts.get(owner,0);parts[owner]=part+1
        cid=book+':'+c['id'];spans=[{**s,'document_id':f'{book}:p{s["page"]:04d}'} for s in c['source_spans']]
        parents.append({'id':cid,'document_id':book,'title':title+' / '+c['title'],'content':c['text'],
            'page_start':c['page_start'],'page_end':c['page_end'],'heading_path':c['heading_path'],
            'kind':c['kind'],'source_spans':spans,'chunker_version':AI_CHUNKER_VERSION})
        chunks.append({'document_id':owner,'part':part,'text':c['text'],'parent_id':cid,
            'page_start':c['page_start'],'page_end':c['page_end'],'char_start':spans[0]['start'],
            'char_end':spans[0]['end'] if len(spans)==1 else None,'heading_path':c['heading_path'],
            'kind':c['kind'],'chunker_version':AI_CHUNKER_VERSION,
            'warnings':[c['boundary_notice']] if c.get('boundary_notice') else [],
            'source_spans':spans,'heading_sources':c['heading_sources'],'summary_title':c['title'],
            'previous_chunk':book+':'+plan['chunks'][i-1]['id'] if i else None,
            'next_chunk':book+':'+plan['chunks'][i+1]['id'] if i+1<len(plan['chunks']) else None})
    with closing(store.connect()) as db,db:
        db.execute('BEGIN IMMEDIATE')
        previous=db.execute('SELECT * FROM knowledge_imports WHERE document_id=?',(book,)).fetchone()
        duplicate=bool(previous and previous['fingerprint']==fingerprint and previous['state']!='invalidated')
        if not duplicate:
            existing_vectors={r['text']:(r['vector'],r['signature']) for r in db.execute(
                'SELECT text,vector,signature FROM chunks WHERE substr(document_id,1,?)=? AND vector IS NOT NULL',
                (len(prefix),prefix))}
            db.execute('DELETE FROM chunks WHERE document_id=? OR substr(document_id,1,?)=?',(book,len(prefix),prefix))
            db.execute('DELETE FROM knowledge_contexts WHERE document_id=?',(book,))
            db.execute('DELETE FROM documents WHERE id=? OR substr(id,1,?)=?',(book,len(prefix),prefix))
            overview=f'{title}\n资料编号：{book}\n物理页：{len(pages)}\nAI分块：{len(chunks)}；自动解析未经人工逐项校核。'
            docs=[(book,title,overview,'document:'+book)]+[(f'{book}:p{p["page"]:04d}',f'{title} · 物理页 {p["page"]}',p['markdown'],f'document:{book}:page:{p["page"]}') for p in pages]
            for identifier,name,text,source_ref in docs:
                db.execute('INSERT INTO documents VALUES(?,?,?,?,?)',(identifier,name,text,source_ref,hashlib.sha256(text.encode()).hexdigest()))
            store._write_index(db,parents,chunks)
            for c in chunks:
                if c['text'] in existing_vectors:
                    v,signature=existing_vectors[c['text']]
                    db.execute('UPDATE chunks SET vector=?,signature=? WHERE document_id=? AND part=?',
                               (v,signature,c['document_id'],c['part']))
            db.execute('INSERT INTO knowledge_imports VALUES(?,?,?,?,?) ON CONFLICT(document_id) DO UPDATE SET '
                       'fingerprint=excluded.fingerprint,version=excluded.version,state=excluded.state,error=excluded.error',
                       (book,fingerprint,AI_CHUNKER_VERSION,'text_ready',''))
        state=db.execute('SELECT state FROM knowledge_imports WHERE document_id=?',(book,)).fetchone()['state']
    return {'saved':True,'document_id':book,'id':book,'pages':len(pages),'chunks':len(chunks),
            'duplicate':duplicate,'chunker_version':AI_CHUNKER_VERSION,'index_mode':'ai_source_boundaries',
            'vector_status':state,'fingerprint':fingerprint,'notice':'正文来自解析副本，AI只决定边界；来源可回看，未人工逐式核对。'}
