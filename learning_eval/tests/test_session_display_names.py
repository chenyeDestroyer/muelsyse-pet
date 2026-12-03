"""显示名称与稳定ID分离：临时SQLite、真实本地网页、固定回答，不调用模型。"""
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Event
import unittest

ROOT = Path(__file__).resolve().parents[2]
REPORTS = ROOT / 'learning_eval/reports'


class SessionTitleTests(unittest.TestCase):
    def setUp(self):
        from session_repository import SessionRepository
        self.temp = TemporaryDirectory(dir=REPORTS)
        self.addCleanup(self.temp.cleanup)
        self.path = Path(self.temp.name) / 'sessions.sqlite'
        self.repo = SessionRepository(self.path, 'fixture')

    def test_first_question_names_session_and_later_questions_keep_it(self):
        s = self.repo.create()
        sid, thread = s['session_id'], s['thread_id']
        self.repo.append(sid, '缪缪', '欢迎')
        self.repo.append(sid, '你', '  如何理解\n 随机过程？  ')
        self.repo.append(sid, '你', '第二个问题')
        current = self.repo.get(sid)
        self.assertEqual(current['title'], '如何理解 随机过程？')
        self.assertEqual(current['thread_id'], thread)
        self.assertEqual(current['session_id'], sid)

    def test_manual_title_including_placeholder_is_not_overwritten(self):
        for title in ('概率论复习', '新会话'):
            s = self.repo.create(); sid = s['session_id']
            self.repo.rename(sid, title)
            self.repo.append(sid, '你', '我的第一个问题')
            self.repo.save_transcript(sid, [('你', '我的第一个问题'), ('缪缪', '答案')])
            self.assertEqual(self.repo.get(sid)['title'], title)

    def test_short_title_and_new_session_do_not_share_names(self):
        first, second = self.repo.create(), self.repo.create()
        self.repo.append(first['session_id'], '你', '长问题' * 60)
        self.assertEqual(len(self.repo.get(first['session_id'])['title']), 40)
        self.assertEqual(self.repo.get(second['session_id'])['title'], '新会话')

    def test_existing_schema_upgrades_without_changing_history_or_ids(self):
        from session_repository import SessionRepository
        s = self.repo.create('以前的自定义标题')
        self.repo.append(s['session_id'], '你', '保留原文')
        with self.repo.connect() as db:
            db.execute('ALTER TABLE sessions DROP COLUMN title_custom')
        upgraded = SessionRepository(self.path, 'fixture')
        self.assertEqual(upgraded.get(s['session_id'])['thread_id'], s['thread_id'])
        self.assertEqual(upgraded.get(s['session_id'])['title'], s['title'])
        self.assertEqual(upgraded.messages(s['session_id'])[0]['text'], '保留原文')


class DisplayNameBrowserTests(unittest.TestCase):
    def test_home_and_workbench_show_names_rename_and_auto_title_before_answer(self):
        from playwright.sync_api import sync_playwright, expect
        from app_runtime import AppRuntime
        from session_repository import SessionRepository
        from settings_store import SettingsStore
        from web_server import WebService
        with TemporaryDirectory(dir=REPORTS) as folder:
            root = Path(folder); release = Event()
            def runner(*args, **kwargs):
                release.wait(15)
                return {'answer': '用于测试的回答', 'status': 'completed'}
            repo = SessionRepository(root / 'sessions.sqlite', 'fixture')
            project = repo.create_project('概率论学习', parent_dir=str(root))
            session = repo.create(project_id=project['project_id'])
            runtime = AppRuntime(repo, runner=runner, settings=SettingsStore(root))
            runtime.harness.root = root / 'harness'
            runtime.set_active(session['session_id'])
            service = WebService(runtime); service.start()
            try:
                with sync_playwright() as p:
                    browser = p.chromium.launch(headless=True)
                    page = browser.new_page(viewport={'width': 1440, 'height': 960})
                    errors = []; page.on('pageerror', lambda e: errors.append(str(e)))
                    page.goto(service.url)
                    expect(page.locator('#session-project-name')).to_have_text('概率论学习')
                    page.locator('#message-input').fill('如何理解随机过程？')
                    page.locator('#send-button').click()
                    expect(page.locator('#session-title')).to_have_text('如何理解随机过程？')
                    self.assertTrue(runtime.busy, '标题应在模型完成前出现')
                    release.set(); self.assertTrue(runtime.wait_idle(10))
                    page.locator('#rename-current-session').click()
                    page.locator('#rename-input').fill('我的随机过程笔记')
                    page.locator('#rename-form').get_by_role('button', name='保存', exact=True).click()
                    expect(page.locator('#session-title')).to_have_text('我的随机过程笔记')
                    page.reload()
                    expect(page.locator('#session-title')).to_have_text('我的随机过程笔记')
                    page.screenshot(path=str(REPORTS / 'session-names-home.png'))
                    page.goto(service.url + 'harness.html?session=' + session['session_id'])
                    expect(page.locator('#scope')).to_contain_text('概率论学习 · 我的随机过程笔记')
                    for internal in (project['project_id'], session['thread_id'], 'deepagents'):
                        self.assertNotIn(internal, page.locator('#scope').inner_text())
                    page.locator('#rename-session').click()
                    page.locator('#session-name-input').fill('第一章复习')
                    page.locator('#session-name-form button[type=submit]').click()
                    expect(page.locator('#scope')).to_contain_text('第一章复习')
                    expect(page.locator('#back-chat')).to_have_attribute('href', '/?session=' + session['session_id'])
                    page.screenshot(path=str(REPORTS / 'session-names-workbench.png'))
                    self.assertEqual(repo.get(session['session_id'])['thread_id'], session['thread_id'])
                    self.assertEqual(repo.get(session['session_id'])['project_id'], project['project_id'])
                    self.assertEqual(errors, [])
                    browser.close()
            finally:
                release.set(); runtime.wait_idle(15); service.stop()


if __name__ == '__main__':
    unittest.main()
