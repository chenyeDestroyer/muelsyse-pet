"""桌面快捷方式入口：固定正式解释器，隐藏控制台，将启动诊断保存在本地。"""
import ctypes
import os
from pathlib import Path
import subprocess


def main():
    """输入无；启动桌宠和独立应用窗口，后台服务与窗口共用生命周期。"""
    root = Path(__file__).resolve().parent
    python = root / '.venv-deepagents' / 'Scripts' / 'python.exe'
    if not python.exists():
        ctypes.windll.user32.MessageBoxW(0, '缺少 .venv-deepagents 环境，请先按 README 安装。', '伙伴启动失败', 16)
        return
    logs = root / 'data' / 'logs'
    logs.mkdir(parents=True, exist_ok=True)
    environment = dict(os.environ, PYTHONUTF8='1', PYTHONUNBUFFERED='1', PET_AGENT_BACKEND='harness')
    with (logs/'desktop-startup.log').open('ab') as output:
        subprocess.Popen([str(python), '-X', 'utf8', '-u', str(root/'main.py')],
                         cwd=root, env=environment, stdout=output, stderr=output,
                         creationflags=subprocess.CREATE_NO_WINDOW)


if __name__ == '__main__':
    main()
