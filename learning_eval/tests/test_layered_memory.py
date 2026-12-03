"""L2/L3 use real SQLite and scripted models; no provider or user-data transmission."""
from contextlib import closing
import json
import sqlite3
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from companion_harness.memory import MemoryStore
from learning_eval.tests.test_memory_reconciliation import ScriptedModel


class LayeredMemoryTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.tmp=TemporaryDirectory();self.addCleanup(self.tmp.cleanup)
        self.store=MemoryStore(Path(self.tmp.name)/'memory.sqlite')

    async def test_l3_cross_topic_exact_sources_and_role_task_isolation(self):
        self.assertTrue(hasattr(self.store,'layers'),'派生L2/L3接口尚未实现')
        row=self.store.save('preferences','讲解','先举生活例子',projection='explanation')['memory']
        self.store.save('relationship:p:c','称呼','只给主角色的称呼',projection='all')
        self.store.layers.refresh_profiles('p','c')
        items,_=self.store.layers.select('p','c','什么是条件概率',actor='supervisor')
        self.assertIn(row['content'],str(items));self.assertIn('只给主角色',str(items))
        items,_=self.store.layers.select('p','c','读取教材第3页',actor='research')
        self.assertNotIn(row['content'],str(items));self.assertNotIn('只给主角色',str(items))
        items,_=self.store.layers.select('other','other','解释矩阵',actor='research')
        self.assertIn(row['content'],str(items));self.assertNotIn('只给主角色',str(items))

    async def test_update_invalidates_immediately_even_through_direct_sql_then_rebuilds(self):
        self.assertTrue(hasattr(self.store,'layers'),'缺少来源失效机制')
        row=self.store.save('preferences','说明','简洁解释',projection='all')['memory']
        self.store.layers.refresh_profiles('p','c')
        with closing(self.store.connect()) as db,db:
            db.execute("UPDATE memories SET content='新要求',version=version+1 WHERE id=?",(row['id'],))
            self.assertEqual(db.execute("SELECT COUNT(*) FROM memory_layers WHERE status='valid'").fetchone()[0],0)
        self.assertEqual(self.store.layers.select('p','c','你好',actor='supervisor')[0],[])
        self.store.layers.refresh_profiles('p','c')
        self.assertIn('新要求',str(self.store.layers.select('p','c','你好',actor='supervisor')[0]))
        with closing(self.store.connect()) as db,db:
            db.execute("UPDATE memories SET quote='改动依据' WHERE id=?",(row['id'],))
            self.assertEqual(db.execute("SELECT COUNT(*) FROM memory_layers WHERE status='valid'").fetchone()[0],0)
        self.store.layers.refresh_profiles('p','c')
        self.store.revoke('preferences',row['id'])
        reopened=MemoryStore(self.store.path)
        self.assertEqual(reopened.layers.select('p','c','你好',actor='supervisor')[0],[])

    async def test_l2_threshold_grouping_receipts_and_no_repeated_call(self):
        self.assertTrue(hasattr(self.store,'layers'),'缺少L2场景整理')
        rows=[self.store.save('project:p',f'电路约定{i}',f'电路学习约定第{i}条')['memory'] for i in range(5)]
        def build(messages):
            data=json.loads(messages[-1].content)
            return {'title':'电路学习背景','groups':[{'label':'项目约定','memory_ids':[r['id'] for r in data['facts']]}]}
        model=ScriptedModel(build)
        result=await self.store.layers.consolidate(model,'p','c','电路学习')
        self.assertTrue(result['saved'],result)
        again=await self.store.layers.consolidate(model,'p','c','电路学习')
        self.assertFalse(again['saved']);self.assertEqual(len(model.calls),1)
        items,_=self.store.layers.select('p','c','电路学习',actor='learning')
        self.assertTrue(any(i['kind']=='memory_scene' for i in items))
        for r in rows:self.assertIn(r['content'],str(items))
        self.assertEqual(self.store.layers.select('foreign','c','电路学习',actor='supervisor')[0],[])
        self.store.revoke('project:p',rows[0]['id'])
        self.assertFalse(any(i['kind']=='memory_scene' for i in self.store.layers.select('p','c','电路学习',actor='learning')[0]))

    async def test_l2_fabricated_sources_fail_and_fallback_keeps_l1(self):
        self.assertTrue(hasattr(self.store,'layers'),'缺少L2边界校验')
        for i in range(5):self.store.save('project:p',str(i),f'概率学习条件{i}')
        model=ScriptedModel(lambda _:{'title':'错误','groups':[{'label':'伪造','memory_ids':['invented']} ]})
        result=await self.store.layers.consolidate(model,'p','c','概率学习')
        self.assertFalse(result['saved']);self.assertIn('error_type',result)
        await self.store.layers.consolidate(model,'p','c','概率学习')
        self.assertEqual(len(model.calls),1)
        self.assertEqual(len(self.store.list('project:p')),5)

    async def test_known_failure_has_bounded_delayed_retry_but_unknown_running_is_not_replayed(self):
        for i in range(5):self.store.save('project:p',str(i),f'电路条件{i}')
        model=ScriptedModel(lambda _:{'title':'错误','groups':[]})
        await self.store.layers.consolidate(model,'p','c','电路条件')
        for _ in range(4):
            with closing(self.store.connect()) as db,db:
                db.execute('UPDATE memory_layer_runs SET updated_at=updated_at-61')
            await self.store.layers.consolidate(model,'p','c','电路条件')
        self.assertEqual(len(model.calls),3)
        with closing(self.store.connect()) as db,db:
            db.execute("UPDATE memory_layer_runs SET status='running',attempts=1,updated_at=0")
        await self.store.layers.consolidate(model,'p','c','电路条件')
        self.assertEqual(len(model.calls),3)

    async def test_projection_only_update_preserves_revision_and_reopens(self):
        row=self.store.save('project:p','形式','先举例')['memory']
        self.assertIn('projection',row,'旧库需要增加用途字段')
        model=ScriptedModel(lambda _:[{'op':'update','scope':'project','memory_id':row['id'],
            'expected_version':1,'content':'先举例','quote':'以后都先举例','projection':'explanation'}])
        result=await self.store.learn(model,'p','c','m1','以后都先举例')
        self.assertTrue(result['saved']);self.assertEqual(self.store.list('project:p')[0]['version'],2)
        with closing(self.store.connect()) as db:
            r=db.execute('SELECT after_projection FROM memory_revisions WHERE memory_id=? ORDER BY version DESC',(row['id'],)).fetchone()
            self.assertEqual(r[0],'explanation')

    async def test_profile_generation_accounts_for_source_metadata_before_choosing_cards(self):
        from companion_harness.memory_selection import packet_tokens
        for i in range(6):self.store.save('preferences',str(i),'每次讲解先给一个生活例子再解释抽象定义。'*8,projection='all')
        self.store.layers.refresh_profiles('p','c')
        items,_=self.store.layers.select('p','c','你好',actor='supervisor')
        self.assertTrue(items)
        self.assertLessEqual(packet_tokens(items),self.store.layers.policy.profile_tokens)

    async def test_oversized_scene_inputs_do_not_spend_a_model_call(self):
        for i in range(5):self.store.save('project:p',str(i),'电路条件及其说明。'*60)
        model=ScriptedModel(lambda _:{'title':'不应该调用','groups':[]})
        result=await self.store.layers.consolidate(model,'p','c','电路条件')
        self.assertFalse(result['saved']);self.assertEqual(model.calls,[])

    async def test_old_schema_upgrade_reopen_and_repeated_profile_build_keep_old_rows(self):
        path=Path(self.tmp.name)/'old.sqlite'
        with closing(sqlite3.connect(path)) as db,db:
            db.execute('CREATE TABLE memories(id TEXT PRIMARY KEY,scope,key,content,kind,quote,source_id,updated_at,revoked,version)')
            db.execute("INSERT INTO memories VALUES('old','preferences','格式','旧偏好','user','旧原话','source','2026',0,1)")
        store=MemoryStore(path)
        self.assertEqual(store.list('preferences')[0]['projection'],'relevant')
        self.assertEqual(store.list('preferences')[0]['content'],'旧偏好')
        store.save('preferences','格式','旧偏好',projection='all')
        store.layers.refresh_profiles('p','c');first=store.layers.catalog('p','c')
        reopened=MemoryStore(path);reopened.layers.refresh_profiles('p','c')
        self.assertEqual(first,reopened.layers.catalog('p','c'))

    async def test_actual_assembly_deduplicates_and_revalidates_in_same_request(self):
        from companion_harness.workspace import ProjectWorkspace
        from agent_core.context_assembly import RequestContext
        from langchain_core.messages import HumanMessage
        from types import SimpleNamespace
        ws=ProjectWorkspace(Path(self.tmp.name)/'ws','u','p','t','c')
        row=ws.memory.save('preferences','回答形式','请一直简洁一点',projection='all')['memory']
        ctx=RequestContext(ws,'你好',{},SimpleNamespace(log=lambda *a,**k:None))
        ctx.load_history(exclude_message_id='current');await ctx.prepare_memory(None)
        result=ctx.assemble([HumanMessage('你好')],actor='supervisor',step=1)
        self.assertEqual(str(result).count('请一直简洁一点'),1)
        self.assertEqual(ctx.manifests[-1]['layered_memory']['delivered_profiles'],1)
        self.assertLessEqual(ctx.manifests[-1]['layered_memory']['estimated_tokens'],3000)
        ws.memory.revoke('preferences',row['id'])
        result=ctx.assemble([HumanMessage('你好')],actor='supervisor',step=2)
        self.assertNotIn('请一直简洁一点',str(result))

    async def test_derived_source_view_links_actual_l1_and_rejects_foreign_scope(self):
        from types import SimpleNamespace
        from agent_core.context_sources import resolve_material
        row=self.store.save('preferences','形式','长期简洁',projection='all')['memory']
        self.store.layers.refresh_profiles('p','c')
        packet=self.store.layers.select('p','c','你好',actor='supervisor')[0][0]
        ws=SimpleNamespace(memory=self.store,user_id='u',project_id='p',character_id='c',thread_id='t')
        targets=resolve_material(ws,packet)
        self.assertEqual(targets[0]['table'],'memory_layers')
        self.assertTrue(any(t['table']=='memories' and t['where']['id']==row['id'] for t in targets))
        forged={**packet,'origin':{**packet['origin'],'memory_scope':'project:foreign'}}
        self.assertEqual(resolve_material(ws,forged),[])

    async def test_scene_rebuild_waits_for_three_new_sources_and_keeps_scene_identity(self):
        for i in range(5):self.store.save('project:p',str(i),f'电路约定{i}')
        model=ScriptedModel(lambda messages:{'title':'电路场景','groups':[{'label':'条件',
            'memory_ids':[r['id'] for r in json.loads(messages[-1].content)['facts']]}]})
        first=await self.store.layers.consolidate(model,'p','c','电路约定')
        self.store.save('project:p','5','电路约定5')
        self.assertFalse((await self.store.layers.consolidate(model,'p','c','电路约定'))['saved'])
        for i in range(6,8):self.store.save('project:p',str(i),f'电路约定{i}')
        rebuilt=await self.store.layers.consolidate(model,'p','c','电路约定')
        self.assertTrue(rebuilt['saved']);self.assertEqual(rebuilt['id'],first['id'])
        self.assertEqual(len(model.calls),2)


