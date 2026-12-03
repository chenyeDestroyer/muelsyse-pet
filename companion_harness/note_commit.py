"""Deterministic Markdown target plus write-ahead intent and content proof."""
import hashlib
import os
from uuid import uuid4
from .jobs import JobConflict
from .document_errors import DocumentError


def digest(data):
    return hashlib.sha256(data).hexdigest()


def append_note_line(original, content):
    """Keep every existing byte and add the supplied fragment on a new line."""
    suffix = content.encode('utf-8')
    if not content.strip():
        raise DocumentError('business_rejected', '追加内容为空，请填写要新增的文字。', field='content', execution_state='not_started')
    if original in (b'', b'\xef\xbb\xbf') or original.endswith((b'\r', b'\n')) or suffix.startswith((b'\r', b'\n')):
        return original + suffix
    lf, cr = original.rfind(b'\n'), original.rfind(b'\r')
    separator = b'\r' if cr > lf else b'\r\n' if lf > 0 and cr == lf-1 else b'\n'
    return original + separator + suffix


def prepare_note_update(original, content, preserve_title=False):
    """仅在明确要求保留标题时处理一级标题；默认保持完整替换的历史语义。"""
    if not preserve_title:
        return content
    old=next((line for line in original.splitlines() if line.startswith('# ')),None)
    new=next((line for line in content.splitlines() if line.startswith('# ')),None)
    if old and new and old.strip()!=new.strip():
        raise DocumentError('note_title_conflict','请求保留原标题，但新正文含不同的一级标题；请核对用户意图。',
                            field='content',execution_state='not_started')
    return old+'\n\n'+content if old and not new else content


def commit_note(store, job_id, workspace, operation_id, arguments):
    action, title, content = arguments['action'], arguments['title'].strip(), arguments['content'].strip()
    append = arguments.get('append_only') is True
    if append and action != 'update':
        raise DocumentError('business_rejected', '追加要求已有笔记及其版本。', field='action', execution_state='not_started')
    if action not in ('create', 'update') or (action=='create' and not title) or not content:
        raise ValueError('笔记标题或正文无效')
    fingerprint = digest(__import__('json').dumps(arguments, sort_keys=True, ensure_ascii=False).encode())
    key = 'note:' + operation_id
    with workspace.lock:
        intent = store.load(job_id, key)
        if intent and intent['fingerprint'] != fingerprint:
            raise JobConflict('同一操作不能修改写入参数；请使用修改重跑')
        if not intent:
            note_id = ('task-' + digest((job_id + ':' + operation_id).encode())[:28]
                       if action == 'create' else arguments['note_id'])
            if action == 'update':
                note = workspace.notes.read(note_id)
                original = note.path.read_bytes()
                before = digest(original)
                if before != arguments['expected_version']:
                    raise DocumentError('version_conflict','笔记版本不匹配，尚未写入；请重新读取完整正文及版本，再确认需要的修改。',
                                        field='expected_version',execution_state='not_started')
                target = note.path
                if append:
                    raw = append_note_line(original, arguments['content'])
                else:
                    raw = prepare_note_update(note.content,content,arguments.get('preserve_title',False)).encode('utf-8')
            else:
                workspace.notes.root.mkdir(parents=True, exist_ok=True)
                target = workspace.notes.root / (note_id + '.md')
                before = None
                raw = f'# {title}\n\n{content}\n'.encode('utf-8')
            intent = dict(status='prepared', fingerprint=fingerprint, note_id=note_id,
                          target=str(target), before=before, expected=digest(raw), raw=raw.decode('utf-8'), title=title)
            store.put(job_id, key, intent)
        from pathlib import Path
        target = Path(intent['target'])
        if not target.resolve().is_relative_to(workspace.notes.root.resolve()):
            raise JobConflict('笔记目标不属于当前工作区')
        actual = digest(target.read_bytes()) if target.exists() else None
        if actual == intent['expected']:
            intent['status'] = 'committed'
            store.put(job_id, key, intent)
            return {'saved': True, 'note_id': intent['note_id'], 'title': intent['title'],
                    'operation_id': operation_id, 'version': actual}
        if intent['status'] == 'committed' or (intent['status'] == 'dispatched' and actual != intent['before']):
            raise JobConflict('笔记结果已变化或未知，停止自动重写，请核对成果')
        if intent['status'] == 'dispatched' and action == 'create' and actual is None:
            raise JobConflict('已派发保存但目标缺失，无法排除保存后被删除，请核对成果')
        if actual != intent['before']:
            raise JobConflict('笔记版本冲突，停止覆盖')
        intent['status'] = 'dispatched'
        store.put(job_id, key, intent)
        temporary = target.with_name(target.name + '.' + uuid4().hex + '.tmp')
        try:
            with temporary.open('xb') as stream:
                stream.write(intent['raw'].encode('utf-8'))
                stream.flush()
                os.fsync(stream.fileno())
            if action == 'create':
                if os.name == 'nt':
                    os.rename(temporary, target)  # Windows rename fails if target exists.
                else:
                    os.link(temporary, target)  # POSIX rename would overwrite, so use exclusive link.
            else:
                if digest(target.read_bytes()) != intent['before']:
                    raise JobConflict('发布前笔记版本已变化')
                os.replace(temporary, target)
        finally:
            temporary.unlink(missing_ok=True)
        # A process can die here. Recovery proves the deterministic target before completing this receipt.
        intent['status'] = 'committed'
        store.put(job_id, key, intent)
        return {'saved': True, 'note_id': intent['note_id'], 'title': intent['title'],
                'operation_id': operation_id, 'version': intent['expected']}
