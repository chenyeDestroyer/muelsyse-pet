"""Reader stability in Chromium and the production Qt shell; no model calls."""
import json
import os
from pathlib import Path
from types import SimpleNamespace
from uuid import uuid4
import time
import unittest
from contextlib import ExitStack

from langchain_core.messages import SystemMessage,HumanMessage,AIMessage,ToolMessage
from agent_core.context_inspector import ContextInputCapture
from agent_core.context_assembly import ContextAssembler,ContextSource
from learning_eval.tests import test_fastapi_web as fixtures

REPORTS=Path(__file__).resolve().parents[1]/'reports'


def setup(test):
    fixture=fixtures.FastAPIWebTests();fixture.setUp();test.addCleanup(fixture.doCleanups)
    fixture.service.assets_dir=Path(__file__).resolve().parents[2]/'web'
    fixture.service.desktop_mode=True
    ws=fixture.runtime.harness.workspace(fixture.session)
    manager=SimpleNamespace(root=ws.root/'requests'/'reader-fixture',request_id='reader-fixture',
        context=SimpleNamespace(manifests=[]),log=lambda *a,**kw:None)
    capture=ContextInputCapture(manager,ws)
    for step in range(1,17):
        manager.context.manifests.append({'actor':'supervisor','task_id':'','step':step})
        original=[SystemMessage('规则'),
            HumanMessage('本轮问题'),AIMessage('',tool_calls=[{'id':'read','name':'read_note','args':{}}]),
            ToolMessage(('长资料正文，逐项核验。\n'*1800) if step==16 else '原始资料',tool_call_id='read')]
        capture.before_assembly(original,[],actor='supervisor',step=step)
        assembler=ContextAssembler({'user_id':ws.user_id,'project_id':ws.project_id,'thread_id':ws.thread_id},'本轮问题',window_tokens=100000)
        assembler.sources=[ContextSource('memory','preference-1','本轮问题：希望先给例子',assembler.scope,representation='summary',version='v2')]
        assembler.add(ContextSource('history_pair','old-pair',[{'role':'human','source_id':'old-user','text':'旧问题原文'},{'role':'ai','source_id':'old-answer','text':'旧回答原文'}],assembler.scope,priority=401))
        final,manifest=assembler.assemble(
            [*original[:-1],ToolMessage('压缩后的结果。\n'*500,tool_call_id='read')],actor='supervisor',step=step)
        manager.context.manifests[-1]=manifest
        identifier=uuid4()
        capture.on_chat_model_start({},[final],run_id=identifier,metadata={'phase':'supervisor'})
        if step<16:capture.finish(identifier,'completed',{'input_tokens':1,'output_tokens':1})
    fixture.capture,fixture.last_call=capture,identifier
    fixture.service.start();fixture.started=True
    return fixture


OPEN_SYNC="""(() => {
 const row=document.querySelector('.ci-block-tool_result');row.querySelector('summary').click();
 return row.open && row.querySelectorAll('pre').length===1;
})()"""
SAVE_STATE="""(() => {
 window.readerRow=document.querySelector('.ci-block-tool_result');
 window.readerCall=document.querySelector('.ci-call');
 document.querySelector('.ci-timeline').scrollLeft=850;
 document.querySelector('.ci-detail').scrollTop=300;
 window.readerScroll=document.querySelector('.ci-detail').scrollTop;
 const pre=readerRow.querySelector('pre');pre.scrollTop=100;
 return true;
})()"""
STATE="""(() => ({rowAlive:readerRow.isConnected,expanded:readerRow.open,
 callAlive:readerCall.isConnected,timeline:document.querySelector('.ci-timeline').scrollLeft,
 scroll:document.querySelector('.ci-detail').scrollTop,expectedScroll:readerScroll,
 innerScroll:readerRow.querySelector('pre')?.scrollTop,
 emptyOpen:[...document.querySelectorAll('.ci-block-tool_result[open]')].some(d=>!d.querySelector('pre'))}))()"""


