"""Resolve inspector sources from scoped repositories; open only server-resolved targets."""
import json
import ast
from functools import lru_cache
import os
from pathlib import Path
import shutil
from companion_harness import store_backend as storage
import subprocess
import xml.etree.ElementTree as ET
from contextlib import closing


def _rows(path, sql, values=()):
    if not path or not storage.exists(path):return []
    try:
        with closing(storage.connect(Path(path).resolve().as_uri()+'?mode=ro',uri=True)) as db:
            db.row_factory=storage.Row
            return [dict(row) for row in db.execute(sql,values)]
    except storage.Error:return []


def _target(path, table, where, label):
    # Table/column names are constants supplied only by the branches below.
    clause=' AND '.join(f'"{key}"=?' for key in where)
    if not _rows(path,f'SELECT 1 FROM "{table}" WHERE {clause} LIMIT 1',tuple(where.values())):return None
    literal=lambda value:str(value) if isinstance(value,int) else "'"+str(value).replace("'","''")+"'"
    query=f'SELECT * FROM "{table}" WHERE '+ ' AND '.join(f'"{key}"={literal(value)}' for key,value in where.items())+' LIMIT 50;'
    if storage.using_mysql():
        from companion_harness.mysql_storage import physical, mysql_database
        physical_table = physical(path, table)
        def mysql_value(value):
            if isinstance(value, int):
                return str(value)
            return "CONVERT(X'" + str(value).encode("utf8").hex() + "' USING utf8mb4)"
        predicate = ' AND '.join(f'`{key}`={mysql_value(value)}' for key, value in where.items())
        return {'kind':'mysql', 'path':str(path), 'table':table, 'where':where, 'label':label,
                'database':mysql_database(), 'physical_table':physical_table, 'query':f'SELECT * FROM `{mysql_database()}`.`{physical_table}` WHERE {predicate} LIMIT 50;'}
    return {'kind':'sqlite','path':str(Path(path).resolve()),'table':table,'where':where,'query':query,'label':label}


def _path(ws, attr):return getattr(getattr(ws,attr,None),'path',None)


def _file(path, label, *, purpose='origin'):
    return {'kind':'file','path':str(Path(path).resolve()),'label':label,'purpose':purpose}


def _assets(ws, payload, catalog):
    """Resolve catalogue records inside repository-bound roots, never a supplied host path."""
    targets=[]
    filename=payload.get('filename')
    if not any(payload.get(k) for k in ('filename','file_ref','document_id')):return targets
    for folder in (getattr(ws,'assets',None),getattr(ws,'character_assets',None)):
        if folder is None or not (filename or payload.get('file_ref')):continue
        folder=Path(folder).resolve()
        for meta in folder.glob('*.meta.json'):
            if not meta.resolve().is_relative_to(folder):continue
            try:record=json.loads(meta.read_text(encoding='utf8'))
            except (OSError,ValueError):continue
            match=(filename and record.get('filename')==filename) or (payload.get('file_ref') and record.get('file_ref')==payload['file_ref'])
            if not match:continue
            if payload.get('scope') and record.get('scope','project')!=payload['scope']:continue
            targets.append(_file(meta,'附件目录记录（本项数据读取处）'))
            name=record.get('filename','')
            asset=(folder/name).resolve()
            if name and asset.is_relative_to(folder) and asset.is_file():
                targets.append(_file(asset,'关联原件',purpose='artifact'))
    identifier=payload.get('document_id')
    store=getattr(ws,'documents',None)
    if identifier and store and (catalog=='document_catalog' or not targets):
        try:
            folder=store._folder(identifier)
            targets.extend([_file(folder/'meta.json','资料目录记录（本项数据读取处）'),
                            _file(folder/'source.pdf','关联 PDF 原件',purpose='artifact')])
        except (ValueError,OSError):pass
    return targets


