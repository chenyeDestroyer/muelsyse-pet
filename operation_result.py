"""业务回复附带状态，让图根据真实执行结果决定是否继续。"""
 # 接受内容和住哪个太，返回AI信息，包装作用
from typing import Literal
from langchain_core.messages import AIMessage

OperationStatus = Literal['success', 'needs_clarification', 'failed']


def operation_reply(text: str, status: OperationStatus = 'success') -> AIMessage:
    return AIMessage(content=text, additional_kwargs={'operation_status': status})
