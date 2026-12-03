"""原表按固定归属条件查无记录的业务结果；不捕获未知KeyError或SQL故障。"""
class _MissingResource:
    code = 'record_not_found'

    def as_tool_error(self):
        # 读取已执行；外层写入是否有副作用未知，不能据此豁免写入核验。
        return {'ok':False, 'error':{'code':self.code, 'message':self.args[0],
                'scope':'当前用户和当前项目的指定记录'}, 'execution_state':'unknown'}


class MissingRecordError(_MissingResource, KeyError):
    """兼容原仓库KeyError，只在SELECT确实返回零行时抛出。"""


class MissingEventError(_MissingResource, ValueError):
    """兼容原批改事件ValueError，只表示按归属查询未命中。"""
