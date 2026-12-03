"""真实 Chromium/Qt 控件 + 可控事件夹具；不调用真实模型。"""
import os
os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')

import re
import unittest
from pathlib import Path
from types import SimpleNamespace

ROOT = Path(__file__).resolve().parents[2]


class SessionControlBrowserTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        from playwright.sync_api import sync_playwright
        cls.playwright = sync_playwright().start()
        cls.browser = cls.playwright.chromium.launch(headless=True)

    @classmethod
    def tearDownClass(cls):
        cls.browser.close()
        cls.playwright.stop()

    def setUp(self):
        self.page = self.browser.new_page(viewport={'width': 1180, 'height': 900})
        html = (ROOT / 'web/index.html').read_text(encoding='utf-8-sig')
        self.page.set_content(re.sub(r'<script\b[^>]*>.*?</script>|<link\b[^>]*>', '', html, flags=re.S))
        self.page.add_style_tag(path=str(ROOT / 'web/styles.css'))
        self.page.add_script_tag(path=str(ROOT / 'web/task-recovery.js'))
        source = (ROOT / 'web/app.js').read_text(encoding='utf-8')

        def part(start, end):
            return source[source.index(start):source.index(end)]

        self.page.add_script_tag(content='''
            const $ = id => document.getElementById(id);
            const state = {activeId:'a',busy:true,busySession:'a',runId:'old',activeRun:null,sessions:[],projects:[],
              connected:true,cursor:5,trace:[{event:'original'}],taskText:'原步骤',jobs:[],inputs:[],
              messages:[{role:'user',text:'原问题',key:'u'},
                {role:'assistant',text:'原回答',streaming:true,run_id:'old',key:'live-old'}]};
            const sideState={busy:false,quotes:[]}; let submitting=false,taskMode=null,syncingJobs=false,
              stopping=false,loadingSession=0,localSequence=0,selectedImage=null,selectedTextFiles=[],
              catalogRevision=0,creatingSession=false,switchingSession=null,sideSubmitting=false,syncingHistory=false;
            const learningRoute={setBusy(){}}; const messageNodes=new Map();
            const taskRecovery=new TaskRecoveryDock($('task-recovery-dock'),$('task-recovery-toggle'),$('task-recovery'));
            let requests=[],reply={run_id:'queued-id'},requestError=null,pendingReply=null;
            async function api(path,options){requests.push({path,...options});
              if(path==='/api/chat'){if(requestError)throw Error(requestError);return reply;}
              if(path.startsWith('/api/sessions/'))return await new Promise(resolve=>pendingReply=resolve);
              return {inputs:state.inputs};}
            const normalMessage=message=>({...message}); const isUser=message=>message.role==='user';
            function updateMessage(){} function renderTrace(){} function renderMessages(){}
            function renderSessions(){} function renderAnswerTrace(){} function refreshStudyChoices(){}
            function syncSessionURL(){} function renderCharacter(){} function applyTheme(){}
            function closeAttachmentMenu(){} function resizeInput(){} function scrollBottom(){}
            function renderTextFiles(){} function clearImage(){selectedImage=null;}
            async function encodeTextFile(file){return file;} async function readImage(){return '';}
            function toast(message){window.notice=message;}
            function queueMessageRender(){} function flushMessageRender(){} function applySideSnapshot(){}
            function restoreRun(run){state.activeRun=run;}
            function catalogGuard(){return {loading:loadingSession,cursor:state.cursor};}
            function catalogGuardCurrent(guard){return guard.cursor===state.cursor;}
            Object.defineProperty(crypto,'randomUUID',{value:()=> 'command-fixture',configurable:true});
        ''' + part('  function renderTaskRecovery()', '  async function stopGeneration()')
            + part('  let savingExecutor =', '  function renderSessions()')
            + part('  function liveMessage(', '  function taskRecords()')
            + part('  function acceptState(', '  function connectEvents()')
            + part('  function handleEvent(', '  async function refreshStudyChoices()')
            + part('  async function submitPlanOperation(', '  async function switchSession(')
            + part('  async function syncStoredHistory()', '  setInterval(syncStoredHistory,')
            + part('  async function sendMessage(', '  function renderSideQuotes()'))

    def tearDown(self):
        self.page.close()

    def test_busy_send_preserves_stream_and_only_start_creates_new_turn(self):
        p = self.page
        p.locator('#message-input').fill('接着帮我出一道题')
        p.evaluate('updateBusy()')
        self.assertFalse(p.locator('#send-button').is_disabled())
        self.assertTrue(p.locator('#send-button').is_visible())
        self.assertTrue(p.locator('#stop-button').is_visible())
        send, stop = p.locator('#send-button').bounding_box(), p.locator('#stop-button').bounding_box()
        self.assertLessEqual(stop['x'] + stop['width'], send['x'])
        before = p.evaluate('JSON.stringify({messages:state.messages,trace:state.trace,run:state.runId})')
        p.evaluate('sendMessage()')
        self.assertEqual(p.evaluate('JSON.stringify({messages:state.messages,trace:state.trace,run:state.runId})'), before)
        request = p.evaluate("requests.find(request=>request.path==='/api/chat').body")
        self.assertEqual(request['input_mode'], 'auto')
        self.assertEqual(request['expected_run_id'], 'old')
        self.assertEqual(p.locator('#message-input').input_value(), '')
        p.evaluate("handleEvent({type:'input_queued',session_id:'a',run_id:'old',data:{input_id:'queued-id',state:'pending',mode:'auto',message:'接着帮我出一道题'}})")
        self.assertEqual(p.evaluate('state.messages.length'), 2)
        self.assertEqual(p.evaluate('state.runId'), 'old')
        self.assertIn('接着帮我出一道题', p.locator('#task-recovery').text_content())
        p.evaluate("handleEvent({type:'start',session_id:'a',run_id:'queued-id',data:{message:'接着帮我出一道题'}})")
        self.assertEqual(p.evaluate('state.runId'), 'queued-id')
        self.assertEqual(p.evaluate("state.messages.filter(x=>x.text==='接着帮我出一道题').length"), 1)
        self.assertEqual(p.evaluate("state.messages.find(x=>x.run_id==='old').text"), '原回答')

    def test_busy_rejection_keeps_original_answer_and_newer_draft(self):
        p = self.page
        p.locator('#message-input').fill('调整一下')
        p.evaluate("requestError='目标已变化'")
        p.evaluate('sendMessage()')
        self.assertTrue(p.evaluate("requests.some(request=>request.path==='/api/chat')"))
        self.assertEqual(p.evaluate('state.runId'), 'old')
        self.assertTrue(p.evaluate('state.busy'))
        self.assertEqual(p.evaluate('state.messages[1].text'), '原回答')
        self.assertEqual(p.locator('#message-input').input_value(), '调整一下')

    def test_held_inputs_have_explicit_resume_and_cancel_actions(self):
        p = self.page
        p.evaluate("state.busy=false;state.inputs=[{input_id:'hold',state:'held',mode:'auto',message:'<img src=x onerror=alert(1)>',error:'routing_failed'}];updateBusy()")
        self.assertIn('等待继续', p.locator('#task-recovery').text_content())
        self.assertEqual(p.locator('#task-recovery img').count(), 0)
        p.locator('#task-recovery-toggle').hover()
        p.get_by_role('button', name='继续队列', exact=True).dispatch_event('click')
        self.assertTrue(p.evaluate("requests.some(r=>r.path==='/api/chat/inputs/resume'&&r.body.session_id==='a')"))
        p.get_by_role('button', name='取消待办', exact=True).dispatch_event('click')
        self.assertTrue(p.evaluate("requests.some(r=>r.path==='/api/chat/inputs/cancel'&&r.body.input_id==='hold')"))

    def test_old_done_snapshot_does_not_overwrite_new_start(self):
        p = self.page
        p.evaluate("handleEvent({type:'done',session_id:'a',run_id:'old',data:{answer:'原回答完成'}})")
        p.evaluate("state.cursor=6;handleEvent({type:'start',session_id:'a',run_id:'new',data:{message:'队列问题'}})")
        p.locator('#message-input').fill('追加补充')
        p.evaluate('updateBusy()')
        self.assertFalse(p.locator('#send-button').is_disabled())
        p.evaluate("pendingReply({messages:[{role:'assistant',text:'旧快照'}],trace:[],jobs:[],active_run:null,event_cursor:5})")
        p.wait_for_timeout(20)
        self.assertEqual(p.evaluate('state.runId'), 'new')
        self.assertTrue(p.evaluate('state.busy'))
        self.assertTrue(p.evaluate("state.messages.some(x=>x.text==='队列问题')"))

    def test_idle_submit_does_not_invent_turn_when_server_queues_it(self):
        p = self.page
        p.evaluate("state.busy=false;state.runId=null;state.busySession=null")
        before = p.evaluate('JSON.stringify(state.messages)')
        p.locator('#message-input').fill('稍后处理这个')
        p.evaluate('sendMessage()')
        self.assertEqual(p.evaluate('JSON.stringify(state.messages)'), before)
        self.assertFalse(p.evaluate('state.busy'))
        self.assertIsNone(p.evaluate('state.runId'))

    def test_idle_queued_or_pending_input_has_resume_after_storage_recovers(self):
        for value in ('queued','pending'):
            with self.subTest(state=value):
                self.page.evaluate("value=>{state.busy=false;state.inputs=[{input_id:'saved',state:value,message:'保留的输入'}];updateBusy();}",value)
                self.page.locator('#task-recovery-toggle').hover()
                self.assertTrue(self.page.get_by_role('button',name='继续队列',exact=True).is_visible())

    def test_input_events_are_session_scoped_and_blocked_notice_survives_refresh(self):
        p = self.page
        p.evaluate("handleEvent({type:'input_queued',session_id:'b',data:{input_id:'other',state:'queued',message:'别的会话'}})")
        self.assertEqual(p.evaluate('state.inputs'), [])
        p.evaluate("handleEvent({type:'input_blocked',session_id:'a',data:{input_id:'blocked',state:'blocked',error:'routing_failed',message:'调整原任务'}})")
        self.assertEqual(p.evaluate('state.messages.length'), 2)
        self.assertIn('已保留', p.evaluate('window.notice'))
        self.assertIn('待处理', p.locator('#composer-status').text_content())
        p.evaluate('acceptInputs([...state.inputs])')
        self.assertEqual(p.evaluate('state.inputs[0].input_id'), 'blocked')

    def test_blocked_input_can_be_cancelled_from_existing_queue_drawer(self):
        p = self.page
        p.evaluate("state.inputs=[{input_id:'blocked',state:'blocked',message:'未开始的输入',error:'JobConflict'}];updateBusy()")
        p.evaluate("() => {api=async(path,options)=>{requests.push({path,...options});return path.includes('?')?{inputs:[]}:{cancelled:true}}}")
        p.locator('#task-recovery-toggle').hover()
        self.assertEqual(p.get_by_role('button', name='取消待办', exact=True).count(), 1)
        p.get_by_role('button', name='取消待办', exact=True).click()
        self.assertTrue(p.evaluate("requests.some(r=>r.path==='/api/chat/inputs/cancel'&&r.body.input_id==='blocked')"))
        self.assertEqual(p.evaluate('state.inputs'), [])

    def test_late_old_done_does_not_reset_new_trace_or_request_snapshot(self):
        p = self.page
        p.evaluate("handleEvent({type:'start',session_id:'a',run_id:'new',data:{message:'新问题'}})")
        p.evaluate("state.trace=[{event:'new-step'}];handleEvent({type:'done',session_id:'a',run_id:'old',data:{answer:'旧回答完成'}})")
        self.assertEqual(p.evaluate('state.runId'), 'new')
        self.assertEqual(p.evaluate('state.trace'), [{'event': 'new-step'}])
        self.assertEqual(p.evaluate('requests.length'), 0)
        self.assertEqual(p.evaluate("state.messages.filter(x=>x.run_id==='old').length"), 1)

    def test_stale_state_snapshot_cannot_replace_newer_stream(self):
        p = self.page
        p.evaluate("state.cursor=6;acceptState({active_session_id:'a',messages:[],busy:false,event_cursor:5},true,{cursor:5,loading:0})")
        self.assertEqual(p.evaluate('state.runId'), 'old')
        self.assertEqual(p.evaluate('state.messages[1].text'), '原回答')

    def test_plan_button_acceptance_also_waits_for_start_event(self):
        p = self.page
        p.evaluate("state.busy=false;state.runId=null;state.busySession=null")
        self.assertTrue(p.evaluate("submitPlanOperation('/plan-build','a')"))
        self.assertFalse(p.evaluate('state.busy'))
        self.assertIsNone(p.evaluate('state.runId'))
        self.assertEqual(p.evaluate("requests.find(r=>r.path==='/api/chat').body.input_mode"), 'auto')

    def test_idle_history_sync_updates_held_inputs_without_replacing_history(self):
        p = self.page
        p.evaluate("""state.busy=false;state.runId=null;state.inputs=[];
            api=async()=>({active_session_id:'a',messages:state.messages,sessions:[],projects:[],
                queued_inputs:[{input_id:'held',state:'held',message:'保留的待办'}]})""")
        p.evaluate('syncStoredHistory()')
        self.assertEqual(p.evaluate('state.inputs[0]?.state'), 'held')
        self.assertIn('保留', p.locator('#composer-status').text_content())

    def test_real_http_busy_input_waits_without_creating_early_answer(self):
        from tempfile import TemporaryDirectory
        from threading import Event
        from playwright.sync_api import expect
        from app_runtime import AppRuntime
        from session_repository import SessionRepository
        from settings_store import SettingsStore
        from web_server import WebService
        ready, finish = Event(), Event()
        def runner(message, emit, **kwargs):
            if message == '原任务':
                emit('chunk', {'text':'原回答正在继续'})
                ready.set()
                finish.wait(15)
            return {'answer': '完成：' + message}
        reports = ROOT / 'learning_eval/reports/session-control-20261027'
        reports.mkdir(parents=True, exist_ok=True)
        with TemporaryDirectory(dir=reports) as folder:
            root = Path(folder)
            runtime = AppRuntime(SessionRepository(root/'sessions.sqlite', 'fixture'), runner=runner, settings=SettingsStore(root))
            runtime.harness.root = root/'harness'
            service = WebService(runtime)
            service.start()
            errors = []
            self.page.on('pageerror', lambda error: errors.append(str(error)))
            try:
                p = self.page
                p.goto(service.url)
                p.locator('#message-input').fill('原任务')
                p.locator('#send-button').click()
                self.assertTrue(ready.wait(10))
                expect(p.locator('.assistant-message')).to_contain_text('原回答正在继续')
                original = runtime.snapshot()['run_id']
                p.locator('#message-input').fill('之后处理这件事')
                p.locator('#send-button').click()
                expect(p.locator('#composer-status')).to_contain_text('待处理')
                self.assertEqual(runtime.snapshot()['run_id'], original)
                self.assertEqual(p.locator('.assistant-message').count(), 1)
                self.assertNotIn('之后处理这件事', p.locator('#messages').text_content())
                p.screenshot(path=str(reports/'busy-input-queued.png'))
                finish.set()
                self.assertTrue(runtime.wait_idle(15))
                expect(p.locator('.assistant-message').last).to_contain_text('完成：之后处理这件事')
                self.assertEqual(p.locator('.user-message').count(), 2)
                self.assertEqual(errors, [])
            finally:
                finish.set()
                runtime.wait_idle(15)
                self.page.goto('about:blank')
                service.stop()


class DesktopSessionControlTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        from PySide6.QtWidgets import QApplication
        cls.app = QApplication.instance() or QApplication([])

    def test_composer_allows_running_input_but_guards_submission_reentry(self):
        from PySide6.QtWidgets import QWidget
        from ui.pet_composer import PetComposer
        pet = QWidget()
        composer = PetComposer(pet)
        try:
            emitted = []
            def receive(message):
                emitted.append(message)
                composer.send_message()  # 同步信号重入不得发第二次。
            composer.submitted.connect(receive)
            composer.set_busy(True)
            composer.input.setText('请按新要求继续')
            self.assertTrue(composer.send_button.isEnabled())
            composer.send_message()
            self.assertEqual(emitted, ['请按新要求继续'])
        finally:
            composer.close()
            pet.close()

    def test_runtime_client_defaults_to_auto_and_rejects_reentry_only(self):
        from ui.runtime_bridge import RuntimeClient
        calls = []
        runtime = SimpleNamespace(add_listener=lambda listener: None,
                                  remove_listener=lambda listener: None,
                                  refresh_selection=lambda: 'a')
        client = RuntimeClient(runtime)
        def submit(session, message, **options):
            calls.append(options)
            if message != '重复':
                with self.assertRaisesRegex(RuntimeError, '接收'):
                    client.ask('重复')
            return 'input-id'
        runtime.submit = submit
        try:
            self.assertEqual(client.ask('运行中补充'), 'input-id')
            self.assertEqual(calls, [{'input_mode': 'auto'}])
            self.assertEqual(client.ask('下一条'), 'input-id')
        finally:
            client.close()

    def test_pet_controller_keeps_queue_acceptance_notice_after_clearing_draft(self):
        from PySide6.QtCore import QObject, Signal
        from PySide6.QtWidgets import QWidget
        from ui.pet_composer import PetComposer
        from ui.pet_composer_controller import PetComposerController
        from ui.runtime_bridge import RuntimeClient
        class Chat(QObject):
            request_started = Signal()
            snapshot_loaded = Signal(dict)
        snapshot = {'active_session_id':'a', 'busy':True, 'active_run':{'session_id':'a','run_id':'old'}, 'queued_inputs':[]}
        listeners = []
        runtime = SimpleNamespace(snapshot=lambda: snapshot, refresh_selection=lambda: 'a',
            active_session_id='a', add_listener=listeners.append, remove_listener=listeners.remove)
        pet = QWidget()
        pet.runtime = runtime
        pet.chat = Chat()
        pet.chat.session_id = 'a'
        pet.chat.client = RuntimeClient(runtime)
        pet.composer = PetComposer(pet)
        controller = PetComposerController(pet)
        def submit(session, message, **options):
            row = {'input_id':'queued', 'state':'pending', 'message':message}
            snapshot['queued_inputs'] = [row]
            for listener in list(listeners):
                listener({'id':1,'type':'input_queued','session_id':'a','run_id':'old','data':row})
            return 'queued'
        runtime.submit = submit
        try:
            pet.composer.input.setText('接着讲下一章')
            pet.composer.send_message()
            self.assertEqual(pet.composer.input.text(), '')
            self.assertIn('已接收', pet.composer.error_label.text())
        finally:
            pet.chat.client.close()
            controller.deleteLater()
            pet.composer.close()
            pet.close()


if __name__ == '__main__':
    unittest.main()