class ReaderBrowserTests(unittest.TestCase):
    def test_topics_dialog_uses_raw_questions_without_summary_fields(self):
        from playwright.sync_api import sync_playwright, expect
        fixture = setup(self)
        sid = fixture.session
        fixture.runtime.repository.append(sid, '你', '原话话题一')
        fixture.runtime.repository.append(sid, '缪尔赛思', '中间助手回答')
        fixture.runtime.repository.append(sid, '你', '<script>用户话题二</script>')
        with sync_playwright() as p, ExitStack() as resources:
            browser = p.chromium.launch(); resources.callback(browser.close)
            page = browser.new_page(extra_http_headers={'X-Pet-Desktop':fixture.service._cookie})
            page.goto(fixture.service.url)
            expect(page.locator('#messages')).to_contain_text('原话话题一')
            page.locator('#open-memory').click()
            expect(page.locator('#memory-dialog')).to_be_visible()
            expect(page.locator('#memory-content')).to_contain_text('原话话题一')
            expect(page.locator('#memory-content')).to_contain_text('<script>用户话题二</script>')
            self.assertEqual(page.locator('#memory-content script').count(), 0)
            expect(page.locator('#memory-meta')).to_contain_text('原话摘录')

    def test_thread_filter_and_event_history_in_actual_browser(self):
        import asyncio
        from playwright.sync_api import sync_playwright, expect
        from agent_core.content_blocks import model_receipts
        from agent_core.context_compaction import ContextCompactor, CompactionPolicy
        from learning_eval.tests.test_receipt_layers import ReceiptLayers, dispatch, delivery
        fixture = setup(self)
        ws = fixture.runtime.harness.workspace(fixture.session)
        raw = [HumanMessage('概括观测')]
        for i in range(10):
            raw.extend(dispatch(i))
            raw.append(delivery(i,'室温观测。'*80))
        view = asyncio.run(ReceiptLayers().project(ContextCompactor(
            CompactionPolicy(soft_input_tokens=2000,min_body_tokens=10000)),raw))
        ref = next(r['history_ref'] for r in view.replacements if r.get('kind')=='event_history')
        for rev in (1,2):
            req = 'request-'+str(rev)
            manager = SimpleNamespace(root=ws.root/'requests'/req, request_id=req,
                tasks={'T':{'agent':'practice'}}, opened_task_threads={'T':dict(thread_id='task:T',revision=rev,history_messages=8 if rev==2 else 0)},
                context=SimpleNamespace(manifests=[]), log=lambda *a,**kw:None)
            capture = ContextInputCapture(manager,ws)
            capture.on_chat_model_start({},[[HumanMessage('核实')]],run_id=uuid4(),metadata={'phase':'practice','task_id':'T'})
        capture = fixture.capture
        capture.manager.context.manifests.append(dict(actor='supervisor',task_id='',step=17,compaction=view.metadata()))
        capture.before_assembly(raw,[],actor='supervisor',step=17)
        capture.on_chat_model_start({},[model_receipts(view.messages)],run_id=uuid4(),
                                    metadata={'phase':'skill_routing'},tags=['usage:supervisor'])
        with sync_playwright() as p, ExitStack() as resources:
            browser=p.chromium.launch();resources.callback(browser.close)
            page=browser.new_page(extra_http_headers={'X-Pet-Desktop':fixture.service._cookie})
            errors=[];page.on('pageerror',lambda error:errors.append(str(error)))
            page.goto(fixture.service.url);page.locator('#open-context-inspector').click()
            expect(page.locator('.ci-call[aria-pressed=true]')).to_contain_text('已压缩事件')
            page.locator('.ci-compression > summary').click()
            item = page.locator('.ci-compression-change').first
            item.locator('summary').first.click()
            expect(item).to_contain_text(ref)
            expect(item).to_contain_text('ordered_deliveries')
            page.get_by_label('按子任务跨请求筛选').select_option('T')
            expect(page.locator('.ci-call')).to_have_count(2)
            expect(page.locator('.ci-detail')).to_contain_text('图线程 task:T · 第 2 版委派 · 打开检查点时已有 8 条消息')
            self.assertFalse(errors)

    def test_real_projection_and_source_code_are_visible(self):
        import asyncio
        from playwright.sync_api import sync_playwright,expect
        from learning_eval.tests.test_context_compaction_integration import make_context,FixedModel
        from learning_eval.tests.test_context_compaction import CompactionContracts
        fixture=setup(self);ws=fixture.runtime.harness.workspace(fixture.session)
        context=make_context()
        # Exercise the real preparation/capture path with a deterministic model.
        record=ws.import_attachment('source.txt',b'fixture material')
        context.add('material_index','asset',record,origin={'catalog':'attachments'})
        manager=SimpleNamespace(root=ws.root/'requests'/'compression-reader',request_id='compression-reader',context=context,log=lambda *a,**kw:None)
        context.manager=manager;capture=ContextInputCapture(manager,ws)
        async def prepare():
            model=FixedModel(callbacks=[capture])
            rows=await context.prepare_model_input(CompactionContracts().messages(),actor='research',task_id='A',step=1,model=model)
            await model.ainvoke(rows,config={'metadata':{'phase':'research','task_id':'A'}})
        asyncio.run(prepare())
        with sync_playwright() as p,ExitStack() as resources:
            browser=p.chromium.launch();resources.callback(browser.close)
            page=browser.new_page(extra_http_headers={'X-Pet-Desktop':fixture.service._cookie},viewport={'width':1440,'height':1000})
            errors=[];page.on('pageerror',lambda error:errors.append(str(error)))
            page.goto(fixture.service.url);page.locator('#open-context-inspector').click()
            expect(page.locator('.ci-compression')).to_contain_text('已生成正文摘要')
            expect(page.locator('.ci-call[aria-pressed="true"]')).to_contain_text('已压缩正文')
            self.assertFalse(page.locator('.ci-compression').evaluate('(e)=>e.open'))
            self.assertTrue(page.locator('.ci-compression').evaluate('(e)=>e.nextElementSibling?.classList.contains("ci-footnote") && !e.nextElementSibling.nextElementSibling'))
            expect(page.locator('.ci-compression-metric')).to_have_count(0)
            page.locator('.ci-compression').scroll_into_view_if_needed()
            page.screenshot(path=str(REPORTS/'context-compression-collapsed.png'))
            page.locator('.ci-compression > summary').click()
            expect(page.locator('.ci-compression-metric')).to_be_visible()
            self.assertFalse(page.locator('.ci-compression-code').evaluate('(e)=>e.open'))
            expect(page.locator('.ci-compression-code .ci-code-preview')).to_have_count(0)
            page.locator('.ci-compression-code > summary').click()
            page.locator('.ci-compression-code .ci-code-preview > summary').first.click()
            expect(page.locator('.ci-compression-code .ci-code-preview pre').first).to_be_visible()
            page.locator('.ci-compression-code > summary').click()
            page.locator('.ci-compression-change > summary').first.click()
            expect(page.locator('.ci-compression-change')).to_contain_text('ToolMessage / role=tool')
            expect(page.locator('.ci-compression-change .ci-diff-cell').last).to_contain_text('历史工具正文摘要')
            before=page.locator('.ci-compression-change .ci-diff-cell pre').first.inner_text()
            after=page.locator('.ci-compression-change .ci-diff-cell pre').last.inner_text()
            self.assertGreater(len(before),len(after))
            page.screenshot(path=str(REPORTS/'context-compression-before-after.png'))
            page.get_by_role('button',name='装配来源',exact=True).click()
            page.locator('.ci-source-card > summary').first.click()
            expect(page.locator('.ci-source-link').first).to_contain_text('source.txt.meta.json')
            expect(page.locator('.ci-source-locations')).to_contain_text('读取来源')
            page.locator('[data-symbol="ProjectWorkspace.asset_catalog"] > summary').click()
            expect(page.locator('[data-symbol="ProjectWorkspace.asset_catalog"] pre')).to_contain_text('read_text')
            page.screenshot(path=str(REPORTS/'context-source-code.png'))
            page.set_viewport_size({'width':390,'height':780})
            self.assertLessEqual(page.locator('#context-inspector').evaluate('(e)=>e.scrollWidth'),391)
            self.assertFalse(errors)

    def test_history_loading_notice_and_source_ids(self):
        from playwright.sync_api import sync_playwright, expect
        fixture=setup(self)
        ws=fixture.runtime.harness.workspace(fixture.session)
        # A saved model-input packet supplies this presentation-only fixture.
        for path in (ws.root/'requests'/'reader-fixture'/'context_inputs').glob('*.json'):
            if path.name.endswith('.meta.json'):continue
            data=json.loads(path.read_text(encoding='utf8'))
            data['manifest']['history_snapshot']={'recent_message_count':2,'total_messages':5,
                'omitted_messages':3,'source_ids':['old-user','old-answer'],
                'loading':'once_per_request'}
            path.write_text(json.dumps(data,ensure_ascii=False),encoding='utf8')
        with sync_playwright() as p, ExitStack() as resources:
            browser=p.chromium.launch();resources.callback(browser.close)
            page=browser.new_page(extra_http_headers={'X-Pet-Desktop':fixture.service._cookie})
            page.goto(fixture.service.url);page.locator('#open-context-inspector').click()
            page.locator('.ci-block-tool_result').wait_for()
            page.get_by_role('button',name='装配来源',exact=True).click()
            expect(page.locator('.ci-materials')).to_contain_text('本轮读取原始会话 2 条')
            expect(page.locator('.ci-materials')).to_contain_text('预览省略 3 条')
            expect(page.locator('.ci-materials')).not_to_contain_text('覆盖游标')

    def test_structured_state_unknown_packet_and_omissions(self):
        from playwright.sync_api import sync_playwright,expect
        fixture=setup(self)
        fixture.capture.manager.context.manifests.append({'actor':'research','task_id':'T2','step':17,
            'omitted':[{'kind':'memory','source_id':'excluded-memory','reason':'capacity'}]})
        messages=[HumanMessage('当前状态：\n'+json.dumps({'plan':{'title':'复习'},'current_practice':None},ensure_ascii=False),additional_kwargs={'context_origin':{'kind':'business_state','source_id':'thread-1'}}),
                  HumanMessage('旧版交接正文，没有 JSON',additional_kwargs={'context_origin':{'kind':'task_handoff'}}),
                  HumanMessage('背景：\n'+json.dumps([{'kind':'preference','source_id':'P1','content':'<script>alert(1)</script>','representation':'summary'},
                      {'kind':'knowledge_excerpt','source_id':'K1','content':'知识正文','representation':'excerpt'}]),additional_kwargs={'context_origin':{'kind':'assembled_background'}})]
        fixture.capture.on_chat_model_start({},[messages],run_id=uuid4(),metadata={'phase':'research','task_id':'T2'})
        with sync_playwright() as p,ExitStack() as resources:
            browser=p.chromium.launch();resources.callback(browser.close)
            page=browser.new_page(extra_http_headers={'X-Pet-Desktop':fixture.service._cookie})
            page.goto(fixture.service.url);page.locator('#open-context-inspector').click();page.locator('.ci-status').wait_for()
            page.get_by_role('button',name='装配来源',exact=True).click()
            expect(page.locator('.ci-materials')).to_contain_text('当前计划')
            expect(page.locator('.ci-materials')).to_contain_text('尚无可解析的材料目录')
            expect(page.locator('.ci-source-edge-memory')).to_have_count(1)
            expect(page.locator('.ci-source-edge-material')).to_have_count(1)
            self.assertEqual(page.locator('.ci-packet h4').all_text_contents(),
                             ['当前业务状态','task_handoff','检索记忆与背景材料'])
            self.assertEqual(page.locator('.ci-packet').last.locator('.ci-source-id').all_text_contents(),['P1','K1'])
            self.assertEqual(page.locator('.ci-packet').last.locator('.ci-source-order').all_text_contents(),['#1','#2'])
            page.locator('.ci-source-edge-memory > summary').click()
            expect(page.locator('.ci-source-edge-memory pre')).to_have_text('<script>alert(1)</script>')
            self.assertEqual(page.locator('.ci-materials script').count(),0)
            page.locator('.ci-omitted > summary').click()
            expect(page.locator('.ci-omitted')).to_contain_text('受本次上下文容量限制')

    def test_assembly_sources_and_top_layer(self):
        from playwright.sync_api import sync_playwright,expect
        fixture=setup(self)
        with sync_playwright() as p,ExitStack() as resources:
            browser=p.chromium.launch();resources.callback(browser.close)
            page=browser.new_page(extra_http_headers={'X-Pet-Desktop':fixture.service._cookie},viewport={'width':1440,'height':900})
            page.goto(fixture.service.url)
            # A competing chat paint layer must stay beneath the modal reader.
            page.evaluate("""() => {const s=document.createElement('div');s.id='paint-sentinel';s.textContent='底层聊天';Object.assign(s.style,{position:'fixed',inset:'80% 0 0 80%',background:'rgb(255,0,255)',zIndex:'2147483647',pointerEvents:'none'});document.body.append(s);} """)
            page.locator('#open-context-inspector').click();page.locator('.ci-block-tool_result').wait_for()
            self.assertTrue(page.locator('#context-inspector').evaluate('(e)=>e.matches(":modal")'))
            page.get_by_role('button',name='装配来源',exact=True).click()
            expect(page.locator('.ci-materials')).to_contain_text('HumanMessage · role=user')
            expect(page.locator('.ci-source-card')).to_have_count(2)
            expect(page.locator('.ci-materials')).to_contain_text('preference-1')
            page.locator('.ci-source-card > summary').first.click()
            expect(page.locator('.ci-source-card pre')).to_contain_text('旧问题原文')
            expect(page.locator('.ci-source-link').first).to_contain_text('context_inputs')
            page.evaluate("""() => {window.sourceOpenCount=0;const fetch=PetRPC.fetch;PetRPC.fetch=(url,options)=>{if(url.endsWith('/open')){window.sourceOpenCount++;return Promise.resolve(new Response(JSON.stringify({opened:true,message:'已打开测试来源'})));}return fetch(url,options);};} """)
            page.locator('.ci-source-link').first.dblclick()
            self.assertEqual(page.evaluate('sourceOpenCount'),1)
            self.assertEqual(page.locator('.ci-source-card').evaluate_all('(es)=>es.reduce((n,e)=>n+Number(e.dataset.characters),0)'),int(page.locator('.ci-distribution').get_attribute('data-characters')))
            page.screenshot(path=str(REPORTS/'context-assembly-browser.png'))
            page.get_by_role('button',name='查看这条消息原文',exact=True).click()
            expect(page.locator('.ci-block[open]')).to_contain_text('程序装配的背景材料')
            page.get_by_role('button',name='装配来源',exact=True).click()
            page.locator('#context-inspector > input').fill('preference-1')
            expect(page.locator('.ci-source-card')).to_have_count(1)
            page.locator('#context-inspector > input').fill('没有这个来源')
            expect(page.locator('.ci-materials')).to_contain_text('没有匹配的装配材料')
            page.locator('#context-inspector > input').fill('')
            page.set_viewport_size({'width':390,'height':780})
            self.assertLessEqual(page.locator('#context-inspector').evaluate('(e)=>e.scrollWidth'),391)
            page.keyboard.press('Escape')
            expect(page.locator('#context-inspector')).to_be_hidden()
            expect(page.locator('#open-context-inspector')).to_be_focused()

    def test_reader_survives_refresh_and_completion(self):
        from playwright.sync_api import sync_playwright,expect
        fixture=setup(self);checks={}
        with sync_playwright() as p,ExitStack() as resources:
            browser=p.chromium.launch();resources.callback(browser.close)
            page=browser.new_page(extra_http_headers={'X-Pet-Desktop':fixture.service._cookie},viewport={'width':1440,'height':900})
            errors=[];page.on('pageerror',lambda e:errors.append(str(e)))
            page.goto(fixture.service.url);page.locator('#open-context-inspector').click();page.locator('.ci-block-tool_result').wait_for()
            checks['synchronous_expand']=page.evaluate(OPEN_SYNC)
            page.wait_for_timeout(100);page.evaluate(SAVE_STATE)
            page.wait_for_timeout(4300)
            checks['after_poll']=page.evaluate(STATE)
            fixture.capture.finish(fixture.last_call,'completed',{'input_tokens':500,'output_tokens':20})
            page.get_by_role('button',name='刷新',exact=True).click()
            expect(page.locator('.ci-status')).to_have_text('已返回')
            checks['after_completion']=page.evaluate(STATE)
            self.assertEqual(page.locator('.ci-view-tabs button').count(),2)
            self.assertEqual(page.get_by_role('button',name='输入变化 · 左右对照').count(),0)
            checks['final_input_only']=True
            for _ in range(10):
                page.locator('.ci-block-tool_result > summary').click()
                page.locator('.ci-block-tool_result > summary').click()
            self.assertEqual(page.locator('.ci-block-tool_result pre').count(),1)
            self.assertTrue(page.locator('.ci-block-tool_result').evaluate('(d)=>d.open'))
            page.screenshot(path=str(REPORTS/'context-reader-browser.png'))
            checks['errors']=errors
            (REPORTS/'context-reader-browser.json').write_text(json.dumps(checks,ensure_ascii=False,indent=2),encoding='utf8')
        self.assertTrue(checks['synchronous_expand'],checks)
        for phase in ('after_poll','after_completion'):
            state=checks[phase]
            self.assertTrue(state['rowAlive'] and state['expanded'] and state['callAlive'],checks)
            self.assertEqual(state['timeline'],850,checks)
            self.assertAlmostEqual(state['scroll'],state['expectedScroll'],delta=2,msg=str(checks))
            self.assertEqual(state['innerScroll'],100,checks)
            self.assertFalse(state['emptyOpen'],checks)
        self.assertFalse(errors)


