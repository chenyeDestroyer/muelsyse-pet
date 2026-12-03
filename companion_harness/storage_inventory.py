"""只读存储盘点：只接受可信会话目录中的项目，不实例化会建表的业务仓库。"""
from contextlib import contextmanager
import hashlib
import json
import os
from pathlib import Path
import re
from companion_harness import store_backend as storage

from .blob_store import checked_path,file_digest
from .project_storage import ProjectPaths,identity


def fingerprint(value):
    return hashlib.sha256(json.dumps(value,ensure_ascii=False,sort_keys=True,separators=(',',':')).encode('utf-8')).hexdigest()


@contextmanager
def read_database(path):
    db=storage.connect(Path(path).resolve().as_uri()+'?mode=ro',uri=True,timeout=15)
    db.row_factory=storage.Row
    try:
        db.execute('BEGIN');yield db
    finally:db.close()


def rows(db,table,user_id=None):
    if not db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name=?",(table,)).fetchone():return []
    # table仅来自本模块固定表名，用户和模型不能传入SQL标识符。
    clause=' WHERE user_id=?' if user_id is not None else ''
    return [dict(row) for row in db.execute('SELECT * FROM '+table+clause,() if user_id is None else (user_id,))]


def public_catalog(database,user_id):
    with read_database(database) as db:
        data={name:rows(db,name,user_id) for name in
              ('projects','sessions','side_threads','session_messages','side_messages')}
    data['fingerprint']=fingerprint(data)
    return data


def _scopes(base,user_id,catalog,skipped):
    project_rows={p['project_id']:p for p in catalog['projects']}
    for session in catalog['sessions']:
        if not session.get('project_id'):
            key='session:'+session['session_id'];project_rows.setdefault(key,None)
    scopes=[]
    for project_id,record in sorted(project_rows.items()):
        try:
            paths=ProjectPaths.for_project(base,user_id,project_id,project_record=record)
            if not paths.storage.exists():continue
            checked_path(paths.storage,paths.storage)
            for path in (paths.learning,paths.assets,paths.assets/'.objects',paths.internal/'documents'):
                checked_path(paths.storage,path)
            scopes.append({'scope_id':'project:'+project_id,'project_id':project_id,
                'root':str(paths.storage),'database':str(paths.learning),'objects':str(paths.assets/'.objects'),
                'documents':str(paths.internal/'documents'),'assets':str(paths.assets)})
        except (OSError,ValueError) as error:
            skipped.append({'scope_id':'project:'+project_id,'reason':'invalid_project_location','detail':str(error)})
    characters=Path(base)/'users'/identity(user_id)/'characters'
    if characters.exists():
        for root in sorted(characters.iterdir()):
            if not re.fullmatch(r'[0-9a-f]{24}',root.name):continue
            try:
                checked_path(characters,root)
                if not root.is_dir():continue
                for path in (root/'knowledge'/'knowledge.sqlite',root/'assets'/'.objects',root/'documents',root/'assets'):
                    checked_path(root,path)
                scopes.append({'scope_id':'character:'+root.name,'root':str(root),
                    'database':str(root/'knowledge'/'knowledge.sqlite'),'objects':str(root/'assets'/'.objects'),
                    'documents':str(root/'documents'),'assets':str(root/'assets')})
            except (OSError,ValueError) as error:
                skipped.append({'scope_id':'character:'+root.name,'reason':'invalid_character_location','detail':str(error)})
    return scopes


