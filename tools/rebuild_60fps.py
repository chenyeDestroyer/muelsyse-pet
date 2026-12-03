"""用已有 WebM 重建安装目录内的动画包，无需联网；原包会先备份。"""
from pathlib import Path
import shutil
import sys
from uuid import uuid4

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from asset_service import process_webm, install_pack
from ui.ark_pack_adapter import load_ark_pack


def main():
    operators = ROOT / 'assets' / 'operators'
    work = ROOT / 'data' / 'asset_cache' / ('60fps-upgrade-' + uuid4().hex[:8])
    for target in sorted(operators.iterdir()):
        if not target.is_dir() or not (target / 'manifest.json').is_file():
            continue
        if load_ark_pack(target).fps == 60:
            print(f'跳过已是 60 FPS 的包：{target.name}', flush=True)
            continue
        source = target / 'webm'
        if not source.is_dir() or not any(source.glob('*.webm')):
            print(f'缺少原视频，未修改：{target.name}', flush=True)
            continue
        task = work / target.name
        shutil.copytree(target, task / 'backup')
        log = lambda percent, message: print(f'{target.name} {percent}% {message}', flush=True)
        # 转换完成并通过安装校验后，才替换正在使用的目录。
        converted = process_webm(source, task / 'pack', log)
        install_pack(converted, operators, target.name, log, folder_name=target.name)
        print(f'完成：{target}; 备份：{task / "backup"}', flush=True)


if __name__ == '__main__':
    main()
