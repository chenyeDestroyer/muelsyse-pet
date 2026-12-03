"""Bind discovered tools to trusted roles and adapt MCP results at the tool boundary."""
import asyncio
from contextlib import contextmanager
from contextvars import ContextVar
from hashlib import sha256
import json
import re

from langchain_core.tools import StructuredTool
from langchain_core.runnables import RunnableConfig
from pydantic import BaseModel, ConfigDict

from .mcp_client import Endpoint, tool_session, connection_error
from .mcp_store import McpStore

_execution = ContextVar('mcp_execution', default=None)


@contextmanager
def executing(manager, actor, task_id, call_id):
    token = _execution.set((manager, actor, task_id, call_id))
    try:
        yield
    finally:
        _execution.reset(token)


def adapt(result, server, tool, receipt):
    """Preserve protocol order and JSON pointers. Binary bytes stay in the original receipt."""
    blocks, order = [], []
    facts = {'server':server, 'tool':tool, 'receipt_ref':receipt, 'content_order':order}

    def body(text, path):
        blocks.append({'text':text, 'ref':{**receipt, 'pointer':'/result/' + path}})
        return {'content_block':len(blocks)-1}

    structured = result.get('structuredContent')
    if structured is not None:
        facts['structured_content'] = body(json.dumps(structured,ensure_ascii=False), 'structuredContent')
    for index, item in enumerate(result.get('content', [])):
        path = f'content/{index}'
        row = {k:v for k,v in item.items() if k not in ('text','data','resource','_meta')}
        if item['type'] == 'text':
            text = item['text']
            try:
                duplicate = (structured is not None and
                             json.dumps(json.loads(text),sort_keys=True) == json.dumps(structured,sort_keys=True))
            except (ValueError, RecursionError):
                duplicate = False
            if duplicate:
                row['same_as'] = 'structuredContent'
            else:
                row.update(body(text, path+'/text'))
        if 'data' in item:
            row['data_ref'] = {**receipt,'pointer':'/result/'+path+'/data'}
        if 'resource' in item:
            resource = item['resource']
            row['resource'] = {k:v for k,v in resource.items() if k not in ('text','blob','_meta')}
            if 'text' in resource:
                row['resource'].update(body(resource['text'], path+'/resource/text'))
            if 'blob' in resource:
                row['resource']['blob_ref'] = {**receipt,'pointer':'/result/'+path+'/resource/blob'}
        order.append(row)
    return {'status':'error' if result.get('isError') else 'success', 'facts':facts, 'content_blocks':blocks}


class Arguments(BaseModel):
    model_config = ConfigDict(extra='forbid', strict=True)
    arguments: dict


class RemoteTool(StructuredTool):
    def get_input_schema(self, config=None):
        return Arguments

    async def _arun(self, *args, config: RunnableConfig, run_manager=None, **kwargs):
        from companion_harness.document_errors import DocumentError
        try:
            return await super()._arun(*args, config=config, run_manager=run_manager, **kwargs)
        except DocumentError as exc:
            return exc.as_tool_error()


def descriptor(schema):
    # Relocate document-local JSON pointers because the remote object sits under "arguments".
    if isinstance(schema, list):
        return [descriptor(item) for item in schema]
    if isinstance(schema, dict):
        return {k:('#/properties/arguments'+v[1:] if k in ('$ref','$dynamicRef') and isinstance(v,str)
                   and (v == '#' or v.startswith('#/')) else descriptor(v)) for k,v in schema.items()}
    return schema


def alias(server, name, readonly):
    identity = json.dumps([server,name],ensure_ascii=False).encode()
    stem = re.sub(r'[^a-zA-Z0-9_-]', '_', f'{server}__{name}')
    return ('mcp_r_' if readonly else 'mcp_w_') + stem[:43] + '_' + sha256(identity).hexdigest()[:12]


def reject(code, message, **detail):
    from companion_harness.document_errors import DocumentError
    raise DocumentError(code, message, **detail)


