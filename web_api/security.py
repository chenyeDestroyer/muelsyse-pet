"""ASGI 本机边界与有上限的 JSON 读取，先检查权限再解析请求体。"""
import asyncio
from http.cookies import SimpleCookie
import json
import secrets

from starlette.datastructures import Headers, MutableHeaders
from starlette.responses import JSONResponse

SECURITY_HEADERS = {
    'Cache-Control': 'no-store',
    'X-Content-Type-Options': 'nosniff',
    'Referrer-Policy': 'no-referrer',
    'Cross-Origin-Resource-Policy': 'same-origin',
    'Content-Security-Policy': "default-src 'self'; script-src 'self'; style-src 'self'; img-src 'self' data: blob:; media-src 'self' blob:; connect-src 'self' ws://127.0.0.1:*; frame-ancestors 'none'; base-uri 'none'; form-action 'self'",
}
MUTATIONS = {'POST', 'PATCH', 'DELETE'}


async def discard_small_rejected_body(scope, headers, receive):
    """有限地丢弃小正文，避免 Windows 的未读请求数据吞掉错误响应。"""
    if scope.get('state', {}).get('_pet_body_consumed'):
        return
    try:
        declared = int(headers.get('content-length', '-1'))
    except ValueError:
        return
    maximum = 2 * 1024 * 1024
    chunked = headers.get('transfer-encoding', '').lower().strip() == 'chunked'
    if not (0 < declared <= maximum or (declared == -1 and chunked)):
        return
    count = 0
    try:
        async with asyncio.timeout(.25):
            while count <= maximum:
                event = await receive()
                if event['type'] != 'http.request':
                    break
                count += len(event.get('body', b''))
                if not event.get('more_body', False):
                    break
    except (TimeoutError, OSError):
        pass


class LocalOnlyMiddleware:
    def __init__(self, app, service):
        self.app, self.service = app, service

    def rejection(self, scope, headers):
        service = self.service
        if scope['method'] == 'OPTIONS':
            return 403, '不允许跨站请求'
        if headers.get('host', '').lower() not in {f'127.0.0.1:{service.port}', f'localhost:{service.port}'}:
            return 403, '仅允许本机地址访问'
        if (not scope.get('client') or scope['client'][0] != '127.0.0.1'
                or headers.get('sec-fetch-site', '').lower() == 'cross-site'):
            return 403, '不允许跨站请求'
        origin = headers.get('origin')
        if origin is not None and origin not in {f'http://127.0.0.1:{service.port}', f'http://localhost:{service.port}'}:
            return 403, '请求来源无效'
        path = scope['path']
        if getattr(service, 'desktop_mode', False):
            internal = secrets.compare_digest(headers.get('x-pet-rpc-internal', ''), service._rpc_internal)
            shell = secrets.compare_digest(headers.get('x-pet-desktop', ''), service._cookie)
            if path.startswith('/api/') or path == '/character/avatar':
                if not internal:return 403, '应用业务接口通过 WebSocket JSON-RPC 调用'
            elif not shell:
                return 403, '请从桌面应用打开界面'
        authenticated = path.startswith('/api/') or path in {'/character/avatar', '/docs'}
        if authenticated or scope['method'] in MUTATIONS:
            cookie = SimpleCookie()
            try:
                cookie.load(headers.get('cookie', ''))
                value = cookie.get('pet_session')
                authorized = value is not None and secrets.compare_digest(value.value, service._cookie)
            except (ValueError, TypeError):
                authorized = False
            if not authorized:
                return 403, '请从桌宠打开本机网页'
        if scope['method'] in MUTATIONS and headers.get('x-pet-request') != '1':
            return 403, '请求标记缺失'
        return None

    async def read_json(self, scope, headers, receive):
        service, path = self.service, scope['path']
        if headers.get('transfer-encoding'):
            raise ValueError('不支持分块请求正文')
        if headers.get('content-type', '').split(';', 1)[0].strip().lower() != 'application/json':
            raise ValueError('请发送 JSON 请求')
        try:
            size = int(headers.get('content-length', '-1'))
        except ValueError:
            raise ValueError('请求长度无效') from None
        maximum = service.MAX_JSON_BYTES
        if path in {'/api/skills', '/api/skills/preview'}:
            maximum = 2 * 1024 * 1024  # JSON escapes can expand a 256 KiB UTF-8 Markdown document.
        if path == '/api/persona/import':
            maximum = service.MAX_IMPORT_BYTES * 4 // 3 + 4096
        chat = path in {'/api/chat', '/api/voice/transcribe', '/api/harness/action'}
        if chat:
            maximum = service.MAX_CHAT_BYTES
        if path in {'/api/settings', '/api/voice/settings'}:
            maximum = service.MAX_IMPORT_BYTES + service.MAX_JSON_BYTES
        if size < 0 or size > maximum:
            raise OverflowError()
        chunks, count = [], 0
        async with asyncio.timeout(20):
            while True:
                event = await receive()
                if event['type'] == 'http.disconnect':
                    raise ValueError('请求正文不完整')
                part = event.get('body', b'')
                count += len(part)
                if count > maximum:
                    raise OverflowError()
                if count > size:
                    raise ValueError('请求长度无效')
                chunks.append(part)
                if not event.get('more_body', False):
                    scope.setdefault('state', {})['_pet_body_consumed'] = True
                    break
        if count != size:
            raise ValueError('请求正文不完整')
        body = b''.join(chunks)
        try:
            data = json.loads(body.decode('utf-8'))
        except (ValueError, UnicodeError):
            raise ValueError('JSON 请求格式无效') from None
        if not isinstance(data, dict):
            raise ValueError('JSON 请求必须是对象')
        upload = path == '/api/harness/action' and data.get('action') == 'upload' and isinstance(data.get('content_base64'), str)
        if chat and not upload and data.get('image') is None and not data.get('attachments') and size > service.MAX_JSON_BYTES:
            raise OverflowError()
        return body

    async def __call__(self, scope, receive, send):
        if scope['type'] != 'http':
            return await self.app(scope, receive, send)

        async def secure_send(event):
            if event['type'] == 'http.response.start':
                headers = MutableHeaders(scope=event)
                for key, value in SECURITY_HEADERS.items():
                    headers[key] = value
                # The application embeds its workbench in the main content area.
                # Only this local page accepts an ancestor from the same origin.
                if scope['path'] == '/harness.html' and event['status'] == 200:
                    headers['Content-Security-Policy'] = SECURITY_HEADERS['Content-Security-Policy'].replace(
                        "frame-ancestors 'none'", "frame-ancestors 'self'")
            await send(event)

        async def reject(status, message):
            response = JSONResponse({'error': message}, status_code=status)
            await response(scope, receive, secure_send)

        headers = Headers(scope=scope)
        rejected = self.rejection(scope, headers)
        if rejected:
            await discard_small_rejected_body(scope, headers, receive)
            return await reject(*rejected)
        if scope['method'] in MUTATIONS:
            try:
                body = await self.read_json(scope, headers, receive)
            except OverflowError:
                await discard_small_rejected_body(scope, headers, receive)
                return await reject(413, '请求内容超过允许大小')
            except (ValueError, TimeoutError) as error:
                await discard_small_rejected_body(scope, headers, receive)
                return await reject(400, str(error) or '请求正文读取超时')
            delivered = False

            async def replay_body():
                nonlocal delivered
                if not delivered:
                    delivered = True
                    return {'type': 'http.request', 'body': body, 'more_body': False}
                return await receive()

            return await self.app(scope, replay_body, secure_send)
        return await self.app(scope, receive, secure_send)