@lru_cache(maxsize=128)
def _component(relative, symbol, stamp):
    """Only caller-owned constants enter this reader; code is previewed, never executed."""
    path=Path(__file__).resolve().parents[1]/relative
    text=path.read_text(encoding='utf8');tree=ast.parse(text);node=tree
    for part in symbol.split('.'):
        node=next((child for child in getattr(node,'body',[]) if getattr(child,'name',None)==part),None)
        if node is None:return None
    lines=text.splitlines();end=min(node.end_lineno,node.lineno+59)
    return {'kind':'code','purpose':'code','label':symbol,'path':str(path),'line':node.lineno,
            'end_line':end,'truncated':end<node.end_lineno,
            'excerpt':'\n'.join(f'{n+1}: {lines[n]}' for n in range(node.lineno-1,end))}


def components(source):
    """Explain the current implementation route; this is a code index, not a historical stack."""
    kind=source.get('kind');catalog=(source.get('origin') or {}).get('catalog')
    routes={
        'history_pair':[('agent_core/conversation_store.py','ConversationStore.context'),('agent_core/context_assembly.py','RequestContext.load_history')],
        'history_message':[('agent_core/context_assembly.py','RequestContext.load_history')],
        'knowledge_excerpt':[('companion_harness/knowledge_snapshots.py','KnowledgeSnapshots.remember'),
                             ('companion_harness/knowledge_snapshots.py','KnowledgeSnapshots.select'),
                             ('agent_core/context_assembly.py','RequestContext.prepare_knowledge')],
        'business_state':[('agent_core/context_assembly.py','state_message')],
        'task_handoff':[('agent_core/task_handoff.py','TaskHandoff.build')],
        'tool_evidence':[('agent_core/context_assembly.py','RequestContext.tool_result')],
        'record_search_context':[('record_search.py','RecordSearch.history'),('agent_core/search_history.py','retrieve'),
                                 ('agent_core/context_assembly.py','RequestContext.prepare_search_history')],
        'context_compaction':[('agent_core/context_assembly.py','RequestContext.prepare_model_input'),('agent_core/context_compaction.py','ContextCompactor.project'),('agent_core/context_compaction.py','ContextCompactor._candidates'),('agent_core/context_compaction.py','ContextCompactor._fold_history')],
    }
    if kind == 'history_pair' and (source.get('origin') or {}).get('linked_search_history'):
        routes['history_pair'] = [('agent_core/conversation_store.py', 'ConversationStore.read_exchange'),
                                 ('agent_core/context_assembly.py', 'RequestContext.prepare_search_history'),
                                 ('agent_core/search_history.py', 'ordered_materials')]
    if kind in ('memory_profile','memory_scene'):
        route=[('companion_harness/memory_layers.py','MemoryLayers.select'),
               ('companion_harness/memory_layers.py','MemoryLayers._valid'),
               ('agent_core/context_assembly.py','RequestContext._layered_sources')]
    elif kind in ('memory','preference','relationship','session_memory'):
        route=[('companion_harness/memory.py','MemoryStore.list'),('agent_core/context_assembly.py','RequestContext._load')]
        if (source.get('origin') or {}).get('selector') == 'memory_retrieval':
            route=[('companion_harness/memory_selection.py','MemorySelector.retrieve'),
                   ('agent_core/context_assembly.py','RequestContext.prepare_memory')]
    elif kind=='material_index':
        reader={'attachments':('companion_harness/workspace.py','ProjectWorkspace.asset_catalog'),
                'current_local_files':('companion_harness/local_files.py','import_requested_files'),
                'document_catalog':('companion_harness/document_store.py','DocumentStore.catalog'),
                'note_catalog':('notes_repository.py','NotesRepository.catalog'),
                'note_title_candidates':('agent_core/context_assembly.py','matching_note_candidates')}.get(catalog)
        route=([reader] if reader else [])
        if (source.get('origin') or {}).get('selector')=='material_catalog':
            route += [('agent_core/material_catalog.py','normalize_catalog'),
                      ('agent_core/material_catalog.py','select_material_candidates'),
                      ('agent_core/context_assembly.py','RequestContext._select_materials')]
        else:route += [('agent_core/context_assembly.py','RequestContext._load')]
    else:route=routes.get(kind,[('agent_core/context_assembly.py','RequestContext.assemble')])
    route=list(route)+[('agent_core/context_assembly.py','ContextAssembler.assemble')]
    result=[]
    for relative,symbol in route:
        path=Path(__file__).resolve().parents[1]/relative
        item=_component(relative,symbol,path.stat().st_mtime_ns)
        if item:result.append(item)
    return result


