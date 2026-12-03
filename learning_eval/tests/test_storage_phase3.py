"""第三批存储验收：真实临时SQLite/文件，不调用外部模型。"""
import errno
import hashlib
import importlib
import importlib.util
import json
import os
import io
from contextlib import redirect_stdout
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch


class BlobStoreTests(unittest.TestCase):
    def setUp(self):
        self.temp = TemporaryDirectory(dir=Path(__file__).resolve().parents[1]/'reports')
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)

    def store(self):
        name = 'companion_harness.blob_store'
        self.assertIsNotNone(importlib.util.find_spec(name),'缺少统一原件保存层')
        return importlib.import_module(name).BlobStore(self.root,self.root/'learning.sqlite')

    def test_equal_bytes_have_one_object_and_two_compatible_paths(self):
        store = self.store()
        raw = b'original bytes kept exactly\n'
        a,b = self.root/'assets'/'a.txt',self.root/'assets'/'b.txt'
        first,second = store.bind(raw,a),store.bind(raw,b)
        self.assertEqual(first['sha256'],hashlib.sha256(raw).hexdigest())
        self.assertEqual(a.read_bytes(),raw)
        self.assertTrue(os.path.samefile(a,b))
        self.assertEqual(len(list((self.root/'assets'/'.objects').iterdir())),1)
        self.assertEqual(second['storage_mode'],'hardlink')
        self.assertEqual(store.stats()['objects'],1)
        self.assertEqual(store.stats()['aliases'],2)

    def test_rebind_is_idempotent_and_refuses_changed_original(self):
        store=self.store();alias=self.root/'assets'/'a.txt'
        store.bind(b'original',alias)
        store.bind(b'original',alias)
        self.assertEqual(store.stats()['aliases'],1)
        with self.assertRaises(ValueError):
            store.bind(b'another body',alias)
        self.assertEqual(alias.read_bytes(),b'original')

    def test_unsupported_links_fall_back_without_losing_upload(self):
        store=self.store();alias=self.root/'assets'/'a.txt'
        with patch('os.link',side_effect=OSError(errno.ENOTSUP,'fixture filesystem')):
            result=store.bind(b'original',alias)
        self.assertEqual(result['storage_mode'],'copy')
        self.assertEqual(alias.read_bytes(),b'original')

    def test_windows_link_errors_fall_back_without_losing_upload(self):
        store=self.store()
        for index,(code,winerror) in enumerate([(errno.EACCES,5),(errno.EINVAL,1)]):
            with self.subTest(winerror=winerror):
                error=OSError(code,'fixture Windows link error');error.winerror=winerror
                alias=self.root/'assets'/f'windows-{index}.txt'
                with patch('os.link',side_effect=error):result=store.bind(b'original',alias)
                self.assertEqual(result['storage_mode'],'copy')
                self.assertEqual(alias.read_bytes(),b'original')

    def test_character_pdf_read_uses_character_catalog_not_an_extra_learning_database(self):
        from companion_harness.workspace import ProjectWorkspace
        from companion_harness.tools import build_extra_tools
        import pymupdf
        doc=pymupdf.open();doc.new_page();raw=doc.tobytes();doc.close()
        ws=ProjectWorkspace(self.root/'work','u','p','t')
        uploaded=ws.import_attachment('role.pdf',raw,scope='character')
        md=self.root/'fixture.md';md.write_text('角色资料',encoding='utf-8')
        tools=build_extra_tools(ws)
        reader=next(tool for tool in tools['research'] if tool.name=='document_read')
        with patch('companion_harness.document_store.DocumentStore.prepare',return_value={}), \
             patch('companion_harness.document_store.DocumentStore.artifact',return_value=md):
            reader.func(filename=uploaded['filename'])
        self.assertFalse((ws.paths.character/'learning.sqlite').exists(),'角色资料额外创建了另一份登记库')

    def test_replace_failure_keeps_existing_original(self):
        store=self.store();a=self.root/'assets'/'a.txt';b=self.root/'assets'/'b.txt'
        store.bind(b'original',a)
        b.write_bytes(b'original')
        with patch('os.replace',side_effect=OSError(errno.EIO,'injected replace failure')):
            with self.assertRaises(OSError):store.bind(b'original',b)
        self.assertEqual(b.read_bytes(),b'original')
        self.assertEqual(store.stats()['aliases'],1)

    def test_cannot_bind_outside_scope(self):
        store=self.store()
        with self.assertRaises(ValueError):store.bind(b'original',self.root.parent/'outside.txt')

    def test_uploads_and_pdf_source_share_physical_bytes(self):
        from companion_harness.workspace import ProjectWorkspace
        import pymupdf
        doc=pymupdf.open();doc.new_page();raw=doc.tobytes();doc.close()
        ws=ProjectWorkspace(self.root/'work','u','p','t')
        first=ws.import_attachment('first.pdf',raw)
        second=ws.import_attachment('renamed.pdf',raw)
        a=ws.asset(first['filename']);b=ws.asset(second['filename'])
        source=ws.documents.artifact(first['document_id'],'source.pdf')
        self.assertNotEqual(first['filename'],second['filename'],'逻辑上传引用不能按字节合并')
        self.assertTrue(os.path.samefile(a,b),'重复上传仍写入了不同物理文件')
        self.assertTrue(os.path.samefile(a,source),'文档目录仍复制原件')

    def test_pdf_parser_cache_shares_source_and_reuses_committed_batches(self):
        from companion_harness.workspace import ProjectWorkspace
        from companion_harness.pdf_pipeline import parse_document
        from learning_eval.tests.test_long_pdf import LongPDFTests,make_pdf
        ws=ProjectWorkspace(self.root/'work','u','p','t');raw=make_pdf(2)
        uploaded=ws.import_attachment('source.pdf',raw)
        source=ws.documents.artifact(uploaded['document_id'],'source.pdf')
        fixture=LongPDFTests();fixture.calls=[];fixture.fail_start=None
        cache=source.parent/'parse-cache'
        with patch('companion_harness.pdf_pipeline.run_batch',fixture.worker):
            first=parse_document(raw,'source.pdf',cache,source_file=source,use_formula_ocr=False)
            parse_document(raw,'source.pdf',cache,source_file=source,use_formula_ocr=False)
        self.assertEqual(len(first['pages']),2)
        self.assertEqual(len(fixture.calls),1)
        self.assertTrue(os.path.samefile(source,next(cache.glob('*/source.pdf'))))

    def test_document_path_guard_runs_before_directory_creation(self):
        from companion_harness.document_store import DocumentStore
        target=self.root/'not-created'
        with patch('companion_harness.blob_store.checked_path',side_effect=ValueError('redirect fixture')):
            with self.assertRaises(ValueError):DocumentStore(target)
        self.assertFalse(target.exists())


