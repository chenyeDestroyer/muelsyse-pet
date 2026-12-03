"""纯运行期工具策略；不改变持久化记录格式，不重跑整个Agent。"""
import asyncio
from dataclasses import dataclass
import json


class OperationKeyRequired(ValueError):
    """明确发生在写入前的参数拒绝；不可套用于未知的写入异常。"""
    def as_tool_error(self):
        return {'ok': False, 'error': {'code': 'operation_key_required', 'field': 'operation_key',
            'message': '尚未写入：请补充非空operation_key（最多120字符），保持原业务参数不变后重试。'}}


# 兼容原来的公开常量；权限、证据和持久化共用同一份定义。
WRITE_ACTIONS = {'create','update','assess','record','advance','link_practice',
                 'begin','update_intake','revise','confirm','use','sync','import','delete','remember','forget',
                 'ask','answer','jump','edit_stage','insert_stage','observe'}
WRITE_TOOLS = {'write_note','save_practice_note','document_write','note_delete','document_analysis_submit'}
RECONCILABLE_WRITES = {'write_note','save_practice_note','practice_records','study_plan','learning_progress'}
DERIVED_TOOLS = {'document_prepare','document_formula_read','inspect_image'}
READ_TOOLS = {'activate_tools','list_notes','search_notes','read_note','web_search','read_attachment',
              'knowledge_search','knowledge_read','document_read','document_catalog','document_outline',
              'document_read_sections','document_page_source','document_analysis_read','record_search',
              'project_report','knowledge_graph'}
READ_ACTIONS = {
    'practice_records':{'list','read','current'}, 'learning_records':{'list','review','read','profile','recommend'},
    'study_plan':{'list','read','current'}, 'learning_progress':{'pending','read','evidence'},
    'knowledge_manage':{'list'}, 'memory_profile':{'read'}, 'task_board':{'list'},
}
TRANSIENT_CODES = {'timeout','request_timeout','service_unavailable','rate_limited','provider_timeout'}
TRANSIENT_TYPES = {'TimeoutError','ConnectionError','ConnectTimeout','ReadTimeout','ConnectError','ReadError'}
# submit_analysis 中这些检查全部位于唯一的save_json之前；按工具限定，不能推广到任意异常。
REJECTION_CODES = {'practice_records': {'operation_key_required','invalid_question','plan_not_active','practice_not_requested','practice_already_created','stage_binding_required','reference_too_long','invalid_mode','plan_changed','operation_key_conflict',
    'practice_review_conflict'},
    'write_note': {'version_conflict','note_title_conflict'},
    'document_analysis_submit':{
    'no_request','read_only','empty_analysis','empty_exclusion','stale_document',
    'invalid_citations','analysis_coverage','unread_sources','invalid_document_id',
    'invalid_scope','document_not_found','not_parsed'}}


@dataclass(frozen=True)
class ToolPolicy:
    kind: str
    is_write: bool = False
    reconcilable: bool = False
    retryable: bool = False


def tool_policy(name,args):
    if name.startswith('mcp_w_'):
        return ToolPolicy('external_effect', is_write=True)
    if name.startswith('mcp_r_'):
        return ToolPolicy('read')
    if name in WRITE_TOOLS or args.get('action') in WRITE_ACTIONS:
        return ToolPolicy('business_write',True,name in RECONCILABLE_WRITES)
    if name in DERIVED_TOOLS:return ToolPolicy('derived',retryable=True)
    if name in READ_TOOLS or args.get('action') in READ_ACTIONS.get(name,set()):
        return ToolPolicy('read',retryable=True)
    return ToolPolicy('unregistered')  # 旧工具仍可执行，但未登记能力不自动重试。


def result_failure(result):
    """只识别消息状态和顶层业务协议，笔记正文中的error字样不是错误。"""
    content=getattr(result,'content',None)
    try:payload=json.loads(content) if isinstance(content,str) else content
    except (ValueError,TypeError):payload=None
    payload=payload if isinstance(payload,dict) else {}
    failed=(getattr(result,'status',None)=='error' or payload.get('ok') is False
            or payload.get('query_status') == 'failed'
            or payload.get('status') in ('error','failed'))
    return failed,payload


def known_rejection(name,*,error=None,payload=None):
    """有明确前置校验契约才认定本次未写入；不从ValueError或错误正文推断。"""
    if error is not None:
        if isinstance(error, OperationKeyRequired):return True
        from .plan_schema import PlanValidationError
        if isinstance(error,PlanValidationError):return True
        from .practice_errors import PracticeValidationError
        if isinstance(error,PracticeValidationError):
            return name=='practice_records' and error.code in REJECTION_CODES.get(name,set())
        from pydantic import ValidationError
        from companion_harness.document_errors import DocumentError
        if isinstance(error,ValidationError):return False  # 可能来自工具内部的数据校验，不能证明调用前被拒绝。
        if isinstance(error,DocumentError) and name=='write_note':
            return error.code in REJECTION_CODES.get(name,set()) and error.details.get('execution_state')=='not_started'
        return isinstance(error,DocumentError) and error.code in REJECTION_CODES.get(name,set())
    detail=(payload or {}).get('error')
    code=detail.get('code') if isinstance(detail,dict) else None
    if name.startswith(('mcp_r_', 'mcp_w_')) and (payload or {}).get('execution_state') == 'not_started':
        return True
    if name=='write_note' and code in REJECTION_CODES['write_note']:
        return (payload or {}).get('execution_state')=='not_started'
    return isinstance(code,str) and ((code=='invalid_parameters' and (payload or {}).get('execution_state')=='not_started')
                                    or code in REJECTION_CODES.get(name,set()))


def _transient_exception(error):
    from companion_harness.jobs import JobConflict
    if isinstance(error,JobConflict):return False
    import httpx
    seen=set()
    while error is not None and id(error) not in seen:
        seen.add(id(error))
        if isinstance(error,(TimeoutError,ConnectionError,httpx.TimeoutException,httpx.NetworkError)):
            return True
        if isinstance(error,httpx.HTTPStatusError):
            return error.response.status_code in (429,500,502,503,504)
        # 派生文档处理会包装异常；只跟随真实异常因果，不按错误文本猜测。
        if getattr(error,'code',None) in ('invalid_parameters','invalid_scope','source_changed','invalid_document_id'):
            return False
        error=error.__cause__
    return False


def _transient_result(result):
    failed,payload=result_failure(result)
    if not failed:return False
    error=payload.get('error');error=error if isinstance(error,dict) else {}
    code=error.get('code') or payload.get('code')
    if code:return isinstance(code,str) and code in TRANSIENT_CODES
    kind=error.get('error_type') or payload.get('error_type')
    return isinstance(kind,str) and kind in TRANSIENT_TYPES


async def execute_tool(call,execute,*,check=None,on_retry=None):
    """最多一次机械重试；业务写入依靠原提交协议，不能因超时假定未写入。"""
    policy=tool_policy(call['name'],call.get('args',{}))
    maximum=2 if policy.retryable else 1
    for attempt in range(1,maximum+1):
        if check:check()
        try:
            result=await execute()
        except Exception as error:
            if attempt==maximum or not _transient_exception(error):raise
            reason=type(error).__name__
        else:
            if attempt==maximum or not _transient_result(result):return result
            reason='structured_transient_error'
        if check:check()
        if on_retry:on_retry({'tool':call['name'],'tool_call_id':call.get('id'),
                             'attempt':attempt+1,'max_attempts':maximum,'error_type':reason})
        await asyncio.sleep(.05*attempt)
