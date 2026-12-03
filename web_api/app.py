"""组装 FastAPI。HTTP 层与 Agent 核心分开，便于教学、测试和替换。"""
from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from starlette.exceptions import HTTPException

from app_runtime import BusyError
from asset_service import AssetError
from execution_trace import safe_text
from voice_assets import VoiceAssetError
from voice_service import VoiceError

from . import chat, events, sessions, settings, media, docs, mcp
from .files import file_response
from .security import LocalOnlyMiddleware, SECURITY_HEADERS


def create_app(service):
    app = FastAPI(title='缪缪学习助手 API', version='1.0.0',
        description='本机应用共用业务处理器。正式窗口使用 WebSocket JSON-RPC；HTTP/SSE 保留兼容测试。',
        docs_url=None, redoc_url=None, openapi_url='/api/openapi.json', redirect_slashes=False)
    app.state.service = service

    async def business_error(request: Request, error):
        if isinstance(error, (AssetError, VoiceAssetError, VoiceError)):
            status, message = 400, str(error) or '资源操作失败'
        elif isinstance(error, BusyError):
            status, message = 409, '已有任务正在执行，请等待本轮完成'
        elif isinstance(error, KeyError):
            status, message = 404, '会话不存在'
        elif isinstance(error, FileNotFoundError):
            status, message = 404, '图片不存在'
        elif isinstance(error, OverflowError):
            status, message = 413, '请求内容超过允许大小'
        elif isinstance(error, (ValueError, TypeError)):
            status = 400
            message = '请求参数无效' if request.method == 'GET' else safe_text(str(error)) or '请求参数无效'
        else:
            status, message = 500, '本机服务暂时无法完成请求'
        return JSONResponse({'error': message}, status_code=status, headers=SECURITY_HEADERS)

    for error_type in (AssetError, VoiceAssetError, VoiceError, BusyError, KeyError, FileNotFoundError, OverflowError, ValueError, TypeError, Exception):
        app.add_exception_handler(error_type, business_error)

    @app.exception_handler(RequestValidationError)
    async def invalid_request(request, error):
        # 不回显请求值、上传正文或密钥；继续使用前端已经认识的 error 格式。
        return JSONResponse({'error': '请求参数无效，请检查必填字段和字段类型'}, status_code=400)

    @app.exception_handler(HTTPException)
    async def http_error(request, error):
        message = '接口不存在' if request.method != 'GET' else '页面不存在'
        # 旧前端将未知变更地址视为404；GET静态兜底不能让它意外变为405。
        status = 404 if error.status_code == 405 else error.status_code
        return JSONResponse({'error': message}, status_code=status)

    for module in (chat, sessions, settings, media, events, docs, mcp):
        app.include_router(module.router)

    from .rpc import RpcGateway
    service.rpc = RpcGateway(app, port=lambda: service.port, token=lambda: service._cookie,
        runtime=service.runtime, internal_headers={'X-Pet-Rpc-Internal':service._rpc_internal},
        max_request=lambda: service.MAX_CHAT_BYTES + 65536)

    @app.get('/{filename:path}', include_in_schema=False)
    def static_file(filename: str):
        filename = filename or 'index.html'
        if filename not in service.STATIC_FILES:
            return JSONResponse({'error': '页面不存在'}, status_code=404)
        target = (service.assets_dir / filename).resolve()
        if not target.is_relative_to(service.assets_dir):
            return JSONResponse({'error': '页面不存在'}, status_code=404)
        return file_response(service, target, cookie=filename in {'index.html', 'study.html', 'harness.html'})

    app.add_middleware(LocalOnlyMiddleware, service=service)
    return app