class MigrationTests(unittest.TestCase):
    def setUp(self):
        from session_repository import SessionRepository
        from companion_harness.workspace import ProjectWorkspace
        self.temp=TemporaryDirectory(dir=Path(__file__).resolve().parents[1]/'reports')
        self.addCleanup(self.temp.cleanup)
        self.root=Path(self.temp.name);self.base=self.root/'harness'
        self.repo=SessionRepository(self.root/'sessions.sqlite','u')
        self.project=self.repo.create_project('迁移沙箱')
        self.session=self.repo.create(project_id=self.project['project_id'])
        self.sid=self.session['session_id'];self.thread=self.session['thread_id']
        self.ws=ProjectWorkspace(self.base,'u',self.project['project_id'],self.thread)
        self.repo.append(self.sid,'你','原始问题\n  完整保留')
        self.repo.append(self.sid,'缪尔赛思','原始回答')
        self.ws.conversation.add_user(self.thread,'原始问题\n  完整保留','ui-0')
        self.result={'answer':'原始回答','status':'completed','usage':{'total_tokens':13},'stages':[]}
        self.reply=self.ws.conversation.add_assistant(self.thread,'ui-0','原始回答',speaker_id='old-role',execution_result=self.result)
        self.raw=b'%PDF-legacy original fixture\n'
        sha=hashlib.sha256(self.raw).hexdigest();self.doc='doc-'+sha[:24]
        folder=self.ws.documents.root/self.doc
        folder.mkdir()
        self.aliases=[self.ws.assets/'legacy.pdf',folder/'source.pdf',folder/'parse-cache'/'cached'/'source.pdf']
        for path in self.aliases:
            path.parent.mkdir(parents=True,exist_ok=True);path.write_bytes(self.raw)
        (self.ws.assets/'legacy.pdf.meta.json').write_text(json.dumps({'filename':'legacy.pdf','name':'原资料.pdf',
            'document_id':self.doc,'source_sha256':sha,'format':'pdf'}),encoding='utf-8')
        (folder/'meta.json').write_text(json.dumps({'document_id':self.doc,'name':'原资料.pdf',
            'source_sha256':sha,'status':'registered','size':len(self.raw)}),encoding='utf-8')
        self.output=self.root/'migration-backup'

    def api(self):
        name='companion_harness.storage_migration'
        self.assertIsNotNone(importlib.util.find_spec(name),'缺少可核验迁移和恢复入口')
        return importlib.import_module(name)

    def plan(self):
        name='companion_harness.storage_inventory'
        self.assertIsNotNone(importlib.util.find_spec(name),'缺少只读存储盘点')
        return importlib.import_module(name).inspect_storage(self.repo.path,'u',self.base)

    def test_inventory_is_read_only_and_reports_exact_matches_and_bytes(self):
        before=[p.read_bytes() for p in (self.repo.path,self.ws.conversation.path)]
        plan=self.plan()
        self.assertEqual(plan['summary']['messages_to_migrate'],2)
        self.assertEqual(plan['summary']['potential_active_bytes_saved'],2*len(self.raw))
        self.assertEqual([p.read_bytes() for p in (self.repo.path,self.ws.conversation.path)],before)
        self.assertEqual(list((self.ws.assets/'.objects').iterdir()),[])
        self.assertNotIn('原始问题',json.dumps(plan,ensure_ascii=False),'计划不应包含聊天正文')

    def test_apply_preserves_text_order_role_result_and_linked_originals(self):
        result=self.api().apply_plan(self.plan(),self.output)
        self.assertEqual(result['status'],'completed')
        self.assertEqual(result['summary']['messages_migrated'],2)
        self.assertTrue(all(os.path.samefile(self.aliases[0],p) for p in self.aliases[1:]))
        store=self.ws.conversation
        self.assertEqual(store.read_message(self.thread,'ui-0')['content'],'原始问题\n  完整保留')
        self.assertEqual(store.reply_for(self.thread,'ui-0')['message_id'],self.reply['message_id'])
        self.assertEqual(store.reply_for(self.thread,'ui-0')['speaker_id'],'old-role')
        self.assertEqual(store.result_for(self.thread,'ui-0'),self.result)
        with store._connection() as db:
            self.assertEqual([r[0] for r in db.execute('SELECT content FROM lab_conversation_messages ORDER BY seq')],['',''])
            self.assertEqual(db.execute('SELECT COUNT(*) FROM agent_turn_results').fetchone()[0],0)
        self.assertEqual(len(self.repo.messages(self.sid)),2)
        self.assertTrue(list((self.output/'databases').glob('*.sqlite')))

    def test_rerun_and_resume_do_not_duplicate_public_messages_or_backup(self):
        api=self.api();plan=self.plan()
        fired=[]
        def interrupt(step):
            fired.append(step)
            raise RuntimeError('injected after-step interruption')
        with self.assertRaisesRegex(RuntimeError,'injected'):
            api.apply_plan(plan,self.output,after_step=interrupt)
        backups={p.name:p.read_bytes() for p in (self.output/'databases').glob('*.sqlite')}
        first=api.apply_plan(plan,self.output)
        second=api.apply_plan(plan,self.output)
        self.assertEqual(first['summary'],second['summary'])
        self.assertEqual(len(self.repo.messages(self.sid)),2)
        self.assertEqual({p.name:p.read_bytes() for p in (self.output/'databases').glob('*.sqlite')},backups)

    def test_restore_is_selective_and_keeps_new_chat(self):
        api=self.api();api.apply_plan(self.plan(),self.output)
        self.repo.append(self.sid,'你','迁移后新增，不能丢失')
        result=api.restore(self.output/'manifest.json')
        self.assertEqual(result['status'],'restored')
        self.assertEqual(self.repo.messages(self.sid)[-1]['text'],'迁移后新增，不能丢失')
        self.assertEqual(self.ws.conversation.result_for(self.thread,'ui-0'),self.result)
        with self.ws.conversation._connection() as db:
            self.assertEqual([r[0] for r in db.execute('SELECT content FROM lab_conversation_messages ORDER BY seq')],
                             ['原始问题\n  完整保留','原始回答'])
        self.assertEqual([p.read_bytes() for p in self.aliases],[self.raw]*3)

    def test_changed_plan_and_changed_alias_are_not_overwritten(self):
        api=self.api();plan=self.plan()
        self.repo.append(self.sid,'你','计划生成后新增')
        with self.assertRaisesRegex(ValueError,'计划|变化|重新'):
            api.apply_plan(plan,self.output)
        self.assertFalse(self.output.exists())
        api.apply_plan(self.plan(),self.output)
        temporary=self.aliases[0].with_suffix('.changed')
        temporary.write_bytes(b'new user edit');temporary.replace(self.aliases[0])
        with self.assertRaisesRegex(ValueError,'变化|覆盖|冲突'):
            api.restore(self.output/'manifest.json')
        self.assertEqual(self.aliases[0].read_bytes(),b'new user edit')

    def test_running_job_owner_blocks_migration(self):
        from companion_harness.jobs import JobStore,JobConflict
        from companion_harness.project_storage import SessionPaths
        jobs=JobStore(SessionPaths(self.repo.path).jobs,'u')
        job=jobs.create(self.sid,self.project['project_id'],self.thread,'正在处理','ui-0')
        claim=jobs.claim(job['job_id'],self.sid,job['revision'],'run')
        self.addCleanup(claim.close)
        with self.assertRaises(JobConflict):self.api().apply_plan(self.plan(),self.output)
        self.assertFalse(self.output.exists())

    def test_conflicting_old_original_is_retained_and_reported(self):
        with self.repo.connect() as db:
            db.execute("UPDATE session_messages SET text='不同的公共原文' WHERE session_id=? AND position=0",(self.sid,))
        plan=self.plan()
        self.assertTrue(plan['skipped'])
        self.api().apply_plan(plan,self.output)
        self.assertEqual(self.ws.conversation.read_message(self.thread,'ui-0')['content'],'原始问题\n  完整保留')

    def test_reference_can_be_relocated_only_after_full_scope_and_hash_check(self):
        api=self.api();api.apply_plan(self.plan(),self.output)
        with self.ws.conversation._connection() as db:
            rows=db.execute('SELECT seq,source_json FROM lab_conversation_messages').fetchall()
            for row in rows:
                source=json.loads(row['source_json']);source['database']=str(self.root/'missing-old-location.sqlite')
                db.execute('UPDATE lab_conversation_messages SET source_json=? WHERE seq=?',(json.dumps(source),row['seq']))
        plan=self.plan()
        self.assertEqual(plan['summary']['references_to_relocate'],2)
        api.apply_plan(plan,self.root/'relocation-backup')
        self.assertEqual(self.ws.conversation.read_message(self.thread,'ui-0')['content'],'原始问题\n  完整保留')

    def test_existing_separate_object_is_counted_in_physical_savings(self):
        sha=hashlib.sha256(self.raw).hexdigest()
        (self.ws.assets/'.objects'/sha).write_bytes(self.raw)
        result=self.api().apply_plan(self.plan(),self.output)
        self.assertEqual(result['summary']['active_original_bytes_before'],4*len(self.raw))
        self.assertEqual(result['summary']['active_original_bytes_saved'],3*len(self.raw))

    def test_restore_refuses_changed_message_identity_and_edited_backup_row(self):
        api=self.api();api.apply_plan(self.plan(),self.output)
        manifest=self.output/'manifest.json'
        with self.ws.conversation._connection() as db:
            db.execute("UPDATE lab_conversation_messages SET speaker_id='new-owner' WHERE role='assistant'")
        with self.assertRaisesRegex(ValueError,'变化|冲突|指纹'):api.restore(manifest)
        with self.ws.conversation._connection() as db:
            db.execute("UPDATE lab_conversation_messages SET speaker_id='old-role' WHERE role='assistant'")
        saved=json.loads(manifest.read_text(encoding='utf-8'))
        saved['messages_before'][0]['row']['content']='edited backup body'
        manifest.write_text(json.dumps(saved,ensure_ascii=False),encoding='utf-8')
        with self.assertRaisesRegex(ValueError,'指纹|备份'):api.restore(manifest)

    def test_edited_plan_cannot_include_unregistered_project_file(self):
        from companion_harness.storage_inventory import fingerprint
        path=self.ws.storage_root/'private.txt';path.write_bytes(b'not an original')
        info=path.stat();plan=self.plan()
        scope=next(s for s in plan['scopes'] if s.get('project_id')==self.project['project_id'])
        scope['files'].append({'path':str(path),'sha256':hashlib.sha256(path.read_bytes()).hexdigest(),
                               'size':info.st_size,'physical_id':[info.st_dev,info.st_ino]})
        plan['plan_sha256']=fingerprint({k:v for k,v in plan.items() if k!='plan_sha256'})
        with self.assertRaisesRegex(ValueError,'原件|登记|计划'):self.api().apply_plan(plan,self.output)
        self.assertFalse(self.output.exists())

    def test_restore_does_not_shadow_new_public_delivery_result(self):
        from conversation_transcript import PublicTranscript
        api=self.api();api.apply_plan(self.plan(),self.output)
        PublicTranscript(self.repo,self.sid).delivery(self.thread,'ui-0',{'total_tokens':999},[],None)
        with self.assertRaisesRegex(ValueError,'结果|变化|覆盖'):api.restore(self.output/'manifest.json')
        self.assertEqual(self.ws.conversation.result_for(self.thread,'ui-0')['usage']['total_tokens'],999)

    def test_cli_inspect_migrate_restore_and_no_plan_overwrite(self):
        from companion_harness.storage_admin import main
        plan=self.root/'plan.json'
        command=['inspect','--sessions-db',str(self.repo.path),'--harness-root',str(self.base),
                 '--user-id','u','--output',str(plan)]
        with redirect_stdout(io.StringIO()) as output:
            self.assertEqual(main(command),0)
        self.assertNotIn('原始问题',output.getvalue())
        with redirect_stdout(io.StringIO()):
            self.assertEqual(main(command),2)
            self.assertEqual(main(['migrate','--plan',str(plan),'--output',str(self.output)]),0)
            self.assertEqual(main(['restore','--manifest',str(self.output/'manifest.json')]),0)

    def test_edited_message_action_cannot_redirect_existing_body(self):
        from companion_harness.storage_inventory import fingerprint
        self.repo.append(self.sid,'你','another question')
        plan=self.plan();scope=next(s for s in plan['scopes'] if s.get('project_id')==self.project['project_id'])
        action=next(a for a in scope['messages'] if a['role']=='user')
        action['message_id']='ui-2';action['source']['position']=2
        action['source']['sha256']=hashlib.sha256(b'another question').hexdigest()
        plan['plan_sha256']=fingerprint({k:v for k,v in plan.items() if k!='plan_sha256'})
        with self.assertRaisesRegex(ValueError,'消息|计划'):self.api().apply_plan(plan,self.output)
        self.assertFalse(self.output.exists())
        self.assertEqual(self.ws.conversation.read_message(self.thread,'ui-0')['content'],'原始问题\n  完整保留')

    def test_database_reparse_point_is_rejected_before_migration(self):
        from types import SimpleNamespace
        plan=self.plan();database=self.ws.conversation.path;original=Path.lstat
        def redirected(path,*args,**kwargs):
            value=original(path,*args,**kwargs)
            if path==database:return SimpleNamespace(st_mode=value.st_mode,st_file_attributes=1024)
            return value
        with patch.object(Path,'lstat',redirected):
            with self.assertRaisesRegex(ValueError,'范围|变化'):self.api().apply_plan(plan,self.output)
        self.assertFalse(self.output.exists())

    def test_resume_after_project_commit_before_progress_journal(self):
        from agent_core.conversation_store import ConversationStore
        api=self.api();plan=self.plan();original=ConversationStore.read_message
        def failed_read(store,*args,**kwargs):
            if store.path==self.ws.conversation.path:raise RuntimeError('crash after project commit')
            return original(store,*args,**kwargs)
        with patch.object(ConversationStore,'read_message',failed_read):
            with self.assertRaisesRegex(RuntimeError,'crash'):api.apply_plan(plan,self.output)
        api.apply_plan(plan,self.output)
        self.assertEqual(self.ws.conversation.result_for(self.thread,'ui-0'),self.result)
        self.assertEqual(len(self.repo.messages(self.sid)),2)

    def test_interrupted_restore_cannot_be_reported_as_completed_migration(self):
        api=self.api();plan=self.plan();api.apply_plan(plan,self.output)
        with patch('companion_harness.storage_migration.shutil.copyfile',side_effect=OSError(errno.EIO,'restore failure')):
            with self.assertRaises(OSError):api.restore(self.output/'manifest.json')
        with self.assertRaisesRegex(ValueError,'恢复'):api.apply_plan(plan,self.output)
        self.assertEqual(json.loads((self.output/'manifest.json').read_text(encoding='utf-8'))['status'],'restoring')
        self.assertEqual(api.restore(self.output/'manifest.json')['status'],'restored')

    def test_side_conversation_migrates_to_side_source_with_main_unchanged(self):
        from side_conversation import SideStore
        sides=SideStore(self.repo);side=sides.ensure(self.sid);thread=side['thread_id']
        sides.append(side['side_id'],'你','side question');sides.append(side['side_id'],'缪尔赛思','side answer')
        self.ws.conversation.add_user(thread,'side question','ui-0')
        result={'answer':'side answer','status':'completed'}
        reply=self.ws.conversation.add_assistant(thread,'ui-0','side answer',execution_result=result)
        self.api().apply_plan(self.plan(),self.output)
        self.assertEqual(self.ws.conversation.read_message(thread,reply['message_id'])['content'],'side answer')
        self.assertEqual(self.ws.conversation.result_for(thread,'ui-0'),result)
        self.assertEqual(len(self.repo.messages(self.sid)),2)
        with self.ws.conversation._connection() as db:
            source=json.loads(db.execute('SELECT source_json FROM lab_conversation_messages WHERE thread_id=? LIMIT 1',(thread,)).fetchone()[0])
        self.assertEqual(source['kind'],'side')

    def test_registered_custom_project_migrates_with_marker_and_result_preserved(self):
        from companion_harness.request_pipeline import workspace_for
        parent=self.root/'chosen';parent.mkdir()
        project=self.repo.create_project('自选项目',parent_dir=str(parent))
        session=self.repo.create(project_id=project['project_id'])
        ws=workspace_for(self.repo,session['session_id'],base=self.base)
        self.repo.append(session['session_id'],'你','custom question')
        self.repo.append(session['session_id'],'缪尔赛思','custom answer')
        # 模拟第一批之前留下的完整旧行；没有绑定公共正文的独立保存模式。
        from agent_core.conversation_store import ConversationStore
        old=ConversationStore(ws.paths.learning,'u')
        old.add_user(session['thread_id'],'custom question','ui-0')
        old.add_assistant(session['thread_id'],'ui-0','custom answer',execution_result={'answer':'custom answer','status':'completed'})
        self.api().apply_plan(self.plan(),self.output)
        self.assertEqual(old.result_for(session['thread_id'],'ui-0')['answer'],'custom answer')
        self.assertTrue((Path(project['storage_path'])/'.companion'/'project.json').exists())


if __name__=='__main__':unittest.main()
