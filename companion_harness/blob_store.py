"""原件内容对象及兼容路径；硬链接共享字节，上传引用/授权仍分别保存。"""
from contextlib import contextmanager
import errno
import hashlib
import os
from pathlib import Path
import shutil
from companion_harness import store_backend as storage
import stat
from uuid import uuid4


def file_digest(path):
    value=hashlib.sha256()
    with Path(path).open('rb') as stream:
        for block in iter(lambda:stream.read(1024*1024),b''):value.update(block)
    return value.hexdigest()


def checked_path(root,path):
    """只允许root内的普通目录/文件，拒绝符号链接、联接和路径跳转。"""
    root=Path(root).absolute();path=Path(path).absolute()
    if '..' in path.parts or not path.is_relative_to(root):
        raise ValueError('原件路径超出当前资料范围')
    for candidate in (path,*path.parents):
        if candidate.exists() or candidate.is_symlink():
            info=candidate.lstat()
            if candidate.is_symlink() or getattr(info,'st_file_attributes',0)&getattr(stat,'FILE_ATTRIBUTE_REPARSE_POINT',1024):
                raise ValueError('原件路径不能经过符号链接或目录联接')
    return path


def link_source(source,target,*,expected_hash=None,replace_cache=False):
    """原子安装同内容别名；不支持硬链接时保留复制能力，返回实际模式。"""
    source,target=Path(source),Path(target)
    expected_hash=expected_hash or file_digest(source)
    if file_digest(source)!=expected_hash:raise ValueError('原件内容指纹不匹配')
    if target.exists():
        if target.is_symlink() or not target.is_file():raise ValueError('原件别名不是普通文件')
        if not replace_cache and file_digest(target)!=expected_hash:
            raise ValueError('不能覆盖已变化的原件，请重新导入')
        if os.path.samefile(source,target):return 'hardlink'
    target.parent.mkdir(parents=True,exist_ok=True)
    temporary=target.with_name(target.name+'.'+uuid4().hex+'.tmp')
    try:
        try:
            os.link(source,temporary);mode='hardlink'
        except OSError as error:
            if (error.errno not in {errno.EXDEV,errno.EPERM,errno.ENOTSUP,errno.ENOSYS,errno.EACCES}
                    and getattr(error,'winerror',None) not in {1,5,17,50}):
                raise
            shutil.copyfile(source,temporary);mode='copy'
        os.replace(temporary,target)
        return mode
    finally:
        temporary.unlink(missing_ok=True)


class BlobStore:
    def __init__(self,root,database,objects=None):
        self.root=Path(root).absolute()
        self.database=checked_path(self.root,database)
        self.objects=checked_path(self.root,objects or self.root/'assets'/'.objects')
        self.store_id=hashlib.sha256(str(self.objects).encode('utf-8')).hexdigest()[:24]
        self.database.parent.mkdir(parents=True,exist_ok=True)
        self.objects.mkdir(parents=True,exist_ok=True)
        with self.connect() as db:
            db.executescript('''CREATE TABLE IF NOT EXISTS resource_objects(
                store_id TEXT NOT NULL,sha256 TEXT NOT NULL,size INTEGER NOT NULL,object_path TEXT NOT NULL,
                PRIMARY KEY(store_id,sha256));
                CREATE TABLE IF NOT EXISTS resource_aliases(
                store_id TEXT NOT NULL,alias_path TEXT NOT NULL,sha256 TEXT NOT NULL,storage_mode TEXT NOT NULL,
                PRIMARY KEY(store_id,alias_path));''')

    @contextmanager
    def connect(self):
        db=storage.connect(self.database,timeout=15);db.row_factory=storage.Row
        try:
            yield db;db.commit()
        except BaseException:
            db.rollback();raise
        finally:db.close()

    def bind(self,raw,alias):
        if not isinstance(raw,bytes) or not raw:raise ValueError('原件必须是非空字节')
        alias=checked_path(self.root,alias)
        sha=hashlib.sha256(raw).hexdigest()
        object_path=checked_path(self.root,self.objects/sha)
        if alias==object_path:raise ValueError('逻辑文件名不能占用内容对象路径')
        with self.connect() as db:
            db.execute('BEGIN IMMEDIATE')  # 与其他进程的上传/迁移串行安装同一原件。
            if alias.exists() and (not alias.is_file() or file_digest(alias)!=sha):
                raise ValueError('不能覆盖已变化的原件')
            if object_path.exists():
                if file_digest(object_path)!=sha:raise ValueError('已登记的原件对象内容变化，请从备份恢复')
            else:
                temporary=self.objects/(sha+'.'+uuid4().hex+'.tmp')
                try:
                    with temporary.open('xb') as stream:
                        stream.write(raw);stream.flush();os.fsync(stream.fileno())
                    os.replace(temporary,object_path)
                finally:temporary.unlink(missing_ok=True)
            mode=link_source(object_path,alias,expected_hash=sha)
            relative=str(alias.relative_to(self.root))
            db.execute('INSERT OR IGNORE INTO resource_objects VALUES(?,?,?,?)',
                       (self.store_id,sha,len(raw),str(object_path.relative_to(self.root))))
            db.execute('INSERT INTO resource_aliases VALUES(?,?,?,?) ON CONFLICT(store_id,alias_path) '
                       'DO UPDATE SET sha256=excluded.sha256,storage_mode=excluded.storage_mode',
                       (self.store_id,relative,sha,mode))
        return {'sha256':sha,'size':len(raw),'object_path':str(object_path),'storage_mode':mode}

    def stats(self):
        with self.connect() as db:
            count=db.execute('SELECT COUNT(*),COALESCE(SUM(size),0) FROM resource_objects WHERE store_id=?',
                             (self.store_id,)).fetchone()
            aliases=db.execute('SELECT COUNT(*) FROM resource_aliases WHERE store_id=?',(self.store_id,)).fetchone()[0]
        return {'objects':count[0],'object_bytes':int(count[1]),'aliases':aliases}
