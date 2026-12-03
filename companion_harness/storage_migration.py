"""先备份、逐项核验的存储迁移；只清除已证明等价的旧正文，不重排业务ID。"""
from contextlib import closing
import hashlib
import json
import os
from pathlib import Path
import shutil
import sqlite3
from uuid import uuid4

from .blob_store import BlobStore,checked_path,file_digest
from .jobs import ExecutionOwner
from .project_storage import SessionPaths
from .storage_inventory import fingerprint,public_catalog,read_database


def atomic_json(path,value):
    path=Path(path);temporary=path.with_name(path.name+'.'+uuid4().hex+'.tmp')
    try:
        with temporary.open('x',encoding='utf-8') as stream:
            json.dump(value,stream,ensure_ascii=False,indent=2);stream.flush();os.fsync(stream.fileno())
        os.replace(temporary,path)
    finally:temporary.unlink(missing_ok=True)


def _owner(plan):
    jobs=SessionPaths(Path(plan['sessions_db'])).jobs
    lock=jobs.with_name(jobs.name+'.'+hashlib.sha256(plan['user_id'].encode()).hexdigest()[:16]+'.lock')
    return ExecutionOwner(lock)


def _validate_plan(plan,*,restore_only=False,resuming=False):
    if plan.get('version')!=1 or plan.get('plan_sha256')!=fingerprint({k:v for k,v in plan.items() if k!='plan_sha256'}):
        raise ValueError('迁移计划指纹无效，请重新盘点')
    catalog=public_catalog(plan['sessions_db'],plan['user_id'])
    if not restore_only and catalog['fingerprint']!=plan['catalog_sha256']:
        raise ValueError('公共会话或项目在计划生成后发生变化，请重新盘点')
    # 重新从可信目录确认所有存储范围，不能让编辑过的计划把操作扩展到任意目录。
    from .storage_inventory import _scopes,_originals,_message_actions
    current=_scopes(Path(plan['harness_root']),plan['user_id'],catalog,[])
    keys=('root','database','objects','documents','assets')
    roots={s['scope_id']:tuple(s[k] for k in keys) for s in current}
    for scope in plan['scopes']:
        if roots.get(scope['scope_id'])!=tuple(scope[k] for k in keys):
            raise ValueError('项目存储范围已经变化，请重新盘点')
        if restore_only:continue
        registered={item['path']:(item['sha256'],item['size']) for item in _originals(scope,[])}
        for item in scope['files']:
            path=checked_path(scope['root'],item['path'])
            if registered.get(str(path))!=(item['sha256'],item['size']):
                raise ValueError('计划中的文件已变化或不是登记的原件，请重新盘点')
            if not path.is_file() or file_digest(path)!=item['sha256']:
                raise ValueError('计划中的原件已经变化，请重新盘点')
        if not resuming:
            eligible,_=_message_actions(scope,plan['user_id'],catalog,plan['sessions_db'],[])
            eligible={action['seq']:action for action in eligible}
            for action in scope['messages']:
                if eligible.get(action['seq'])!=action:
                    raise ValueError('消息迁移计划与真实正文及身份不符，请重新盘点')


def _converted(current,before,action):
    """只允许正文与来源引用变化；身份、角色、顺序等字段也须与备份一致。"""
    expected=dict(before['row']);expected.update(content='',source_json=current.get('source_json',''))
    return (fingerprint(current)==fingerprint(expected)
            and json.loads(current.get('source_json') or '{}')==action['source'])


def _validate_manifest(manifest):
    plan=manifest['plan']
    files=[{'scope_id':scope['scope_id'],**entry} for scope in plan['scopes'] for entry in scope['files']]
    if manifest['files_before']!=files:raise ValueError('原件备份清单与计划不符')
    actions={(s['scope_id'],a['seq']):a for s in plan['scopes'] for a in s['messages']}
    if len(manifest['messages_before'])!=len(actions):raise ValueError('消息备份清单不完整')
    seen=set()
    for before in manifest['messages_before']:
        key=(before['scope_id'],before['row']['seq']);action=actions.get(key)
        if key in seen or action is None or fingerprint(before['row'])!=action['before_sha256']:
            raise ValueError('消息备份指纹不符')
        seen.add(key)
        result_hash=fingerprint(before['result_json']) if before['result_json'] is not None else None
        if result_hash!=action['result_sha256']:raise ValueError('执行结果备份指纹不符')


