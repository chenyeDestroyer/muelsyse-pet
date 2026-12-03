"""Only the authenticated desktop settings UI can test and register executable endpoints."""
from collections import OrderedDict
from pathlib import Path
import sys
import time
from typing import Literal
from uuid import uuid4

from fastapi import APIRouter, Depends
from pydantic import BaseModel, ConfigDict, Field

from agent_core.mcp_client import discover, Endpoint, parse_config
from agent_core.mcp_store import McpStore
from .dependencies import get_service

router = APIRouter(tags=['MCP'])


class Body(BaseModel):
    model_config = ConfigDict(extra='forbid')
    session_id: str


class Probe(Body):
    config: dict | None = None
    server: str | None = None


class Grant(BaseModel):
    model_config = ConfigDict(extra='forbid', strict=True)
    roles: list[Literal['supervisor','research','practice','learning','single']]
    readonly: bool = False


class Save(Body):
    ticket: str | None = None
    grants: dict[str,dict[str,Grant]]
    versions: dict[str,str | None] = Field(default_factory=dict)


class Remove(Body):
    server: str
    version: str


def store_for(service, session):
    service.runtime.repository.get(session)
    return McpStore(service.runtime.harness.workspace(session))


@router.get('/api/mcp')
def mcp_settings(session_id: str, service=Depends(get_service)):
    store = store_for(service,session_id)
    return {'servers':store.public(store.all()),'templates':{
        'stdio':{'mcpServers':{'text':{'command':sys.executable,'args':[str(
            Path(__file__).resolve().parents[1]/'agent_core'/'mcp_demo.py')]}}},
        'http':{'mcpServers':{'remote':{'type':'http','url':'http://127.0.0.1:8000/mcp'}}}}}


@router.post('/api/mcp/test')
async def mcp_test(body: Probe, service=Depends(get_service)):
    store = store_for(service,body.session_id)
    saved = store.all()
    if (body.config is None) == (body.server is None):
        raise ValueError('请选择一个已保存服务或输入新配置')
    if body.config is not None:
        endpoints = parse_config(body.config)
    elif body.server in saved:
        endpoints = {body.server:Endpoint.model_validate(saved[body.server]['endpoint'])}
    else:
        raise ValueError('服务不存在')
    entries = {}
    for name, endpoint in endpoints.items():
        try:
            tools = await discover(endpoint)
        except ValueError as exc:
            raise ValueError(f'{name}：{exc}') from None
        config = endpoint.model_dump()
        old = saved.get(name,{})
        grants = {}
        if old.get('endpoint') == config:
            for item in tools:
                if item in old['tools'] and item['name'] in old['grants']:
                    grants[item['name']] = old['grants'][item['name']]
        entries[name] = {'endpoint':config,'tools':tools,'grants':grants,'version':old.get('version')}
    tickets = service.__dict__.setdefault('_mcp_probes',OrderedDict())
    while tickets and (len(tickets)>=32 or next(iter(tickets.values()))[0] < time.monotonic()):
        tickets.popitem(last=False)
    key = uuid4().hex
    tickets[key] = (time.monotonic()+600, store.path, store.project, entries)
    return {'ticket':key, 'servers':store.public(entries)}


@router.post('/api/mcp/save')
async def mcp_save(body: Save, service=Depends(get_service)):
    store = store_for(service,body.session_id)
    if body.ticket:
        probe = getattr(service,'_mcp_probes',{}).get(body.ticket)
        if not probe or probe[0]<time.monotonic() or probe[1:3] != (store.path,store.project):
            raise ValueError('测试结果已失效，请重新测试连接')
        entries = probe[3]
        versions = {name:item.get('version') for name,item in entries.items()}
    else:
        saved = store.all()
        if not body.grants or not set(body.grants)<=saved.keys():
            raise ValueError('请先测试连接')
        entries = {name:saved[name] for name in body.grants}
        versions = body.versions
    if entries.keys()!=body.grants.keys():
        raise ValueError('请核对已测试的服务和授权清单')
    updated = {}
    for name, item in entries.items():
        grants = body.grants[name]
        if not set(grants) <= {t['name'] for t in item['tools']}:
            raise ValueError('授权含未发现的工具')
        updated[name] = {**item,'grants':{tool:g.model_dump() for tool,g in grants.items() if g.roles}}
    store.change(updated,versions)
    if body.ticket:
        service._mcp_probes.pop(body.ticket,None)
    return {'servers':store.public(store.all())}


@router.post('/api/mcp/remove')
def mcp_remove(body: Remove, service=Depends(get_service)):
    store = store_for(service,body.session_id)
    store.change({body.server:None},{body.server:body.version})
    return {'servers':store.public(store.all())}
