"""项目位置登记：目录来自用户界面，身份来自服务端数据库，模型不参与选址。"""
import json
import hashlib
import os
import re
import stat
from dataclasses import dataclass
from pathlib import Path
from uuid import uuid4


def checked_directory(value):
    """输入现有本地目录；返回规范绝对路径；拒绝网络路径和重定向目录。"""
    if not isinstance(value, str) or not value.strip():
        raise ValueError('请选择已有的本地父文件夹')
    raw = value.strip()
    path = Path(raw)
    if not path.is_absolute() or raw.startswith(('\\\\', '//')) or '..' in path.parts:
        raise ValueError('请使用本地绝对目录，不支持网络路径或上级跳转')
    for component in (path, *path.parents):
        try:
            info = component.lstat()
        except OSError as exc:
            raise ValueError('项目目录不存在或无法访问') from exc
        if component.is_symlink() or getattr(info, 'st_file_attributes', 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT:
            raise ValueError('项目目录不能经过符号链接或目录联接')
    if not path.is_dir():
        raise ValueError('保存位置必须是文件夹')
    return path.resolve()


def create_storage(parent_dir, name, user_id, project_id):
    """输入用户所选父目录与可信身份；新建专属目录，返回登记路径和随机身份键。"""
    parent = checked_directory(parent_dir)
    for ancestor in (parent, *parent.parents):
        if (ancestor / '.companion' / 'project.json').exists():
            raise ValueError('不能在另一个项目内部创建项目')
    folder = re.sub(r'[<>:"/\\|?*\x00-\x1f]', '_', name).rstrip(' .')
    if not folder or folder.upper().split('.')[0] in {'CON', 'PRN', 'AUX', 'NUL', *(f'COM{i}' for i in range(10)), *(f'LPT{i}' for i in range(10))}:
        raise ValueError('项目名称不能作为本地文件夹名称，请换一个名称')
    root = parent / folder
    try:
        root.mkdir()  # 不允许接管已有目录，包含空目录。
    except FileExistsError as exc:
        raise ValueError('同名文件夹已经存在，请更换项目名称或保存位置') from exc
    key = uuid4().hex
    for child in ('assets', 'notes', 'outputs', '.companion'):
        (root / child).mkdir()
    marker = dict(version=1, user_id=user_id, project_id=project_id, storage_key=key, storage_path=str(root))
    (root / '.companion' / 'project.json').write_text(json.dumps(marker, ensure_ascii=False, indent=2), encoding='utf-8')
    return str(root), key


def registered_storage(record, user_id, project_id):
    """核对登记与磁盘标记后返回项目根目录；缺失时不自动创建空项目。"""
    root = checked_directory(record['storage_path'])
    for child in ('.companion', 'assets', 'notes', 'outputs'):
        checked_directory(str(root / child))
    marker_path = root / '.companion' / 'project.json'
    if marker_path.is_symlink():
        raise ValueError('项目身份文件不能是链接')
    try:
        marker = json.loads(marker_path.read_text(encoding='utf-8'))
    except (OSError, ValueError) as exc:
        raise ValueError('项目身份文件缺失或损坏，请恢复原目录或备份') from exc
    expected = dict(version=1, user_id=user_id, project_id=project_id,
                    storage_key=record['storage_key'], storage_path=str(root))
    if marker != expected or record['user_id'] != user_id or record['project_id'] != project_id:
        raise ValueError('项目目录身份与登记不匹配，请恢复原目录')
    return root


def identity(value):
    """身份只用于生成兼容旧目录的稳定名称，不表示加密。"""
    return hashlib.sha256(str(value).encode()).hexdigest()[:24]


def harness_directory(project_dir=None):
    """解析正式Harness根目录；不创建目录，不加载或修改全局配置。"""
    project = Path(project_dir) if project_dir is not None else Path(__file__).resolve().parents[1]
    from .store_backend import using_mysql
    base = project / 'data' / 'mysql-live' if using_mysql() else project / 'data'
    return Path(os.getenv('PET_HARNESS_DIR') or base/'harness').resolve()


@dataclass(frozen=True)
class SessionPaths:
    """显示消息、恢复任务和图检查点的现有文件命名规则。"""
    sessions: Path

    @classmethod
    def configured(cls, project_dir):
        from .store_backend import using_mysql
        base = Path(project_dir) / 'data'
        if using_mysql():
            base = base / 'mysql-live'
        path = Path(os.getenv('PET_SESSIONS_DB', '').strip() or base/'sessions.sqlite').expanduser()
        return cls(path if path.is_absolute() else Path(project_dir)/path)

    @property
    def jobs(self):
        return self.sessions.with_name(self.sessions.stem + '.jobs.sqlite')

    @property
    def graphs(self):
        return graph_database(self.jobs)


def graph_database(jobs_database):
    return Path(jobs_database).with_suffix('.graphs.sqlite')


def request_directory(internal_root, request_id):
    """只计算请求目录；请求编号不能变成任意磁盘路径。"""
    if not isinstance(request_id, str) or not re.fullmatch(r'[A-Za-z0-9_-]{1,128}', request_id):
        raise ValueError('请求编号无效')
    root = Path(internal_root)
    path = root/'requests'/request_id
    if not path.resolve().is_relative_to(root.resolve()):
        raise ValueError('请求目录超出项目范围')
    return path


@dataclass(frozen=True)
class ProjectPaths:
    """默认项目与已登记项目的统一布局；构造时不创建文件或迁移数据。"""
    base: Path
    user: Path
    storage: Path
    internal: Path
    character: Path

    @classmethod
    def for_project(cls, base, user_id, project_id, character_id='muelsyse', project_record=None):
        base = Path(base).resolve()
        user = base/'users'/identity(user_id)
        storage = internal = user/'projects'/identity(project_id)
        if project_record and project_record.get('storage_path'):
            storage = registered_storage(project_record, user_id, project_id)
            internal = storage/'.companion'
        return cls(base, user, storage, internal, user/'characters'/identity(character_id))

    @property
    def learning(self): return self.internal/'learning.sqlite'

    @property
    def memory(self): return self.user/'memory.sqlite'

    @property
    def notes(self): return self.storage/'notes'

    @property
    def assets(self): return self.storage/'assets'

    @property
    def outputs(self): return self.storage/'outputs'

    @property
    def knowledge(self): return self.internal/'knowledge'

    @property
    def character_knowledge(self): return self.character/'knowledge'

    @property
    def character_assets(self): return self.character/'assets'

    @property
    def library(self): return self.user/'library'

    @property
    def receipts(self): return self.internal/'receipts.json'

    @property
    def attachment_map(self): return self.internal/'attachment_map.json'

    def request(self, request_id):
        return request_directory(self.internal, request_id)
