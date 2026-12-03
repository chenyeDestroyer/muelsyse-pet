"""知识库关键词评分；统计仅使用调用方已授权的分块。"""
from collections import Counter
import math
import os


def selected_scorer():
    value = os.getenv('PET_KNOWLEDGE_LEXICAL_SCORER', 'basic').strip().lower()
    return value if value in ('basic', 'bm25') else 'basic'


def bm25_scores(documents, query, k1=1.2, b=0.75):
    counts = [Counter(document) for document in documents]
    n = len(counts)
    if not n:
        return []
    lengths = [sum(document.values()) for document in counts]
    average = sum(lengths) / n or 1
    frequency = Counter(term for document in counts for term in document)
    scores = []
    for terms, length in zip(counts, lengths):
        score = 0.0
        for term in set(query):
            tf = terms[term]
            if tf:
                idf = math.log1p((n - frequency[term] + 0.5) / (frequency[term] + 0.5))
                score += idf * tf * (k1 + 1) / (tf + k1 * (1 - b + b * length / average))
        scores.append(score)
    return scores
