"""Export a fresh source snapshot, without user data or the original Git history."""
import argparse
import hashlib
import json
from pathlib import Path
import re
import shutil
import subprocess

ROOT = Path(__file__).resolve().parents[1]
EXCLUDED = {'data', 'lab-data', 'lab-learning', '.git', '.secrets', '.vscode', '.idea'}
PATTERNS = [re.compile(rb'\b(?:sk-[A-Za-z0-9_-]{20,}|gh[pousr]_[A-Za-z0-9]{30,}|github_pat_[A-Za-z0-9_]{30,})'),
            re.compile(rb'-----BEGIN (?:RSA |EC |OPENSSH )?PRIVATE KEY-----')]


def allowed(path):
    p = Path(path)
    if any(part in EXCLUDED or part.startswith('.venv') or part == '__pycache__' for part in p.parts):
        return False
    if p.name == 'AGENTS.md' or p.suffix.lower() in {'.lnk', '.sqlite', '.db', '.log', '.pyc', '.pdf', '.docx', '.zip', '.pem', '.key', '.p12', '.pfx'}:
        return False
    if p.name in {'credentials.json', 'release-audit.json'} or p.name.startswith('service-account'):
        return False
    if path.startswith('assets/') and ('frames' in p.parts or 'webm' in p.parts or
            p.suffix.lower() in {'.wav', '.mp3', '.ogg', '.flac', '.webm', '.mp4'}):
        return False
    if p.name.startswith('.env') and p.name != '.env.example':
        return False
    if path.startswith(('docs/lessons/', 'docs/lesson ', 'learning_eval/reports/')):
        return False
    return True


def local_secrets():
    # Values stay in memory. Reports contain locations only, never matching values.
    values = set()
    from dotenv import dotenv_values
    for key, value in dotenv_values(ROOT / '.env').items():
        if value and len(value) >= 12 and re.search(r'KEY|TOKEN|SECRET|PASSWORD', key, re.I):
            values.add(value.encode())
    secrets_dir = ROOT / '.secrets'
    if secrets_dir.exists():
        for file in secrets_dir.rglob('*'):
            if file.is_file() and file.stat().st_size < 4096:
                value = file.read_bytes().strip()
                if len(value) >= 12:
                    values.add(value)
    # Saved application settings can override .env values.
    for file in (ROOT / 'data').glob('*settings*.json'):
        def visit(value, key=''):
            if isinstance(value, dict):
                for k, v in value.items(): visit(v, k)
            elif isinstance(value, str) and len(value) >= 12 and re.search(r'KEY|TOKEN|SECRET|PASSWORD', key, re.I):
                values.add(value.encode())
        visit(json.loads(file.read_text(encoding='utf-8')))
    return values


def export(output):
    output = output.resolve()
    if output.exists() or output == ROOT or ROOT in output.parents:
        raise ValueError('Output must be a new directory outside the source project')
    tracked = subprocess.check_output(['git', 'ls-files', '-z', '--cached', '--others', '--exclude-standard'], cwd=ROOT)
    files = sorted({p for p in tracked.decode('utf-8').split('\0') if p and allowed(p) and (ROOT / p).is_file()})
    secrets = local_secrets()
    findings, manifest = [], []
    for name in files:
        source = ROOT / name
        if source.is_symlink():
            findings.append({'path': name, 'reason': 'symlink requires review'})
            continue
        data = source.read_bytes()
        if any(value in data for value in secrets) or any(p.search(data) for p in PATTERNS):
            findings.append({'path': name, 'reason': 'possible credential; content redacted'})
        if len(data) > 50 * 1024 * 1024:
            findings.append({'path': name, 'reason': 'file exceeds release size limit'})
        manifest.append({'path': name, 'sha256': hashlib.sha256(data).hexdigest(), 'bytes': len(data)})
    if findings:
        print(json.dumps({'ok': False, 'findings': findings}, ensure_ascii=False, indent=2))
        raise SystemExit(1)
    output.mkdir(parents=True)
    for entry in manifest:
        target = output / entry['path']
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(ROOT / entry['path'], target)
        if hashlib.sha256(target.read_bytes()).hexdigest() != entry['sha256']:
            raise RuntimeError('Source changed during export: ' + entry['path'])
    report = {'ok': True, 'files': len(manifest), 'bytes': sum(e['bytes'] for e in manifest),
              'history_included': False, 'manifest': manifest}
    (output / 'release-audit.json').write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding='utf-8')
    print(json.dumps({k: v for k, v in report.items() if k != 'manifest'}))


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--output', required=True, type=Path)
    export(parser.parse_args().output)
