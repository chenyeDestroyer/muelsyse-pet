import asyncio
import json
from contextlib import closing
from pathlib import Path
import socket
import sqlite3
from tempfile import TemporaryDirectory
from threading import Thread
from time import monotonic
from types import SimpleNamespace
import unittest

from agent_core.context_compaction import ContextCompactor, history_reader
from agent_core.mcp_client import Endpoint, discover
from agent_core.mcp_store import McpStore
from agent_core.mcp_tools import adapt, executing, role_tools, supervisor_call
from web_api.mcp import Grant, Probe, Save, mcp_save, mcp_settings, mcp_test


class McpTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.workspace = SimpleNamespace(user_root=self.root,project_id='p')
        self.service = SimpleNamespace(runtime=SimpleNamespace(
            repository={'sid':True},harness=SimpleNamespace(workspace=lambda sid:self.workspace)))
        self.manager = SimpleNamespace(request_id='req',turn=None,log=lambda *a,**kw:None,
            context=SimpleNamespace(compactor=ContextCompactor(scope={'thread_id':'t'},archive_root=self.root)))

    async def test_stdio_grants_call_reopen_handoff_and_revoke(self):
        from agent_core.task_gaps import remember_attempt
        from agent_core.tool_catalog import task_tools
        from langchain_core.utils.function_calling import convert_to_openai_tool
        config = mcp_settings('sid',self.service)['templates']['stdio']
        probe = await mcp_test(Probe(session_id='sid',config=config),self.service)
        self.assertEqual(McpStore(self.workspace).all(),{})
        grants = {'text':{'inspect_text':Grant(roles=['research','supervisor'],readonly=True)}}
        saved = await mcp_save(Save(session_id='sid',ticket=probe['ticket'],grants=grants),self.service)
        groups = role_tools(self.workspace)
        item, = groups['research']
        args = {'arguments':{'text':'第二条的原话'}}
        self.assertFalse(groups['practice'] or groups['single'])
        self.assertEqual(task_tools([item],'research',[]),[])
        self.assertEqual(task_tools([item],'research',[{'name':item.name}]),[item])
        schema = convert_to_openai_tool(item)['function']['parameters']
        self.assertIn('text',schema['properties']['arguments']['properties'])
        call = {'id':'call-9','name':item.name,'args':args,'type':'tool_call'}
        with executing(self.manager,'research','B','call-9'):
            invalid = await item.ainvoke({'arguments':{'text':123}})
            self.assertIn('text',invalid['error']['field'])
            wire = await item.ainvoke(args)
        self.assertEqual(wire['status'],'success')
        ref=wire['facts']['receipt_ref']
        proof = SimpleNamespace(successful_operations={},gap_attempts={},task_id='B')
        remember_attempt(proof,call,False,wire)
        self.assertEqual(next(iter(proof.successful_operations.values()))['owner_task_id'],'B')
        ctx = SimpleNamespace(compactor=ContextCompactor(scope={'thread_id':'t'},archive_root=self.root))
        read = {**ref,'pointer':'/result/structuredContent/text'}
        self.assertEqual(history_reader(ctx,'research','B').invoke(read)['receipt'],args['arguments']['text'])
        self.assertIn('error',history_reader(ctx,'supervisor').invoke(read))
        self.assertEqual((await supervisor_call(self.manager,None,item,call))['status'],'success')
        self.assertFalse(McpStore(SimpleNamespace(user_root=self.root,project_id='other')).all())
        with self.assertRaises(ValueError):
            McpStore(self.workspace).change({'text':None},{})
        McpStore(self.workspace).change({'text':None},{'text':saved['servers']['text']['version']})
        with executing(self.manager,'research','B','next'):
            self.assertEqual((await item.ainvoke(args))['error']['code'],'mcp_grant_changed')
        with closing(sqlite3.connect(self.root/'context-receipts.sqlite3')) as db:
            self.assertEqual(db.execute('SELECT COUNT(*) FROM receipts').fetchone()[0],2)

    async def test_http_session_and_real_result(self):
        import uvicorn
        from mcp.server.fastmcp import FastMCP
        from agent_core.mcp_client import tool_session, turn_sessions
        server = FastMCP('http-test',json_response=True)
        @server.tool()
        def length(text:str)->int:
            return len(text)
        with socket.socket() as listener:
            listener.bind(('127.0.0.1',0))
            port = listener.getsockname()[1]
            app = uvicorn.Server(uvicorn.Config(server.streamable_http_app(),log_level='critical'))
            thread = Thread(target=app.run,kwargs={'sockets':[listener]},daemon=True)
            thread.start()
            try:
                deadline = monotonic()+10
                while not app.started and monotonic()<deadline:
                    await asyncio.sleep(.02)
                self.assertTrue(app.started)
                endpoint = Endpoint(url=f'http://127.0.0.1:{port}/mcp')
                self.assertEqual([t['name'] for t in await discover(endpoint)],['length'])
                async with turn_sessions():
                    async with tool_session(endpoint,('B',)) as client:
                        result=await client.call_tool('length',{'text':'猫猫'})
                    async with tool_session(endpoint,('B',)) as same:
                        self.assertIs(same,client)
                self.assertEqual(result.structuredContent,{'result':2})
            finally:
                app.should_exit=True
                await asyncio.to_thread(thread.join,8)

    async def test_delegated_stdio_at_child_model_boundary(self):
        from companion_harness.workspace import ProjectWorkspace
        from companion_harness.request_pipeline import run_turn
        from learning_eval.tests.test_light_continuation import FollowupModel
        from langchain_core.outputs import ChatResult, ChatGeneration
        from langchain_core.messages import AIMessage, ToolMessage
        ws=ProjectWorkspace(self.root/'app','u','p','thread')
        self.workspace=ws
        template=mcp_settings('sid',self.service)['templates']['stdio']
        probe=await mcp_test(Probe(session_id='sid',config=template),self.service)
        await mcp_save(Save(session_id='sid',ticket=probe['ticket'],grants={
            'text':{'inspect_text':Grant(roles=['research'],readonly=True)}}),self.service)
        name=role_tools(ws)['research'][0].name
        received=[]
        class Script(FollowupModel):
            dispatched:bool=False
            async def _agenerate(model,messages,**kwargs):
                names={t['function']['name'] for t in kwargs.get('tools',[])}
                calls=[]
                if 'start_task' in names and not model.dispatched:
                    self.assertNotIn(name,names)
                    model.dispatched=True
                    calls=[('start_task',{'agent':'research','task':'用文本统计工具计算猫猫的字符数',
                           'key':'inspect','expected_output':'返回字符数','tool_scope':[{'name':name}]})]
                elif name in names:
                    receipts=[m for m in messages if isinstance(m,ToolMessage) and m.tool_call_id=='mcp-call']
                    if receipts:
                        data=json.loads(receipts[-1].content)
                        received.append(json.loads(data['content_blocks'][0]['text']))
                        calls=[('submit_task_result',{'summary':'共有两个字符','completion':'completed','gaps':[]})]
                    else:
                        calls=[(name,{'arguments':{'text':'猫猫'}})]
                reply=AIMessage(content='' if calls else '共有两个字符。',tool_calls=[
                    {'name':n,'args':a,'id':'mcp-call' if n==name else n,'type':'tool_call'} for n,a in calls],
                    usage_metadata={'input_tokens':5,'output_tokens':2,'total_tokens':7})
                return ChatResult(generations=[ChatGeneration(message=reply)])
        model=Script()
        result=await run_turn(ws,'请让检索角色统计“猫猫”的字符数',model,{'name':'测试'},{'id':'fixture'},
                              message_id='mcp-turn',learn_memory=False,web=False,vision=False)
        self.assertEqual(received,[{'characters':2,'lines':1,'text':'猫猫'}])
        self.assertEqual(result['status'],'completed',result['answer'])
        completed=next(e['result'] for e in result['events'] if e['event']=='task_completed')
        proofs=[p for p in completed['successful_operations'] if p.get('remote_tool')=='inspect_text']
        self.assertEqual(proofs[0]['receipt_ref']['call_id'],'mcp-call')

    def test_typed_receipt_and_deduplication(self):
        from agent_core.content_blocks import declared_fields
        doc={'items':[1,2]}
        packet={'structuredContent':doc,'content':[{'type':'text','text':'{"items":[1,2]}'},
            {'type':'resource','resource':{'uri':'test://a','text':'正文'}},
            {'type':'image','mimeType':'image/png','data':'YWJj'}]}
        wire=adapt(packet,'server','tool',{'history_ref':'h','call_id':'c'})
        order=wire['facts']['content_order']
        self.assertEqual(order[0]['same_as'],'structuredContent')
        self.assertEqual(order[2]['data_ref']['pointer'],'/result/content/2/data')
        self.assertEqual(len(list(declared_fields({'name':'mcp_r_t','args':{}},wire))),2)
        self.assertNotIn('YWJj',str(wire))
        self.assertEqual(adapt({**packet,'isError':True},'s','t',{})['status'],'error')

    async def test_compaction_preserves_mcp_ref_and_original_for_both_roles(self):
        from agent_core.context_compaction import CompactionPolicy
        from langchain_core.messages import AIMessage, ToolMessage
        policy=CompactionPolicy(keep_recent_groups=0,min_body_tokens=4)
        compactor=ContextCompactor(policy,scope={'thread_id':'t'},archive_root=self.root)
        async def summarize(*args,**kwargs):
            return '源文本列出了复习资料。'
        for role, task_id in [('supervisor',None),('research','B')]:
            raw={'result':{'content':[{'type':'text','text':'复习资料 '*1000}]}}
            ref={'history_ref':'mcp-sample','call_id':'c'}
            compactor.archive_receipt((role,task_id),'mcp-sample','c',json.dumps(raw))
            wire=adapt(raw['result'],'s','lookup',ref)
            messages=[AIMessage(content='',tool_calls=[{'name':'mcp_r_lookup','args':{},'id':'c'}]),
                      ToolMessage(content=json.dumps(wire,ensure_ascii=False),tool_call_id='c')]
            opts=dict(actor=role,task_id=task_id,query='继续',input_budget=1000,
                      cost=lambda seq:sum(len(m.content) for m in seq),summarize=summarize)
            first=await compactor.project(messages,**opts)
            second=await compactor.project(messages,**opts)
            self.assertTrue(first.changed)
            self.assertEqual(second.cache_hits,1)
            compact=json.loads(first.messages[1].content)
            self.assertEqual(compact['facts'],wire['facts'])
            block=compact['content_blocks'][0]
            self.assertIn('源文本',block['text'])
            reader=history_reader(SimpleNamespace(compactor=compactor),role,task_id)
            self.assertEqual(reader.invoke(block['ref'])['receipt'],raw['result']['content'][0]['text'])


