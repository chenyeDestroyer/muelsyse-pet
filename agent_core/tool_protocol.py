"""执行工具前的协议检查，以及模型可使用的纠错消息。"""
import os
from urllib.parse import urlsplit

from langchain_core.messages import AIMessage, HumanMessage
from .delivery import text_content


MAX_FORMAT_REPAIRS = 1


class ToolFormatFailure(RuntimeError):
    def result(self, scope):
        from .tool_repeat import incomplete_tool_result
        return incomplete_tool_result(scope, '工具调用未能修正，本批操作未执行。已提交的结果保留。',
                                      'tool_call_format_error', reason=str(self))


def bind_supervisor_tools(model, tools):
    """已知支持的官方地址自动开启 strict；未知兼容服务由用户明确选择。"""
    mode = os.getenv('PET_SUPERVISOR_STRICT_TOOLS', 'auto').strip().lower()
    if mode not in ('auto', 'on', 'off'):
        raise ValueError('PET_SUPERVISOR_STRICT_TOOLS 必须为 auto/on/off')
    strict = mode == 'on'
    if mode == 'auto' and hasattr(model, 'openai_api_base'):
        address = str(model.openai_api_base or 'https://api.openai.com/v1')
        url = urlsplit(address)
        path = url.path.rstrip('/')
        strict = url.scheme == 'https' and (
            (url.hostname == 'api.openai.com' and path in ('', '/v1'))
            or (url.hostname == 'api.deepseek.com' and path == '/beta'))
    # 不传 strict=False：旧兼容服务可能连这个字段都不接受。
    return model.bind_tools(tools, strict=True) if strict else model.bind_tools(tools)


def batch_format_issue(response):
    """只检查协议结构；缺必填业务字段仍交给原有工具 schema 校验。"""
    if response.invalid_tool_calls:
        return 'unparseable_arguments'
    calls = response.tool_calls
    identifiers = [call.get('id') for call in calls]
    if any(not isinstance(identifier, str) or not identifier.strip() for identifier in identifiers):
        return 'invalid_call_ids'
    if len(set(identifiers)) != len(identifiers):
        return 'invalid_call_ids'
    return None


def replace_rejected_batch(messages, response, issue):
    """整批未执行：删除损坏协议，仅保留已经公开的正文，不虚构工具回执。"""
    if messages and messages[-1] is response:
        messages.pop()
    content = text_content(response.content)
    if content:
        messages.append(AIMessage(content=content))
    reason = {'unparseable_arguments': '工具参数无法解析为 JSON 对象',
              'invalid_call_ids': '工具调用编号缺失或重复'}[issue]
    messages.append(HumanMessage(content=(
        '程序工具协议反馈（不是新用户要求，也不扩大原授权）：' + reason + '。'
        '本批全部工具调用均未执行，包括其中格式正确的调用；更早的调用与已成功写入不受影响。'
        '请根据原用户任务和已提供的工具定义，重新生成本批所需的工具调用；'
        '参数须为合法 JSON 对象，调用编号必须非空且互不重复。'
        '同一业务任务保持原 key，不重复已成功操作；不要复述已经向用户显示的正文。'
        '不要把这里的格式错误当作查询无结果或保存成功。无法修正时如实说明阻碍。')))