def _history(ws, source):
    result=[]
    rows=source.get('content',[]) if source.get('kind')=='history_pair' else [source]
    thread=source.get('scope',{}).get('thread_id',ws.thread_id)
    for item in rows if isinstance(rows,list) else []:
        if not isinstance(item,dict):continue
        if item.get('role') == 'program':
            ref = (item.get('event') or {}).get('receipt_ref', {})
            target = _target(_path(ws, 'conversation'), 'supervisor_turn_history', {
                'user_id': ws.user_id, 'project_id': ws.project_id, 'thread_id': thread,
                'speaker_id': getattr(ws, 'character_id', ''), 'message_id': ref.get('message_id', '')
            }, '主管历史回执')
            if target and target not in result:
                result.append(target)
            continue
        where={'user_id':ws.user_id,'thread_id':thread,'message_id':item.get('source_id','')}
        path=_path(ws,'conversation')
        record=_rows(path,'SELECT * FROM lab_conversation_messages WHERE user_id=? AND thread_id=? AND message_id=?',tuple(where.values()))
        if not record:continue
        index=_target(path,'lab_conversation_messages',where,'会话账本索引')
        if index:result.append(index)
        try:ref=json.loads(record[0].get('source_json') or '{}')
        except ValueError:continue
        transcript=getattr(getattr(ws,'conversation',None),'transcript',None)
        # Only the repository-bound public database can be followed.
        if transcript and ref.get('database') and Path(ref['database']).resolve()==Path(transcript.path).resolve():
            kind=ref.get('kind')
            if kind in ('session','side'):
                table,key=('session_messages','session_id') if kind=='session' else ('side_messages','side_id')
                original=_target(transcript.path,table,{'user_id':ws.user_id,key:ref['session_id'],'position':ref['position']},'聊天原文')
                if original:result.insert(0,original)
    return result


