"""拒绝HTTP输入后的有限收尾；仍拒绝请求，不扩大正文读取上限。"""
import asyncio
import unittest
from starlette.datastructures import Headers
from web_api.security import discard_small_rejected_body


class RejectedBodyTests(unittest.IsolatedAsyncioTestCase):
    async def test_chunked_rejection_drain_keeps_byte_and_time_bounds(self):
        calls=0
        async def oversized():
            nonlocal calls
            calls+=1
            return {'type':'http.request','body':b'x'*(2*1024*1024+1),'more_body':True}
        headers=Headers({'transfer-encoding':'chunked'})
        await asyncio.wait_for(discard_small_rejected_body({},headers,oversized),1)
        self.assertEqual(calls,1,'超过上限不能继续拉取后续数据')
        async def slow():
            await asyncio.sleep(10)
        await asyncio.wait_for(discard_small_rejected_body({},headers,slow),1)

    async def test_known_oversize_or_consumed_body_is_not_read_again(self):
        async def forbidden():raise AssertionError('不应读取已消费或声明超限正文')
        await discard_small_rejected_body({},Headers({'content-length':str(3*1024*1024)}),forbidden)
        await discard_small_rejected_body({'state':{'_pet_body_consumed':True}},
                                         Headers({'transfer-encoding':'chunked'}),forbidden)


if __name__=='__main__':unittest.main()