def _backup_database(source,target):
    if target.exists():return
    if not source.is_file():return
    temporary=target.with_suffix('.tmp')
    try:
        with closing(sqlite3.connect(source.resolve().as_uri()+'?mode=ro',uri=True)) as original:
            with closing(sqlite3.connect(temporary)) as backup:original.backup(backup)
        os.replace(temporary,target)
    finally:temporary.unlink(missing_ok=True)


def _begin_backup(plan,output):
    output.mkdir(parents=True,exist_ok=False)
    (output/'databases').mkdir();(output/'originals').mkdir()
    manifest={'version':1,'plan':plan,'status':'backing_up','database_backups':[],
              'files_before':[],'messages_before':[],'completed_files':[],'completed_messages':[],
              'results_migrated':[],'results_retained':[]}
    path=output/'manifest.json';atomic_json(path,manifest)
    databases={plan['sessions_db'],*(scope['database'] for scope in plan['scopes'])}
    for source in sorted(databases):
        source=Path(source)
        from . import store_backend as storage
        if not storage.exists(source):continue
        target=output/'databases'/(hashlib.sha256(str(source).encode()).hexdigest()[:24]+'.sqlite')
        if storage.using_mysql():
            from .mysql_storage import export_rows
            target = target.with_suffix('.mysql.json')
            atomic_json(target, export_rows(source))
        else:
            _backup_database(source,target)
        manifest['database_backups'].append({'source':str(source),'backup':str(target),'sha256':file_digest(target)})
    for scope in plan['scopes']:
        for item in scope['files']:
            target=output/'originals'/item['sha256']
            if not target.exists():
                shutil.copyfile(item['path'],target)
            if file_digest(target)!=item['sha256']:raise ValueError('原件备份校验失败')
            manifest['files_before'].append({'scope_id':scope['scope_id'],**item})
        if scope['messages']:
            with read_database(scope['database']) as db:
                for action in scope['messages']:
                    row=db.execute('SELECT * FROM lab_conversation_messages WHERE user_id=? AND seq=?',
                                   (plan['user_id'],action['seq'])).fetchone()
                    if row is None:raise ValueError('待迁移的旧消息已变化')
                    row=dict(row);row.setdefault('speaker_id','');row.setdefault('source_json','')
                    if fingerprint(row)!=action['before_sha256']:raise ValueError('旧消息在计划后变化，请重新盘点')
                    result=None
                    if action['result_sha256'] is not None:
                        result=db.execute('SELECT result_json FROM agent_turn_results WHERE user_id=? AND thread_id=? AND user_message_id=?',
                            (plan['user_id'],action['thread_id'],action['in_reply_to'])).fetchone()
                        result=result[0] if result else None
                        if fingerprint(result)!=action['result_sha256']:raise ValueError('旧执行结果在计划后变化')
                    manifest['messages_before'].append({'scope_id':scope['scope_id'],'row':row,'result_json':result})
    manifest['status']='ready';atomic_json(path,manifest)
    return manifest


def _message_key(scope,action):return scope['scope_id']+':'+str(action['seq'])


def _restore_result_guard(plan,action,before,existing,scope,manifest):
    if before['result_json'] is None:return
    if existing and existing[0]!=before['result_json']:raise ValueError('执行结果已变化，拒绝覆盖')
    # 旧结果已迁入公共库后，不能插回旧快照遮住更新过的usage/stages等信息。
    if not existing or _message_key(scope,action) in manifest['results_migrated']:
        expected=json.loads(before['result_json']);expected.pop('answer',None)
        with read_database(plan['sessions_db']) as db:
            saved=db.execute('SELECT result_json FROM public_message_bindings WHERE user_id=? AND thread_id=? AND in_reply_to=?',
                             (plan['user_id'],action['thread_id'],action['in_reply_to'])).fetchone()
        if saved is None or saved[0] is None or json.loads(saved[0])!=expected:
            raise ValueError('公共执行结果迁移后已经变化，拒绝用旧结果覆盖')