def _originals(scope,skipped):
    root=Path(scope['root']);assets=Path(scope['assets']);documents=Path(scope['documents'])
    candidates={}
    def take(path,expected=None):
        try:
            path=checked_path(root,path)
            if not path.is_file():raise ValueError('登记原件不存在')
            sha=file_digest(path)
            if expected and sha!=expected:raise ValueError('原件内容与登记指纹不同')
            info=path.stat()
            candidates[str(path)]={'path':str(path),'sha256':sha,'size':info.st_size,
                                   'physical_id':[info.st_dev,info.st_ino]}
        except (OSError,ValueError) as error:
            skipped.append({'scope_id':scope['scope_id'],'path':str(path),'reason':'original_unverified','detail':str(error)})
    if assets.exists():
        checked_path(root,assets)
        for meta_path in sorted(assets.glob('*.meta.json')):
            try:
                checked_path(root,meta_path)
                meta=json.loads(meta_path.read_text(encoding='utf-8'))
                filename=meta.get('filename',meta_path.name[:-10])
                from .documents import safe_name
                safe_name(filename)
                expected=meta.get('source_sha256') or meta.get('sha256')
                if not expected and meta.get('document_id'):
                    doc=meta['document_id']
                    if not re.fullmatch(r'doc-[0-9a-f]{24}',doc):raise ValueError('文档编号无效')
                    target=checked_path(root,documents/doc/'meta.json')
                    if target.is_file():expected=json.loads(target.read_text(encoding='utf-8')).get('source_sha256')
                take(assets/filename,expected)
            except (OSError,ValueError,TypeError) as error:
                skipped.append({'scope_id':scope['scope_id'],'path':str(meta_path),'reason':'invalid_asset_metadata','detail':str(error)})
    if documents.exists():
        checked_path(root,documents)
        for folder in sorted(documents.glob('doc-*')):
            if not re.fullmatch(r'doc-[0-9a-f]{24}',folder.name):continue
            try:
                checked_path(root,folder)
                meta_path=checked_path(root,folder/'meta.json')
                meta=json.loads(meta_path.read_text(encoding='utf-8'))
                expected=meta['source_sha256']
                take(folder/'source.pdf',expected)
                cache=folder/'parse-cache'
                if cache.exists():
                    checked_path(root,cache)
                    for source in sorted(cache.glob('*/source.pdf')):take(source,expected)
            except (OSError,ValueError,KeyError,TypeError) as error:
                skipped.append({'scope_id':scope['scope_id'],'path':str(folder),'reason':'invalid_document_metadata','detail':str(error)})
    return sorted(candidates.values(),key=lambda item:item['path'])


