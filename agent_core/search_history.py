"""Retrieve saved search receipts and arrange their linked dialogue; no new business search."""
from copy import deepcopy
import hashlib
import json
import re
import time

from companion_harness.knowledge_scoring import bm25_scores
from record_embeddings import embed
from record_search import vector_value
from .material_catalog import words


def search_text(row):
    parts = [row.get('query', ''), row.get('original_text', '')]
    for item in row.get('candidates', []):
        parts.extend(str(item.get(key, '')) for key in ('topic', 'excerpt'))
    return '\n'.join(parts)


def mentioned(identifier, query):
    return bool(identifier and re.search(r'(?<![A-Za-z0-9_-])' + re.escape(str(identifier)) + r'(?![A-Za-z0-9_-])', query))


def retrieve(store, conversation, thread, query, *, recent=(), exclude_message_id='',
             embeddings=None, signature='', limit=6, index_limit=64):
    """All scoped receipts are eligible for lexical/ID recall; semantic indexing is incremental."""
    rows = [r for r in store.history(thread) if not exclude_message_id or
            r.get('trigger_message_id') != exclude_message_id]
    texts = [search_text(r) for r in rows]
    query_terms = words(query)
    lexical_scores = bm25_scores([words(text) for text in texts], query_terms)
    lexical = sorted((i for i, value in enumerate(lexical_scores) if value > 0),
                     key=lambda i: (-lexical_scores[i], -rows[i]['search_seq']))
    stats = {'available_count': len(rows), 'selected_count': 0, 'method': 'bm25',
             'semantic_configured': embeddings is not None, 'indexed_count': 0,
             'pending_index_count': len(rows), 'warnings': [], 'links': [], 'limit': limit}
    vectors, semantic_scores, semantic = {}, {}, []
    if embeddings is not None and rows:
        signature = signature or type(embeddings).__name__ + ':' + str(getattr(embeddings, 'model', ''))
        digests = [hashlib.sha256(text.encode()).hexdigest() for text in texts]
        try:
            with store.connect() as db:
                db.execute('CREATE TABLE IF NOT EXISTS record_search_vectors('
                           'user_id TEXT,thread_id TEXT,search_id TEXT,signature TEXT,digest TEXT,vector TEXT,'
                           'PRIMARY KEY(user_id,thread_id,search_id,signature))')
                cached = {r['search_id']: dict(r) for r in db.execute(
                    'SELECT * FROM record_search_vectors WHERE user_id=? AND thread_id=? AND signature=?',
                    (store.user_id, thread, signature))}
            for i, row in enumerate(rows):
                old = cached.get(row['search_id'])
                if old and old['digest'] == digests[i]:
                    try:
                        vectors[i] = vector_value(json.loads(old['vector']))
                    except (ValueError, TypeError):
                        pass
            pending = [i for i in dict.fromkeys([*lexical, *range(len(rows))]) if i not in vectors][:index_limit]
            deadline = time.monotonic() + 8
            for offset in range(0, len(pending), 16):
                if time.monotonic() >= deadline:
                    stats['warnings'].append('index_time_limit')
                    break
                batch = pending[offset:offset+16]
                values = [vector_value(v) for v in embed(embeddings, [texts[i] for i in batch],
                                                       phase='search_history_embedding')]
                if len({len(v) for v in values}) != 1:
                    raise ValueError('inconsistent_embedding_dimensions')
                with store.connect() as db:
                    for i, vector in zip(batch, values):
                        db.execute('INSERT OR REPLACE INTO record_search_vectors VALUES(?,?,?,?,?,?)',
                                   (store.user_id, thread, rows[i]['search_id'], signature, digests[i], json.dumps(vector)))
                        vectors[i] = vector
            if vectors and query.strip():
                qv = vector_value(embed(embeddings, [query], query=True, phase='search_history_embedding')[0])
                for i, vector in vectors.items():
                    value = sum(a*b for a, b in zip(qv, vector_value(vector, len(qv))))
                    if value >= .45:
                        semantic_scores[i] = value
                semantic = sorted(semantic_scores, key=lambda i: (-semantic_scores[i], -rows[i]['search_seq']))
                stats['method'] = 'hybrid_rrf'
        except Exception as error:
            semantic, semantic_scores = [], {}
            stats['warnings'].append('embedding_failed:' + type(error).__name__)
    elif embeddings is None:
        stats['warnings'].append('embedding_not_configured')
    stats.update(indexed_count=len(vectors), pending_index_count=len(rows)-len(vectors))
    scores, reasons = {}, {}
    for code, ranking in (('keyword_match', lexical), ('semantic_match', semantic)):
        for rank, i in enumerate(ranking, 1):
            scores[i] = scores.get(i, 0) + 1/(60+rank)
            reasons.setdefault(i, []).append(code)
    assistants = [r for r in recent if r.get('role') == 'assistant']
    last_reply = assistants[-1] if assistants else {}
    continuation = bool(re.search(r'刚才|上面|前面|上述|那道|那次|那条|第[一二三四五六七八九十\d]+[道个项条]|继续', query))
    for i, row in enumerate(rows):
        identifiers = [row['search_id']]
        identifiers += [str(c.get(key, '')) for c in row.get('candidates', []) for key in ('resource_id', 'archive_id')]
        if any(mentioned(value, query) for value in identifiers):
            reasons.setdefault(i, []).append('explicit_id')
            scores[i] = scores.get(i, 0) + 2
        if continuation and row.get('trigger_message_id') and row['trigger_message_id'] == last_reply.get('in_reply_to'):
            reasons.setdefault(i, []).append('dialogue_reference')
            scores[i] = scores.get(i, 0) + 1
    order = sorted(scores, key=lambda i: (-scores[i], -rows[i]['search_seq']))[:limit]
    selected, exchanges = [], {}
    for i in order:
        row = deepcopy(rows[i])
        message_id = row.get('trigger_message_id', '')
        exchange, link = [], 'legacy_unlinked'
        if message_id:
            try:
                exchange = exchanges.get(message_id) or conversation.read_exchange(thread, message_id)
                link = 'linked' if exchange else 'message_missing'
            except (ValueError, OSError):
                link = 'source_unavailable'
            if exchange:
                exchanges[message_id] = exchange
        row['history_selection'] = {
            'reasons': reasons[i], 'method': stats['method'],
            'matched_terms': sorted(query_terms & words(texts[i])),
            'semantic_score': semantic_scores.get(i), 'retrieval_score': scores[i],
            'link_status': link, 'history_group_id': message_id if exchange else '',
            'turn_seq': exchange[0]['seq'] if exchange else None,
            'display_order_source': 'assistant_original',
            'notice': '历史搜索快照；候选顺序见工具结果，用户看到的顺序须核对助手原文；当前记录按真实编号核验。'}
        selected.append(row)
        stats['links'].append({'search_id': row['search_id'], 'message_id': message_id, 'status': link})
    stats.update(selected_count=len(selected), matched_count=len(scores),
                 unselected_count=max(0, len(scores)-len(selected)),
                 dialogue_status=('linked' if any('dialogue_reference' in r['history_selection']['reasons'] for r in selected)
                                  else 'unresolved' if continuation else 'not_requested'))
    return selected, exchanges, stats


