"""把本轮用户明确指定的本地文件导入项目；不接受模型生成的宿主机路径。"""
import hashlib
import json
import re
import time
from pathlib import Path
from uuid import uuid4

from .local_file_io import LocalFileError, read_local_snapshot

MAX_FILES = 3
MAX_TOTAL_BYTES = 32 * 1024 * 1024
_PATH_START = re.compile(r'^(?:[A-Za-z]:|\\\\|//)')
_QUOTES = re.compile(r'"([^"\r\n]+)"|“([^”\r\n]+)”|`([^`\r\n]+)`|\'([^\'\r\n]+)\'')


def requested_paths(message):
    """输入本轮真实用户消息；返回明确读取指令中的路径，最多3个。

    支持引号路径和不含空格的Windows绝对路径；代码块、引用行、否定和教程提问不授权。
    这是保守的输入约定，不能当成理解任意自然语言的权限模型。
    """
    text = re.sub(r'```[\s\S]*?```|~~~[\s\S]*?~~~', '', message)
    text = '\n'.join(line for line in text.splitlines() if not line.lstrip().startswith('>'))
    paths = []
    def take(match):
        value = next(part for part in match.groups() if part is not None)
        if _PATH_START.match(value):
            paths.append(value)
        return ' '  # 文件名内出现“读取”二字不算操作指令，普通引用也不再次扫描。
    intent = _QUOTES.sub(take, text)
    bare = re.compile(r'(?<![\w])(?:[A-Za-z]:[\\/]|\\\\|//)[^\s"“”`<>|，。；！？]+')
    def take_bare(match):
        paths.append(match[0].rstrip(',;!?)）]'))
        return ' '
    intent = bare.sub(take_bare, intent)
    if re.search(r'(?:不要|禁止|不用|别|不许|无需|不能|不需要|不允许).{0,8}(?:读|打开|分析|导入|访问)|(?:如何|怎么).{0,4}(?:读|打开|导入)|仅.{0,3}路径|只.{0,3}路径', intent):
        return []
    # 只接收以操作要求开头的常见句式；“日志里说读取……”不是新的文件授权。
    command = intent.lstrip()
    direct = re.match(r'^(?:(?:请|帮我|替我|为我|麻烦你?|能否|可以|我想让你)\s*){0,2}'
                      r'(?:读取|阅读|打开|分析|总结|解读|导入|根据)', command)
    if not (re.match(r'^/read-file(?:\s|$)', command) or direct):
        return []
    if re.search(r'(?:分析|解释|阅读|总结).{0,4}(?:以下|下面|这段).{0,6}(?:日志|代码|报错|提示词|对话)', command):
        return []
    paths = list(dict.fromkeys(paths))
    if len(paths) > MAX_FILES:
        raise LocalFileError('too_many_files', '一次最多读取3个本地文件，请分批发送。')
    return paths


def _load_receipts(workspace):
    path = workspace.root / 'local_file_imports.json'
    return json.loads(path.read_text(encoding='utf-8')) if path.exists() else {}


def import_requested_files(workspace, message, message_id, request_id, emit):
    """输入绑定的工作区、真实消息、消息/请求编号、事件回调；返回本轮快照公开元数据。

    在模型调用前完成一次性读取，后续工具只读项目副本。相同消息重试复用原副本；
    新消息重新读取原路径，生成新版本。路径来源不取自历史、文档或子Agent任务。
    """
    paths = requested_paths(message)
    if not paths:
        return []
    if any(phrase in message for phrase in ('不要保存任何内容', '不要保存副本', '不要复制', '不落盘')):
        raise LocalFileError('snapshot_not_allowed', '当前本地文件分析需要在项目内保存资料副本；你要求不保存，因此本轮未读取。可上传允许保留的资料，或改为明确允许导入副本。')
    prepared, total = [], 0
    with workspace.lock:
        receipts = _load_receipts(workspace)
        for value in paths:
            key = hashlib.sha256((workspace.thread_id + '\0' + message_id + '\0' + value).encode()).hexdigest()
            old = receipts.get(key)
            if old:
                try:
                    workspace.local_file_asset(old['public']['file_ref'])  # 先验证已保存快照没有损坏。
                except (ValueError, OSError):
                    raise LocalFileError('snapshot_changed', '先前导入的副本缺失或已变化，请发送新消息重新导入。') from None
                prepared.append((key, value, None, old['public']))
                continue
            emit('local_file_read_started', name=Path(value).name, access='read_only')
            path, raw = read_local_snapshot(value)
            total += len(raw)
            if total > MAX_TOTAL_BYTES:
                raise LocalFileError('total_size', '本轮文件总量超过32MB，请分批读取。')
            prepared.append((key, str(path), raw, None))
        result = []
        for key, source, raw, public in prepared:
            reused = public is not None
            if not reused:
                try:
                    imported = workspace.import_attachment(Path(source).name, raw, add_knowledge=False)
                except ValueError as error:
                    raise LocalFileError('parse_failed', '文件已读取但无法导入：' + str(error)) from None
                public = {k: v for k, v in imported.items() if k not in ('text', 'knowledge')}
                public.update(file_ref='file-' + uuid4().hex, sha256=hashlib.sha256(raw).hexdigest(),
                              imported_at=time.time(), origin_kind='local_file_snapshot')
                # 资产目录只暴露文件编号和哈希；完整宿主路径只存在本机审计回执。
                meta = workspace.assets / (public['filename'] + '.meta.json')
                metadata = {**imported, **public}
                temporary = meta.with_suffix('.tmp')
                temporary.write_text(json.dumps(metadata, ensure_ascii=False), encoding='utf-8')
                temporary.replace(meta)
                receipts[key] = {'user_id': workspace.user_id, 'project_id': workspace.project_id,
                                 'thread_id': workspace.thread_id, 'message_id': message_id,
                                 'request_id': request_id, 'source_path': source, 'public': public}
                target = workspace.root / 'local_file_imports.json'
                temporary = target.with_suffix('.tmp')
                temporary.write_text(json.dumps(receipts, ensure_ascii=False, indent=2), encoding='utf-8')
                temporary.replace(target)
            if not any(item.get('file_ref') == public['file_ref'] for item in workspace.attachments):
                workspace.attachments.append(public)
            if public.get('document_id') and public['document_id'] not in workspace.request_document_ids:
                workspace.request_document_ids.append(public['document_id'])
            emit('local_file_imported', **public, reused=reused, access='project_snapshot')
            result.append(public)
        return result
