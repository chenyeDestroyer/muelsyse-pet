"""练习业务的安全错误协议；不把底层异常或密钥直接交给模型。"""


class PracticeValidationError(ValueError):
    def __init__(self, code, message, field='', **details):
        """输入稳定错误码、修正说明和字段；保存供工具反馈的业务错误。"""
        super().__init__(message)
        self.code, self.field = code, field
        self.details=details

    def as_tool_error(self):
        """返回模型可理解的结构；只有明确的业务校验错误采用这条通道。"""
        return {'ok': False, 'error': {'code': self.code, 'field': self.field, 'message': str(self),**self.details}}


class PracticeReviewFailure(RuntimeError):
    """审题依赖未能完成；题目尚未落库，相同参数和操作编号可重试。"""
    CODES = {'practice_review_invalid': 'upstream_protocol', 'practice_review_unavailable': 'upstream_service'}

    def __init__(self, code, message):
        super().__init__(message)
        self.code, self.category = code, self.CODES[code]

    def as_tool_error(self):
        return {'ok': False, 'saved': False, 'execution_state': 'not_started',
                'error': {'code': self.code, 'category': self.category, 'origin': 'practice_review',
                          'recovery': 'retry_same_arguments_and_key', 'message': str(self)}}
