"""Compare returned evidence across rephrased searches in one task."""
import asyncio
import hashlib
import json
from urllib.parse import urlsplit, urlunsplit

from companion_harness.document_errors import error_feedback


def _source_key(url):
    if not isinstance(url, str):
        return None
    try:
        parts = urlsplit(url.strip())
        if parts.scheme not in ('http', 'https') or not parts.hostname or parts.username is not None:
            return None
    except ValueError:
        return None
    # Preserve meaningful query parameters, their order, fragments and path case.
    query = '&'.join(p for p in parts.query.split('&') if not p.lower().startswith('utm_'))
    return urlunsplit((parts.scheme, parts.netloc.lower(), parts.path or '/', query, parts.fragment))


SEARCH_RESULT_FIELDS = {'web_search': 'sources', 'search_notes': 'matches',
                        'knowledge_search': 'matches', 'record_search': 'candidates'}


def _evidence(tool, row):
    if not isinstance(row, dict):
        return None, ()
    if tool == 'web_search':
        return _source_key(row.get('url')), (row.get('snippet'),)
    if tool == 'search_notes':
        key = row.get('id')
        return key if isinstance(key, str) and key else None, (row.get('excerpt'),)
    if tool == 'knowledge_search':
        key = (row.get('knowledge_scope'), row.get('document_id'))
        context = row.get('context')
        body = context.get('content') if isinstance(context, dict) else context
        parts = (row.get('citation'), row.get('excerpt'), body)
    else:
        key = (row.get('resource_type'), row.get('resource_id'))
        parts = (row.get('source_version'), row.get('excerpt'))
    return key if all(isinstance(part, str) and part for part in key) else None, parts


class SearchProgress:
    limit = 3

    def __init__(self, tool):
        self.tool = tool
        self.seen_snippets = {}
        self.stale = 0
        self.lock = asyncio.Lock()

    @property
    def stopped(self):
        return self.tool == 'web_search' and self.stale >= self.limit

    def refusal(self):
        return error_feedback({
            'code': 'web_search_no_new_evidence', 'category': 'rejected',
            'message': '本任务连续三次联网查询未取得新网址或新片段。请使用已有材料、继续其他步骤，或说明缺失的证据。',
        }, tool='web_search', execution_state='not_started')

    def observe(self, sources):
        """Return labels in provider order. Only real search responses enter here."""
        labels = []
        for source in sources:
            key, parts = _evidence(self.tool, source)
            if key is None:
                labels.append('uncompared')
                continue
            fingerprints = set()
            for position, part in enumerate(parts):
                if isinstance(part, str) and part.strip():
                    text = ' '.join(part.split())
                    fingerprints.add((position, hashlib.sha256(text.encode('utf-8')).digest()))
            if key not in self.seen_snippets:
                self.seen_snippets[key] = set()
                label = 'new_source'
            elif fingerprints - self.seen_snippets[key]:
                label = 'new_snippet'
            else:
                label = 'repeat'
            self.seen_snippets[key].update(fingerprints)
            labels.append(label)

        if all(label == 'repeat' for label in labels):  # A genuine empty search also adds no evidence.
            self.stale += 1
        else:
            self.stale = 0
        progress = {'source_changes': labels, 'new_sources': labels.count('new_source'),
                    'known_sources_with_unseen_snippets': labels.count('new_snippet'),
                    'repeated_results': labels.count('repeat'),
                    'consecutive_without_new_evidence': self.stale, 'search_stopped': self.stopped}
        if self.stopped:
            progress['message'] = self.refusal()['error']['message']
        elif self.stale:
            progress['message'] = '本次没有新增来源或片段。对照原任务，材料已够就交付；仍缺具体依据时，针对缺口查找或读取原文。'
        return progress

    def observe_receipt(self, payload):
        sources = payload.get(SEARCH_RESULT_FIELDS[self.tool])
        if payload.get('query_status') in ('found', 'empty') and isinstance(sources, list):
            return self.observe(sources)
        return None

    async def run(self, request, handler):
        from langchain_core.messages import ToolMessage

        if self.tool != 'web_search':
            return self.annotate(await handler(request))
        # Parallel web calls must see earlier results before spending another network request.
        async with self.lock:
            if self.stopped:
                return ToolMessage(content=json.dumps(self.refusal(), ensure_ascii=False),
                                   tool_call_id=request.tool_call['id'], status='error')
            return self.annotate(await handler(request))

    def annotate(self, result):
        from .tool_policy import result_failure
        failed, payload = result_failure(result)
        if not failed:
            progress = self.observe_receipt(payload)
            if progress is not None:
                content = json.dumps({**payload, 'search_progress': progress}, ensure_ascii=False)
                return result.model_copy(update={'content': content})
        return result
