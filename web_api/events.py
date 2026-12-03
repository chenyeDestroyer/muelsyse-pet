"""SSE 是进度通知通道，不负责运行 Agent。阻塞等待移到线程池。"""
from functools import partial
import json

import anyio
from fastapi import APIRouter, Depends, Request
from fastapi.responses import JSONResponse, StreamingResponse

from .dependencies import get_service, query_value

router = APIRouter(tags=['事件流'])


class EventResponse(StreamingResponse):
    def __init__(self, service, after):
        self.service, self.after = service, after
        super().__init__(self.frames(), media_type='text/event-stream', headers={'X-Accel-Buffering': 'no'})

    async def frames(self):
        yield 'retry: 2000\n\n'
        while not self.service._stop.is_set():
            events = await anyio.to_thread.run_sync(
                partial(self.service.runtime.events_since, self.after, timeout=1), abandon_on_cancel=True)
            if not events:
                yield ': keepalive\n\n'
            for event in events:
                payload = json.dumps(event, ensure_ascii=False)
                yield f'id: {event["id"]}\nevent: {event["type"]}\ndata: {payload}\n\n'
                self.after = event['id']

    async def __call__(self, scope, receive, send):
        try:
            await super().__call__(scope, receive, send)
        finally:
            # 连接断开/取消/服务退出都释放；即使生成器尚未开始也不泄漏名额。
            self.service._streams.release()


@router.get('/api/events', response_class=StreamingResponse)
def events(request: Request, service=Depends(get_service)):
    """使用 after 或 Last-Event-ID 续接；缓存过期时发送 reset。"""
    after = max(int(query_value(request, 'after', '0')), int(request.headers.get('last-event-id', '0')))
    if after < 0:
        raise ValueError('事件游标无效')
    if not service._streams.acquire(blocking=False):
        return JSONResponse({'error': '事件连接过多，请稍后重试'}, status_code=429)
    return EventResponse(service, after)