def resolve_material(ws, source):
    kind=source.get('kind','');identifier=source.get('source_id','');content=source.get('content')
    origin=source.get('origin') or {};targets=[]
    if kind in ('history_pair','history_message'):targets+=_history(ws,source)
    elif kind in ('memory_profile','memory_scene'):
        allowed={'preferences','project:'+ws.project_id,'relationship:'+ws.project_id+':'+getattr(ws,'character_id','')}
        scope=origin.get('memory_scope')
        path=_path(ws,'memory')
        if scope in allowed:
            rows=_rows(path,'SELECT id FROM memory_layers WHERE id=? AND scope=?',(identifier,scope))
            if rows:
                targets.append(_target(path,'memory_layers',{'id':identifier,'scope':scope},'派生缓存；当前事实以L1为准'))
                for ref in _rows(path,'SELECT s.memory_id FROM memory_layer_sources s JOIN memories m ON m.id=s.memory_id '
                                'WHERE s.derived_id=? AND m.scope=?',(identifier,scope)):
                    targets.append(_target(path,'memories',{'id':ref['memory_id'],'scope':scope},'对应L1当前事实'))
    elif kind in ('memory','preference','relationship','session_memory'):
        allowed={'preferences','project:'+ws.project_id,'relationship:'+ws.project_id+':'+getattr(ws,'character_id',''),'session:'+ws.thread_id}
        scope=origin.get('memory_scope')
        if scope is None:
            matches=_rows(_path(ws,'memory'),'SELECT scope FROM memories WHERE id=?',(identifier,))
            scope=matches[0]['scope'] if matches else None
        if scope in allowed:
            targets.append(_target(_path(ws,'memory'),'memories',{'id':identifier,'scope':scope},'记忆事实卡（当前版本）'))
    elif kind=='knowledge_excerpt' and isinstance(content,dict):
        store={'project':'knowledge','character':'character_knowledge','shared':'shared_knowledge',
               'project_knowledge':'knowledge','character_knowledge':'character_knowledge','shared_knowledge':'shared_knowledge'}.get(identifier.split(':',1)[0])
        repo=getattr(ws,store,None) if store else None
        if store=='shared_knowledge':
            try:repo.authorize(content.get('read_id') or content.get('document_id'));repo=getattr(getattr(ws,'library',None),'knowledge',None)
            except (ValueError,AttributeError,KeyError):repo=None
        path=getattr(repo,'path',None)
        if origin.get('selector')=='session_knowledge':
            character=ws.character_id if content.get('knowledge_scope')=='character' else ''
            targets.append(_target(ws.learning.database,'knowledge_read_snapshots',
                {'user_id':ws.user_id,'project_id':ws.project_id,'thread_id':ws.thread_id,
                 'character_id':character,'snapshot_id':content.get('snapshot_id','')},'本会话已读知识快照'))
            table={'document':'documents','context':'knowledge_contexts','chunk':'chunks'}.get(content.get('read_kind'))
            where={'document_id':content.get('read_id',''),'part':content.get('part')} if table=='chunks' else {'id':content.get('read_id','')}
            if table:targets.append(_target(path,table,where,'当前知识来源'))
        else:
            where={'document_id':content.get('document_id','')}
            if content.get('part') is not None:where['part']=content['part']
            targets.append(_target(path,'chunks',where,'知识库片段'))
    elif kind in ('material_index','tool_evidence') and isinstance(content,dict):
        payload=content.get('result',content)
        if isinstance(payload,dict):
            targets+=_assets(ws,payload,origin.get('catalog'))
            note_id=payload.get('note_id') or (payload.get('id') if content.get('tool')=='read_note' else None)
            if note_id:
                try:
                    note=ws.notes.read(note_id)
                    targets.append({'kind':'file','path':str(note.path),'label':'笔记正文'})
                except (ValueError,OSError,AttributeError):pass
            archive_id=payload.get('archive_id')
            if archive_id:
                for table,label in [('practice_archives','原题档案'),('practice_attempts','历次作答与批改')]:
                    targets.append(_target(_path(ws,'practice'),table,{'user_id':ws.user_id,'archive_id':archive_id},label))
    elif kind=='business_state':
        field=source.get('field');record=content if isinstance(content,dict) else {}
        if field=='plan' and record.get('plan_id'):
            targets.append(_target(_path(ws,'plans'),'study_plans',{'user_id':ws.user_id,'plan_id':record['plan_id']},'当前计划'))
        if field=='current_practice' and record.get('archive_id'):
            targets.append(_target(_path(ws,'practice'),'practice_archives',{'user_id':ws.user_id,'archive_id':record['archive_id']},'当前练习'))
    elif kind=='record_search_context':
        path=getattr(getattr(ws,'learning',None),'database',None)
        targets.append(_target(path,'record_search_runs',{'user_id':ws.user_id,'thread_id':ws.thread_id,'search_id':identifier},'历史检索候选回执'))
    return [t for t in targets if t]


