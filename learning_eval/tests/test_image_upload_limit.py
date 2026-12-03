"""图片限额：合成有效PNG、临时存储与真实网页；不调用模型。"""
import base64
from contextlib import ExitStack
from functools import lru_cache
from io import BytesIO
import os
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from .rpc_browser_support import expect_rpc_response
from unittest.mock import patch

from PIL import Image


@lru_cache(maxsize=1)
def large_png():
    image=Image.frombytes('RGB',(1200,1200),os.urandom(1200*1200*3))
    output=BytesIO();image.save(output,format='PNG',compress_level=0)
    value=output.getvalue();assert 3*1024*1024<len(value)<5*1024*1024
    return value


@lru_cache(maxsize=1)
def high_resolution_png():
    output=BytesIO()
    with Image.new('RGB',(4000,4000),'white') as image:
        image.save(output,format='PNG')
    return output.getvalue()


class ImageLimitTests(unittest.TestCase):
    def setUp(self):
        self.temp=TemporaryDirectory(dir=Path(__file__).resolve().parents[1]/'reports')
        self.addCleanup(self.temp.cleanup);self.root=Path(self.temp.name)

    def test_setting_default_range_and_live_save(self):
        from settings_store import SettingsStore
        with patch('settings_store.PROJECT_DIR',self.root),patch.dict(os.environ,{},clear=True):
            store=SettingsStore(self.root)
            fields={f['key']:f for f in store.public()['fields']}
            self.assertIn('PET_IMAGE_MAX_MB',fields,'图片上限尚未成为网页设置')
            self.assertEqual(fields['PET_IMAGE_MAX_MB']['value'],50)
            self.assertFalse(fields['PET_IMAGE_MAX_MB']['restart'])
            saved=store.save({'values':{'PET_IMAGE_MAX_MB':6}})
            self.assertFalse(saved['restart_required']);self.assertEqual(os.environ['PET_IMAGE_MAX_MB'],'6')
            for value in (0,51,3.5,True):
                with self.subTest(value=value),self.assertRaises(ValueError):store.save({'values':{'PET_IMAGE_MAX_MB':value}})
            self.assertEqual(next(f for f in SettingsStore(self.root).public()['fields'] if f['key']=='PET_IMAGE_MAX_MB')['value'],6)

    def test_backend_accepts_large_image_and_uses_changed_limit(self):
        from vision_service import save_image,image_file
        encoded=base64.b64encode(large_png()).decode('ascii')
        with patch('vision_service.IMAGE_DIR',self.root/'images'),patch.dict(os.environ,{},clear=True):
            identifier=save_image(encoded,'u','s')
            self.assertTrue(image_file('u','s',identifier).is_file())
            os.environ['PET_IMAGE_MAX_MB']='3'
            with self.assertRaisesRegex(ValueError,'3'):save_image(encoded,'u','s')
            os.environ['PET_IMAGE_MAX_MB']='6'
            self.assertTrue(image_file('u','s',save_image(encoded,'u','s')).is_file())

    def test_desktop_file_and_draft_share_live_limit(self):
        from ui.composer_attachments import AttachmentDraft
        target=self.root/'large.png';target.write_bytes(large_png())
        with patch.dict(os.environ,{'PET_IMAGE_MAX_MB':'6'}):
            draft=AttachmentDraft();draft.add_file(target)
            self.assertEqual(len(draft.items),1)
            os.environ['PET_IMAGE_MAX_MB']='3'
            with self.assertRaisesRegex(ValueError,'3'):AttachmentDraft().add_file(target)
            self.assertEqual(len(draft.items),1)

    def test_http_body_cap_tracks_runtime_image_limit(self):
        from web_server import WebService
        from text_attachments import MAX_TOTAL_BYTES
        service=object.__new__(WebService)
        for value in (3,10,50):
            with patch.dict(os.environ,{'PET_IMAGE_MAX_MB':str(value)}):
                self.assertEqual(service.MAX_CHAT_BYTES,(value*1024*1024+MAX_TOTAL_BYTES)*4//3+65536)

    def test_large_screenshot_now_accepted_and_normalized(self):
        from vision_service import save_image,image_file
        from ui.composer_attachments import AttachmentDraft
        with patch('vision_service.IMAGE_DIR',self.root/'images'),patch.dict(os.environ,{'PET_IMAGE_MAX_MB':'50'}):
            path=self.root/'screenshot.png';path.write_bytes(high_resolution_png())
            draft=AttachmentDraft();draft.add_file(path)
            self.assertEqual(len(draft.items),1)
            identifier=save_image(base64.b64encode(high_resolution_png()).decode(),'u','s')
            with Image.open(image_file('u','s',identifier)) as normalized:
                self.assertEqual(normalized.size,(1600,1600))

    def test_desktop_clipboard_entry_accepts_high_resolution_image(self):
        from types import SimpleNamespace
        from PySide6.QtGui import QImage
        from ui.pet_composer import PetComposer
        from ui.composer_attachments import AttachmentDraft
        errors=[];updates=[]
        composer=SimpleNamespace(attachment_draft=AttachmentDraft(),set_error=errors.append,
                                 _attachments_updated=lambda:updates.append(True))
        image=QImage.fromData(high_resolution_png())
        with patch.dict(os.environ,{'PET_IMAGE_MAX_MB':'50'}):
            PetComposer.import_clipboard_image(composer,image)
        self.assertEqual(len(composer.attachment_draft.items),1)
        self.assertEqual(errors,['']);self.assertEqual(updates,[True])

    def test_pixel_upper_boundary_checked_before_decoding(self):
        # 只改PNG头尺寸并修正CRC，测试超限提前拦截，无需分配超大位图。
        import struct,zlib
        from vision_service import save_image
        from ui.composer_attachments import _check_image
        output=BytesIO();Image.new('RGB',(1,1)).save(output,format='PNG')
        data=bytearray(output.getvalue())
        data[16:24]=struct.pack('>II',10000,6001)
        data[29:33]=struct.pack('>I',zlib.crc32(data[12:29]) & 0xffffffff)
        with patch.dict(os.environ,{'PET_IMAGE_MAX_MB':'50'}):
            with self.assertRaisesRegex(ValueError,'6000 万'):
                save_image(base64.b64encode(data).decode(),'u','s')
            with self.assertRaisesRegex(ValueError,'6000 万'):_check_image(bytes(data))


class ImageToolLimitTests(unittest.IsolatedAsyncioTestCase):
    async def test_vision_tool_uses_same_limit_and_webp_mime(self):
        from companion_harness.workspace import ProjectWorkspace
        from agent_core.tools import build_tools
        from langchain_core.messages import AIMessage
        class Vision:
            calls=0
            async def ainvoke(self,messages):self.calls+=1;self.messages=messages;return AIMessage(content='固定识图结果')
        with TemporaryDirectory(dir=Path(__file__).resolve().parents[1]/'reports') as folder:
            ws=ProjectWorkspace(Path(folder)/'work','u','p','t');vision=Vision()
            filename=ws.import_attachment('large.png',large_png())['filename']
            tools=build_tools(ws,vision_model=vision)
            tool=next(t for group in tools.values() for t in group if t.name=='inspect_image')
            with patch.dict(os.environ,{'PET_IMAGE_MAX_MB':'6'}):
                result=await tool.ainvoke({'filename':filename,'question':'图中有什么？'})
                self.assertEqual(result['answer'],'固定识图结果')
                os.environ['PET_IMAGE_MAX_MB']='3'
                with self.assertRaisesRegex(ValueError,'3'):await tool.ainvoke({'filename':filename,'question':'图中有什么？'})
            self.assertEqual(vision.calls,1)
            output=BytesIO();Image.new('RGB',(10,10)).save(output,format='WEBP')
            filename=ws.import_attachment('small.webp',output.getvalue())['filename']
            await tool.ainvoke({'filename':filename,'question':'图中有什么？'})
            self.assertTrue(vision.messages[1].content[1]['image_url']['url'].startswith('data:image/webp;base64,'))


class ImageLimitBrowserTests(unittest.TestCase):
    def test_web_settings_live_limit_and_preview_survive_reload(self):
        from playwright.sync_api import sync_playwright,expect
        from app_runtime import AppRuntime
        from settings_store import SettingsStore
        from session_repository import SessionRepository
        from web_server import WebService
        with ExitStack() as stack:
            folder=stack.enter_context(TemporaryDirectory(dir=Path(__file__).resolve().parents[1]/'reports'))
            root=Path(folder)
            stack.enter_context(patch('settings_store.PROJECT_DIR',root))
            stack.enter_context(patch('vision_service.IMAGE_DIR',root/'images'))
            for name in ('pet_config.load_dotenv','execution_engine.load_dotenv','session_repository.load_dotenv'):
                stack.enter_context(patch(name,return_value=False))
            stack.enter_context(patch.dict(os.environ,{'PET_IMAGE_MAX_MB':'10'}))
            runtime=AppRuntime(SessionRepository(root/'sessions.sqlite','u'),settings=SettingsStore(root),
                runner=lambda *args,**kwargs:{'answer':'ok','status':'completed'})
            runtime.harness.root=root/'harness'
            service=WebService(runtime);service.start();stack.callback(service.stop)
            playwright=stack.enter_context(sync_playwright());browser=playwright.chromium.launch(headless=True);stack.callback(browser.close)
            page=browser.new_page();page.goto(service.url)
            expect(page.locator('#send-button')).to_be_visible()
            # 浏览器收到剪贴板图片后的真实事件链；不读写系统剪贴板。
            page.locator('#message-input').evaluate('''(input,encoded)=>{
                const bytes=Uint8Array.from(atob(encoded),c=>c.charCodeAt(0));
                const data=new DataTransfer();data.items.add(new File([bytes],'截图.png',{type:'image/png'}));
                input.dispatchEvent(new ClipboardEvent('paste',{clipboardData:data,bubbles:true,cancelable:true}));
            }''',base64.b64encode(high_resolution_png()).decode('ascii'))
            expect(page.locator('#image-preview')).to_be_visible()
            page.locator('#message-input').fill('测试1600万像素截图')
            with expect_rpc_response(page) as pasted:
                page.locator('#send-button').click()
            self.assertEqual(pasted.value.status,202)
            self.assertTrue(runtime.wait_idle(10))
            expect(page.locator('#image-preview')).not_to_be_visible()
            file={'name':'large.png','mimeType':'image/png','buffer':large_png()}
            page.locator('#image-input').set_input_files(file)
            expect(page.locator('#image-preview')).to_be_visible()
            page.locator('#remove-image').click()
            for limit in (3,6):
                page.locator('nav.app-rail [data-page="settings"]').click()
                page.locator('[data-tab="图片上传"]').click()
                page.locator('#setting-PET_IMAGE_MAX_MB').fill(str(limit))
                page.locator('#save-settings').click()
                expect(page.locator('#settings-dialog')).not_to_be_visible()
                page.locator('#image-input').set_input_files(file)
                if limit==3:
                    expect(page.locator('#image-preview')).not_to_be_visible()
                    expect(page.locator('#toast-region')).to_contain_text('3 MB')
                    rejected=page.request.post(service.url+'api/chat',headers={'X-Pet-Request':'1'},data={
                        'session_id':runtime.active_session_id,'message':'测试超限图片',
                        'image':{'content_base64':base64.b64encode(large_png()).decode('ascii')}})
                    self.assertEqual(rejected.status,400)
                    self.assertIn('3 MB',rejected.json()['error'])
                else:expect(page.locator('#image-preview')).to_be_visible()
                self.assertEqual(service.MAX_CHAT_BYTES,(limit*1024*1024+32*1024*1024)*4//3+65536)
            page.reload();page.locator('#image-input').set_input_files(file)
            expect(page.locator('#image-preview')).to_be_visible()
            page.locator('#attach-image').click();expect(page.locator('#attachment-menu')).to_be_visible()
            expect(page.locator('#attach-file')).to_be_visible()
            page.locator('#attach-image').click()
            page.locator('#message-input').fill('发送大于3MB的测试图片')
            with expect_rpc_response(page) as sent:
                page.locator('#send-button').click()
            self.assertEqual(sent.value.status,202)
            runtime._thread.join(timeout=10)
            self.assertFalse(runtime._thread.is_alive())
            user_message=next(row for row in runtime.repository.messages(runtime.active_session_id) if row['role']=='你')
            self.assertTrue(user_message['image_ref'])
            self.assertEqual(len(list((root/'images').rglob('*.png'))),2)  # 先粘贴高像素截图，再发送较大文件。


if __name__=='__main__':unittest.main()
