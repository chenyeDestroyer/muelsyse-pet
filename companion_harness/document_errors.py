"""共用工具错误反馈；保留业务协议，不暴露原始输入、密钥或底层堆栈。"""


def _received_type(item):
    """只读取输入的类型，不序列化输入，也不调用其自定义字符串方法。"""
    if item['type'] == 'missing':
        return 'missing'
    value = item.get('input')
    return {type(None): 'null', bool: 'boolean', int: 'integer', float: 'number',
            str: 'string', list: 'array', dict: 'object'}.get(type(value), 'non_json')


def error_feedback(detail, *, tool='', execution_state='unknown', **extra):
    """包装程序已确认安全的业务说明；未知异常必须先经过tool_error脱敏。"""
    result = {**extra, 'ok': False, 'error': dict(detail), 'execution_state': execution_state}
    if tool:
        result['tool'] = tool
    return result


class DocumentError(ValueError):
    def __init__(self, code, message, field='', **details):
        """输入稳定错误码、说明、字段及安全细节；生成可供工具协议反馈的业务异常。"""
        super().__init__(message)
        self.code, self.field, self.details = code, field, details

    def as_tool_error(self):
        """返回可序列化字典；调用者应将它作为 error ToolMessage 交回模型修正。"""
        details = dict(self.details)
        state = details.pop('execution_state', 'unknown')
        return error_feedback({'code': self.code, 'field': self.field,
                              'message': str(self), **details}, execution_state=state)


def validation_fields(error):
    """只返回结构路径和固定说明，不回显输入或自定义校验器的异常正文。"""
    messages = {'list_type': '必须是列表', 'string_type': '必须是字符串',
        'int_type': '必须是整数', 'int_parsing': '必须是整数', 'bool_type': '必须是布尔值',
        'missing': '必须提供此字段', 'extra_forbidden': '不支持此字段，请删除',
        'string_too_short': '字符串太短或为空', 'string_too_long': '字符串超出长度限制',
        'too_long': '超过工具声明的数量上限', 'too_short': '少于工具声明的数量下限',
        'greater_than_equal': '小于工具声明的最小值', 'less_than_equal': '超过工具声明的最大值',
        'model_type': '必须是符合字段定义的对象',
        'dict_type': '必须是对象', 'float_type': '必须是数值',
        'finite_number': '必须是有限数值，不能是NaN或无穷大',
        'literal_error': '必须从工具声明的枚举值中选择',
        'string_pattern_mismatch': '不符合工具声明的字符串格式',
        'invalid_rectangle': 'bbox须为[x0,y0,x1,y1]，且x1>x0、y1>y0；坐标单位为PDF point',
        'invalid_json_value': '必须是JSON值：字符串、数值、布尔值、空值、列表或对象'}
    fields = []
    # input仅用于提取类型；绝不将input、ctx或校验器自定义msg放进模型反馈。
    errors = error.errors(include_input=True, include_context=False, include_url=False)
    stage_objects = set()
    for entry in errors:
        loc = entry['loc']
        if 'PlanStage' in loc[:-1]:
            stage_objects.add(loc[:loc.index('PlanStage')])
    for item in errors:
        loc = item['loc']
        # 普通阶段允许对象或旧文字格式。对象内部已有精确错误时，隐藏无关的str分支错误。
        if loc and loc[-1] in ('str', 'constrained-str') and loc[:-1] in stage_objects:
            continue
        parts = [p for p in item['loc'] if p not in ('PlanStage', 'StagePatch', 'DocumentStage', 'str', 'constrained-str')]
        path = ''.join(f'[{p}]' if isinstance(p, int) else ('.' if i else '') + str(p)
                       for i, p in enumerate(parts))
        message = messages.get(item['type'], '不符合工具声明的字段约束')
        if item['type'] == 'list_type' and parts and parts[-1] in ('source_note_ids', 'source_sections'):
            source = '笔记' if parts[-1] == 'source_note_ids' else '章节'
            message = f'必须是字符串列表，每个元素使用已查证的{source}编号；不能是对象或裸字符串'
        expected = {'list_type': 'array', 'string_type': 'string', 'int_type': 'integer',
            'int_parsing': 'integer', 'bool_type': 'boolean', 'bool_parsing': 'boolean',
            'dict_type': 'object', 'model_type': 'object', 'float_type': 'number',
            'float_parsing': 'number', 'missing': 'required', 'extra_forbidden': 'omit_field'
        }.get(item['type'], 'see_tool_schema')
        fields.append({'path': path, 'message': message, 'type': item['type'],
                       'expected': expected, 'received_type': _received_type(item)})
    return fields


def tool_error(error, *, tool='', pre_execution=False):
    """共用异常适配器。只有调用入口确认尚未进入执行器，才报告not_started。"""
    if hasattr(error, 'as_tool_error'):
        result = dict(error.as_tool_error())
    else:
        from pydantic import ValidationError
        if isinstance(error, ValidationError):
            result = {'ok': False, 'error': {'code': 'invalid_parameters',
                'fields': validation_fields(error),
                'message': '按fields中的路径及工具Schema修正参数；不要重跑已经保存的操作。'}}
        else:
            message = '工具执行失败，执行结果尚未确认；先核对状态，不要盲目重试写入或宣称已完成'
            result = {'ok': False, 'error_type': type(error).__name__, 'message': message,
                      'error': {'code': 'tool_execution_failed', 'message': message}}
    result.setdefault('ok', False)
    if pre_execution:
        result['execution_state'] = 'not_started'
    else:
        result.setdefault('execution_state', 'unknown')
    if tool:
        result['tool'] = tool
    return result
