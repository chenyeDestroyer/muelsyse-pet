"""真实 Chromium + 正式 HTML/CSS/任务渲染函数；不访问真实会话或模型。"""
import re
import unittest
from pathlib import Path
from playwright.sync_api import sync_playwright, expect

ROOT = Path(__file__).resolve().parents[2]


class TaskRecoveryDrawerTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.pw = sync_playwright().start()
        cls.browser = cls.pw.chromium.launch(headless=True)

    @classmethod
    def tearDownClass(cls):
        cls.browser.close()
        cls.pw.stop()

    def setUp(self):
        self.page = self.browser.new_page(viewport={'width': 1440, 'height': 960})
        self.errors = []
        self.page.on('pageerror', lambda error: self.errors.append(str(error)))
        html = (ROOT / 'web/index.html').read_text(encoding='utf-8-sig')
        html = re.sub(r'<script\b[^>]*>.*?</script>|<link\b[^>]*>', '', html, flags=re.S)
        self.page.set_content(html)
        self.page.add_style_tag(path=str(ROOT / 'web/styles.css'))
        for name in ('voice-settings.css', 'study-choices.css', 'learning-route.css'):
            self.page.add_style_tag(path=str(ROOT / 'web' / name))
        self.page.add_script_tag(path=str(ROOT / 'web/task-recovery.js'))
        app = (ROOT / 'web/app.js').read_text(encoding='utf-8')
        render = app[app.index('  function renderTaskRecovery()'):app.index('  async function stopGeneration()')]
        self.page.add_script_tag(content='''
            const $ = id => document.getElementById(id);
            const state = {jobs:[],activeId:'a',busy:false,connected:true};
            const sideState={busy:false}; let submitting=false, taskMode=null;
            let sent=0; function sendMessage(){sent++} function resizeInput(){} function updateBusy(){}
            const taskRecovery = new TaskRecoveryDock($('task-recovery-dock'), $('task-recovery-toggle'), $('task-recovery'));
        ''' + render)
        self.page.wait_for_timeout(250)

    def tearDown(self):
        self.page.close()
        self.assertEqual(self.errors, [])

    def jobs(self, count=2):
        self.page.evaluate('''count => {state.jobs=Array.from({length:count},(_,i)=>({job_id:'job'+i,
            status:'incomplete',revision:1,original_text:'这份教材帮我解析并保存到知识库 · '+i,
            attempts:[{usage:{total_tokens:715638,complete:true}}]}));renderTaskRecovery()}''', count)

    def test_abandoned_job_is_history_without_resume_button(self):
        self.jobs(1)
        self.page.evaluate("state.jobs[0].status='abandoned';renderTaskRecovery()")
        self.page.locator('#task-recovery-toggle').hover()
        expect(self.page.locator('#task-recovery')).to_contain_text('用户已放弃')
        expect(self.page.get_by_role('button', name='继续原任务', exact=True)).to_have_count(0)
        expect(self.page.get_by_role('button', name='修改后重跑', exact=True)).to_be_visible()
        self.page.get_by_role('button', name='修改后重跑', exact=True).click()
        self.assertEqual(self.page.evaluate('taskMode.action'), 'restart')

    def test_hover_navigation_timer_actions_and_session_reset(self):
        p = self.page
        self.jobs()
        expect(p.locator('.attachment-input-help')).to_have_count(0)
        expect(p.locator('#task-recovery')).to_be_hidden()
        before = p.locator('#chat-form').bounding_box()
        p.locator('#task-recovery-toggle').hover()
        expect(p.locator('#task-recovery')).to_be_visible()
        p.get_by_role('button', name='继续原任务', exact=True).first.hover()
        p.wait_for_timeout(220)
        expect(p.locator('#task-recovery')).to_be_visible()
        self.assertEqual(before, p.locator('#chat-form').bounding_box())
        p.mouse.move(800, 100)
        expect(p.locator('#task-recovery')).to_be_hidden()
        p.locator('#task-recovery-toggle').focus()
        expect(p.locator('#task-recovery')).to_be_visible()
        p.keyboard.press('Escape')
        expect(p.locator('#task-recovery')).to_be_hidden()
        p.locator('#task-recovery-toggle').click()
        p.mouse.move(800, 100)
        expect(p.locator('#task-recovery')).to_be_hidden()
        p.locator('#task-recovery-toggle').hover()
        p.get_by_role('button', name='继续原任务', exact=True).first.click()
        self.assertEqual(p.evaluate('sent'), 1)
        expect(p.locator('#message-input')).to_have_value('继续原任务')
        p.evaluate("taskMode=null;state.activeId='b';renderTaskRecovery()")
        expect(p.locator('#task-recovery')).to_be_hidden()
        p.locator('#task-recovery-toggle').hover()
        p.get_by_role('button', name='修改后重跑', exact=True).first.click()
        expect(p.locator('#message-input')).to_have_value('这份教材帮我解析并保存到知识库 · 0')
        p.get_by_role('button', name='取消选择', exact=True).click()
        self.jobs(0)
        expect(p.locator('#task-recovery-dock')).to_be_hidden()

    def test_themes_narrow_viewports_and_required_choice(self):
        p = self.page
        reports = ROOT / 'learning_eval/reports/task_recovery_drawer'
        reports.mkdir(parents=True, exist_ok=True)
        self.jobs(12)
        for theme in ('rhine', 'codex'):
            p.evaluate('theme => document.documentElement.dataset.theme=theme', theme)
            for width in (1440, 390):
                p.set_viewport_size({'width': width, 'height': 900})
                p.mouse.move(0, 0)
                p.evaluate('taskRecovery.setOpen(false)')
                p.screenshot(path=str(reports / f'{theme}-{width}-closed.png'))
                p.locator('#task-recovery-toggle').hover()
                p.wait_for_timeout(200)
                box = p.locator('#task-recovery').bounding_box()
                self.assertGreaterEqual(box['x'], 0)
                self.assertLessEqual(box['x'] + box['width'], width)
                self.assertGreaterEqual(box['y'], 0)
                self.assertTrue(p.locator('#task-recovery').evaluate('(e)=>e.scrollHeight>e.clientHeight'))
                p.screenshot(path=str(reports / f'{theme}-{width}-open.png'))
        p.evaluate("taskMode={action:'choose'};renderTaskRecovery()")
        expect(p.get_by_role('button', name='作为新任务发送', exact=True)).to_be_visible()
        p.get_by_role('button', name='作为新任务发送', exact=True).click()
        self.assertEqual(p.evaluate('sent'), 1)

    def test_real_local_page_serves_drawer_and_restart_keeps_original_request(self):
        from tempfile import TemporaryDirectory
        from app_runtime import AppRuntime
        from session_repository import SessionRepository
        from settings_store import SettingsStore
        from web_server import WebService
        reports = ROOT / 'learning_eval/reports'
        with TemporaryDirectory(dir=reports) as folder:
            root = Path(folder)
            runtime = AppRuntime(SessionRepository(root / 'sessions.sqlite', 'fixture'),
                                 runner=lambda *a, **kw: {'answer': '测试回答'}, settings=SettingsStore(root))
            sid = runtime.active_session_id
            session = runtime.repository.get(sid)
            runtime.jobs.create(sid, session.get('project_id'), session['thread_id'],
                                '这份教材帮我解析并保存到知识库', 'drawer-fixture')
            service = WebService(runtime)
            service.start()
            try:
                p = self.page
                p.goto(service.url)
                expect(p.locator('#task-recovery-toggle')).to_be_visible()
                expect(p.locator('#task-recovery')).to_be_hidden()
                p.locator('#task-recovery-toggle').hover()
                p.get_by_role('button', name='修改后重跑', exact=True).click()
                expect(p.locator('#message-input')).to_have_value('这份教材帮我解析并保存到知识库')
                expect(p.get_by_role('button', name='取消选择', exact=True)).to_be_visible()
                p.get_by_role('button', name='取消选择', exact=True).click()
                p.locator('#message-input').click()
                expect(p.locator('#task-recovery')).to_be_hidden()
                expect(p.locator('.attachment-input-help')).to_have_count(0)
                p.screenshot(path=str(reports / 'task_recovery_drawer/local-page.png'))
            finally:
                p.goto('about:blank')
                service.stop()


if __name__ == '__main__':
    unittest.main()
