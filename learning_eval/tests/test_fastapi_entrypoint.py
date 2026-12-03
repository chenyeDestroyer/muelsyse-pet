"""启动契约测试：替身代替服务和运行时，不加载真实设置或建立网络连接。"""
from contextlib import redirect_stdout
from io import StringIO
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch
import unittest

import web_main


class DemoEntrypointTests(unittest.TestCase):
    def run_demo(self):
        runtime = SimpleNamespace(harness=SimpleNamespace(root=Path('unisolated')))
        runtime_factory = Mock(return_value=runtime)
        service = Mock(url='http://127.0.0.1:12345/')
        service_factory = Mock(return_value=service)
        with patch.dict('sys.modules', {'web_server': SimpleNamespace(WebService=service_factory)}), \
                patch('sys.argv', ['web_main.py', '--demo', '--headless', '--port', '12345']), \
                patch('app_runtime.AppRuntime', runtime_factory), \
                patch('settings_store.load_settings_environment') as load_environment, \
                patch('web_main.time.sleep', side_effect=KeyboardInterrupt), redirect_stdout(StringIO()):
            web_main.main()
        return runtime, runtime_factory, service, service_factory, load_environment

    def test_offline_demo_does_not_load_real_environment(self):
        *_, loader = self.run_demo()
        loader.assert_not_called()

    def test_demo_harness_is_in_the_same_temporary_workspace(self):
        runtime, factory, service, service_factory, _ = self.run_demo()
        temporary_root = Path(factory.call_args.kwargs['settings'].project_dir)
        self.assertEqual(runtime.harness.root, temporary_root / 'harness')
        service_factory.assert_called_once_with(runtime, port=12345, desktop_mode=False)
        service.start.assert_called_once()
        service.stop.assert_called_once()


if __name__ == '__main__':
    unittest.main()