def _migrate_message(repository,scope,action,before):
    from conversation_transcript import PublicTranscript
    from agent_core.conversation_store import ConversationStore
    checked_path(scope['root'],scope['database']);source=action['source']
    old=before['row'];old_source=json.loads(old.get('source_json') or '{}')
    old_sha=old_source.get('sha256') or hashlib.sha256(old['content'].encode()).hexdigest()
    if (any(action[key]!=old.get(key) for key in ('message_id','thread_id','role','in_reply_to','speaker_id'))
            or source['sha256']!=old_sha):
        raise ValueError('消息身份或原文与迁移计划不同，拒绝替换')
    if source['kind']=='side':
        from side_conversation import SideStore,SideRepositoryAdapter
        adapter=SideRepositoryAdapter(SideStore(repository),source['session_id'])
    else:adapter=repository
    transcript=PublicTranscript(adapter,source['session_id'])
    # 通过公开库回读，而非使用备份中的文字作为新的权威原文。
    target=next((r for r in adapter.messages(source['session_id']) if r['position']==source['position']),None)
    if target is None or hashlib.sha256(target['text'].encode()).hexdigest()!=source['sha256']:
        raise ValueError('公共原文已变化，不能清除旧正文')
    transcript.save(action['thread_id'],action['message_id'],action['role'],target['text'],
                    in_reply_to=action['in_reply_to'],speaker_id=action['speaker_id'],source_position=source['position'])
    remove_result=False
    old_result=before['result_json']
    if old_result is not None:
        payload=json.loads(old_result)
        if isinstance(payload,dict) and payload.get('answer')==target['text']:
            canonical={k:v for k,v in payload.items() if k!='answer'}
            with repository.connect() as db:
                db.execute('BEGIN IMMEDIATE')
                saved=db.execute('SELECT result_json FROM public_message_bindings WHERE user_id=? AND thread_id=? AND in_reply_to=?',
                                 (repository.user_id,action['thread_id'],action['in_reply_to'])).fetchone()
                if saved and saved[0] is None:
                    db.execute('UPDATE public_message_bindings SET result_json=? WHERE user_id=? AND thread_id=? AND in_reply_to=?',
                               (json.dumps(canonical,ensure_ascii=False),repository.user_id,action['thread_id'],action['in_reply_to']))
                    remove_result=True
                elif saved and json.loads(saved[0])==canonical:remove_result=True
    # schema升级也在备份之后；旧文件没有source_json列时使用同一兼容构造器。
    store=ConversationStore(scope['database'],repository.user_id)
    source_json=json.dumps(source,ensure_ascii=False)
    with store._connection() as db:
        db.execute('BEGIN IMMEDIATE')
        row=db.execute('SELECT * FROM lab_conversation_messages WHERE user_id=? AND seq=?',
                       (repository.user_id,action['seq'])).fetchone()
        if row is None:raise ValueError('项目消息在迁移时缺失')
        current=dict(row)
        converted=_converted(current,before,action)
        if not converted and fingerprint(current)!=action['before_sha256']:
            raise ValueError('项目消息在迁移时变化，未覆盖')
        if old_result is not None:
            existing=db.execute('SELECT result_json FROM agent_turn_results WHERE user_id=? AND thread_id=? AND user_message_id=?',
                                (repository.user_id,action['thread_id'],action['in_reply_to'])).fetchone()
            if existing and existing[0]!=old_result:raise ValueError('项目执行结果在迁移时变化，未覆盖')
            if remove_result:
                db.execute('DELETE FROM agent_turn_results WHERE user_id=? AND thread_id=? AND user_message_id=?',
                           (repository.user_id,action['thread_id'],action['in_reply_to']))
        db.execute("UPDATE lab_conversation_messages SET content='',source_json=? WHERE user_id=? AND seq=?",
                   (source_json,repository.user_id,action['seq']))
    if hashlib.sha256(store.read_message(action['thread_id'],action['message_id'])['content'].encode()).hexdigest()!=source['sha256']:
        raise ValueError('迁移后正文读取校验失败')
    if old_result is not None and store.result_for(action['thread_id'],action['in_reply_to'])!=json.loads(old_result):
        raise ValueError('迁移后执行结果校验失败')
    return 'migrated' if remove_result else ('retained' if old_result is not None else None)


def _verify_completed(manifest):
    from agent_core.conversation_store import ConversationStore
    before={(m['scope_id'],m['row']['seq']):m for m in manifest['messages_before']}
    for scope in manifest['plan']['scopes']:
        for item in scope['files']:
            if file_digest(checked_path(scope['root'],item['path']))!=item['sha256']:
                raise ValueError('迁移后的原件发生变化')
        if scope['messages']:
            checked_path(scope['root'],scope['database'])
            store=ConversationStore(scope['database'],manifest['plan']['user_id'])
            for action in scope['messages']:
                with read_database(scope['database']) as db:
                    row=db.execute('SELECT * FROM lab_conversation_messages WHERE user_id=? AND seq=?',
                                   (manifest['plan']['user_id'],action['seq'])).fetchone()
                if row is None or not _converted(dict(row),before[(scope['scope_id'],action['seq'])],action):
                    raise ValueError('迁移后的引用或消息身份已经变化，请检查恢复状态')
                value=store.read_message(action['thread_id'],action['message_id'])
                if hashlib.sha256(value['content'].encode()).hexdigest()!=action['source']['sha256']:
                    raise ValueError('迁移后的正文校验失败')