def ordered_materials(sources):
    """Presentation only: split linked pairs into views after admission; never split admission units."""
    materials = [s.material() for s in sources]
    pairs = {s['source_id']: s for s in materials if s['kind'] == 'history_pair'}
    searches = {}
    for item in materials:
        group = item['origin'].get('history_group_id')
        if item['kind'] == 'record_search_context' and group in pairs:
            searches.setdefault(group, []).append(item)
    historical = [s for s in materials if s['kind'] == 'history_pair' or
                  (s['kind'] == 'record_search_context' and s['origin'].get('history_group_id') in searches)]
    if not historical:
        return materials
    groups = sorted(pairs, key=lambda key: (pairs[key]['origin'].get('turn_seq', float('inf')), key))
    arranged = []
    for group in groups:
        pair = pairs[group]
        receipts = sorted(searches.get(group, []), key=lambda s: s['origin'].get('search_seq', 0))
        if not receipts or pair['representation'] in ('supervisor_events', 'supervisor_event_summary'):
            arranged.append(pair)
            arranged.extend(receipts)
            continue
        # Persisted public replies can combine several streamed stages. State that granularity explicitly.
        for phase in ('question', 'answer'):
            content = [m for m in pair['content'] if (m['source_id'] == group) == (phase == 'question')]
            if content:
                view = deepcopy(pair)
                view.update(content=content, presentation_part=phase)
                view['content_digest'] = hashlib.sha256(json.dumps(content, ensure_ascii=False, sort_keys=True).encode()).hexdigest()
                view['origin']['presentation_granularity'] = 'saved_public_reply; intermediate_stream_order_not_reconstructed'
                arranged.append(view)
            if phase == 'question':
                arranged.extend(receipts)
    result, inserted = [], False
    ids = {id(m) for m in historical}
    for item in materials:
        if id(item) in ids:
            if not inserted:
                result.extend(arranged)
                inserted = True
        else:
            result.append(item)
    return result


def group_coverage(all_sources, selected):
    groups = {}
    for source in all_sources:
        group = (source.origin or {}).get('history_group_id')
        if group:
            groups.setdefault(group, set()).add((source.kind, source.source_id))
    actual = {(s.kind, s.source_id) for s in selected}
    return [{'group_id': key, 'expected_count': len(ids), 'selected_count': len(ids & actual),
             'complete': ids <= actual} for key, ids in groups.items() if ids & actual]
