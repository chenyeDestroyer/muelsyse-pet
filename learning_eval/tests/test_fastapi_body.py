"""拒绝请求也要有限地处理传输层；不用网络便可确定性检查消费顺序。"""
import asyncio
import json
from types import SimpleNamespace
import unittest

from web_api.security import LocalOnlyMiddleware


class RejectedBodyTests(unittest.IsolatedAsyncioTestCase):
    async def reject(self, size, *, slow=False):
        service = SimpleNamespace(port=12345, _cookie='fixture', MAX_JSON_BYTES=65536,
            MAX_IMPORT_BYTES=1024*1024, MAX_CHAT_BYTES=49*1024*1024)
        scope = {'type':'http', 'method':'POST', 'path':'/api/sessions', 'client':('127.0.0.1',1),
            'headers':[(b'host',b'127.0.0.1:12345'),(b'cookie',b'pet_session=fixture'),
                (b'x-pet-request',b'1'),(b'content-type',b'application/json'),
                (b'content-length',str(size).encode())]}
        consumed, replies = [], []
        parts = [b'a'*32768, b'b'*32769]

        async def receive():
            if slow:
                consumed.append('waiting')
                await asyncio.sleep(10)
            part = parts.pop(0)
            consumed.append(len(part))
            return {'type':'http.request', 'body':part, 'more_body':bool(parts)}

        async def send(message):
            replies.append((message, list(consumed)))

        async def application(*_):
            self.fail('An oversized request must not invoke any business route')

        await asyncio.wait_for(LocalOnlyMiddleware(application, service)(scope, receive, send), 1)
        body = next(message['body'] for message, _ in replies if message['type']=='http.response.body')
        self.assertEqual(json.loads(body), {'error':'请求内容超过允许大小'})
        self.assertEqual(replies[0][0]['status'], 413)
        return consumed, replies

    async def test_small_oversize_is_drained_before_error_response(self):
        consumed, replies = await self.reject(65537)
        self.assertEqual(consumed, [32768,32769])
        self.assertEqual(replies[0][1], consumed)

    async def test_very_large_declared_body_is_not_drained(self):
        consumed, _ = await self.reject(64*1024*1024)
        self.assertEqual(consumed, [])

    async def test_slow_rejected_body_has_a_short_discard_deadline(self):
        consumed, _ = await self.reject(65537, slow=True)
        self.assertEqual(consumed, ['waiting'])


if __name__ == '__main__':
    unittest.main()