class McpBrowserTests(unittest.TestCase):
    def test_template_connect_save_reopen_remove(self):
        from playwright.sync_api import sync_playwright, expect
        from learning_eval.tests.test_fastapi_web import FastAPIWebTests
        fixture=FastAPIWebTests();fixture.setUp()
        self.addCleanup(fixture.doCleanups)
        fixture.service.assets_dir=Path(__file__).resolve().parents[2]/'web'
        fixture.service.desktop_mode=True
        fixture.service.start();fixture.started=True
        with sync_playwright() as pw:
            browser=pw.chromium.launch(headless=True)
            page=browser.new_page(extra_http_headers={'X-Pet-Desktop':fixture.service._cookie})
            page.goto(fixture.service.url)
            expect(page.locator('.session-row.active').first).to_be_visible(timeout=15000)
            page.locator('#manage-mcp').click()
            field=page.locator('#mcp-source')
            expect(field).to_be_visible()
            expect(page.locator('#mcp-test')).to_be_enabled()
            self.assertEqual(field.input_value(),'')
            field.press('Enter')
            self.assertIn('mcpServers',field.input_value())
            page.locator('#mcp-test').click()
            expect(page.locator('#mcp-notice')).to_contain_text('连接成功',timeout=45000)
            page.locator('#mcp-tools input[value=research]').check()
            page.locator('#mcp-tools input[value=readonly]').check()
            page.locator('#mcp-save').click()
            expect(page.locator('#mcp-notice')).to_contain_text('已保存')
            page.locator('#mcp-close').click()
            page.locator('#manage-mcp').click()
            page.locator('#mcp-saved').get_by_text('text',exact=True).click()
            expect(page.locator('#mcp-tools input[value=research]')).to_be_checked()
            page.locator('#mcp-remove').click()
            expect(page.locator('#mcp-notice')).to_contain_text('已移除')
            browser.close()