def apply_plan(plan,output,*,after_step=None):
    output=Path(output).resolve();owner=_owner(plan)
    try:
        path=output/'manifest.json'
        _validate_plan(plan,resuming=path.exists())
        if path.exists():
            manifest=json.loads(path.read_text(encoding='utf-8'))
            if manifest['plan']['plan_sha256']!=plan['plan_sha256']:raise ValueError('备份目录属于另一份迁移计划')
            if manifest['status']=='restored':raise ValueError('本次迁移已恢复，请生成新计划和备份目录')
            if manifest['status']=='restoring':raise ValueError('本次迁移正在恢复或恢复中断，请继续执行restore恢复命令')
            if manifest['status']=='backing_up':raise ValueError('备份阶段未完成；原件未切换，请检查备份后使用新目录重试')
            if manifest['status']=='completed':
                _validate_manifest(manifest);_verify_completed(manifest);return manifest
        else:
            if output.exists():raise ValueError('迁移备份目录已经存在，不能覆盖')
            manifest=_begin_backup(plan,output)
        _validate_manifest(manifest)
        for backup in manifest['database_backups']:
            if file_digest(backup['backup'])!=backup['sha256']:raise ValueError('数据库备份指纹不匹配')
        manifest['status']='running';atomic_json(path,manifest)
        from session_repository import SessionRepository
        repository=SessionRepository(plan['sessions_db'],plan['user_id'])
        before={(m['scope_id'],m['row']['seq']):m for m in manifest['messages_before']}
        try:
            for scope in plan['scopes']:
                if scope['files']:
                    store=BlobStore(scope['root'],scope['database'],scope['objects'])
                    for item in scope['files']:
                        key=scope['scope_id']+':'+item['path']
                        if key in manifest['completed_files']:continue
                        backup=output/'originals'/item['sha256']
                        if file_digest(backup)!=item['sha256']:raise ValueError('原件备份校验失败')
                        store.bind(backup.read_bytes(),item['path'])
                        manifest['completed_files'].append(key);atomic_json(path,manifest)
                        if after_step:after_step({'kind':'file','key':key})
                for action in scope['messages']:
                    key=_message_key(scope,action)
                    if key in manifest['completed_messages']:continue
                    state=_migrate_message(repository,scope,action,before[(scope['scope_id'],action['seq'])])
                    manifest['completed_messages'].append(key)
                    if state:manifest['results_'+state].append(key)
                    atomic_json(path,manifest)
                    if after_step:after_step({'kind':'message','key':key})
            _verify_completed(manifest)
            manifest['status']='completed'
            physical_after=0
            for scope in plan['scopes']:
                groups={}
                for entry in scope['files']:groups.setdefault(entry['sha256'],[]).append(entry)
                for sha,entries in groups.items():
                    physical={(Path(e['path']).stat().st_dev,Path(e['path']).stat().st_ino) for e in entries}
                    canonical=Path(scope['objects'])/sha
                    info=canonical.stat();physical.add((info.st_dev,info.st_ino))
                    physical_after+=len(physical)*entries[0]['size']
            physical_before=sum(len({tuple(e['physical_id']) for e in scope['files']+scope.get('objects_before',[]) if e['sha256']==sha})*
                next(e['size'] for e in scope['files'] if e['sha256']==sha)
                for scope in plan['scopes'] for sha in {e['sha256'] for e in scope['files']})
            manifest['summary']={'messages_migrated':len(manifest['completed_messages']),
                'original_aliases_processed':len(manifest['completed_files']),
                'results_migrated':len(manifest['results_migrated']),'results_retained':len(manifest['results_retained']),
                'active_original_bytes_before':physical_before,'active_original_bytes_after':physical_after,
                'active_original_bytes_saved':physical_before-physical_after,
                'backup_payload_bytes':sum(p.stat().st_size for folder in ('databases','originals') for p in (output/folder).iterdir() if p.is_file()),
                'skipped':len(plan['skipped'])}
            atomic_json(path,manifest);return manifest
        except BaseException as error:
            manifest.update(status='interrupted',error_type=type(error).__name__);atomic_json(path,manifest)
            raise
    finally:owner.close()


