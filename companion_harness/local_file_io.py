"""文件门卫的只读入口；不执行文件，不提供目录遍历，不是操作系统沙箱。"""
import os
import stat
from pathlib import Path, PureWindowsPath

from .documents import IMAGE_SUFFIXES, OFFICE_SUFFIXES, TEXT_SUFFIXES, MAX_BYTES, safe_name


class LocalFileError(ValueError):
    """输入可公开的错误代码和说明；不把系统异常中的隐私信息直接发给模型。"""
    def __init__(self, code, message):
        super().__init__(message)
        self.code = code


def validate_local_path(value):
    """输入用户指定的绝对路径；返回规范路径。只接受常规本地文件的路径语法。

    此处不读取正文；后面还会检查已打开句柄，避免只检查字符串就相信文件。
    """
    if not isinstance(value, str) or not value or len(value) > 1000:
        raise LocalFileError('invalid_path', '请提供一个完整的本地文件绝对路径。')
    if any(ord(c) < 32 for c in value) or any(c in value for c in '*?<>|'):
        raise LocalFileError('invalid_path', '路径不能含控制字符、通配符或设备路径。')
    if value.startswith(('\\\\', '//')) or (os.name == 'nt' and ':' in value[2:]):
        raise LocalFileError('unsupported_path', '当前只支持本机磁盘文件，不接受网络共享、设备路径或备用数据流。')
    path = Path(value)
    parts = PureWindowsPath(value).parts if os.name == 'nt' else path.parts
    if not path.is_absolute() or '..' in parts or any(p.endswith((' ', '.')) for p in parts):
        raise LocalFileError('invalid_path', '请使用不含“..”和末尾空格/句点的完整绝对路径。')
    if any(p.casefold() in {'.ssh', '.aws', '.azure', '.gnupg', '.kube', '.git'} for p in parts):
        raise LocalFileError('sensitive_path', '该路径位于凭据或内部配置目录，请改为提供要分析的学习资料。')
    if path.name.casefold().startswith('.env') or path.suffix.lower() not in TEXT_SUFFIXES | OFFICE_SUFFIXES | IMAGE_SUFFIXES:
        raise LocalFileError('unsupported_format', '支持文本、PDF、DOCX、XLSX、PPTX和常见图片；不读取可执行程序或环境密钥文件。')
    try:
        safe_name(path.name)
    except ValueError:
        raise LocalFileError('invalid_name', '文件名无效或过长，请使用普通文件名。') from None
    if len(path.name) > 147:  # 导入器会加12位编号及“-”，合成附件名仍须满足160字符上限。
        raise LocalFileError('invalid_name', '文件名超过147字符，请缩短文件名后再导入。')
    if os.name == 'nt':
        import ctypes
        from ctypes import wintypes
        drive_type = ctypes.WinDLL('kernel32', use_last_error=True).GetDriveTypeW
        drive_type.argtypes, drive_type.restype = [wintypes.LPCWSTR], wintypes.UINT
        if drive_type(path.anchor) not in (2, 3):  # DRIVE_REMOVABLE / DRIVE_FIXED；拒绝映射网络盘。
            raise LocalFileError('nonlocal_drive', '当前只读取本机固定或可移动磁盘，不读取映射网络盘。')
    return path


def _check_components(path):
    """输入合法路径；拒绝符号链接和Windows重解析点，包括父目录中的junction。"""
    for part in (*reversed(path.parents), path):
        info = part.lstat()  # lstat检查链接本身，不跟随链接到其他目录。
        if stat.S_ISLNK(info.st_mode) or getattr(info, 'st_file_attributes', 0) & 0x400:
            raise LocalFileError('linked_path', '暂不接受符号链接、目录联接或其他重解析点，请提供原文件的真实路径。')
    if not stat.S_ISREG(info.st_mode):
        raise LocalFileError('not_file', '这里只能读取单个普通文件，不能读取文件夹或设备。')


