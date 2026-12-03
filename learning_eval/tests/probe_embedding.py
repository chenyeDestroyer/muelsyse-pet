from uuid import uuid4


class ProbeEmbedding:
    """仅供显式--semantic探针：SDK兼容接口，保留服务商usage；不估算账单。"""
    def __init__(self, client, model, ledger):
        self.client,self.model,self.ledger=client,model,ledger

    def _embed(self, texts, phase):
        identifier=uuid4().hex
        self.ledger.start(identifier,['usage:knowledge_embedding'],model=self.model,provider='embedding',
                          metadata={'phase':phase})
        usage=None
        try:
            response=self.client.embeddings.create(model=self.model,input=texts,encoding_format='float')
            raw=response.model_dump() if not isinstance(response,dict) else response
            counts=raw.get('usage') or {}
            prompt,total=counts.get('prompt_tokens'),counts.get('total_tokens')
            if type(prompt) is int and type(total) is int and prompt==total:
                usage={'input_tokens':prompt,'output_tokens':0,'total_tokens':total}
            rows=sorted(raw['data'],key=lambda r:r['index'])
            if [r['index'] for r in rows]!=list(range(len(texts))):raise ValueError('embedding数量/索引不匹配')
            vectors=[r['embedding'] for r in rows]
        except BaseException as error:
            self.ledger.finish(identifier,usage,'failed',error_type=type(error).__name__,usage_source='provider_usage' if usage else 'not_provided')
            raise
        self.ledger.finish(identifier,usage,usage_source='provider_usage' if usage else 'not_provided')
        return vectors

    def embed_documents(self,texts):
        return self._embed(texts,'knowledge_index')

    def embed_query(self,query):
        return self._embed([query],'knowledge_query')[0]
