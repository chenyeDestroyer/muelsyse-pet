"""Qt WebEngine 原生窗口验收；临时业务库和固定回答，无真实模型费用。"""
from pathlib import Path
import time
import unittest
from PySide6.QtWidgets import QApplication
from ui.application_window import ApplicationHost
from learning_eval.tests import test_fastapi_web as fixtures


class NativeApplicationTests(unittest.TestCase):
    def test_native_window_bootstrap_and_chat(self):
        app=QApplication.instance() or QApplication([])
        fixture=fixtures.FastAPIWebTests();fixture.setUp()
        self.addCleanup(fixture.doCleanups)
        fixture.service.assets_dir=Path(__file__).resolve().parents[2]/'web'
        fixture.service.desktop_mode=True
        fixture.service.start();fixture.started=True
        host=ApplicationHost(fixture.service.url,fixture.service._cookie,keep_alive=False)
        self.addCleanup(host.close)
        host.open()
        result=[]
        ready=[]
        deadline=time.monotonic()+20
        injected=False
        while time.monotonic()<deadline:
            app.processEvents()
            if not injected and host.primary.view.url().toString()==fixture.service.url:
                # Wait for the deferred shared transport, then use the real DOM form.
                host.primary.view.page().runJavaScript("typeof PetRPC !== 'undefined' && document.readyState === 'complete'",lambda value:ready.append(value))
                if any(ready):
                    injected=True;result.clear()
                    host.primary.view.page().runJavaScript("""(() => {
                        const input=document.querySelector('#message-input');input.value='原生窗口离线测试';
                        input.dispatchEvent(new Event('input',{bubbles:true}));
                        const timer=setInterval(()=>{const button=document.querySelector('#send-button');
                          if(!button.disabled){clearInterval(timer);button.click();}},100);
                    })()""")
            if injected:
                host.primary.view.page().runJavaScript("document.body.innerText.includes('处理完成')",lambda value:result.append(value))
                if any(result):break
            time.sleep(.05)
        self.assertTrue(any(result), '原生窗口应收到并展示 RPC 回答')
        self.assertEqual(fixture.calls,['原生窗口离线测试'])
        paint_until=time.monotonic()+.8
        while time.monotonic()<paint_until:app.processEvents();time.sleep(.03)
        screenshot=Path(__file__).resolve().parents[1]/'reports'/'desktop_rpc_native.png'
        self.assertTrue(host.primary.grab().save(str(screenshot)))
        host.close()
        for window in host.windows:window.view.setPage(None);window.deleteLater()
        app.processEvents()


if __name__=='__main__':unittest.main()
