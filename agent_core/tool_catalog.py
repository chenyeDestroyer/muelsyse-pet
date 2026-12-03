"""Shared business tool assembly; duplicate names must describe the same bound implementation."""
import os
from contextvars import ContextVar

CURRENT_ACTOR = ContextVar("business_tool_actor", default=None)
from .tools import build_tools


def _function_key(function):
    if function is None:
        return None
    # Factories may create equivalent closures per role; compare code AND bound objects.
    return (getattr(function, '__code__', function), getattr(function, '__defaults__', None), getattr(function, '__kwdefaults__', None),
            id(getattr(function, '__self__', None)),
            tuple(id(cell.cell_contents) for cell in (getattr(function, '__closure__', None) or ())))


def union_tools(groups):
    """输入角色工具字典；返回工具并集。同名仅允许同schema、说明和绑定实现。"""
    merged = {}
    for group in groups.values():
        for item in group:
            previous = merged.get(item.name)
            if previous is not None:
                if (previous.get_input_schema().model_json_schema() != item.get_input_schema().model_json_schema()
                    or previous.description != item.description
                    or _function_key(getattr(previous, 'func', None)) != _function_key(getattr(item, 'func', None))
                    or _function_key(getattr(previous, 'coroutine', None)) != _function_key(getattr(item, 'coroutine', None))):
                    raise ValueError('Conflicting business tool: ' + item.name)
            else:
                merged[item.name] = item
    return list(merged.values())


def specialist_tools(tools, role):
    """只缩窄专业图暴露的搜索参数；原绑定函数、后台权限和单Agent目录不变。"""
    from pydantic import create_model
    from typing import Literal
    allowed = {'practice': Literal['practice_archive', 'practice_attempt'],
               'learning': Literal['learning_record']}.get(role)
    if allowed is None:
        return list(tools)
    result=[]
    for item in tools:
        if item.name=='record_search':
            schema=create_model(role+'RecordSearch',__base__=item.get_input_schema(),resource_type=(allowed,...))
            item=item.model_copy(update={'args_schema':schema})
        result.append(item)
    return result


def task_tools(tools, role, grants=None, *, turn=None):
    """任务菜单=已绑定角色能力的子集；返回的同一schema在实际invoke前仍会校验。"""
    from pydantic import create_model
    from typing import Literal, get_args
    from .tool_contracts import TaskToolGrant
    from companion_harness.document_errors import DocumentError
    candidates = {item.name: item for item in specialist_tools(tools, role)}
    role_names = set(candidates)
    if turn is not None:
        candidates = {item.name: item for item in turn_tools(candidates.values(), turn)}
    if grants is None:
        return list(candidates.values())  # 已持久化旧任务/可信内部入口兼容；新模型委派必须显式声明。
    selected, names = [], set()
    for raw in grants:
        grant = raw if isinstance(raw, TaskToolGrant) else TaskToolGrant.model_validate(raw)
        if grant.name in role_names and grant.name not in candidates:
            raise DocumentError('invalid_tool_scope', '本轮用户指令未授权该工具的操作。请按本轮请求完成其余交付。',
                                field='tool_scope', tool_name=grant.name, restriction='current_user_request',
                                execution_state='not_started')
        if grant.name not in candidates or grant.name in names:
            raise DocumentError('invalid_tool_scope', '工具未配置、非本角色能力或重复声明。',
                                field='tool_scope', execution_state='not_started')
        names.add(grant.name); item = candidates[grant.name]
        fields = item.get_input_schema().model_fields
        if 'action' in fields:
            allowed = set(get_args(fields['action'].annotation))
            actions = list(dict.fromkeys(grant.actions))
            if not actions or not set(actions) <= allowed:
                excluded = sorted(set(actions) & set((item.metadata or {}).get('turn_excluded_actions', ())))
                if excluded:
                    raise DocumentError('invalid_tool_scope', 'tool_scope.actions 中有本轮用户指令未授权的动作。请完成已授权的交付；缩小委派菜单或更换角色不能授权同一动作。',
                                        field='tool_scope.actions', tool_name=grant.name, allowed_actions=sorted(allowed),
                                        restriction='current_user_request', excluded_actions=excluded, execution_state='not_started')
                raise DocumentError('invalid_tool_scope', 'tool_scope.actions 只能从当前菜单选择完成委派所需的动作。',
                                    field='tool_scope.actions', tool_name=grant.name, allowed_actions=sorted(allowed),
                                    execution_state='not_started')
            schema = create_model(role + item.name + 'TaskScope', __base__=item.get_input_schema(),
                                  action=(Literal[tuple(actions)], ...))
            item = item.model_copy(update={'args_schema': schema,
                'metadata': {**(item.metadata or {}), 'role_actions': sorted(allowed)}})
        elif grant.actions:
            raise DocumentError('invalid_tool_scope', '此工具没有action参数，actions应为空。',
                                field='tool_scope.actions', execution_state='not_started')
        selected.append(item)
    return selected