def _message_actions(scope,user_id,catalog,database,skipped):
    if 'project_id' not in scope or not storage.exists(scope['database']):return [],0
    sessions={s['session_id']:s for s in catalog['sessions']}
    threads={}
    for sid,session in sessions.items():
        project=session.get('project_id') or 'session:'+sid
        if project==scope['project_id']:threads[session['thread_id']]=('session',sid)
    for side in catalog['side_threads']:
        parent=sessions.get(side['parent_session_id'])
        if parent and (parent.get('project_id') or 'session:'+parent['session_id'])==scope['project_id']:
            threads[side['thread_id']]=('side',side['side_id'])
    public={}
    for kind,table,key in [('session','session_messages','session_id'),('side','side_messages','side_id')]:
        for row in catalog[table]:public.setdefault((kind,row[key]),{})[row['position']]=row
    with read_database(scope['database']) as db:
        messages=rows(db,'lab_conversation_messages',user_id)
        results={(r['thread_id'],r['user_message_id']):r['result_json'] for r in rows(db,'agent_turn_results',user_id)}
    for row in messages:
        row.setdefault('speaker_id','');row.setdefault('source_json','')
    local={(r['thread_id'],r['message_id']):r for r in messages}
    actions=[];already=0
    for row in messages:
        try:
            kind,sid=threads[row['thread_id']]
            history=public.get((kind,sid),{})
            origin=row.get('in_reply_to') or row['message_id']
            if not re.fullmatch(r'ui-(0|[1-9][0-9]*)',origin):raise ValueError('旧消息没有可核对的界面位置编号')
            position=int(origin[3:]);parent=history.get(position)
            if not parent or parent['role']!='你':raise ValueError('公共库不存在对应用户原文')
            original=local.get((row['thread_id'],origin))
            if not original:raise ValueError('项目账本缺少该用户原文关联')
            original_source=json.loads(original.get('source_json') or '{}')
            original_sha=original_source.get('sha256') or hashlib.sha256(original['content'].encode()).hexdigest()
            if hashlib.sha256(parent['text'].encode()).hexdigest()!=original_sha:
                raise ValueError('公共用户原文与旧账本不同')
            source=json.loads(row.get('source_json') or '{}')
            sha=source.get('sha256') or hashlib.sha256(row['content'].encode()).hexdigest()
            if row['role']=='assistant':
                boundary=min((p for p,m in history.items() if p>position and m['role']=='你'),default=float('inf'))
                matches=[p for p,m in history.items() if position<p<boundary and m['role'] not in ('你','系统')
                         and hashlib.sha256(m['text'].encode()).hexdigest()==sha]
                if len(matches)!=1:raise ValueError('助手正文缺失、不同或存在多条候选，不能猜测')
                position=matches[0]
            target=history.get(position)
            if not target or hashlib.sha256(target['text'].encode()).hexdigest()!=sha:
                raise ValueError('公共正文与旧消息不同')
            expected={'database':str(Path(database).resolve()),'kind':kind,'session_id':sid,'position':position,'sha256':sha}
            result=results.get((row['thread_id'],origin)) if row['role']=='assistant' else None
            if source==expected and result is None:already+=1;continue
            actions.append({'seq':row['seq'],'message_id':row['message_id'],'thread_id':row['thread_id'],
                'role':row['role'],'in_reply_to':row.get('in_reply_to'),'speaker_id':row.get('speaker_id',''),
                'before_sha256':fingerprint(row),'source':expected,'relocation':bool(source and source!=expected),
                'result_sha256':fingerprint(result) if result is not None else None})
        except (ValueError,KeyError,TypeError) as error:
            skipped.append({'scope_id':scope['scope_id'],'seq':row['seq'],'reason':'message_unmatched','detail':str(error)})
    return actions,already


def inspect_storage(database,user_id,base):
    database=Path(database).resolve();base=Path(base).resolve()
    catalog=public_catalog(database,user_id);skipped=[];scopes=_scopes(base,user_id,catalog,skipped)
    summary={'scopes':len(scopes),'original_aliases':0,'potential_active_bytes_saved':0,
             'messages_to_migrate':0,'references_to_relocate':0,'already_referenced':0,'duplicate_groups':0}
    for scope in scopes:
        scope['files']=_originals(scope,skipped)
        scope['objects_before']=[]
        scope['messages'],already=_message_actions(scope,user_id,catalog,database,skipped)
        summary['original_aliases']+=len(scope['files']);summary['already_referenced']+=already
        summary['messages_to_migrate']+=len(scope['messages'])
        summary['references_to_relocate']+=sum(m['relocation'] for m in scope['messages'])
        groups={}
        for entry in scope['files']:groups.setdefault(entry['sha256'],[]).append(entry)
        for sha,entries in groups.items():
            physical={tuple(item['physical_id']) for item in entries}
            canonical=Path(scope['objects'])/sha
            if canonical.is_file():
                checked_path(scope['root'],canonical)
                if file_digest(canonical)!=sha:raise ValueError('已存在的原件对象指纹不符，请先检查原件库')
                info=canonical.stat();physical.add((info.st_dev,info.st_ino))
                scope['objects_before'].append({'sha256':sha,'size':info.st_size,'physical_id':[info.st_dev,info.st_ino]})
            if len(physical)>1:
                summary['duplicate_groups']+=1
                summary['potential_active_bytes_saved']+=(len(physical)-1)*entries[0]['size']
    plan={'version':1,'sessions_db':str(database),'user_id':str(user_id),'harness_root':str(base),
          'catalog_sha256':catalog['fingerprint'],'scopes':scopes,'summary':summary,'skipped':skipped}
    plan['plan_sha256']=fingerprint(plan)
    return plan
