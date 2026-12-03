"""可替换的检索模块：关键词 / embedding + SQLite 向量索引。"""

from dataclasses import dataclass
import hashlib
import json
import math
import os
from companion_harness import store_backend as storage
from contextlib import closing

from langchain_openai import OpenAIEmbeddings
from notes_repository import Note, NotesRepository
from pet_config import get_notes_dir


class RetrievalError(Exception):
    pass


@dataclass
class SearchHit:
    note: Note
    excerpt: str
    score: float


class KeywordRetriever: # 笔记检索系统中的一个“适配器”或“包装器”
    def __init__(self, repository):
        self.repository = repository

    def search(self, query, limit=3):
        return [SearchHit(n, n.content, 0.0) for n in self.repository.search(query, limit)]


def normalize(vector):
    if not vector or any(not math.isfinite(float(x)) for x in vector):
        raise RetrievalError("embedding 返回了无效向量")
    norm = math.sqrt(sum(float(x) ** 2 for x in vector))
    if norm == 0:
        raise RetrievalError("embedding 返回了零向量")
    return [float(x) / norm for x in vector]


class SemanticRetriever:
    def __init__(self, repository, embeddings, signature, chunk_size=800, overlap=120, min_score=0.35):
        if not 0 <= overlap < chunk_size:
            raise RetrievalError("分块设置必须满足 0 <= overlap < chunk_size")
        self.repository = repository
        self.embeddings = embeddings
        self.signature = f"v1:{signature}:{chunk_size}:{overlap}"
        self.chunk_size, self.overlap, self.min_score = chunk_size, overlap, min_score
        self.index_path = repository.root / ".pet_notes_index.sqlite"

    def sync(self):
        notes = {n.note_id: n for n in self.repository.list(limit=None)}
        self.repository.root.mkdir(parents=True, exist_ok=True)
        with closing(storage.connect(self.index_path)) as db, db:
            db.execute("CREATE TABLE IF NOT EXISTS meta (key TEXT PRIMARY KEY, value TEXT)")
            db.execute("CREATE TABLE IF NOT EXISTS documents (id TEXT PRIMARY KEY, digest TEXT)")
            db.execute("CREATE TABLE IF NOT EXISTS chunks (id TEXT, part INTEGER, text TEXT, vector TEXT, PRIMARY KEY(id, part))")
            meta = dict(db.execute("SELECT key, value FROM meta"))
            same = meta.get("signature") == self.signature
            old = dict(db.execute("SELECT id, digest FROM documents")) if same else {}
            hashes = {nid: hashlib.sha256(n.content.encode('utf-8')).hexdigest() for nid, n in notes.items()}
            changed = [nid for nid in notes if old.get(nid) != hashes[nid]]
            rows, texts = [], []
            for nid in changed:
                note = notes[nid]
                step = self.chunk_size - self.overlap
                for part, start in enumerate(range(0, len(note.content), step)):
                    text = note.content[start:start + self.chunk_size]
                    rows.append((nid, part, text))
                    texts.append(note.title + "\n" + text)
                    if start + self.chunk_size >= len(note.content):
                        break
            # 接口成功、数量和维度校验通过后，才替换旧索引。
            vectors = []
            try:
                for start in range(0, len(texts), 32):
                    batch = self.embeddings.embed_documents(texts[start:start + 32])
                    if len(batch) != len(texts[start:start + 32]):
                        raise RetrievalError("embedding 返回数量与分块数量不一致")
                    vectors.extend(normalize(v) for v in batch)
            except RetrievalError:
                raise
            except Exception as error:
                raise RetrievalError(f"embedding 索引更新失败（{type(error).__name__}），请检查 embedding 配置与网络") from error
            dimensions = {len(v) for v in vectors}
            if same and int(meta.get("dimension", "0")) > 0:
                dimensions.add(int(meta['dimension']))
            if len(dimensions) > 1:
                raise RetrievalError("embedding 维度发生变化，请确认模型配置；不同维度不能混用")
            dimension = next(iter(dimensions), 0)
            if not same:
                db.execute("DELETE FROM documents")
                db.execute("DELETE FROM chunks")
            deleted = set(old) - set(notes)
            for nid in deleted | set(changed):
                db.execute("DELETE FROM chunks WHERE id=?", (nid,))
                db.execute("DELETE FROM documents WHERE id=?", (nid,))
            db.executemany("INSERT INTO chunks VALUES (?,?,?,?)", [(nid, part, text, json.dumps(v)) for (nid, part, text), v in zip(rows, vectors)])
            db.executemany("INSERT INTO documents VALUES (?,?)", [(nid, hashes[nid]) for nid in changed])
            db.execute("INSERT OR REPLACE INTO meta VALUES ('signature',?)", (self.signature,))
            db.execute("INSERT OR REPLACE INTO meta VALUES ('dimension',?)", (str(dimension),))
        return {"notes": len(notes), "updated": len(changed), "removed": len(deleted), "chunks_embedded": len(texts)}

    def search(self, query, limit=3):
        if not query.strip():
            return []
        self.sync()
        with closing(storage.connect(self.index_path)) as db, db:
            rows = list(db.execute("SELECT id, text, vector FROM chunks"))
        if not rows:
            return []
        try:
            vector = normalize(self.embeddings.embed_query(query))
        except RetrievalError:
            raise
        except Exception as error:
            raise RetrievalError(f"embedding 查询失败（{type(error).__name__}），请检查配置与网络") from error
        best = {}
        for nid, text, encoded in rows:
            stored = json.loads(encoded)
            if len(vector) != len(stored):
                raise RetrievalError("查询向量与索引维度不一致，请检查 embedding 模型")
            score = sum(a * b for a, b in zip(vector, stored))
            if score >= self.min_score and (nid not in best or score > best[nid][0]):
                best[nid] = (score, text)
        hits = []
        for nid, (score, text) in sorted(best.items(), key=lambda item: (-item[1][0], item[0])):
            try:
                hits.append(SearchHit(self.repository.read(nid), text, score))
            except (OSError, UnicodeError, ValueError):
                continue
            if len(hits) >= limit:
                break
        return hits


