"""JSON-RPC 2.0 transport: authenticated socket, existing validated business handlers.

ASGI dispatch stays in-process. No loopback HTTP request, arbitrary URL forwarding,
or second copy of business authorization. Static UI assets keep their own loader.
"""
import asyncio
import base64
from collections import Counter
from http.cookies import SimpleCookie
import json
import math
import secrets
from urllib.parse import quote, urlencode

import httpx
from fastapi import WebSocket, WebSocketDisconnect
from fastapi.routing import APIRoute

MAX_BINARY = 32 * 1024 * 1024
CHUNK_BYTES = 192 * 1024


class RpcFault(Exception):
    def __init__(self, code, message, data=None):
        self.code, self.message, self.data = code, message, data

    def value(self):
        return {'code': self.code, 'message': self.message, **({'data': self.data} if self.data is not None else {})}


class RpcGateway:
    """传入应用、端口与认证函数；登记 /rpc 和业务方法目录。

    各窗口共用有上限的执行集合。方法名由真实路由生成，参数仍交给
    原业务处理器校验；模型、数据库和授权规则继续使用同一份实现。
    """
    def __init__(self, app, *, port, token, cookie='pet_session', runtime=None,
                 internal_headers=None, max_request=None):
        self.app, self.port, self.token, self.cookie = app, port, token, cookie
        self.runtime = runtime
        self.internal_headers = internal_headers or {}
        self.max_request = max_request or (lambda: 32 * 1024 * 1024)
        self.operations = set()
        self.connections = 0
        self.routes = {}
        counts = Counter()
        for route in app.routes:
            if not isinstance(route, APIRoute) or not route.path.startswith(('/api/', '/character/avatar', '/artifacts/', '/download/')):
                continue
            if route.path in ('/api/events', '/api/openapi.json'):
                continue
            for verb in sorted(route.methods):
                method = route.name + '.' + verb.lower()
                counts[method] += 1
                if counts[method] != 1:
                    raise ValueError('RPC method collision: ' + method)
                self.routes[method] = (route, verb)
        app.add_api_websocket_route('/rpc', self.serve)

    def authorized(self, socket):
        host = f'127.0.0.1:{self.port()}'
        headers = socket.headers
        if not socket.client or socket.client.host != '127.0.0.1':return False
        if headers.get('host') != host or headers.get('origin') != 'http://' + host:return False
        cookies = SimpleCookie()
        try:
            cookies.load(headers.get('cookie', ''))
            item = cookies.get(self.cookie)
            return item is not None and secrets.compare_digest(item.value, self.token())
        except (ValueError, TypeError):return False

    async def dispatch(self, method, params):
        """传入目录方法名与结构化参数；返回业务数据/文件，失败抛 RpcFault。

        ASGITransport 在当前进程内调用现有 FastAPI：复用其 Pydantic
        校验和权限检查。此处不会另建一条 HTTP 网络连接。
        """
        if method not in self.routes:raise RpcFault(-32601, '方法不存在')
        if not isinstance(params, dict) or set(params) - {'path', 'query', 'body'}:
            raise RpcFault(-32602, '参数须为path、query、body组成的对象')
        route, verb = self.routes[method]
        paths, query = params.get('path', {}), params.get('query', [])
        if not isinstance(paths, dict) or set(paths) != set(route.param_convertors):
            raise RpcFault(-32602, '路径参数不匹配')
        if (not isinstance(query, list) or len(query)>100 or any(
                not isinstance(p, list) or len(p)!=2 or any(not isinstance(v,str) for v in p) for p in query)):
            raise RpcFault(-32602, '查询参数无效')
        path = route.path
        for name, converter in route.param_convertors.items():
            value = paths[name]
            if not isinstance(value,str) or len(value)>2048 or any(p in ('.','..') for p in value.replace('\\','/').split('/')):
                raise RpcFault(-32602, '路径参数无效')
            # Explicit route parameters only. Encoded slashes are rejected to preserve the route identity.
            if '/' in value or '\\' in value:raise RpcFault(-32602, '路径参数不能包含分隔符')
            path = path.replace('{'+name+'}',quote(value,safe='')).replace('{'+name+':path}',quote(value,safe=''))
        body = params.get('body')
        if body is not None and not isinstance(body,dict):raise RpcFault(-32602, '正文须为对象')
        if verb in ('GET','HEAD') and body is not None:raise RpcFault(-32602, '查询方法不接受正文')
        origin = f'http://127.0.0.1:{self.port()}'
        headers = {'Cookie': f'{self.cookie}={self.token()}', 'Origin':origin,
                   'X-Pet-Request':'1', **self.internal_headers}
        raw = json.dumps(body,ensure_ascii=False,allow_nan=False).encode() if body is not None else None
        if raw is not None:headers['Content-Type']='application/json'
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=self.app,client=('127.0.0.1',0)),
                                    base_url=origin,trust_env=False) as client:
            response=await client.request(verb,path+('?' + urlencode([tuple(pair) for pair in query]) if query else ''),headers=headers,content=raw)
        content_type=response.headers.get('content-type','application/octet-stream')
        if len(response.content)>MAX_BINARY:raise RpcFault(-32003,'结果超过传输大小上限')
        if response.status_code>=400:
            try:data=response.json()
            except ValueError:data={'error':'业务操作失败'}
            code=-32602 if response.status_code in (400,422) else -32000
            raise RpcFault(code,str(data.get('error','业务操作失败')),{'status':response.status_code,'body':data})
        headers={k:v for k,v in response.headers.items() if k in ('content-type','content-disposition')}
        if 'application/json' in content_type:
            return {'status':response.status_code,'headers':headers,'data':response.json()}
        return {'status':response.status_code,'headers':headers,'_binary':response.content}

    async def serve(self, socket: WebSocket):
        """管理一条窗口连接：校验握手、配对请求、推送事件、清理订阅。

        窗口关闭只结束连接。已经接受的操作继续完成，窗口重连通过
        run_id、业务状态和事件游标核对结果，避免自动重复执行写入。
        """
        if not self.authorized(socket) or self.connections>=8:
            await socket.close(code=1008);return
        self.connections+=1
        await socket.accept()
        lock=asyncio.Lock()
        control=asyncio.Lock()
        closed=False
        seen=set()
        active=set()
        subscription=None
        blobs={}

        async def send(message):
            if closed:return
            try:
                async with lock:
                    async with asyncio.timeout(8):await socket.send_json(message)
            except (TimeoutError,RuntimeError,WebSocketDisconnect,OSError):
                try: await socket.close(code=1013)
                except (RuntimeError, OSError): pass

        async def events(after):
            while not closed:
                batch=await asyncio.to_thread(self.runtime.events_since,after,1)
                for record in batch:
                    await send({'jsonrpc':'2.0','method':'run.event','params':record})
                    after=record['id']

        async def execute(request, respond):
            nonlocal subscription
            identifier=request.get('id')
            notify='id' not in request
            method=request['method']; params=request.get('params',{})
            start_events=None
            try:
                if not isinstance(params,dict):raise RpcFault(-32602,'参数须为对象')
                if method=='system.describe':
                    if params:raise RpcFault(-32602,'此方法不接收参数')
                    result={'transport':'websocket-jsonrpc-2.0','routes':[
                        {'method':name,'path':route.path,'verb':verb} for name,(route,verb) in self.routes.items()]}
                elif method=='events.subscribe':
                    after=params.get('after',0)
                    if set(params)-{'after'} or type(after) is not int or after<0 or self.runtime is None:
                        raise RpcFault(-32602,'事件订阅参数无效')
                    if subscription:
                        subscription.cancel();await asyncio.gather(subscription,return_exceptions=True)
                    result={'subscribed':True};start_events=after
                elif method=='events.unsubscribe':
                    if subscription:
                        subscription.cancel();await asyncio.gather(subscription,return_exceptions=True)
                        subscription=None
                    result={'subscribed':False}
                elif method=='blob.read':
                    key=params.get('blob_id');offset=params.get('offset',0)
                    if set(params)-{'blob_id','offset'} or not isinstance(key,str) or key not in blobs or type(offset) is not int or offset<0:
                        raise RpcFault(-32602,'文件分块引用无效，请重新读取')
                    raw=blobs[key]
                    if offset>len(raw):raise RpcFault(-32602,'文件偏移越界')
                    part=raw[offset:offset+CHUNK_BYTES]
                    result={'base64':base64.b64encode(part).decode(),'offset':offset,'next':offset+len(part),'size':len(raw)}
                elif method=='blob.release':
                    key=params.get('blob_id')
                    if not isinstance(key,str):raise RpcFault(-32602,'文件引用无效')
                    blobs.pop(key,None);result={'released':True}
                else:
                    result=await self.dispatch(method,params)
                    if '_binary' in result:
                        raw=result.pop('_binary')
                        if len(blobs)>=8 or sum(len(v) for v in blobs.values())+len(raw)>MAX_BINARY*2:
                            raise RpcFault(-32003,'文件缓冲已满，请完成当前下载后重试')
                        key=secrets.token_urlsafe(16);blobs[key]=raw
                        result['blob']={'id':key,'size':len(raw),'chunk_bytes':CHUNK_BYTES}
                if not notify:await respond({'jsonrpc':'2.0','id':identifier,'result':result})
                if start_events is not None:subscription=asyncio.create_task(events(start_events))
            except RpcFault as error:
                if not notify:await respond({'jsonrpc':'2.0','id':identifier,'error':error.value()})
            except Exception:
                if not notify:await respond({'jsonrpc':'2.0','id':identifier,'error':{'code':-32603,'message':'服务执行异常，请检查任务状态后再操作'}})

        try:
            while True:
                text=await socket.receive_text()
                if len(text.encode('utf-8'))>self.max_request():
                    await send({'jsonrpc':'2.0','id':None,'error':{'code':-32003,'message':'请求超过大小上限'}});continue
                try:
                    value=json.loads(text,parse_constant=lambda value: (_ for _ in ()).throw(ValueError(value)))
                except ValueError:
                    await send({'jsonrpc':'2.0','id':None,'error':{'code':-32700,'message':'JSON格式无效'}});continue
                batch=value if isinstance(value,list) else [value]
                if not batch or len(batch)>16:
                    await send({'jsonrpc':'2.0','id':None,'error':{'code':-32600,'message':'请求批次须包含1至16项'}});continue
                if len(active)>=16 or len(self.operations)>=32:
                    errors=[{'jsonrpc':'2.0','id':r['id'],'error':{'code':-32001,'message':'请求处理中，请稍后重试'}}
                            for r in batch if isinstance(r,dict) and 'id' in r]
                    if errors: await send(errors if isinstance(value,list) else errors[0])
                    continue
                prepared=[]
                for request in batch:
                    fault=None
                    identifier=request.get('id') if isinstance(request,dict) else None
                    valid_id=identifier is None or type(identifier) in (str,int) or (type(identifier) is float and math.isfinite(identifier))
                    if (not isinstance(request,dict) or request.get('jsonrpc')!='2.0' or not isinstance(request.get('method'),str)
                        or set(request)-{'jsonrpc','id','method','params'} or not valid_id):
                        fault={'jsonrpc':'2.0','id':None,'error':{'code':-32600,'message':'JSON-RPC请求结构无效'}}
                    elif 'id' in request:
                        key=(type(identifier).__name__,identifier)
                        if key in seen:
                            fault={'jsonrpc':'2.0','id':identifier,'error':{'code':-32600,'message':'重复请求ID；请核对原操作状态'}}
                        else:seen.add(key)
                    prepared.append((request,fault))
                if len(seen)>4096:
                    await socket.close(code=1013);break

                async def process(entries, is_batch):
                    results=[]
                    async def respond(result):
                        if is_batch:results.append(result)
                        else:await send(result)
                    for request,fault in entries:
                        if fault:await respond(fault)
                        elif request['method'].startswith('events.'):
                            async with control:await execute(request,respond)
                        else:await execute(request,respond)
                    if is_batch and results:await send(results)

                task=asyncio.create_task(process(prepared,isinstance(value,list)))
                active.add(task);self.operations.add(task)
                task.add_done_callback(active.discard);task.add_done_callback(self.operations.discard)
        except (WebSocketDisconnect,RuntimeError,OSError):pass
        finally:
            closed=True
            self.connections-=1
            if subscription:
                subscription.cancel();await asyncio.gather(subscription,return_exceptions=True)
            # Accepted mutations retain their task until they finish. Reconnection never blindly replays them.
            blobs.clear()
