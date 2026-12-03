"""模型连接的寿命：在所属异步环境关闭前释放，禁止跨请求借用缓存连接。"""
import os
from contextlib import AsyncExitStack, asynccontextmanager
from contextvars import ContextVar
from functools import wraps

from openai import DefaultAsyncHttpxClient, DefaultHttpxClient

_CLIENT_STACK = ContextVar('agent_model_client_stack', default=None)


@asynccontextmanager
async def model_client_scope():
    """输入无；产出资源作用域。退出时关闭其中创建的连接，异常和取消也执行清理。

    ContextVar 隔离不同请求；子任务继承当前作用域。必须先等待或取消子任务，
    再退出此作用域。调用者传入的模型不属于本作用域，不会被擅自关闭。
    """
    async with AsyncExitStack() as stack:
        token = _CLIENT_STACK.set(stack)
        try:
            yield
        finally:
            _CLIENT_STACK.reset(token)


def managed_model_clients(function):
    """输入异步入口；返回带资源清理的入口。模型可以在入口内部多轮复用。"""
    @wraps(function)
    async def wrapped(*args, **kwargs):
        async with model_client_scope():
            return await function(*args, **kwargs)
    return wrapped


def new_http_clients():
    """输入无；返回全新同步/异步客户端。SDK 自己选择匹配的 httpx 版本。

    正式入口由作用域管理关闭；在课外直接 load_model 的调用者须自行关闭
    model.http_client 和 await model.http_async_client.aclose()。
    """
    stack = _CLIENT_STACK.get()
    proxy = os.getenv('OPENAI_PROXY') or None  # 保留显式代理；未设置时沿用 HTTP 客户端的环境代理。
    sync = DefaultHttpxClient(proxy=proxy)
    try:
        asynchronous = DefaultAsyncHttpxClient(proxy=proxy)
    except BaseException:
        sync.close()
        raise
    if stack is not None:
        stack.callback(sync.close)
        stack.push_async_callback(asynchronous.aclose)  # 在当前事件循环仍然有效时关闭。
    return sync, asynchronous
