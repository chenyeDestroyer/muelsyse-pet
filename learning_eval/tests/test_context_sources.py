"""Scoped physical source resolution and read-only desktop launch contracts."""
import json
import os
from pathlib import Path
import sqlite3
import tempfile
from types import SimpleNamespace
import unittest
import xml.etree.ElementTree as ET
from contextlib import closing
from unittest.mock import patch

from agent_core.context_sources import source_locations,open_source,resolve_material,components
from agent_core.context_inspector import input_blocks
from langchain_core.messages import HumanMessage
from companion_harness.memory import MemoryStore
from notes_repository import NotesRepository


class SourceTests(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory();self.addCleanup(self.tmp.cleanup)
        root=Path(self.tmp.name);memory=MemoryStore(root/'memory.sqlite')
        self.ws=SimpleNamespace(root=root,user_id='u',project_id='p',thread_id='t',character_id='c',memory=memory,notes=NotesRepository(root/'notes'))
        with closing(sqlite3.connect(memory.path)) as db,db:
            db.execute("INSERT INTO memories(id,scope,key,content,kind,quote,source_id,updated_at) VALUES(?,?,?,?,?,?,?,?)",('M1','project:p','style','先给例子','user','先给例子','U1','now'))
            db.execute("INSERT INTO memories(id,scope,key,content,kind,quote,source_id,updated_at) VALUES(?,?,?,?,?,?,?,?)",('M2','project:foreign','style','其他项目','user','','U2','now'))
        self.source={'kind':'memory','source_id':'M1','content':'先给例子','origin':{'memory_scope':'project:p'}}
        self.snapshot={'request_id':'R1','call_id':'C1','blocks':input_blocks([HumanMessage('背景：\n'+json.dumps([self.source]),additional_kwargs={'context_origin':{'kind':'assembled_background'}})],[])}
        folder=root/'requests/R1/context_inputs';folder.mkdir(parents=True)
        (folder/'C1.json').write_text(json.dumps(self.snapshot),encoding='utf8')

    def test_real_memory_location_and_snapshot_fallback(self):
        targets=source_locations(self.ws,self.snapshot)['0:0']
        self.assertEqual(targets[0]['path'],str(self.ws.memory.path.resolve()))
        self.assertEqual(targets[0]['table'],'memories')
        with closing(sqlite3.connect(targets[0]['path'])) as db:
            self.assertEqual(db.execute(targets[0]['query']).fetchone()[0],'M1')
        self.assertEqual(targets[1]['kind'],'file')

    def test_other_project_and_forged_path_excluded(self):
        self.assertEqual(resolve_material(self.ws,{**self.source,'source_id':'M2','origin':{'memory_scope':'project:foreign'}}),[])
        self.assertEqual(resolve_material(self.ws,{'kind':'material_index','source_id':'x','content':{'note_id':'../private','path':'C:/private.db'}}),[])

    def test_note_resolves_via_repository(self):
        note=self.ws.notes.save('来源测试','笔记正文')
        targets=resolve_material(self.ws,{'kind':'tool_evidence','content':{'result':{'note_id':note.note_id}}})
        self.assertEqual(targets[0]['path'],str(note.path))
        observed=resolve_material(self.ws,{'kind':'tool_evidence','content':{'tool':'read_note','result':{'id':note.note_id}}})
        self.assertEqual(observed[0]['path'],str(note.path))

    def test_attachment_catalog_points_to_read_metadata_and_separates_artifact(self):
        self.ws.assets=self.ws.root/'assets';self.ws.assets.mkdir()
        record={'filename':'registered.pdf','document_id':'doc-'+'a'*24,'scope':'project'}
        (self.ws.assets/'registered.pdf').write_bytes(b'fixture')
        meta=self.ws.assets/'registered.pdf.meta.json';meta.write_text(json.dumps(record),encoding='utf8')
        source={'kind':'material_index','origin':{'catalog':'attachments'},'content':record}
        targets=resolve_material(self.ws,source)
        self.assertEqual(targets[0]['path'],str(meta.resolve()))
        self.assertEqual([t['purpose'] for t in targets],['origin','artifact'])
        code=components(source)
        self.assertEqual(code[0]['label'],'ProjectWorkspace.asset_catalog')
        self.assertIn('read_text',code[0]['excerpt'])
        self.assertEqual(code[-1]['label'],'ContextAssembler.assemble')
        (self.ws.assets/'registered.pdf.meta.json').write_text(json.dumps({'filename':'../secret'}),encoding='utf8')
        self.assertFalse(any(t['purpose']=='artifact' for t in resolve_material(self.ws,{**source,'content':{'filename':'../secret'}})))

    def test_document_catalog_is_metadata_not_the_capture(self):
        from companion_harness.document_store import DocumentStore
        self.ws.documents=DocumentStore(self.ws.root)
        record=self.ws.documents.register('example.pdf',b'%PDF fixture')
        targets=resolve_material(self.ws,{'kind':'material_index','origin':{'catalog':'document_catalog'},'content':record})
        self.assertEqual(Path(targets[0]['path']).name,'meta.json')
        self.assertEqual(Path(targets[1]['path']).name,'source.pdf')

    def test_code_is_read_only_and_separate_from_snapshot(self):
        targets=source_locations(self.ws,self.snapshot)['0:0']
        index=next(n for n,t in enumerate(targets) if t['kind']=='code')
        self.assertGreater(targets[index]['line'],0)
        self.assertEqual(targets[1]['purpose'],'snapshot')
        with self.assertRaisesRegex(ValueError,'只读预览'):open_source(self.ws,self.snapshot,0,0,index)

    def test_retired_cross_session_summary_is_not_resolved(self):
        path=self.ws.root/'sessions.sqlite'
        with closing(sqlite3.connect(path)) as db,db:
            db.execute('CREATE TABLE sessions(user_id,session_id,project_id,summary)')
            db.execute("INSERT INTO sessions VALUES('u','s','p','summary')")
            db.execute("INSERT INTO sessions VALUES('u','foreign','other','secret')")
        self.ws.conversation=SimpleNamespace(transcript=SimpleNamespace(path=path))
        source={'kind':'cross_session_summary','origin':{'session_id':'s'}}
        self.assertEqual(resolve_material(self.ws,source),[])
        self.assertEqual(resolve_material(self.ws,{**source,'origin':{'session_id':'foreign'}}),[])

    def test_launch_revalidates_and_uses_read_only_sql(self):
        viewer=self.ws.root/'viewer.exe';viewer.touch()
        with patch('agent_core.context_sources.sqlite_viewer',return_value=str(viewer)),patch('agent_core.context_sources.subprocess.Popen') as launch:
            result=open_source(self.ws,self.snapshot,0,0,0)
            args=launch.call_args.args[0]
            self.assertTrue(result['opened']);self.assertEqual(args[1],'-R')
            self.assertFalse(launch.call_args.kwargs['shell'])
            project=ET.parse(args[2]).getroot()
            self.assertEqual(project.find('db').get('readonly'),'1')
            self.assertEqual([c.get('value') for c in project.findall('.//filter_values/column')],['=M1','=project:p'])
            script=project.find('tab_sql/sql').text
            self.assertTrue(script.startswith('SELECT *'));self.assertIn('"scope"=\'project:p\'',script)
            with self.assertRaises(ValueError):open_source(self.ws,self.snapshot,0,0,-1)

    def test_source_history_uses_actual_public_database(self):
        path=self.ws.root/'learning.sqlite';public=self.ws.root/'sessions.sqlite'
        with closing(sqlite3.connect(public)) as db,db:
            db.execute('CREATE TABLE session_messages(user_id,session_id,position,text)')
            db.execute("INSERT INTO session_messages VALUES('u','s',1,'原文')")
        with closing(sqlite3.connect(path)) as db,db:
            db.execute('CREATE TABLE lab_conversation_messages(user_id,thread_id,message_id,source_json)')
            db.execute('INSERT INTO lab_conversation_messages VALUES(?,?,?,?)',('u','t','U1',json.dumps({'database':str(public),'kind':'session','session_id':'s','position':1})))
        self.ws.conversation=SimpleNamespace(path=path,transcript=SimpleNamespace(path=public))
        targets=resolve_material(self.ws,{'kind':'history_pair','scope':{'thread_id':'t'},'content':[{'source_id':'U1'}]})
        self.assertEqual([t['table'] for t in targets],['session_messages','lab_conversation_messages'])
        self.ws.conversation.transcript.path=self.ws.root/'different.sqlite'
        self.assertEqual(len(resolve_material(self.ws,{'kind':'history_pair','content':[{'source_id':'U1'}]})),1)

    def test_renderer_modes_and_idempotence(self):
        from ui.application_window import configure_web_rendering
        with patch.dict(os.environ,{'PET_DESKTOP_RENDERER':'software','QTWEBENGINE_CHROMIUM_FLAGS':'--disable-logging'},clear=True):
            configure_web_rendering();configure_web_rendering()
            self.assertEqual(os.environ['QTWEBENGINE_CHROMIUM_FLAGS'],'--disable-logging --disable-gpu')
        with patch.dict(os.environ,{'PET_DESKTOP_RENDERER':'auto'},clear=True):
            self.assertEqual(configure_web_rendering(),'auto');self.assertNotIn('QTWEBENGINE_CHROMIUM_FLAGS',os.environ)


if __name__=='__main__':unittest.main()
