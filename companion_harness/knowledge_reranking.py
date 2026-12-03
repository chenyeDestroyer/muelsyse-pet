"""知识检索专用重排：有限候选、一次请求、失败保留原顺序，复用本轮用量账本。"""
import math
import os
from uuid import uuid4

import httpx

from agent_core.usage import CURRENT_USAGE
from agent_core.usage_journal import UsagePersistenceError

INSTRUCTION = ("Given a learner's question, retrieve textbook passages that directly answer it. "
    'Respect the stated conditions, negations, and current focus rather than merely matching background topics.')


def enabled():
    return os.getenv('PET_KNOWLEDGE_RERANK_ENABLED', 'false').strip().lower() in ('1', 'true', 'yes', 'on')


def _usage(value):
    raw = value.get('usage') or value.get('meta', {}).get('tokens') or {}
    usage = {key: raw[key] for key in ('input_tokens', 'output_tokens', 'total_tokens')
             if type(raw.get(key)) is int and raw[key] >= 0}
    if 'total_tokens' not in usage and all(key in usage for key in ('input_tokens', 'output_tokens')):
        usage['total_tokens'] = usage['input_tokens'] + usage['output_tokens']
    return usage or None


def _order(value, size):
    results = value.get('results')
    if not isinstance(results, list) or len(results) != size:
        raise ValueError('incomplete_rerank_results')
    indices, scores = [], []
    for item in results:
        index, score = item.get('index'), item.get('relevance_score')
        if (type(index) is not int or not 0 <= index < size or type(score) not in (int, float)
                or not math.isfinite(score)):
            raise ValueError('invalid_rerank_index_or_score')
        indices.append(index)
        scores.append(score)
    if set(indices) != set(range(size)) or scores != sorted(scores, reverse=True):
        raise ValueError('duplicate_or_unsorted_rerank_results')
    return indices, dict(zip(indices, scores))


def rerank(query, candidates):
    """仅接收已经授权的候选正文；不读数据库、不扩展来源、不执行无限重试。"""
    info = {'status': 'disabled', 'candidate_count': len(candidates)}
    if not enabled():
        return info
    model = os.getenv('RERANK_MODEL', 'Qwen/Qwen3-Reranker-8B').strip()
    key = os.getenv('RERANK_API_KEY', '').strip()
    base = os.getenv('RERANK_BASE_URL', 'https://api.siliconflow.cn/v1').strip().rstrip('/')
    info['model'] = model
    if not key or not model or not base:
        return {**info, 'status': 'not_configured'}
    if len(candidates) < 2:
        return {**info, 'status': 'too_few_candidates'}
    documents = [c['title'] + '\n' + c['text'] for c in candidates]
    try:
        timeout = float(os.getenv('RERANK_TIMEOUT_SECONDS', '8'))
        timeout = min(30, max(1, timeout)) if math.isfinite(timeout) else 8
    except ValueError:
        timeout = 8
    identifier, ledger = uuid4().hex, CURRENT_USAGE.get()
    if ledger:
        ledger.start(identifier, ['usage:knowledge_rerank'], model=model, provider='siliconflow',
                     metadata={'phase': 'knowledge_rerank'})
    usage = None
    try:
        payload = {'model': model, 'query': query, 'documents': documents,
                   'top_n': len(documents), 'return_documents': False, 'instruction': INSTRUCTION}
        with httpx.Client(timeout=timeout, follow_redirects=False) as client:
            response = client.post(base + '/rerank', json=payload, headers={
                'Authorization': 'Bearer ' + key, 'Content-Type': 'application/json', 'X-Trace-Id': identifier})
            response.raise_for_status()
            value = response.json()
        usage = _usage(value)
        order, scores = _order(value, len(candidates))
    except UsagePersistenceError:
        raise
    except Exception as error:
        if ledger:
            ledger.finish(identifier, usage, 'failed', error_type=type(error).__name__,
                          usage_source='provider_usage' if usage else 'not_provided')
        # 不返回错误正文、请求头或异常repr，避免鉴权信息进入工具消息和日志。
        return {**info, 'status': 'fallback', 'error_type': type(error).__name__}
    if ledger:
        ledger.finish(identifier, usage, usage_source='provider_usage' if usage else 'not_provided',
                      response_id=value.get('id'))
    return {**info, 'status': 'completed', 'order': order, 'scores': scores}
