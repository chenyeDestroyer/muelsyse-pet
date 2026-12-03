"""模型服务故障切换；不重放Agent/工具，保留独立用量与流式边界。"""
from copy import deepcopy
import os

import httpx
import openai
from pydantic import Field,PrivateAttr

from .budget import BudgetedChatOpenAI,estimate_input_tokens
from .usage import CURRENT_USAGE,UsageCallback


class FallbackContextError(ValueError):
    """备用容量不足，不能静默删减原问题或工具消息。"""


def service_failure(error):
    if isinstance(error,(openai.APIConnectionError,httpx.TimeoutException,httpx.NetworkError,TimeoutError,ConnectionError)):
        return True
    return isinstance(error,openai.APIStatusError) and (error.status_code in (408,429) or 500<=error.status_code<600)


class MiniMaxChatOpenAI(BudgetedChatOpenAI):
    """OpenAI兼容适配：当前ChatOpenAI不会自动保留厂商reasoning_content。"""
    def _create_chat_result(self,response,generation_info=None):
        result=super()._create_chat_result(response,generation_info)
        data=response if isinstance(response,dict) else response.model_dump()
        for generation,choice in zip(result.generations,data.get('choices',[])):
            reasoning=choice.get('message',{}).get('reasoning_content')
            if reasoning:generation.message.additional_kwargs['reasoning_content']=reasoning
        return result

    def _convert_chunk_to_generation_chunk(self,chunk,default_chunk_class,base_generation_info):
        result=super()._convert_chunk_to_generation_chunk(chunk,default_chunk_class,base_generation_info)
        choices=chunk.get('choices') or []
        reasoning=choices[0].get('delta',{}).get('reasoning_content') if choices else None
        if result is not None and reasoning:result.message.additional_kwargs['reasoning_content']=reasoning
        return result

    def _get_request_payload(self,input_,*,stop=None,**kwargs):
        payload=super()._get_request_payload(input_,stop=stop,**kwargs)
        for message,wire in zip(self._convert_input(input_).to_messages(),payload.get('messages',[])):
            reasoning=message.additional_kwargs.get('reasoning_content')
            if message.type in ('ai','AIMessageChunk') and reasoning:wire['reasoning_content']=reasoning
        # 备用服务未声明支持OpenAI strict约束；保留工具schema和本地参数核验。
        if payload.get('tools'):payload['tools']=deepcopy(payload['tools'])
        for tool in payload.get('tools') or []:
            if isinstance(tool,dict) and isinstance(tool.get('function'),dict):
                tool['function'].pop('strict',None)
        return payload


