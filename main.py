"""桌宠启动入口。显示组件位于 ui/，模型与业务模块保持独立。"""

import argparse
import os
import sys
from pathlib import Path
from PySide6.QtWidgets import QApplication
from ui.desktop_pet import DesktopPet, DEFAULT_IMAGE, PET_HEIGHT
# 保留旧导入位置，既有教学代码和测试仍能 from main import ChatWindow。
from ui.chat_window import ChatWindow
from ui.speech_bubble import SpeechBubble
from ui.theme import configure_ui_font
from ui.application_window import ApplicationHost, activate_existing, configure_web_rendering


def main():
    from settings_store import load_settings_environment
    from character_profile import get_character
    from app_runtime import AppRuntime
    from web_server import WebService
    load_settings_environment()
    character = get_character()
    parser = argparse.ArgumentParser(description=__doc__)
    configured_image = Path(character.get('avatar') or DEFAULT_IMAGE).expanduser()
    if not configured_image.is_absolute():
        configured_image = Path(__file__).resolve().parent / configured_image
    parser.add_argument("--image", type=Path, default=configured_image)
    parser.add_argument("--height", type=int, default=int(os.getenv('PET_HEIGHT', str(PET_HEIGHT))))
    parser.add_argument('--open-web', action='store_true', help='兼容旧快捷方式：打开应用窗口')
    parser.add_argument('--pet-only', action='store_true', help='仅显示桌宠，点击桌宠入口打开应用')
    args = parser.parse_args()
    rendering = configure_web_rendering()
    print(f'桌面网页渲染模式：{rendering}', flush=True)
    app = QApplication(sys.argv[:1])
    # 同一安装只启动一个正式进程；再次点击快捷方式唤醒已有应用窗口。
    from PySide6.QtCore import QLockFile
    import json
    runtime_dir = Path(__file__).resolve().parent / 'data'
    runtime_dir.mkdir(exist_ok=True)
    instance_lock = QLockFile(str(runtime_dir / 'companion.lock'))
    instance_lock.setStaleLockTime(0)
    address_file = runtime_dir / 'companion-address.json'
    if not instance_lock.tryLock(0):
        if not activate_existing(Path(__file__).resolve().parent):
            from PySide6.QtWidgets import QMessageBox
            QMessageBox.information(None, '已有应用在运行', '检测到已有进程。若正在运行旧版，请通过桌宠右键菜单退出，再重新启动以启用独立应用窗口。')
        return 0
    configure_ui_font(app)
    runtime = AppRuntime()
    service = None
    try:
        service = WebService(runtime, port=int(os.getenv('PET_WEB_PORT', '0')), desktop_mode=True)
        service.start()
        def open_evaluation():
            from PySide6.QtCore import QUrl
            from PySide6.QtGui import QDesktopServices
            guide = Path(__file__).resolve().parent / 'learning_eval' / 'PAIRED_HARBOR.md'
            QDesktopServices.openUrl(QUrl.fromLocalFile(str(guide)))
        shell = ApplicationHost(service.url, service._cookie, root=Path(__file__).resolve().parent, evaluation=open_evaluation)
        service.open_application = shell.open
        pet = DesktopPet(args.image, args.height, runtime=runtime, web_service=service)
    except (ValueError, OSError) as error:
        if service is not None:
            service.stop()
        parser.exit(1, f"{error}\n")
    app.setQuitOnLastWindowClosed(True)
    # Tool 窗口不一定计入“最后一个主窗口”，所以退出角色时明确结束应用。
    pet.closing.connect(app.quit)
    app.aboutToQuit.connect(service.stop)
    app.aboutToQuit.connect(shell.close)
    print('本地应用服务已启动（WebSocket / JSON-RPC 2.0）', flush=True)
    address_file.write_text(json.dumps({'pid':os.getpid(), 'url':service.url}), encoding='utf-8')
    pet.show()
    if not args.pet_only:
        shell.open()
    else:
        shell.primary.hide()
    # 窗口显示后延迟生成开场白；不会阻塞 Qt 事件循环。
    pet.start_opening_greeting()
    # 事件循环等待鼠标等事件，再调用上面的对应方法。
    return app.exec()


if __name__ == "__main__":
    sys.exit(main())