def source_locations(ws, snapshot):
    result={}
    capture=ws.root/'requests'/snapshot['request_id']/'context_inputs'/(snapshot['call_id']+'.json')
    for block in snapshot.get('blocks',[]):
        if block.get('category')!='context':continue
        try:
            body=json.loads(block['content'])['content']
            if isinstance(body,str):
                try:body=json.loads(body)
                except ValueError:body=json.loads(body.split('\n',1)[1])
            if block['title']=='assembled_background':
                materials=body if isinstance(body,list) else []
            else:
                materials=[{**block.get('origin',{}),'kind':block['title'],'field':key,'content':value} for key,value in body.items()] if isinstance(body,dict) else []
        except (ValueError,TypeError,KeyError,IndexError):materials=[]
        for index,source in enumerate(materials):
            if not isinstance(source,dict):continue
            targets=resolve_material(ws,source)
            targets.append({'kind':'file','path':str(capture.resolve()),'label':'本次调用快照','purpose':'snapshot',
                            'pointer':f'blocks[{block["index"]}].content → 材料[{index}]'})
            targets.extend(components(source))
            result[f'{block["index"]}:{index}']=targets
    return result


def sqlite_viewer():
    root=Path(__file__).resolve().parents[1]
    candidates=[os.getenv('PET_SQLITE_VIEWER',''),str(root/'tools'/'db-browser'/'bin'/'DB Browser for SQLite.exe'),shutil.which('sqlitebrowser') or '']
    return next((str(Path(p).resolve()) for p in candidates if p and Path(p).is_file()),None)


def _viewer_project(location, project):
    """DB Browser 3.13 project: read-only database, selected table and exact filters."""
    table=location['table']
    columns={row['name']:row['cid'] for row in _rows(location['path'],f'PRAGMA table_info("{table}")')}
    root=ET.Element('sqlb_project')
    ET.SubElement(root,'db',path=location['path'],readonly='1')
    window=ET.SubElement(root,'window')
    ET.SubElement(window,'main_tabs',open='browser sql',current='0')
    browse=ET.SubElement(root,'tab_browse')
    settings=ET.SubElement(ET.SubElement(browse,'browse_table_settings'),'table',schema='main',name=table)
    filters=ET.SubElement(settings,'filter_values')
    for key,value in location['where'].items():
        ET.SubElement(filters,'column',index=str(columns[key]),value='='+str(value))
    # Load filters before creating the browser tab, so its first query uses them.
    ET.SubElement(browse,'table',table=f'4,{len(table.encode("utf-8"))}:main{table}',title=table,dock_id='1',custom_title='0')
    sql=ET.SubElement(root,'tab_sql')
    ET.SubElement(sql,'sql',name='来源定位 SQL').text=location['query']
    ET.SubElement(sql,'current_tab',id='0')
    ET.ElementTree(root).write(project,encoding='utf-8',xml_declaration=True)


def open_source(ws, snapshot, block, material, target):
    locations=source_locations(ws,snapshot).get(f'{block}:{material}',[])
    if target<0 or target>=len(locations):raise ValueError('来源位置不存在')
    location=locations[target];path=Path(location['path'])
    if location['kind']=='code':raise ValueError('获取代码在面板内只读预览')
    if location['kind'] == 'mysql':
        where = location['where']
        clause = ' AND '.join(f'"{key}"=?' for key in where)
        rows = _rows(path, f'SELECT * FROM "{location["table"]}" WHERE {clause} LIMIT 50', tuple(where.values()))
        return {'opened':True, 'rows':rows, 'table':location['physical_table'], 'message':'已从 MySQL 读取当前匹配记录'}
    if not path.is_file():raise ValueError('来源文件已移动或不存在')
    if location['kind']=='sqlite':
        viewer=sqlite_viewer()
        if not viewer:raise ValueError('未找到 DB Browser，请运行 tools/db-browser/install.ps1')
        project=ws.root/'requests'/snapshot['request_id']/'context_inputs'/f'locate-{snapshot["call_id"]}-{block}-{material}-{target}.sqbpro'
        _viewer_project(location,project)
        subprocess.Popen([viewer,'-R',str(project)],shell=False)
    elif os.name=='nt':os.startfile(str(path))
    else:raise ValueError('文件打开入口当前支持 Windows 桌面')
    return {'opened':True,'path':str(path),'table':location.get('table'),'message':'已打开当前记录；调用时的历史内容仍以快照为准。'}
