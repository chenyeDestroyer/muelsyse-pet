"""Scoped original fact retrieval with optional derived vector caches."""
from contextlib import closing
from dataclasses import dataclass, replace
import hashlib
import json
import os
import re
import time

from agent_core.budget import local_token_count
from .knowledge_scoring import bm25_scores
from record_embeddings import embed
from record_search import terms, vector_value


def encoded(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True)


def fingerprint(value):
    return hashlib.sha256(encoded(value).encode()).hexdigest()


@dataclass(frozen=True)
class MemorySelectionPolicy:
    project_top_k: int = 8
    session_top_k: int = 4
    preference_top_k: int = 4
    relationship_top_k: int = 4
    total_top_k: int = 8
    token_budget: int | None = 3000
    index_batch_limit: int = 256
    similarity_threshold: float = .45

    @classmethod
    def from_env(cls):
        defaults = cls()
        fields = {
            'project_top_k': ('PET_MEMORY_PROJECT_TOP_K', 0, 50),
            'session_top_k': ('PET_MEMORY_SESSION_TOP_K', 0, 50),
            'preference_top_k': ('PET_L1_PREFERENCE_TOP_K', 0, 50),
            'relationship_top_k': ('PET_L1_RELATIONSHIP_TOP_K', 0, 50),
            'total_top_k': ('PET_L1_TOP_K', 0, 50),
            'token_budget': ('PET_L1_TOKENS', 256, 32000),
            'index_batch_limit': ('PET_MEMORY_INDEX_BATCH_LIMIT', 0, 4096),
        }
        values = {}
        for field, (name, minimum, maximum) in fields.items():
            value = int(os.getenv(name, str(getattr(defaults, field))))
            if not minimum <= value <= maximum:
                raise ValueError(f'{name} must be between {minimum} and {maximum}')
            values[field] = value
        return cls(**values)


def fact_text(row):
    return row['key'] + '\n' + row['content']


def source_ref(row):
    return {'memory_id': row['id'], 'version': row['version'],
            'source_id': row['source_id'], 'digest': fingerprint(fact_text(row))}


def selected_fact(row, kind, method, reasons, **details):
    return {'kind': kind, 'source_id': row['id'], 'version': str(row['version']),
            'representation': 'original',
            'content': {k: row[k] for k in ('key', 'content', 'kind', 'quote', 'source_id')},
            'origin': {'selector': 'memory_retrieval', 'layer': 'L1', 'memory_scope': row['scope'],
                       'message_id': row['source_id'], 'updated_at': row['updated_at'],
                       'selection': {'method': method, 'reasons': reasons, **details}}}


def packet_tokens(items):
    # Include the serialized provenance carried in the model packet, plus scope overhead.
    return sum(local_token_count(encoded(item)) + 128 for item in items)


