"""按真实练习编号复制题干；模型选择来源，程序搬运原始字节。"""
import hashlib
import json
import os
from pathlib import Path
import tempfile

from .context import policy_text
from .permissions import ensure_write_allowed


def digest(value):
    return hashlib.sha256(value).hexdigest()


def save_practice_note(workspace, turn, archive_id, operation_key):
    ensure_write_allowed(policy_text(turn), 'notes', 'create')
    if turn is None:
        raise ValueError('复制原题需要真实用户请求上下文')
    if not isinstance(archive_id, str) or not archive_id or len(archive_id) > 200:
        raise ValueError('需要已创建练习的真实 archive_id；先等待 practice 完成')
    if not isinstance(operation_key, str) or not operation_key.strip() or len(operation_key) > 120:
        raise ValueError('需要稳定的 operation_key，最多120字符')
    # 项目仓库已经绑定路径与用户；不使用模型传入的题干、摘要、参考答案或“最近一题”。
    with workspace.practice._connect() as db:
        try:
            source = dict(workspace.practice._get(db, archive_id))
        except KeyError as error:
            raise ValueError('当前项目没有这个练习编号；先等待出题成功并使用真实archive_id') from error
    question = source['question']
    if not question.strip():
        raise ValueError('原题为空，不能保存')
    body = question.encode('utf-8')
    title = '练习：' + ' '.join(source['topic'].splitlines()).strip()
    prefix = ('# ' + title + '\n\n').encode('utf-8')
    raw = prefix + body  # 不strip、不补尾换行、不归一化公式/Unicode/CRLF。
    identity = json.dumps([workspace.practice.user_id, turn.thread_id, turn.message_id, operation_key],
                          ensure_ascii=False).encode('utf-8')
    note_id = 'practice-' + digest(identity)[:32]
    folder = workspace.notes.root.resolve()
    path = folder / (note_id + '.md')
    result = {'saved': True, 'note_id': note_id, 'title': title,
              'source_archive_id': archive_id, 'source_field': 'practice_archives.question',
              'source_thread_id': source['thread_id'], 'content_sha256': digest(body),
              'file_sha256': digest(raw), 'body_offset_bytes': len(prefix),
              'characters': len(question), 'exact_match': True}

    def verify():
        if path.is_symlink() or path.resolve().parent != folder or path.read_bytes() != raw:
            raise ValueError('目标笔记已变化或与原题不符；保留现有文件，请核对，不自动覆盖')

    def save():
        folder.mkdir(parents=True, exist_ok=True)
        # 写完整临时文件后排他发布；已有文件只核对，不覆盖用户编辑。
        with tempfile.NamedTemporaryFile(dir=folder, prefix='.practice-copy-', delete=False) as stream:
            temporary = Path(stream.name)
            try:
                stream.write(raw)
                stream.flush()
                os.fsync(stream.fileno())
            except BaseException:
                stream.close()
                temporary.unlink(missing_ok=True)
                raise
        try:
            try:
                os.link(temporary, path)  # 同目录原子创建；进程中断不会留下半篇正式笔记。
            except FileExistsError:
                pass
            verify()
        finally:
            temporary.unlink(missing_ok=True)
        return result

    with workspace.lock:
        receipt = workspace.once('practice_note', digest(identity), [archive_id, digest(raw)], save)
        verify()  # 即使回执已存在，也不把后来被删除/修改的文件报告成原样保存。
        return receipt
