"""自托管 Swagger UI：文档与业务接口使用同一个本机会话边界。"""
from pathlib import Path

from fastapi import APIRouter, Depends
from fastapi.responses import HTMLResponse, JSONResponse

from .dependencies import get_service
from .files import file_response

router = APIRouter(include_in_schema=False)
VENDOR = Path(__file__).resolve().parents[1] / 'web' / 'vendor' / 'swagger-ui'
ASSETS = frozenset({'swagger-ui-bundle.js', 'swagger-ui.css', 'docs-init.js'})


@router.get('/docs', response_class=HTMLResponse)
def api_docs():
    return HTMLResponse('''<!doctype html>
<html lang="zh-CN"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>缪缪学习助手 · API 文档</title>
<link rel="stylesheet" href="/api/docs-assets/swagger-ui.css">
<script src="/api/docs-assets/swagger-ui-bundle.js" defer></script>
<script src="/api/docs-assets/docs-init.js" defer></script>
</head><body>
<h1>缪缪学习助手 · FastAPI</h1>
<p>这里的 Execute 会真实调用接口，可能修改当前数据。建议先在离线练习实例中操作。</p>
<p>聊天接单返回 202 和 run_id；完整回答通过 /api/events 的 SSE 推送。</p>
<p><a href="/">返回聊天</a> · <a href="/api/openapi.json">查看 OpenAPI JSON</a></p>
<div id="swagger-ui"></div>
</body></html>''')


@router.get('/api/docs-assets/{filename}')
def documentation_asset(filename: str, service=Depends(get_service)):
    if filename not in ASSETS:
        return JSONResponse({'error': '页面不存在'}, status_code=404)
    return file_response(service, VENDOR / filename)