class MemorySelector:
    def __init__(self, store, policy=None):
        self.store, self.policy = store, policy or MemorySelectionPolicy.from_env()
        with closing(store.connect()) as db, db:
            db.execute('''CREATE TABLE IF NOT EXISTS memory_vectors(
                memory_id TEXT, version INTEGER, signature TEXT, digest TEXT, vector TEXT,
                PRIMARY KEY(memory_id,signature))''')

    def rows(self, scopes):
        with closing(self.store.connect()) as db:
            db.execute('BEGIN')
            return {scope: [dict(r) for r in db.execute(
                'SELECT * FROM memories WHERE scope=? AND revoked=0 ORDER BY updated_at DESC,id',
                (scope,))] for scope in scopes}

    def retrieve(self, project, thread, question, *, character=None, recent=(), embeddings=None, signature=''):
        index_deadline = time.monotonic() + 8  # Stop starting new index batches after 8s; client timeout bounds an in-flight call.
        scopes = [('project:' + project, 'memory', self.policy.project_top_k),
                  ('session:' + thread, 'session_memory', self.policy.session_top_k)]
        if character is not None:
            scopes += [('preferences', 'preference', self.policy.preference_top_k),
                       ('relationship:' + project + ':' + character, 'relationship', self.policy.relationship_top_k)]
        all_rows = self.rows([scope for scope, _, _ in scopes])
        query = question.strip()
        # Only explicit conversational references expand the query; new topics stay independent.
        expanded = bool(re.search(r'继续|刚才|上面|前面|这个|那个|这些|结合我的|我的情况', query))
        if expanded:
            previous = [r['content'] for r in recent if r.get('role') == 'user'][-2:]
            query += '\n' + '\n'.join(previous)
        # A small, visible lexical expansion lets topic questions find general explanation preferences.
        # It only proposes candidates; the model still checks each card's conditions against this request.
        hints = []
        lexical_query = query
        if re.search(r'什么是|是什么|解释|讲解|讲讲|怎么理解|如何理解|为什么|explain|what is', query, re.I):
            hints.append('explanation_style')
            lexical_query += '\n讲解 解释顺序 表达风格 explanation_order detail_level'
        candidates, diagnostics = [], {'layer': 'L1', 'query': query, 'history_expanded': expanded, 'scopes': {},
                                       'query_hints': hints,
                                       'total_limit': self.policy.total_top_k,
                                       'token_budget': self.policy.token_budget, 'warnings': []}
        indexed = 0
        query_vector = None
        backend_ok = embeddings is not None
        signature = signature or (type(embeddings).__name__ + ':' + str(getattr(embeddings, 'model', '')))
        for scope, kind, limit in scopes:
            rows = all_rows[scope]
            lexical_scores = bm25_scores([terms(fact_text(r)) for r in rows], terms(lexical_query))
            lexical = sorted([i for i, score in enumerate(lexical_scores) if score > 0],
                             key=lambda i: -lexical_scores[i])
            vectors, semantic_scores, semantic = {}, {}, []
            if backend_ok and rows and limit:
                try:
                    with closing(self.store.connect()) as db:
                        cached = {r['memory_id']: dict(r) for r in db.execute(
                            'SELECT v.* FROM memory_vectors v JOIN memories m ON m.id=v.memory_id '
                            'WHERE m.scope=? AND m.revoked=0 AND v.signature=?', (scope, signature))}
                    for i, row in enumerate(rows):
                        old = cached.get(row['id'])
                        if old and old['version'] == row['version'] and old['digest'] == fingerprint(fact_text(row)):
                            try:
                                vectors[i] = vector_value(json.loads(old['vector']))
                            except (ValueError, TypeError):
                                pass
                    # Every fact can be indexed; lexical hits first, then oldest unindexed facts.
                    order = list(dict.fromkeys([*lexical, *reversed(range(len(rows)))]))
                    pending = [i for i in order if i not in vectors][:max(0, self.policy.index_batch_limit - indexed)]
                    for start in range(0, len(pending), 16):
                        if time.monotonic() >= index_deadline:
                            diagnostics['warnings'].append({'scope': scope, 'reason': 'index_time_limit'})
                            break
                        ids = pending[start:start + 16]
                        raw = embed(embeddings, [fact_text(rows[i]) for i in ids], phase='memory_embedding')
                        normalized = [vector_value(v) for v in raw]
                        with closing(self.store.connect()) as db, db:
                            for i, vector in zip(ids, normalized):
                                row = rows[i]
                                db.execute('INSERT OR REPLACE INTO memory_vectors VALUES(?,?,?,?,?)',
                                    (row['id'], row['version'], signature, fingerprint(fact_text(row)), encoded(vector)))
                                vectors[i] = vector
                        indexed += len(ids)
                    if vectors:
                        if query_vector is None:
                            query_vector = vector_value(embed(embeddings, [query], query=True, phase='memory_embedding')[0])
                        for i, vector in vectors.items():
                            vector = vector_value(vector, len(query_vector))
                            score = sum(a * b for a, b in zip(query_vector, vector))
                            if score >= self.policy.similarity_threshold:
                                semantic_scores[i] = score
                        semantic = sorted(semantic_scores, key=lambda i: -semantic_scores[i])
                except Exception as error:
                    backend_ok = False
                    semantic, semantic_scores = [], {}
                    diagnostics['warnings'].append({'scope': scope, 'reason': 'embedding_failed', 'error_type': type(error).__name__})
            method = 'hybrid_rrf' if backend_ok and vectors else 'bm25'
            scores = {}
            for ranking in (lexical, semantic):
                for rank, i in enumerate(ranking, 1):
                    scores[i] = scores.get(i, 0) + 1 / (60 + rank)
            ranked = sorted(scores, key=lambda i: -scores[i])
            diagnostics['scopes'][kind] = {'active_count': len(rows), 'matched_count': len(ranked),
                'limit': limit, 'method': method, 'indexed_count': len(vectors),
                'pending_index_count': len(rows) - len(vectors) if embeddings else 0}
            for rank, i in enumerate(ranked):
                reasons = ['scope_match']
                if i in lexical: reasons.append('keyword_match')
                if i in semantic_scores: reasons.append('semantic_match')
                candidates.append((-scores[i], selected_fact(rows[i], kind, method, reasons,
                    matched_terms=sorted(terms(lexical_query) & terms(fact_text(rows[i])))[:12],
                    lexical_score=round(lexical_scores[i], 5),
                    semantic_score=round(semantic_scores[i], 5) if i in semantic_scores else None,
                    rank=rank + 1, rrf_score=round(scores[i], 6))))
        if embeddings is None:
            diagnostics['warnings'].append({'reason': 'embedding_not_configured'})
        # Recheck versions after network work. Concurrent corrections never return an old card.
        current = {r['id']: source_ref(r) for rows in self.rows(list(all_rows)).values() for r in rows}
        counts = {kind: 0 for _, kind, _ in scopes}
        selected, omitted = [], []
        limits = {kind: limit for _, kind, limit in scopes}
        for _, item in sorted(candidates, key=lambda pair: pair[0]):
            ref = current.get(item['source_id'])
            reason = None
            if not ref or str(ref['version']) != item['version']: reason = 'version_changed'
            elif len(selected) >= self.policy.total_top_k: reason = 'total_count_limit'
            elif counts[item['kind']] >= limits[item['kind']]: reason = 'count_limit'
            elif self.policy.token_budget is not None and packet_tokens([*selected, item]) > self.policy.token_budget: reason = 'capacity'
            if reason:
                omitted.append({'source_id': item['source_id'], 'kind': item['kind'], 'reason': reason})
            else:
                selected.append(item); counts[item['kind']] += 1
        diagnostics.update(selected_count=len(selected), estimated_tokens=packet_tokens(selected),
                           omitted=omitted[:100], omitted_count=len(omitted), index_writes=indexed)
        return selected, diagnostics

    def update_candidates(self, project, character, question, *, embeddings=None, signature=''):
        """Relevant old cards plus a small recent tail for short correction/deletion references."""
        policy = replace(self.policy, total_top_k=24, project_top_k=16, session_top_k=0,
                         preference_top_k=8, relationship_top_k=8, token_budget=6000)
        selected, report = MemorySelector(self.store, policy).retrieve(
            project, '', question, character=character, embeddings=embeddings, signature=signature)
        scopes = ['project:' + project, 'preferences', 'relationship:' + project + ':' + character]
        rows = self.rows(scopes)
        by_id = {r['id']: r for group in rows.values() for r in group}
        # Network work may have overlapped a correction. Never substitute a newer version unseen by retrieval.
        selected = [item for item in selected if item['source_id'] in by_id
                    and str(by_id[item['source_id']]['version']) == item['version']]
        seen = {item['source_id'] for item in selected}
        for scope, kind in zip(scopes, ('memory', 'preference', 'relationship')):
            for row in rows[scope][:3]:
                item = selected_fact(row, kind, 'scope_recent', ['recent_update_candidate'])
                if row['id'] not in seen and len(selected) < 24 and packet_tokens([*selected, item]) <= 6000:
                    selected.append(item); seen.add(row['id'])
        snapshot = [{name: by_id[item['source_id']][name] for name in
                     ('id', 'scope', 'key', 'content', 'kind', 'quote', 'source_id', 'version', 'projection')}
                    for item in selected]
        report.update(purpose='update', snapshot_count=len(snapshot), snapshot_ids=[r['id'] for r in snapshot],
                      estimated_tokens=packet_tokens(selected))
        return snapshot, report
