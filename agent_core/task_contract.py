"""当前委派的交付约定；不负责拆任务、选择角色或判断答案是否正确。"""
import json
from langchain_core.messages import HumanMessage

LEGACY_OUTPUT = '完成当前委派 task，返回实际成果、来源或操作回执，以及影响本委派交付的限制。'
COMPLETION_SCOPE = (
    '先读本轮用户原话与追加要求，再参考主管的 objective 和 expected_output，结合当前可用工具判断自己负责哪一部分。'
    '委派超出用户需求的部分跳过，不为它查询、重试或报告缺口。分给其他角色的工作不属于你的交付。'
    '已取得负责部分所需的证据就提交成果。用户确实需要而你无能力取得的部分，如实交回已有成果和实际限制。'
)


def normalize_output(value):
    """输入交付要求或旧调用的 None；返回非空文本，非法参数在启动任务前报错。"""
    if value is None:  # 兼容旧 Python 调用和历史任务，不假装这是模型填写的要求。
        return LEGACY_OUTPUT
    if not isinstance(value, str) or not value.strip():
        raise ValueError('expected_output 须为 非空交付要求')
    return value.strip()


def delegation_message(item, task, task_id):
    """输入任务记录、带程序交接资料的执行文本、任务 ID；返回当前委派消息。

    objective 始终取登记时的 task；前置成果另放参考字段，避免变成新的交付要求。
    """
    objective = item.get('task', task)
    payload = {'task_id': task_id, 'objective': objective,
               'expected_output': normalize_output(item.get('expected_output')),
               'contract_origin': 'explicit' if item.get('expected_output') else 'legacy_default',
               'completion_scope': COMPLETION_SCOPE}
    reference = task[len(objective):].strip() if task.startswith(objective) else task
    if reference:  # 保留运行时注入的前置成果与缺口，不重写或丢弃证据。
        payload['handoff_reference_only'] = reference
    return HumanMessage(content='当前委派及交付要求：\n' + json.dumps(payload, ensure_ascii=False),
                        additional_kwargs={'context_origin': {'kind': 'delegated_task', 'source_id': task_id}})
