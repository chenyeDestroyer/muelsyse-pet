"""MCP v1 transports. A probe initializes and lists tools without invoking one."""
import asyncio
from contextlib import asynccontextmanager, AsyncExitStack
from contextvars import ContextVar
import os
import re
from pathlib import Path
from typing import Literal
from urllib.parse import urlsplit

from pydantic import AliasChoices, BaseModel, ConfigDict, Field, model_validator

_sessions = ContextVar('mcp_turn_sessions', default=None)


@asynccontextmanager
async def turn_sessions():
    """Each transport is opened and closed in the same task (required by AnyIO)."""
    handles = {}
    closing = asyncio.Event()
    token = _sessions.set((handles, closing))
    try:
        yield
    finally:
        _sessions.reset(token)
        closing.set()
        for task, ready in handles.values():
            if not ready.done():
                task.cancel()
        await asyncio.gather(*(task for task, _ in handles.values()),return_exceptions=True)


@asynccontextmanager
async def tool_session(endpoint, key):
    pool = _sessions.get()
    if pool is None:
        async with connected(endpoint) as client:
            yield client
        return
    handles, closing = pool
    if key not in handles:
        ready = asyncio.get_running_loop().create_future()
        async def owner():
            try:
                async with connected(endpoint) as client:
                    ready.set_result(client)
                    await closing.wait()
            except Exception as exc:
                if not ready.done():
                    ready.set_exception(exc)
                    ready.exception()
                raise
        handles[key] = (asyncio.create_task(owner()), ready)
    task, ready = handles[key]
    if task.done():
        await task
        raise ConnectionError('MCP session closed')
    yield await asyncio.shield(ready)


class Endpoint(BaseModel):
    model_config = ConfigDict(extra='forbid', strict=True)
    type: Literal['stdio','http','streamable-http','streamable_http','streamableHttp'] | None = Field(
        default=None, validation_alias=AliasChoices('type','transport'))
    url: str = ''
    command: str = ''
    cwd: str = ''
    args: list[str] = Field(default_factory=list)
    env: dict[str, str] = Field(default_factory=dict)
    headers: dict[str, str] = Field(default_factory=dict)

    @model_validator(mode='after')
    def check_transport(self):
        if bool(self.url) == bool(self.command):
            raise ValueError('每个服务须提供 url 或 command 其中一项')
        if self.url:
            parsed = urlsplit(self.url)
            if (parsed.scheme not in ('https', 'http') or not parsed.hostname or parsed.username
                    or parsed.password or parsed.fragment or self.type == 'stdio' or self.args or self.env or self.cwd):
                raise ValueError('HTTP 服务请使用 http(s) 地址，可选 headers')
        elif self.type not in (None,'stdio') or self.headers or not self.command.strip():
            raise ValueError('stdio 服务请填写 command，可选 args 和 env')
        if self.cwd and (not Path(self.cwd).is_absolute() or not Path(self.cwd).is_dir()):
            raise ValueError('cwd 须为已存在的绝对目录')
        return self


def parse_config(raw):
    from pydantic import ValidationError
    servers = raw.get('mcpServers')
    if set(raw) != {'mcpServers'} or not isinstance(servers, dict) or not servers:
        raise ValueError('请填写带有 mcpServers 对象的 JSON 配置')
    result = {}
    for name, value in servers.items():
        if not re.fullmatch(r'[a-zA-Z0-9_.-]{1,64}', name):
            raise ValueError('服务名支持字母、数字、下划线、点和短横线，最长 64 字符')
        try:
            result[name] = Endpoint.model_validate(value)
        except ValidationError as exc:
            problem = exc.errors(include_input=False, include_url=False)[0]
            raise ValueError(f"{name} 配置无效：{'.'.join(map(str, problem['loc']))} {problem['msg']}") from None
    return result


def expand(value):
    def variable(match):
        key = match[1]
        if key not in os.environ:
            raise ValueError(f'缺少环境变量 {key}')
        return os.environ[key]
    return re.sub(r'\$\{([A-Za-z_][A-Za-z_0-9]*)\}', variable, value)


@asynccontextmanager
async def connected(endpoint):
    import httpx
    from mcp import ClientSession, StdioServerParameters, stdio_client
    from mcp.client.streamable_http import streamable_http_client
    async with AsyncExitStack() as stack:
        if endpoint.url:
            client = await stack.enter_async_context(httpx.AsyncClient(
                headers={k: expand(v) for k, v in endpoint.headers.items()}, timeout=30))
            reader, writer, _ = await stack.enter_async_context(streamable_http_client(endpoint.url, http_client=client))
        else:
            params = StdioServerParameters(command=endpoint.command, args=endpoint.args, cwd=endpoint.cwd or None,
                                          env={k: expand(v) for k, v in endpoint.env.items()})
            reader, writer = await stack.enter_async_context(stdio_client(params))
        session = await stack.enter_async_context(ClientSession(reader, writer))
        await session.initialize()
        yield session


def connection_error(exc):
    while isinstance(exc, BaseExceptionGroup) and exc.exceptions:
        exc = exc.exceptions[0]
    if isinstance(exc, TimeoutError):
        return '连接或工具响应超时'
    if isinstance(exc, FileNotFoundError):
        return '找不到 stdio 启动程序，请检查 command'
    if isinstance(exc, ValueError) and str(exc).startswith('缺少环境变量 '):
        return str(exc)
    response = getattr(exc, 'response', None)
    if response is not None:
        return f'MCP 服务返回 HTTP {response.status_code}'
    return f'MCP 通信失败（{type(exc).__name__}），请检查服务地址、启动参数和认证配置'


async def discover(endpoint):
    tools, seen_cursors = {}, set()
    try:
        async with asyncio.timeout(30), connected(endpoint) as session:
            cursor = None
            while True:
                page = await session.list_tools(cursor=cursor)
                for tool in page.tools:
                    if tool.name in tools:
                        raise ValueError('MCP 返回了重复的工具名')
                    from jsonschema.validators import validator_for
                    validator_for(tool.inputSchema).check_schema(tool.inputSchema)
                    tools[tool.name] = {'name':tool.name, 'description':tool.description or tool.name,
                                        'schema':tool.inputSchema}
                cursor = page.nextCursor
                if not cursor:
                    return list(tools.values())
                if cursor in seen_cursors:
                    raise ValueError('MCP 工具目录分页游标重复')
                seen_cursors.add(cursor)
    except Exception as exc:
        raise ValueError(connection_error(exc)) from None
