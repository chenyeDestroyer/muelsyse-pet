"""用户点击后启动独立原生目录选择器；不让模型获得任意目录浏览工具。"""
import json
import subprocess
import sys
import threading
from pathlib import Path

_LOCK = threading.Lock()


def choose_directory():
    """返回用户所选父目录或空字符串；独立进程避免 Web 线程操作 Tk 主循环。"""
    if not _LOCK.acquire(blocking=False):
        raise ValueError('已有文件夹选择窗口，请先完成或取消')
    try:
        process = subprocess.run(
            [sys.executable, '-m', 'companion_harness.folder_picker'],
            cwd=Path(__file__).resolve().parents[1], capture_output=True, text=True,
            encoding='utf-8', timeout=120,
            creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0))
        if process.returncode:
            raise ValueError('无法打开目录选择器，请在保存位置输入框粘贴绝对路径')
        return json.loads(process.stdout)['parent_dir']
    except (subprocess.TimeoutExpired, OSError, json.JSONDecodeError, KeyError) as exc:
        raise ValueError('目录选择未完成，请重试或手动填写路径') from exc
    finally:
        _LOCK.release()


if __name__ == '__main__':
    import tkinter as tk
    from tkinter import filedialog
    window = tk.Tk()
    window.withdraw()
    window.attributes('-topmost', True)
    try:
        selected = filedialog.askdirectory(parent=window, title='选择项目保存的父文件夹', mustexist=True)
        print(json.dumps({'parent_dir': selected}, ensure_ascii=True))
    finally:
        window.destroy()