class ReaderNativeTests(unittest.TestCase):
    def test_qt_expand_and_scroll(self):
        from PySide6.QtWidgets import QApplication
        from ui.application_window import ApplicationHost,configure_web_rendering
        configure_web_rendering()
        app=QApplication.instance() or QApplication([])
        fixture=setup(self);host=ApplicationHost(fixture.service.url,fixture.service._cookie,keep_alive=False)
        def close():
            host.close()
            for window in host.windows:window.view.setPage(None);window.deleteLater()
            app.processEvents()
        self.addCleanup(close);host.open()
        # Use the production window flags; changing them after WebEngine creation
        # recreates a native handle and can itself detach the compositor surface.
        from PySide6.QtCore import Qt
        host.primary.show();host.primary.raise_();host.primary.activateWindow()
        def wait(seconds):
            end=time.monotonic()+seconds
            while time.monotonic()<end:app.processEvents();time.sleep(.01)
        def js(expression):
            result=[];host.primary.view.page().runJavaScript('JSON.stringify('+expression+')',result.append)
            end=time.monotonic()+5
            while not result and time.monotonic()<end:app.processEvents();time.sleep(.01)
            self.assertTrue(result,'Qt JavaScript callback timed out')
            return json.loads(result[0]) if result[0] else None
        for _ in range(100):
            wait(.1)
            if js("!!document.querySelector('#open-context-inspector') && document.readyState==='complete'"):break
        js("(document.querySelector('#message-input').value='原生窗口草稿',true)")
        host.primary.show_workbench()
        native_navigation=False
        for _ in range(100):
            wait(.1)
            native_navigation=js("(() => {const f=document.querySelector('#workbench-page iframe');return !!f?.contentDocument?.querySelector('#scope') && !f.contentDocument.querySelector('#scope').textContent.includes('正在连接');})()")
            if native_navigation:break
        self.assertTrue(native_navigation,'Native workbench did not load')
        self.assertEqual(len(host.windows),1)
        wait(.5)
        host.primary.grab().save(str(REPORTS/'navigation-native.png'))
        js("(document.querySelector('.app-rail [data-page=chat]').click(),true)")
        self.assertEqual(js("document.querySelector('#message-input').value"),'原生窗口草稿')
        js("(document.querySelector('#open-context-inspector').click(),true)")
        for _ in range(100):
            wait(.1)
            if js("!!document.querySelector('.ci-block-tool_result')"):break
        from ui.speech_bubble import SpeechBubble
        from PySide6.QtWidgets import QLabel
        from PySide6.QtGui import QPixmap
        from ui.desktop_pet import DEFAULT_IMAGE
        pet=QLabel();pet.setWindowFlags(Qt.WindowType.FramelessWindowHint | Qt.WindowType.Tool | Qt.WindowType.WindowStaysOnTopHint)
        pet.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground)
        pet.setPixmap(QPixmap(str(DEFAULT_IMAGE)).scaledToHeight(140,Qt.TransformationMode.SmoothTransformation))
        pet.move(host.primary.x()+host.primary.width()-170,host.primary.y()+600);pet.show();self.addCleanup(pet.close)
        bubble=SpeechBubble(pet)
        bubble_text='透明气泡绘制检查：资料检索、学习记录、批改结果。'*8
        bubble.show_text(bubble_text)
        bubble.reposition();bubble.show()
        self.addCleanup(bubble.close)
        checks={'native_navigation':native_navigation,'synchronous_expand':js(OPEN_SYNC)};wait(.1);js(SAVE_STATE)
        wait(4.3);checks['after_poll']=js(STATE)
        fixture.capture.finish(fixture.last_call,'completed',{'input_tokens':500,'output_tokens':20})
        js("([...document.querySelectorAll('.ci-button')].find(b=>b.textContent==='刷新').click(),true)")
        wait(1);checks['after_completion']=js(STATE)
        from PySide6.QtCore import QPoint,Qt
        from PySide6.QtGui import QWheelEvent
        from PySide6.QtTest import QTest
        # Use the outer reader gutter; scrolling over a long <pre> scrolls its own body.
        rect=js("""(() => {
          const e=document.querySelector('.ci-detail'),r=e.getBoundingClientRect();
          const x=r.x+5,y=r.y+40;
          window.readerWheels=[];window.readerClicks=[];
          window.addEventListener('wheel',v=>readerWheels.push({trusted:v.isTrusted,target:v.target.className,delta:v.deltaY,x:v.clientX,y:v.clientY}),{passive:true,capture:true});
          window.addEventListener('pointerdown',v=>readerClicks.push({target:v.target.className,x:v.clientX,y:v.clientY}),{capture:true});
          return {x,y,hit:document.elementFromPoint(x,y)?.className,height:e.scrollHeight,client:e.clientHeight};
        })()""")
        view=host.primary.view
        window=host.primary.windowHandle()
        self.assertTrue(QTest.qWaitForWindowExposed(window,5000))
        self.assertEqual(rect['hit'],'ci-detail',rect)
        self.assertGreater(rect['height']-rect['client'],checks['after_completion']['scroll'])
        point=QPoint(round(rect['x']*view.zoomFactor()),round(rect['y']*view.zoomFactor()))
        qt_target=view.childAt(point)
        self.assertIsNotNone(qt_target,'Reader must be inside the rendered Qt viewport')
        actual_point=qt_target.mapFrom(view,point)
        host.primary.activateWindow();view.setFocus()
        QTest.mouseMove(qt_target,actual_point)
        QTest.mouseClick(qt_target, Qt.MouseButton.LeftButton, Qt.KeyboardModifier.NoModifier,actual_point)
        # Send a Qt platform wheel event to the WebEngine widget under this point, in its local coordinates.
        global_point=qt_target.mapToGlobal(actual_point)
        event=QWheelEvent(actual_point,global_point,QPoint(),QPoint(0,-120),Qt.MouseButton.NoButton,
                          Qt.KeyboardModifier.NoModifier,Qt.ScrollPhase.NoScrollPhase,False)
        QApplication.sendEvent(qt_target,event)
        deadline=time.monotonic()+5
        while time.monotonic()<deadline:
            state=js(STATE)
            if state['scroll']>checks['after_completion']['scroll'] and js('readerWheels.length>0'):
                break
            wait(.03)
        checks['after_wheel']=js(STATE)
        checks['wheel_target']=rect
        checks['wheel_events']=js('readerWheels')
        checks['qt_platform']=app.platformName()
        checks['qt_wheel_receiver']=qt_target.metaObject().className()
        checks['pointer_clicks']=js('readerClicks')
        host.primary.grab().save(str(REPORTS/'context-reader-native.png'))
        (REPORTS/'context-reader-native.json').write_text(json.dumps(checks,ensure_ascii=False,indent=2),encoding='utf8')
        self.assertGreater(checks['after_wheel']['scroll'],checks['after_completion']['scroll'],checks)
        self.assertTrue(any(e['trusted'] and e['target']=='ci-detail' and e['delta']>0 for e in checks['wheel_events']),checks)
        self.assertTrue(checks['after_wheel']['rowAlive'] and not checks['after_wheel']['emptyOpen'])
        js("(document.querySelector('.ci-detail').scrollTop=300,true)");wait(.2)
        host.primary.grab().save(str(REPORTS/'context-reader-native.png'))
        (REPORTS/'context-reader-native.json').write_text(json.dumps(checks,ensure_ascii=False,indent=2),encoding='utf8')
        self.assertTrue(checks['synchronous_expand'],checks)
        for phase in ('after_poll','after_completion'):
            self.assertTrue(checks[phase]['rowAlive'] and checks[phase]['expanded'] and checks[phase]['callAlive'],checks)

        # Exercise source cards in the real Qt renderer with a competing, changing
        # chat layer. Read pixels from the top-level window, not only DOM state.
        js("""(() => {const s=document.createElement('div');s.id='paint-sentinel';s.textContent='底层聊天绘制检测';Object.assign(s.style,{position:'fixed',inset:'0',background:'rgb(255,0,255)',zIndex:'2147483647',pointerEvents:'none'});document.body.append(s);[...document.querySelectorAll('.ci-view-tabs button')].find(b=>b.textContent==='装配来源').click();return true;})()""")
        from learning_eval.tests.native_reader_paint import (
            GEOMETRY_JS, MARKER_JS, desktop_image, front_for_pixel_capture, native_window_state, sample_image, screen_owners)
        js(MARKER_JS)
        tag=os.getenv('PET_PAINT_REPORT_TAG','current')
        z_order=self.enterContext(ExitStack())
        pet.raise_();bubble.raise_()
        frames=[]
        for i in range(18):
            zoom=(1,1.25,.9)[i//6];host.primary.view.setZoomFactor(zoom)
            pet.move(host.primary.x()+host.primary.width()-170+(i%3)*9,host.primary.y()+600)
            if i%6==0:bubble.show_text(bubble_text)
            bubble.reposition();bubble.update()
            js("""(() => {for(const d of document.querySelectorAll('.ci-source-card')){d.querySelector('summary').click();if(!d.open)d.querySelector('summary').click();}document.querySelector('.ci-detail').scrollTop=10000;document.querySelector('#paint-sentinel').textContent+='▌';return true;})()""")
            marker=f'#{24+i*11:02x}{70+i*5:02x}{197-i*7:02x}'
            js(f"(document.querySelector('#reader-frame-marker').style.backgroundColor='{marker}',true)")
            geometry=js(GEOMETRY_JS)
            self.assertTrue(geometry['underlay_at_source'],geometry)
            offset=view.mapTo(host.primary,QPoint(0,0))
            if i==0:
                screen_owners(host.primary,offset,zoom,geometry)
                before=native_window_state(host.primary,offset,zoom,geometry)
                z_order.callback(front_for_pixel_capture(host.primary,pet,bubble))
                after=native_window_state(host.primary,offset,zoom,geometry)
            def screen_capture():
                image=desktop_image(host.primary)
                return image,sample_image(image,offset,zoom,geometry)

            # WebEngine's requestAnimationFrame precedes presentation to the Windows desktop.
            # Wait for this specific frame at the probes, never for the glyph/background assertions.
            def bubble_present():
                target=app.widgetAt(bubble.geometry().center())
                return bool(target is not None and target.window()==bubble)

            def presented(expected, require_primary=True):
                deadline=time.monotonic()+5
                while True:
                    owners=screen_owners(host.primary,offset,zoom,geometry)
                    image,surface=screen_capture()
                    if surface['marker']==expected and (not require_primary or all(owners.values())) and bubble_present():
                        return image,surface,owners
                    if time.monotonic()>=deadline:
                        return image,surface,owners
                    wait(.03)
            picture,sample,owners=presented(marker)
            widget=host.primary.grab().toImage()
            native=sample_image(widget,offset,zoom,geometry)
            frame={'index':i,'zoom':zoom,'modal':geometry['modal'],'text_present':geometry['text_present'],
                   **sample,'widget':native,'screen_owners':owners,'expected_marker':marker,
                   'bubble_present':bubble_present()}
            frames.append(frame)
            if (sample['marker']!=marker or native['marker']!=marker or not all(owners.values()) or not frame['bubble_present']
                    or any(s['background_leak'] or s['title_dark_pixels']<=15 for s in (sample,native))):
                widget.save(str(REPORTS/f'context-render-{tag}-failed-widget.png'))
                # Only store the small screen probe rectangle when another application covers the window.
                from PySide6.QtCore import QRect
                from learning_eval.tests.native_reader_paint import marker_bounds
                primary=host.primary
                origin=primary.mapToGlobal(QPoint())
                viewport=primary.screen().geometry()
                hwnd_image=primary.screen().grabWindow(primary.winId()).toImage()
                frame['diagnostics']={'origin':origin.toTuple(),'screen':viewport.getRect(),
                    'available':primary.screen().availableGeometry().getRect(),'offset':offset.toTuple(),
                    'native_state':native_window_state(primary,offset,zoom,geometry),
                    'before':before,'after':after,
                    'bubble_opacity':bubble.windowOpacity(),'bubble_visible':bubble.isVisible(),
                    'root_screen_marker':marker_bounds(picture,marker),'hwnd_marker':marker_bounds(hwnd_image,marker),
                    'widget_marker':marker_bounds(widget,marker),
                    'cover_bubble':bubble.geometry().getRect(),'cover_pet':pet.geometry().getRect()}
                if owners.get('title',True):
                    picture.copy(QRect(*sample['title_rect'])).save(str(REPORTS/f'context-render-{tag}-failed-title.png'))
                (REPORTS/f'context-render-{tag}-failed.json').write_text(json.dumps({**frame,'geometry':geometry},indent=2),encoding='utf8')
            self.assertTrue(all(owners.values()),frame)
            self.assertTrue(frame['bubble_present'],frame)
            for surface in (sample,native):
                self.assertEqual(surface['marker'],marker,frame)
                self.assertGreater(surface['title_dark_pixels'],15,frame)
                self.assertFalse(surface['background_leak'],frame)
            self.assertTrue(geometry['modal'] and geometry['text_present'])
            if i==0:
                cover=QLabel()
                cover.setWindowFlags(Qt.WindowType.FramelessWindowHint | Qt.WindowType.Tool | Qt.WindowType.WindowStaysOnTopHint)
                cover.setAttribute(Qt.WidgetAttribute.WA_ShowWithoutActivating)
                cover.setStyleSheet('background:#eadccf')
                x,y,w,h=geometry['title']
                cover.move(view.mapToGlobal(QPoint(int(x-16),int(y-4))))
                cover.resize(int(w+24),int(h+12))
                cover.show();cover.raise_()
                try:
                    self.assertTrue(QTest.qWaitForWindowExposed(cover.windowHandle(),5000))
                    _,covered,covered_owners=presented('#eadccf',require_primary=False)
                    underlying=sample_image(host.primary.grab().toImage(),offset,zoom,geometry)
                    frame['occlusion_control']={'screen':covered,'widget':underlying,'owners':covered_owners}
                    self.assertEqual(covered['marker'],'#eadccf',frame)
                    self.assertEqual(covered['title_dark_pixels'],0,frame)
                    self.assertEqual(underlying['marker'],marker,frame)
                    self.assertGreater(underlying['title_dark_pixels'],15,frame)
                    if owners:self.assertFalse(frame['occlusion_control']['owners']['title'],frame)
                finally:
                    cover.close()
                # A genuine unreadable heading must fail the same pixel probe in both layers.
                js("""(() => {document.querySelector('.ci-header h2').style.color='transparent';
                    document.querySelector('#reader-frame-marker').style.backgroundColor='#215179';return true;})()""")
                _,hidden,own=presented('#215179')
                hidden_widget=sample_image(host.primary.grab().toImage(),offset,zoom,geometry)
                frame['hidden_title_control']={'screen':hidden,'widget':hidden_widget,'owners':own}
                (REPORTS/f'context-render-{tag}-control.json').write_text(json.dumps(frame,indent=2),encoding='utf8')
                self.assertTrue(all(own.values()),frame)
                for surface in (hidden,hidden_widget):
                    self.assertEqual(surface['marker'],'#215179',frame)
                    self.assertEqual(surface['title_dark_pixels'],0,frame)
                js("(document.querySelector('.ci-header h2').style.removeProperty('color'),true)")
        host.primary.view.setZoomFactor(1);wait(.2)
        desktop_image(host.primary).save(str(REPORTS/'context-assembly-native.png'))
        host.primary.grab().save(str(REPORTS/'context-assembly-native-widget.png'))
        (REPORTS/'context-assembly-native-paint.json').write_text(json.dumps(frames,indent=2),encoding='utf8')
        (REPORTS/f'context-render-{tag}.json').write_text(json.dumps({'frames':frames,'chromium_flags':os.getenv('QTWEBENGINE_CHROMIUM_FLAGS',''),'qsg_backend':os.getenv('QT_QUICK_BACKEND','')},indent=2),encoding='utf8')
        desktop_image(host.primary).save(str(REPORTS/f'context-render-{tag}.png'))
        z_order.close()


if __name__=='__main__':unittest.main()