def turn_tools(tools, turn):
    """把本轮明确禁止的动作从菜单移除；执行器仍按同一原文再次授权检查。"""
    from typing import Literal, get_args
    from pydantic import create_model
    from .context import policy_text
    from .permissions import TOOL_RESOURCES, writes_forbidden
    from .tool_policy import WRITE_ACTIONS, WRITE_TOOLS
    from study_plan_service import confirmation_only_turn
    text = policy_text(turn)
    result = []
    for item in tools:
        resource = TOOL_RESOURCES.get(item.name, '*')
        if item.name.startswith('mcp_w_') and writes_forbidden(text,'*'):
            continue
        field = item.get_input_schema().model_fields.get('action')
        if field is not None:
            choices = list(get_args(field.annotation))
            metadata = item.metadata or {}
            role_actions = metadata.get('role_actions', choices)
            excluded = {a for a in role_actions if a in WRITE_ACTIONS and writes_forbidden(text, resource, a)}
            if item.name == 'practice_records' and 'create' in role_actions and turn and confirmation_only_turn(turn):
                excluded.add('create')
            allowed = [a for a in choices if a not in excluded]
            if choices and not allowed:
                continue
            if excluded:
                updates = {'metadata': {**metadata, 'turn_excluded_actions': sorted(excluded)}}
                if allowed != choices:
                    updates['args_schema'] = create_model(item.name + 'TurnScope', __base__=item.get_input_schema(),
                                                          action=(Literal[tuple(allowed)], ...))
                item = item.model_copy(update=updates)
        elif item.name in WRITE_TOOLS and writes_forbidden(text, resource, 'delete' if item.name == 'note_delete' else 'create'):
            continue
        result.append(item)
    return result


def build_tool_catalog(workspace, *, web=False, vision=False, semantic=False, extra_tools=None):
    """输入可信工作区与能力开关；返回角色目录，供两种执行器共用同一装配规则。"""
    backend = None
    if web:
        from web_search_service import BaiduSearch
        key = os.getenv('BAIDU_SEARCH_API_KEY', '')
        if key:
            backend = BaiduSearch(key)
    retriever = None
    if semantic:
        from note_retrieval import get_retriever
        retriever = get_retriever(workspace.notes)
    from .agents import load_model
    vision_model = None
    if vision:
        from vision_config import resolve_vision_config
        if resolve_vision_config(require_key=False)['api_key']:
            vision_model = load_model(True)
    groups = build_tools(workspace, backend, vision_model, retriever)
    disabled = ({'web_search'} if backend is None else set()) | ({'inspect_image'} if vision_model is None else set())
    groups = {role: [tool for tool in tools if tool.name not in disabled] for role, tools in groups.items()}
    for role, additions in (extra_tools or {}).items():
        groups[role].extend(additions)  # 显式注入的已绑定能力不依赖默认服务配置。
    union_tools(groups)  # Fail before either architecture starts on ambiguous capability definitions.
    return groups
