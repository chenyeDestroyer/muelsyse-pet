"""桌宠共用的 FastAPI/Uvicorn 启动器，仅绑定本机地址。"""
from contextlib import suppress
from pathlib import Path
import secrets
import socket
import time
from threading import BoundedSemaphore, Event, RLock, Thread
from urllib.parse import urlencode

import uvicorn

from asset_service import PrtsAssetService
from pet_config import PROJECT_DIR
from text_attachments import MAX_TOTAL_BYTES
from image_limits import image_max_bytes
from voice_assets import VoiceAssetService
from voice_config import VoiceConfigStore
from voice_service import VoiceService
from web_api.app import create_app


class WebService:
    """保留桌宠的启停接口；.app 是实际处理全部 HTTP 路由的 FastAPI。"""
    MAX_JSON_BYTES = 65536
    MAX_IMPORT_BYTES = 1024 * 1024
    STATIC_FILES = {
        'index.html', 'app.js', 'rpc-client.js', 'trace-view.js', 'task-recovery.js', 'session-sidebar.js', 'pet-assets.js',
        'context-inspector.js', 'context-inspector.css', 'app-navigation.js', 'project-skills.js', 'project-mcp.js',
        'companion-settings.js', 'styles.css', 'favicon.ico', 'study.html', 'study.css', 'study.js',
        'study-choices.css', 'learning-route.js', 'learning-route.css',
        'voice-settings.js', 'voice-settings.css', 'mathjax-config.js',
        'vendor/marked.umd.js', 'vendor/mathjax-tex-svg.js', 'harness.html', 'harness.css', 'harness.js', 'shared-library.js', 'run-view.js',
    }

    @property
    def MAX_CHAT_BYTES(self):
        # Base64 约增加三分之一；图片设置热更新后，请求体限额也随之变化。
        return (image_max_bytes() + MAX_TOTAL_BYTES) * 4 // 3 + self.MAX_JSON_BYTES

    def __init__(self, runtime, assets_dir=None, port=0, *, desktop_mode=False):
        self.runtime = runtime
        self.assets_dir = Path(assets_dir or PROJECT_DIR / 'web').resolve()
        project = Path(getattr(runtime._settings(), 'project_dir', PROJECT_DIR)).resolve()
        self.assets = PrtsAssetService(project / 'assets' / 'operators')
        self.voice_store = VoiceConfigStore(project)
        self.voice_service = VoiceService(self.voice_store)
        self.voice_assets = VoiceAssetService(project / 'assets' / 'voices')
        self._cookie = secrets.token_urlsafe(32)
        self.desktop_mode = desktop_mode
        self._rpc_internal = secrets.token_urlsafe(32)
        self._stop = Event()
        self._streams = BoundedSemaphore(8)
        self._lifecycle = RLock()
        self._thread = None
        self._startup_error = None
        self._socket = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        try:
            if hasattr(socket, 'SO_EXCLUSIVEADDRUSE'):
                self._socket.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
            # 先绑定来确定 port=0 的真实端口，Host/Origin 校验也使用这个端口。
            self._socket.bind(('127.0.0.1', int(port)))
            self._port = self._socket.getsockname()[1]
            self.app = create_app(self)
            config = uvicorn.Config(self.app, host='127.0.0.1', port=self._port,
                loop='asyncio', http='h11', ws='websockets-sansio', ws_max_size=self.MAX_CHAT_BYTES + 65536, lifespan='on',
                proxy_headers=False, access_log=False, log_config=None, log_level='critical',
                timeout_keep_alive=5, timeout_graceful_shutdown=3)
            self._server = uvicorn.Server(config)
        except BaseException:
            self._socket.close()
            raise

    @property
    def port(self):
        return self._port

    @property
    def url(self):
        return f'http://127.0.0.1:{self.port}/'

    def chat_url(self, session_id=None, *, settings=False):
        target = ''
        if session_id is not None:
            self.runtime.repository.get(session_id)
            target = '?' + urlencode({'session': session_id})
        return self.url + target + ('#settings' if settings else '')

    def _serve(self):
        try:
            self._server.run(sockets=[self._socket])
        except BaseException as error:
            self._startup_error = error
        finally:
            self._socket.close()

    def start(self):
        with self._lifecycle:
            return self._start_locked()

    def _start_locked(self):
        if self._stop.is_set():
            raise OSError('本机网页服务已关闭，请创建新的服务实例')
        if self._thread is None:
            self._thread = Thread(target=self._serve, name='pet-fastapi', daemon=True)
            self._thread.start()
        deadline = time.monotonic() + 10
        while not self._server.started:
            if not self._thread.is_alive() or time.monotonic() >= deadline:
                self.stop()
                raise OSError('本机 FastAPI 服务启动失败') from self._startup_error
            time.sleep(0.01)
        return self.url

    def stop(self):
        with self._lifecycle:
            self._stop_locked()

    def _stop_locked(self):
        self._stop.set()  # 先结束 SSE 生成器，再等待 ASGI 服务退出。
        self._server.should_exit = True
        if self._thread is not None:
            self._thread.join(5)
            if self._thread.is_alive():
                self._server.force_exit = True
                self._thread.join(1)
        with suppress(OSError):
            self._socket.close()