def bind_tool(store, server, spec, version, grant):
    from jsonschema.validators import validator_for
    from referencing import Registry
    validator = validator_for(spec['schema'])(spec['schema'], registry=Registry())
    name = spec['name']
    local = alias(server, name, grant['readonly'])

    async def invoke(arguments: dict):
        from .context import policy_text, retrieval_policy
        from .permissions import writes_forbidden
        state = _execution.get()
        if state is None:
            reject('mcp_scope_missing','缺少工具执行身份',execution_state='not_started')
        manager, actor, task_id, call_id = state
        current = store.all().get(server,{})
        if current.get('version') != version or actor not in current.get('grants',{}).get(name,{}).get('roles',[]):
            reject('mcp_grant_changed','工具授权已变更，请刷新任务菜单',execution_state='not_started')
        endpoint = Endpoint.model_validate(current['endpoint'])
        instruction = policy_text(manager.turn)
        if (not grant['readonly'] and writes_forbidden(instruction,'*')) or (
                endpoint.url and retrieval_policy(instruction)['reason'] == 'explicitly_offline'):
            reject('mcp_request_denied','当前请求限制了此工具操作',execution_state='not_started')
        issue = next(validator.iter_errors(arguments), None)
        if issue:
            reject('invalid_parameters',f'参数未通过远程工具契约（{issue.validator}）',
                   field=issue.json_path, expected=issue.validator_value, execution_state='not_started')
        try:
            async with asyncio.timeout(60), tool_session(endpoint,(actor,task_id,server,version)) as client:
                result = await client.call_tool(name,arguments)
        except Exception as exc:
            reject('mcp_call_failed',connection_error(exc),execution_state='unknown')
        packet = result.model_dump(mode='json',by_alias=True,exclude_none=True)
        # _meta belongs to the protocol client, not the model. Keep the model-readable result only.
        packet.pop('_meta',None)
        for block in packet.get('content',[]):
            block.pop('_meta',None)
            if isinstance(block.get('resource'),dict):
                block['resource'].pop('_meta',None)
        raw = json.dumps({'result':packet},ensure_ascii=False)
        ref = 'mcp-'+sha256(raw.encode()).hexdigest()
        if not manager.context.compactor.archive_receipt((actor,task_id),ref,call_id,raw):
            reject('mcp_archive_failed','服务已返回，但原文未归档；请核实执行结果',execution_state='unknown')
        receipt = {'history_ref':ref,'call_id':call_id}
        wire = adapt(packet,server,name,receipt)
        manager.log('mcp_receipt',agent=actor,task_id=task_id,tool=local,tool_call_id=call_id,
                    server=server,remote_tool=name,status=wire['status'],receipt_ref=receipt,
                    blocks=len(wire['content_blocks']))
        return wire

    return RemoteTool(name=local, description=f'{server} / {name} · '+spec['description'],
                      args_schema={'type':'object','properties':{'arguments':descriptor(spec['schema'])},
                                   'required':['arguments'],'additionalProperties':False},
                      coroutine=invoke)


def role_tools(workspace):
    from .mcp_store import ROLES
    groups = {role:[] for role in ROLES}
    if not getattr(workspace,'user_root',None):
        return groups
    store = McpStore(workspace)
    for server, record in store.all().items():
        for spec in record['tools']:
            grant = record['grants'].get(spec['name'])
            if grant and grant['roles']:
                item = bind_tool(store,server,spec,record['version'],grant)
                for role in grant['roles']:
                    groups[role].append(item)
    return groups


async def supervisor_call(manager, durable, tool, call):
    from langchain_core.messages import ToolMessage
    from langgraph.prebuilt.tool_node import ToolCallRequest
    from .tool_repeat import ExactReadRepeatGuard
    if not hasattr(manager,'mcp_repeat') or manager.mcp_repeat[0] != manager.request_id:
        manager.mcp_repeat = (manager.request_id, ExactReadRepeatGuard())
    async def perform(req):
        blocked = manager.mcp_repeat[1].admit(tool.name,req.tool_call['args'])
        if blocked:
            return ToolMessage(content=json.dumps(blocked),tool_call_id=call['id'],status='error')
        with executing(manager,'supervisor',None,call['id']):
            wire = await tool.ainvoke(req.tool_call['args'])
        return ToolMessage(content=json.dumps(wire,ensure_ascii=False),tool_call_id=call['id'],
                           status='error' if wire.get('ok') is False else wire['status'])
    request = ToolCallRequest(tool_call=call,tool=tool,state={},runtime=None)
    msg = await durable.tool(request,perform,'supervisor') if durable else await perform(request)
    result = json.loads(msg.content)
    if msg.status == 'error':
        if result.get('error'):
            detail = result['error']
            reject(detail['code'], detail['message'], **{k:v for k,v in detail.items() if k not in ('code','message')},
                   execution_state=result.get('execution_state','unknown'))
        reject('mcp_tool_failed', 'MCP 调用未成功', receipt=result)
    return result