class LayerBrowserTests(unittest.TestCase):
    def test_workbench_projection_and_derived_profiles_are_visible_and_editable_at_source(self):
        from contextlib import ExitStack
        from playwright.sync_api import sync_playwright,expect
        from learning_eval.tests.test_fastapi_web import FastAPIWebTests
        fixture=FastAPIWebTests();fixture.setUp();self.addCleanup(fixture.doCleanups)
        fixture.service.assets_dir=Path(__file__).resolve().parents[2]/'web'
        fixture.service.desktop_mode=True;fixture.service.start();fixture.started=True
        ws=fixture.runtime.harness.workspace(fixture.session)
        ws.memory.save('preferences','说明形式','先举生活例子',projection='explanation')
        with sync_playwright() as p,ExitStack() as stack:
            browser=p.chromium.launch();stack.callback(browser.close)
            page=browser.new_page(extra_http_headers={'X-Pet-Desktop':fixture.service._cookie})
            errors=[];page.on('pageerror',lambda e:errors.append(str(e)))
            page.goto(fixture.service.url.rstrip('/')+'/harness.html?tab=memory&session='+fixture.session)
            expect(page.locator('#memory-derived')).to_contain_text('L3')
            expect(page.locator('#memory-derived')).to_contain_text('先举生活例子')
            page.locator('#memories').get_by_role('button',name='纠正',exact=True).click()
            expect(page.locator('#memory-projection')).to_have_value('explanation')
            page.locator('#memory-content').fill('解释时逐步展开')
            page.locator('#memory-form button').click()
            expect(page.locator('#memory-derived')).to_contain_text('解释时逐步展开')
            self.assertFalse(errors)


if __name__=='__main__':unittest.main()
