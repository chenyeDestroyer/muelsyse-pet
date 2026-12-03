"""受限文件响应。路径的业务授权由调用方负责，不能直接公开整个目录。"""
import mimetypes
from pathlib import Path
from urllib.parse import quote

from fastapi.responses import JSONResponse, Response


def file_response(service, path, *, cookie=False, download=False):
    path = Path(path)
    if not path.is_file() or path.stat().st_size > (16 if download else 8) * 1024 * 1024:
        return JSONResponse({'error': '文件不存在'}, status_code=404)
    content_type = mimetypes.guess_type(str(path))[0] or 'application/octet-stream'
    if content_type.startswith('text/') or content_type == 'application/javascript':
        content_type += '; charset=utf-8'
    headers = {'Content-Type': content_type}
    if download:
        headers['Content-Disposition'] = "attachment; filename*=UTF-8''" + quote(path.name)
    # 保留原有完整体语义，不意外引入 Range、ETag 或目录遍历。
    response = Response(path.read_bytes(), headers=headers)
    if cookie:
        response.set_cookie('pet_session', service._cookie, httponly=True, samesite='strict', path='/')
    return response
