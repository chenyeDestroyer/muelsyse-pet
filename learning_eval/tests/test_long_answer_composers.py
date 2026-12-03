"""真实输入控件区分本人作答和主动添加的附件；只使用本机服务、离线回包。"""
from pathlib import Path
import os
import unittest

ROOT = Path(__file__).resolve().parents[2]


def answer_material():
    return '    第一行缩进\n' + '手写观察。' * 2800 + '\n全文尾标🪶\t\n'


class AnswerComposerTests(unittest.TestCase):
    def test_qt_pasted_text_is_submitted_verbatim_or_explicitly_staged_as_a_file(self):
        os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')
        from PySide6.QtCore import QMimeData
        from PySide6.QtWidgets import QApplication, QWidget
        from ui.pet_composer import PetComposer

        app = QApplication.instance() or QApplication([])
        pet = QWidget()
        composer = PetComposer(pet)
        self.addCleanup(pet.close)
        text = answer_material()
        mime = QMimeData()
        mime.setText(text)
        submitted = []
        composer.submitted.connect(submitted.append)
        composer.input.insertFromMimeData(mime)
        self.assertEqual(composer.snapshot_draft(), {'text': text, 'items': ()})
        composer.send_message()
        self.assertEqual(submitted, [text])

        self.assertIn('作为 TXT 附件', composer.text_action.text())
        composer.text_action.trigger()
        app.processEvents()
        staged = composer.snapshot_draft()
        self.assertEqual(staged['text'], '')
        self.assertEqual([item.data for item in staged['items']], [text.encode('utf-8')])
        self.assertEqual(submitted, [text])  # 菜单选择只准备附件，须再次发送。
        composer.remove_attachment(staged['items'][0].id)
        self.assertEqual(composer.snapshot_draft()['items'], ())

    def test_web_plain_paste_and_authorized_attachment_reach_runtime_sqlite_separately(self):
        from playwright.sync_api import sync_playwright, expect
        from learning_eval.tests import test_fastapi_web as fixtures
        fixture = fixtures.FastAPIWebTests()
        fixture.setUp()
        self.addCleanup(fixture.doCleanups)
        fixture.service.assets_dir = ROOT / 'web'
        fixture.service.start()
        fixture.started = True
        text = answer_material()
        with sync_playwright() as playwright:
            browser = playwright.chromium.launch(headless=True)
            try:
                page = browser.new_page()
                page.goto(fixture.service.url)
                box = page.locator('#message-input')
                expect(box).to_be_visible()
                # 合成剪贴板不接触用户的系统剪贴板。确认浏览器允许原生粘贴后，用 Chromium 输入。
                native = box.evaluate('''(box, text) => {
                    const data = new DataTransfer();
                    data.setData('text/plain', text);
                    return box.dispatchEvent(new ClipboardEvent('paste', {bubbles:true, cancelable:true, clipboardData:data}));
                }''', text)
                self.assertTrue(native)
                box.focus()
                page.keyboard.insert_text(text)
                self.assertEqual(box.input_value(), text)
                expect(page.locator('#text-file-preview')).to_be_hidden()
                page.locator('#send-button').click()
                expect(page.locator('.assistant-message').last).to_contain_text('处理完成')
                self.assertEqual(fixture.calls, [text])

                box.fill(text)
                page.locator('#attach-image').click()
                action = page.get_by_role('menuitem', name='将输入框全文作为 TXT 附件', exact=False)
                expect(action).to_contain_text('点击发送后提交附件')
                action.click()
                expect(page.locator('#text-file-preview')).to_be_visible()
                self.assertEqual(box.input_value(), '')
                self.assertEqual(fixture.calls, [text])
                box.fill('请读我选的文档。')
                page.locator('#send-button').click()
                expect(page.locator('.assistant-message')).to_have_count(2)
                self.assertTrue(fixture.runtime.wait_idle(10))
                db = fixture.runtime.repository
                users = [r for r in db.messages(fixture.session) if r['role'] == '你']
                self.assertEqual([(r['text'], len(r['attachments'])) for r in users],
                    [(text, 0), ('请读我选的文档。', 1)])
                file_id = users[1]['attachments'][0]['id']
                self.assertEqual(db.attachments(fixture.session, [file_id])[0]['content'], text)
            finally:
                browser.close()
