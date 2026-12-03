"""为现有 PRTS 包重取原时间轴；保留完整备份和原 WebM，不按重复帧裁剪。"""
import argparse
import json
from pathlib import Path
import shutil
import sys
from uuid import uuid4

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from asset_service import export_timeline_only, process_webm, install_pack


def rebuild(folder, operator, skin=None):
    target = (ROOT / 'assets' / 'operators' / folder).resolve()
    operators = (ROOT / 'assets' / 'operators').resolve()
    if target.parent != operators or not (target / 'manifest.json').is_file():
        raise ValueError('请选择 assets/operators 下已有的有效动画包文件夹。')
    work = ROOT / 'data' / 'asset_cache' / ('loop-seam-upgrade-' + uuid4().hex[:8]) / folder
    shutil.copytree(target, work / 'backup')
    shutil.copytree(target / 'webm', work / 'source')
    report = lambda percent, message: print(f'{folder} {percent}% {message}', flush=True)
    print(f'原包备份：{work / "backup"}', flush=True)
    # 只升级循环动作；交互和特殊动作仍完整保留原视频。
    info = export_timeline_only(operator, work / 'source', report, skin=skin,
                                actions=['Relax', 'Move', 'Sit', 'Sleep'])
    converted = process_webm(work / 'source', work / 'pack', report)
    install_pack(converted, operators, operator, report, folder_name=folder)
    result = {'folder': folder, 'operator': operator, 'skin': skin,
              'backup': str(work / 'backup'), 'timeline': info}
    (work / 'verification.json').write_text(json.dumps(result, ensure_ascii=False, indent=2),
                                           encoding='utf-8')
    print(json.dumps(result, ensure_ascii=False), flush=True)
    return result


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('folder', help='已有包的目录名称，不是路径')
    parser.add_argument('operator', help='PRTS 上的准确中文干员名称')
    parser.add_argument('--skin', default=None, help='准确时装名称；留空使用默认')
    args = parser.parse_args()
    rebuild(args.folder, args.operator, args.skin)
