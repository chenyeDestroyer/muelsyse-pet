"""单独运行应用窗口；--demo 使用临时数据和离线示例，--headless 供传输测试。"""

import argparse
import tempfile
import time
from pathlib import Path


def main():
    from settings_store import SettingsStore, load_settings_environment
    from session_repository import SessionRepository
    from app_runtime import AppRuntime, demo_runner
    from web_server import WebService
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--port', type=int, default=0)
    parser.add_argument('--demo', action='store_true')
    parser.add_argument('--headless', action='store_true', help='只启动兼容测试服务，不显示窗口')
    args = parser.parse_args()
    scratch = tempfile.TemporaryDirectory(prefix='muelsyse-preview-') if args.demo else None
    if scratch:
        root = Path(scratch.name)
        runtime = AppRuntime(repository=SessionRepository(root / 'sessions.sqlite', 'preview'),
                             runner=demo_runner, settings=SettingsStore(project_dir=root))
        runtime.harness.root = root / 'harness'
    else:
        load_settings_environment()
        runtime = AppRuntime()
    service = WebService(runtime, port=args.port, desktop_mode=not args.headless)
    service.start()
    print('离线界面示例（不连接模型）' if args.demo else '仅本机访问', flush=True)
    print(service.url, flush=True)
    try:
        if args.headless:
            while True:time.sleep(0.3)
        else:
            from ui.application_window import run_standalone
            run_standalone(service.url,service._cookie,workspace_pages=True)
    except KeyboardInterrupt:
        pass
    finally:
        service.stop()
        if scratch:
            scratch.cleanup()


if __name__ == '__main__':
    main()