class ServiceFallbackChatOpenAI(BudgetedChatOpenAI):
    """公开调用边界切换，因此主/备各自触发真实模型回调和预算结算。"""
    fallback_model: BudgetedChatOpenAI|None=Field(default=None,exclude=True,repr=False)
    fallback_window_tokens: int | None=Field(default=None,exclude=True,repr=False)
    _fallback_scopes: set=PrivateAttr(default_factory=set)

    def _scope(self):
        ledger=CURRENT_USAGE.get()
        return ledger.trace_id if ledger is not None else 'client-lifetime'

    def _ready(self):return self.fallback_model is not None and self._scope() in self._fallback_scopes

    def _prepare(self,input_,config,kwargs,error=None):
        model=self.fallback_model
        config=dict(config or {});config.pop('run_id',None)  # 备用必须是独立调用，不能被usage按run_id去重。
        config['metadata']={**(config.get('metadata') or {}),'fallback_from':self.model_name,'fallback_to':model.model_name}
        kwargs=deepcopy(kwargs)
        kwargs.pop('model',None)
        messages=self._convert_input(input_).to_messages()
        reserve=kwargs.get('max_tokens') or kwargs.get('max_completion_tokens') or model.max_tokens or 0
        if self.fallback_window_tokens is not None and estimate_input_tokens(messages,kwargs)+int(reserve)>self.fallback_window_tokens:
            raise FallbackContextError('备用模型容量不足；原问题、工具关系与已保存成果保留，请调整容量或材料范围')
        if error is not None:
            self._fallback_scopes.add(self._scope())
            ledger=CURRENT_USAGE.get()
            if ledger is not None:
                try:
                    ledger.emit('trace',{'event':'model_fallback','primary_model':self.model_name,
                        'fallback_model':model.model_name,'error_type':type(error).__name__,
                        'status_code':getattr(error,'status_code',None)})
                except Exception:ledger.issue('fallback_observer_failed')
        return config,kwargs

    async def ainvoke(self,input,config=None,*,stop=None,**kwargs):
        if self._ready():
            config,kwargs=self._prepare(input,config,kwargs)
            return await self.fallback_model.ainvoke(input,config,stop=stop,**kwargs)
        try:return await super().ainvoke(input,config,stop=stop,**kwargs)
        except Exception as error:
            if self.fallback_model is None or not service_failure(error):raise
            config,kwargs=self._prepare(input,config,kwargs,error)
            return await self.fallback_model.ainvoke(input,config,stop=stop,**kwargs)

    async def astream(self,input,config=None,*,stop=None,**kwargs):
        if self._ready():
            config,kwargs=self._prepare(input,config,kwargs)
            async for chunk in self.fallback_model.astream(input,config,stop=stop,**kwargs):yield chunk
            return
        emitted=False
        try:
            async for chunk in super().astream(input,config,stop=stop,**kwargs):
                emitted=True
                yield chunk
        except Exception as error:
            if emitted or self.fallback_model is None or not service_failure(error):raise
            config,kwargs=self._prepare(input,config,kwargs,error)
            async for chunk in self.fallback_model.astream(input,config,stop=stop,**kwargs):yield chunk

    def invoke(self,input,config=None,*,stop=None,**kwargs):
        if self._ready():
            config,kwargs=self._prepare(input,config,kwargs)
            return self.fallback_model.invoke(input,config,stop=stop,**kwargs)
        try:return super().invoke(input,config,stop=stop,**kwargs)
        except Exception as error:
            if self.fallback_model is None or not service_failure(error):raise
            config,kwargs=self._prepare(input,config,kwargs,error)
            return self.fallback_model.invoke(input,config,stop=stop,**kwargs)


def configure_fallback(primary):
    """仅load_model的文本客户端接入；两个服务各自创建连接、密钥与用量回调。"""
    enabled=os.getenv('PET_MODEL_FALLBACK_ENABLED','false').lower().strip()
    if enabled in ('false','0','no','off',''):return primary
    if enabled not in ('true','1','yes','on'):raise ValueError('备用模型开关必须为true或false')
    name=os.getenv('FALLBACK_MODEL','MiniMax-M3.1-Flash').strip()
    key=os.getenv('FALLBACK_API_KEY','').strip()
    base=os.getenv('FALLBACK_BASE_URL','https://api.minimax.cn/v1').strip().rstrip('/')
    if not name or not key or not base:raise ValueError('启用备用模型时必须配置独立的模型名、地址和密钥')
    timeout=float(os.getenv('FALLBACK_TIMEOUT_SECONDS','45'))
    if not 1<=timeout<=180:raise ValueError('备用模型容量或超时配置无效')
    from .model_lifecycle import new_http_clients
    sync,asynchronous=new_http_clients()
    minimax=name.lower().startswith('minimax')
    client=MiniMaxChatOpenAI if minimax else BudgetedChatOpenAI
    options=({'extra_body':{'reasoning_split':True},**({'reasoning_effort':'low'} if name=='MiniMax-M3.1-Flash' else {})} if minimax else {})
    primary.fallback_model=client(model=name,api_key=key,base_url=base,timeout=timeout,max_retries=0,
        callbacks=[UsageCallback(model=name,provider='minimax' if minimax else 'openai_compatible')],
        http_client=sync,http_async_client=asynchronous,openai_proxy='',stream_usage=True,
        default_headers={'Accept-Encoding':'identity'},**options)
    return primary