def get_retriever(repository=None, mode=None):
    # get_notes_dir 会加载本地配置，但不会把密钥写入索引。
    configured_root = get_notes_dir()
    repository = repository or NotesRepository(configured_root)
    mode = mode or os.getenv("PET_RETRIEVAL_MODE", "keyword").strip().lower()
    if mode == "keyword":
        return KeywordRetriever(repository)
    if mode != "semantic":
        raise RetrievalError("PET_RETRIEVAL_MODE 只能是 keyword 或 semantic")
    base_url = os.getenv("EMBEDDING_BASE_URL", "").strip().rstrip('/')
    model = os.getenv("EMBEDDING_MODEL", "").strip()
    key = os.getenv("EMBEDDING_API_KEY", "").strip()
    if not all((base_url, model, key)):
        raise RetrievalError("请在 .env 填写 EMBEDDING_BASE_URL、EMBEDDING_MODEL、EMBEDDING_API_KEY 后使用 semantic")
    try:
        threshold = float(os.getenv('PET_SEMANTIC_MIN_SCORE', '0.35'))
        if not -1 <= threshold <= 1:
            raise ValueError()
    except ValueError as error:
        raise RetrievalError("PET_SEMANTIC_MIN_SCORE 必须在 -1 到 1 之间") from error
    embeddings = OpenAIEmbeddings(model=model, base_url=base_url, api_key=key, timeout=20,
                                  max_retries=0, check_embedding_ctx_length=False)
    # 使用字符串输入而非 OpenAI tokenizer ID，以兼容不同服务的模型。
    signature = hashlib.sha256(f"{base_url}|{model}".encode()).hexdigest()
    return SemanticRetriever(repository, embeddings, signature, min_score=threshold)