def restore(manifest_path):
    manifest_path=Path(manifest_path).resolve();output=manifest_path.parent
    manifest=json.loads(manifest_path.read_text(encoding='utf-8'));plan=manifest['plan'];owner=_owner(plan)
    try:
        _validate_plan(plan,restore_only=True);_validate_manifest(manifest)
        if manifest['status']=='restored':return manifest
        # 全部预检完再恢复；不能拿旧库整文件覆盖迁移后新增的消息/学习数据。
        scopes={s['scope_id']:s for s in plan['scopes']}
        for item in manifest['files_before']:
            scope=scopes[item['scope_id']];target=checked_path(scope['root'],item['path'])
            if not target.is_file() or file_digest(target)!=item['sha256']:
                raise ValueError('原件迁移后发生变化，拒绝覆盖新内容')
            backup=output/'originals'/item['sha256']
            if file_digest(backup)!=item['sha256']:raise ValueError('原件备份校验失败')
        for before in manifest['messages_before']:
            scope=scopes[before['scope_id']];old=before['row']
            with read_database(scope['database']) as db:
                row=db.execute('SELECT * FROM lab_conversation_messages WHERE user_id=? AND seq=?',(plan['user_id'],old['seq'])).fetchone()
                action=next(a for a in scope['messages'] if a['seq']==old['seq'])
                if row is None:raise ValueError('旧消息已变化，拒绝恢复覆盖')
                current=dict(row);current.setdefault('speaker_id','');current.setdefault('source_json','')
                expected=_converted(current,before,action)
                if fingerprint(current)!=action['before_sha256'] and not expected:
                    raise ValueError('旧消息迁移后有冲突，拒绝覆盖')
                if before['result_json'] is not None:
                    result=db.execute('SELECT result_json FROM agent_turn_results WHERE user_id=? AND thread_id=? AND user_message_id=?',
                                      (plan['user_id'],old['thread_id'],old['in_reply_to'])).fetchone()
                    _restore_result_guard(plan,action,before,result,scope,manifest)
        manifest['status']='restoring';atomic_json(manifest_path,manifest)
        for before in manifest['messages_before']:
            scope=scopes[before['scope_id']];old=before['row']
            from agent_core.conversation_store import ConversationStore
            checked_path(scope['root'],scope['database'])
            store=ConversationStore(scope['database'],plan['user_id'])
            with store._connection() as db:
                db.execute('BEGIN IMMEDIATE')
                action=next(a for a in scope['messages'] if a['seq']==old['seq'])
                row=db.execute('SELECT * FROM lab_conversation_messages WHERE user_id=? AND seq=?',
                               (plan['user_id'],old['seq'])).fetchone()
                if row is None or (fingerprint(dict(row))!=action['before_sha256'] and not _converted(dict(row),before,action)):
                    raise ValueError('恢复提交前消息发生变化，拒绝覆盖')
                if before['result_json'] is not None:
                    result=db.execute('SELECT result_json FROM agent_turn_results WHERE user_id=? AND thread_id=? AND user_message_id=?',
                                     (plan['user_id'],old['thread_id'],old['in_reply_to'])).fetchone()
                    _restore_result_guard(plan,action,before,result,scope,manifest)
                db.execute('UPDATE lab_conversation_messages SET content=?,source_json=? WHERE user_id=? AND seq=?',
                           (old['content'],old.get('source_json',''),plan['user_id'],old['seq']))
                if before['result_json'] is not None:
                    db.execute('INSERT OR IGNORE INTO agent_turn_results VALUES(?,?,?,?)',
                               (plan['user_id'],old['thread_id'],old['in_reply_to'],before['result_json']))
        for item in manifest['files_before']:
            scope=scopes[item['scope_id']];target=checked_path(scope['root'],item['path'])
            temporary=target.with_name(target.name+'.'+uuid4().hex+'.restore.tmp')
            try:
                if file_digest(target)!=item['sha256']:raise ValueError('恢复提交前原件发生变化，拒绝覆盖')
                shutil.copyfile(output/'originals'/item['sha256'],temporary);os.replace(temporary,target)
            finally:temporary.unlink(missing_ok=True)
            store=BlobStore(scope['root'],scope['database'],scope['objects'])
            with store.connect() as db:
                db.execute("UPDATE resource_aliases SET storage_mode='copy' WHERE store_id=? AND alias_path=?",
                           (store.store_id,str(target.relative_to(store.root))))
        manifest['status']='restored';atomic_json(manifest_path,manifest);return manifest
    finally:owner.close()
