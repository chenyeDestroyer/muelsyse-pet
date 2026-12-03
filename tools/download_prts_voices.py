"""明确指定 --download 才联网下载；也可只核对现有语音包完整性。"""

import argparse
import json
from pathlib import Path
import sys
import time

PROJECT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(PROJECT))
from voice_assets import VoiceAssetService, validate_voice_wav


def wait_task(service, task_id):
    last = None
    try:
        while True:
            task = service.status(task_id)
            message = (task['progress'], task['message'])
            if message != last:
                print(f"[{task['name']}] {task['progress']:3d}% {task['message']}", flush=True)
                last = message
            if task['status'] != 'running':
                return task
            time.sleep(0.2)
    except KeyboardInterrupt:
        service.cancel(task_id)
        raise


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--download', action='store_true', help='下载指定角色的全部中文语音，包含中文时装版本')
    parser.add_argument('--operator', action='append', dest='operators', help='准确的 PRTS 中文角色名；可重复传入')
    parser.add_argument('--root', type=Path, default=PROJECT / 'assets' / 'voices')
    parser.add_argument('--report', type=Path, default=PROJECT / 'data' / 'qa' / 'lesson48' / 'prts_voice_download.json')
    args = parser.parse_args()
    service = VoiceAssetService(args.root)
    report = {'download_requested': args.download, 'tasks': [], 'packs': [], 'files': 0,
              'bytes': 0, 'verification_errors': []}
    if args.download:
        for operator in args.operators or ['予愿安洁莉娜', '缪尔赛思', '塑心']:
            task = wait_task(service, service.start(operator, languages=['zh']))
            report['tasks'].append(task)
    for pack in service.list_packs():
        summary = {**pack, 'valid_files': 0, 'bytes': 0, 'errors': []}
        for track in service.tracks(pack['id'])['tracks']:
            try:
                path = service.resolve_track(pack['id'], track['id'])
                meta = validate_voice_wav(path)
                if meta['sha256'] != track.get('sha256'):
                    raise ValueError('SHA256 与安装清单不一致')
                summary['valid_files'] += 1
                summary['bytes'] += meta['bytes']
            except Exception as error:
                failure = {'pack': pack['id'], 'track': track['id'], 'error': str(error)[:160]}
                summary['errors'].append(failure)
                report['verification_errors'].append(failure)
        report['packs'].append(summary)
        report['files'] += summary['valid_files']
        report['bytes'] += summary['bytes']
    args.report.parent.mkdir(parents=True, exist_ok=True)
    args.report.write_text(json.dumps(report, ensure_ascii=False, indent=2), 'utf-8')
    print(json.dumps({'files': report['files'], 'bytes': report['bytes'],
                      'packs': len(report['packs']), 'verification_errors': len(report['verification_errors']),
                      'task_status': [task['status'] for task in report['tasks']],
                      'report': str(args.report)}, ensure_ascii=False), flush=True)
    return 1 if report['verification_errors'] or any(t['status'] != 'complete' for t in report['tasks']) else 0


if __name__ == '__main__':
    raise SystemExit(main())