def _open_readonly(path):
    """输入校验过的路径；返回只读文件对象。Windows按实际打开的句柄复核路径。

    不共享写入/删除，避免读取过程中原文件被替换；句柄交给Python后由with负责关闭。
    """
    if os.name != 'nt':
        descriptor = os.open(path, os.O_RDONLY | getattr(os, 'O_NOFOLLOW', 0))
        return os.fdopen(descriptor, 'rb')
    import ctypes
    import msvcrt
    from ctypes import wintypes
    kernel = ctypes.WinDLL('kernel32', use_last_error=True)
    create = kernel.CreateFileW
    create.argtypes = [wintypes.LPCWSTR, wintypes.DWORD, wintypes.DWORD, ctypes.c_void_p,
                       wintypes.DWORD, wintypes.DWORD, wintypes.HANDLE]
    create.restype = wintypes.HANDLE
    final_name = kernel.GetFinalPathNameByHandleW
    final_name.argtypes = [wintypes.HANDLE, wintypes.LPWSTR, wintypes.DWORD, wintypes.DWORD]
    final_name.restype = wintypes.DWORD
    close = kernel.CloseHandle
    close.argtypes, close.restype = [wintypes.HANDLE], wintypes.BOOL
    file_type = kernel.GetFileType
    file_type.argtypes, file_type.restype = [wintypes.HANDLE], wintypes.DWORD
    handle = create(str(path), 0x80000000, 1, None, 3, 0x08200000, None)
    # GENERIC_READ / FILE_SHARE_READ / OPEN_EXISTING / OPEN_REPARSE_POINT + SEQUENTIAL_SCAN。
    if handle == ctypes.c_void_p(-1).value:
        raise OSError(ctypes.get_last_error(), '无法只读打开文件')
    try:
        if file_type(handle) != 1:  # FILE_TYPE_DISK
            raise LocalFileError('not_file', '目标不是磁盘上的普通文件。')
        buffer = ctypes.create_unicode_buffer(32768)
        length = final_name(handle, buffer, len(buffer), 0)
        if not length or length >= len(buffer):
            raise LocalFileError('unverified_path', '无法确认已打开文件的真实路径，已停止读取。')
        actual = buffer.value
        if actual.startswith('\\\\?\\'):
            actual = actual[4:]  # 只移除系统返回的扩展前缀；用户输入不能使用该前缀。
        if os.path.normcase(os.path.normpath(actual)) != os.path.normcase(os.path.normpath(str(path))):
            raise LocalFileError('path_changed', '文件的实际位置与指定路径不一致，已停止读取。')
        _check_components(path)  # 打开后再次拒绝重解析点；实际读取始终使用同一个句柄。
        descriptor = msvcrt.open_osfhandle(handle, os.O_RDONLY | os.O_BINARY)
        handle = None  # 所有权已转交fd，防止重复关闭。
        return os.fdopen(descriptor, 'rb')
    finally:
        if handle is not None:
            close(handle)


def read_local_snapshot(value):
    """输入明确指定的本地路径；返回(path, bytes)。只读且单文件最多16MB，不修改原件。"""
    path = validate_local_path(value)
    try:
        _check_components(path)
        with _open_readonly(path) as stream:
            before = os.fstat(stream.fileno())
            if not stat.S_ISREG(before.st_mode) or not 0 < before.st_size <= MAX_BYTES:
                raise LocalFileError('file_size', '文件为空或超过16MB，请拆分后再提供。')
            raw = stream.read(MAX_BYTES + 1)  # 即使文件大小判断失效，读取量仍有硬上限。
            after = os.fstat(stream.fileno())
            if len(raw) != before.st_size or (before.st_size, before.st_mtime_ns) != (after.st_size, after.st_mtime_ns):
                raise LocalFileError('file_changed', '文件在读取过程中发生变化，请保存文件后重试。')
        return path, raw
    except LocalFileError:
        raise
    except FileNotFoundError:
        raise LocalFileError('file_not_found', '指定文件不存在，请检查路径；本轮尚未读取该文件。') from None
    except OSError:
        raise LocalFileError('file_unreadable', '文件不可读取或正在被其他程序写入，请检查权限并保存文件后重试。') from None
