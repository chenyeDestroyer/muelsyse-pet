"""路由依赖：从当前应用取共享服务，不在导入时创建真实运行时。"""
from urllib.parse import parse_qs

from fastapi import Request


def get_service(request: Request):
    return request.app.state.service


def query_value(request: Request, key: str, default=None):
    # 与旧网页保持一致：?session= 视为没有提供 session。
    return parse_qs(request.url.query).get(key, [default])[0]
