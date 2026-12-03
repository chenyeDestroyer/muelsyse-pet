"""历史角色错误的结构字段兼容；实际补派由主模型通过统一缺口协议决定。"""
import hashlib
import json

from record_sources import OWNERS

MAX_ROLE_ROUTES = 3  # 单请求的纠正上限；同时继续受 TaskManager 和模型总预算约束。


def canonical(arguments):
    """输入 record_search 参数；返回包含默认值的只读请求，非法参数返回 None。"""
    if not isinstance(arguments, dict) or set(arguments) - {'resource_type','query','action','limit'}:
        return None
    value = {'resource_type':arguments.get('resource_type'), 'query':arguments.get('query',''),
             'action':arguments.get('action','search'), 'limit':arguments.get('limit',5)}
    if (not isinstance(value['resource_type'],str) or value['resource_type'] not in OWNERS
            or value['action'] not in ('search','recall')
            or not isinstance(value['query'],str) or len(value['query']) > 1000
            or (value['action']=='search' and not value['query'].strip())
            or type(value['limit']) is not int or not 1 <= value['limit'] <= 10):
        return None
    return value


def route_request(call, payload, actor):
    """输入实际调用、真实工具错误和受信任角色；返回可改派契约，其他错误返回 None。"""
    error = payload.get('error',{}) if isinstance(payload,dict) else {}
    args = canonical(call.get('args')) if call.get('name') == 'record_search' else None
    if not args or not isinstance(error,dict) or error.get('code') != 'record_role_mismatch':
        return None
    owner = OWNERS[args['resource_type']]
    if (actor not in ('research','learning','practice') or actor == owner
            or error.get('required_owner') != owner or error.get('resource_type') != args['resource_type']):
        return None  # 角色和资源归属来自固定目录，模型不能借错误正文指定任意 Agent。
    encoded = json.dumps(args,sort_keys=True,ensure_ascii=False)
    return {'route_id':hashlib.sha256(encoded.encode('utf-8')).hexdigest()[:24],
            'tool':'record_search','arguments':args,'required_owner':owner}


# 历史导入路径兼容；统一缺口协议只反馈与验收，不会自动派任务。
from .task_gaps import task_blocks, reconcile
