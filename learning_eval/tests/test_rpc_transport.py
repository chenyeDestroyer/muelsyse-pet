"""真实回环 WebSocket 的协议/业务验证；业务数据使用既有隔离夹具。"""
import json
import unittest
from websockets.sync.client import connect
from websockets.exceptions import InvalidStatus
from learning_eval.tests import test_fastapi_web as fixtures


class RpcTransportTests(unittest.TestCase):
    def setUp(self):
        self.fixture = fixtures.FastAPIWebTests()
        self.fixture.setUp()
        self.addCleanup(self.fixture.doCleanups)
        self.fixture.start()
        self.service = self.fixture.service
        self.url = self.service.url.replace('http:', 'ws:') + 'rpc'

    def socket(self, **kwargs):
        return connect(self.url, origin=self.service.url.rstrip('/'),
                       additional_headers={'Cookie': self.fixture.cookie}, proxy=None, **kwargs)

    def call(self, socket, method, params=None, identifier='1'):
        socket.send(json.dumps({'jsonrpc':'2.0','id':identifier,'method':method,'params':params or {}}))
        while True:
            result=json.loads(socket.recv(timeout=5))
            if result.get('id') == identifier:return result

    def test_rpc_entry_is_registered(self):
        self.assertTrue(any(getattr(r,'path',None)=='/rpc' for r in self.service.app.routes),
                        '应用需要真实WebSocket RPC入口')

    def test_catalog_and_existing_business_validation(self):
        with self.socket() as ws:
            catalog=self.call(ws,'system.describe')['result']
            methods={r['path']:r['method'] for r in catalog['routes'] if r['verb']=='GET'}
            state=self.call(ws,methods['/api/state'],identifier='2')['result']['data']
            self.assertEqual(state['active_session_id'], self.fixture.session)
            chat=next(r['method'] for r in catalog['routes'] if r['path']=='/api/chat')
            bad=self.call(ws,chat,{'body':{'message':12}},'3')
            self.assertEqual(bad['error']['code'],-32602)
            self.assertFalse(self.fixture.calls)

    def test_bad_protocol_unknown_method_and_duplicate_id(self):
        with self.socket() as ws:
            ws.send('{')
            self.assertEqual(json.loads(ws.recv(timeout=3))['error']['code'],-32700)
            self.assertEqual(self.call(ws,'unknown')['error']['code'],-32601)
            self.assertEqual(self.call(ws,'system.describe',identifier='1')['error']['code'],-32600)
            ws.send(json.dumps({'jsonrpc':'1.0','id':2,'method':'system.describe'}))
            self.assertEqual(json.loads(ws.recv(timeout=3))['error']['code'],-32600)

    def test_handshake_requires_authentication_and_same_origin(self):
        with self.assertRaises(InvalidStatus):
            connect(self.url,origin='https://example.com',additional_headers={'Cookie':self.fixture.cookie},proxy=None)
        with self.assertRaises(InvalidStatus):
            connect(self.url,origin=self.service.url.rstrip('/'),proxy=None)

    def test_subscribe_replays_real_runtime_events(self):
        cursor=self.fixture.runtime.snapshot()['event_cursor']
        self.fixture.runtime._publish('trace',{'event':'offline_probe'})
        with self.socket() as ws:
            result=self.call(ws,'events.subscribe',{'after':cursor})
            self.assertTrue(result['result']['subscribed'])
            event=json.loads(ws.recv(timeout=4))
            self.assertEqual(event['method'],'run.event')
            self.assertEqual(event['params']['type'],'trace')
            self.assertGreater(event['params']['id'],cursor)

    def test_batch_and_notification(self):
        with self.socket() as ws:
            ws.send(json.dumps([{'jsonrpc':'2.0','method':'system.describe'}, 1,
                                {'jsonrpc':'2.0','method':'system.describe','id':None},
                                {'jsonrpc':'2.0','method':'unknown','id':2.5}]))
            reply=json.loads(ws.recv(timeout=4))
            self.assertEqual(len(reply),3)
            self.assertEqual(reply[0]['error']['code'],-32600)
            self.assertIn('result',reply[1])
            self.assertEqual(reply[2]['id'],2.5)
            ws.send(json.dumps([{'jsonrpc':'2.0','method':'system.describe'}]))
            with self.assertRaises(TimeoutError):ws.recv(timeout=.15)

    def test_desktop_disables_http_business_but_rpc_still_works(self):
        self.service.desktop_mode=True
        self.assertEqual(self.fixture.request('/api/state')[0],403)
        with self.socket() as ws:
            catalog=self.call(ws,'system.describe')['result']['routes']
            method=next(r['method'] for r in catalog if r['path']=='/api/state')
            self.assertIn('active_session_id',self.call(ws,method,identifier='2')['result']['data'])

    def test_chat_acceptance_and_reconnect_replay(self):
        cursor=self.fixture.runtime.snapshot()['event_cursor']
        with self.socket() as ws:
            routes=self.call(ws,'system.describe')['result']['routes']
            chat=next(r['method'] for r in routes if r['path']=='/api/chat')
            result=self.call(ws,chat,{'body':{'message':'离线通信测试','session_id':self.fixture.session}},'chat')
            self.assertEqual(result['result']['status'],202)
        self.assertTrue(self.fixture.runtime.wait_idle(5))
        self.assertEqual(self.fixture.calls,['离线通信测试'])
        with self.socket() as ws:
            self.call(ws,'events.subscribe',{'after':cursor})
            types=[]
            for _ in range(40):
                record=json.loads(ws.recv(timeout=4))['params']
                types.append(record['type'])
                if record['type']=='done':break
            self.assertIn('chunk',types)
            self.assertIn('done',types)


if __name__=='__main__':unittest.main()
