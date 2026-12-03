"""业务搜索的embedding调用回执；兼容客户端保留服务商usage，不估算账单。"""
import asyncio
from uuid import uuid4

from agent_core.usage import CURRENT_USAGE


def embed(backend, texts, *, query=False, phase='record_embedding'):
    """一批至多16片/一个查询；兼容通用适配器，未提供usage时明确未知。"""
    identifier, ledger = uuid4().hex, CURRENT_USAGE.get()
    model = getattr(backend, 'model', type(backend).__name__)
    if ledger:
        ledger.start(identifier, ['usage:'+phase], model=model, provider='embedding',
                     metadata={'phase':phase+('_query' if query else '_index')})
    usage = None
    try:
        # 当前安装的OpenAIEmbeddings会丢弃response.usage；直接使用其兼容客户端和同一参数。
        from langchain_openai import OpenAIEmbeddings
        if isinstance(backend, OpenAIEmbeddings) and not backend.check_embedding_ctx_length:
            response = backend.client.create(input=texts, **backend._invocation_params)
            response = response if isinstance(response, dict) else response.model_dump()
            raw = response.get('usage') or {}
            prompt, total = raw.get('prompt_tokens'), raw.get('total_tokens')
            if type(prompt) is int and type(total) is int and prompt == total:
                usage = {'input_tokens':prompt, 'output_tokens':0, 'total_tokens':total}
            data = sorted(response['data'], key=lambda r:r['index'])
            if [r['index'] for r in data] != list(range(len(texts))):
                raise ValueError('embedding索引缺失或重复')
            vectors = [r['embedding'] for r in data]
        else:
            vectors = [backend.embed_query(texts[0])] if query else backend.embed_documents(texts)
        if len(vectors) != len(texts):
            raise ValueError('embedding数量不一致')
    except BaseException as error:
        if ledger:
            ledger.finish(identifier, usage, 'cancelled' if isinstance(error, asyncio.CancelledError) else 'failed',
                          error_type=type(error).__name__, usage_source='provider_usage' if usage else 'not_provided')
        raise
    if ledger:
        ledger.finish(identifier, usage, usage_source='provider_usage' if usage else 'not_provided')
    return vectors
