"""Policy retrieval: ChromaDB semantic search with a dependency-free BM25 fallback."""

from __future__ import annotations

import hashlib
import logging
import math
import re
import threading
from collections import Counter
from dataclasses import dataclass
from pathlib import Path
from typing import Protocol

from aura.knowledge.documents import Chunk, Document, chunk_documents, load_documents
from aura.text import singular, tokenize

logger = logging.getLogger("aura.knowledge")

COLLECTION_NAME = "aura_policies"


@dataclass
class RetrievedChunk:
    id: str
    text: str
    metadata: dict
    score: float

    def source(self) -> dict:
        return {
            "doc_id": self.metadata.get("doc_id", ""),
            "title": self.metadata.get("title", ""),
            "section": self.metadata.get("section", ""),
            "url": self.metadata.get("source_url") or None,
            "last_updated": self.metadata.get("last_updated") or None,
        }


class SearchIndex(Protocol):
    name: str

    def build(self, chunks: list[Chunk]) -> None: ...

    def query(self, text: str, k: int) -> list[RetrievedChunk]: ...


class KeywordIndex:
    """Okapi BM25 over chunk text. Deterministic and works fully offline."""

    name = "keyword"

    def __init__(self, min_score: float = 1.2, k1: float = 1.4, b: float = 0.6):
        self.min_score = min_score
        self.k1, self.b = k1, b
        self._chunks: list[Chunk] = []
        self._tfs: list[Counter] = []
        self._idf: dict[str, float] = {}
        self._avg_len = 1.0

    @staticmethod
    def _terms(text: str) -> list[str]:
        return [singular(t) for t in tokenize(text)]

    def build(self, chunks: list[Chunk]) -> None:
        self._chunks = list(chunks)
        self._tfs = [Counter(self._terms(c.text)) for c in self._chunks]
        n = len(self._chunks) or 1
        df: Counter = Counter()
        for tf in self._tfs:
            df.update(tf.keys())
        self._idf = {t: math.log(1 + (n - d + 0.5) / (d + 0.5)) for t, d in df.items()}
        self._avg_len = sum(sum(tf.values()) for tf in self._tfs) / n or 1.0

    def query(self, text: str, k: int) -> list[RetrievedChunk]:
        terms = set(self._terms(text))
        results: list[RetrievedChunk] = []
        for chunk, tf in zip(self._chunks, self._tfs):
            length = sum(tf.values()) or 1
            score = 0.0
            for term in terms:
                freq = tf.get(term)
                if not freq:
                    continue
                denom = freq + self.k1 * (1 - self.b + self.b * length / self._avg_len)
                score += self._idf.get(term, 0.0) * freq * (self.k1 + 1) / denom
            if score >= self.min_score:
                results.append(RetrievedChunk(chunk.id, chunk.text, dict(chunk.metadata), round(score, 4)))
        results.sort(key=lambda r: -r.score)
        return results[:k]


class ChromaIndex:
    """Persistent ChromaDB collection using Chroma's bundled ONNX MiniLM embeddings (no PyTorch)."""

    name = "chroma"

    def __init__(self, persist_dir: Path, min_score: float = 0.30):
        import chromadb  # imported lazily so the keyword backend works without it
        from chromadb.config import Settings as ChromaSettings
        from chromadb.utils.embedding_functions import DefaultEmbeddingFunction

        self.min_score = min_score
        self._client = chromadb.PersistentClient(
            path=str(persist_dir), settings=ChromaSettings(anonymized_telemetry=False)
        )
        self._embedding = DefaultEmbeddingFunction()
        self._collection = self._client.get_or_create_collection(
            COLLECTION_NAME, embedding_function=self._embedding, metadata={"hnsw:space": "cosine"}
        )

    def build(self, chunks: list[Chunk]) -> None:
        try:
            self._client.delete_collection(COLLECTION_NAME)
        except Exception:  # collection may not exist yet
            pass
        self._collection = self._client.create_collection(
            COLLECTION_NAME, embedding_function=self._embedding, metadata={"hnsw:space": "cosine"}
        )
        if chunks:
            self._collection.add(
                ids=[c.id for c in chunks],
                documents=[c.text for c in chunks],
                metadatas=[c.metadata for c in chunks],
            )

    def count(self) -> int:
        return self._collection.count()

    def query(self, text: str, k: int) -> list[RetrievedChunk]:
        total = self._collection.count()
        if total == 0:
            return []
        result = self._collection.query(query_texts=[text], n_results=min(k, total))
        rows = zip(result["ids"][0], result["documents"][0], result["metadatas"][0], result["distances"][0])
        hits = []
        for chunk_id, doc, meta, distance in rows:
            similarity = 1.0 - float(distance)
            if similarity >= self.min_score:
                hits.append(RetrievedChunk(chunk_id, doc, dict(meta), round(similarity, 4)))
        return hits


class KnowledgeBase:
    """Loads policy documents, keeps the search index current, and returns deduplicated passages."""

    def __init__(
        self,
        knowledge_dir: Path,
        backend: str = "auto",
        chroma_dir: Path | None = None,
        top_k: int = 4,
        min_score: float = 0.30,
        chunk_size: int = 700,
        chunk_overlap: int = 80,
    ):
        self.knowledge_dir = knowledge_dir
        self.top_k = top_k
        self.chunk_size = chunk_size
        self.chunk_overlap = chunk_overlap
        self._lock = threading.Lock()
        self._documents: list[Document] = []
        self._chunks: list[Chunk] = []
        self._keyword = KeywordIndex()
        self._semantic: SearchIndex | None = None
        if backend in ("auto", "chroma") and chroma_dir is not None:
            try:
                self._semantic = ChromaIndex(chroma_dir, min_score=min_score)
            except Exception as exc:  # missing package, model download blocked, etc.
                if backend == "chroma":
                    raise
                logger.warning("Chroma unavailable (%s); using keyword retrieval only", type(exc).__name__)
        self.backend = self._semantic.name if self._semantic else "keyword"

    # --- indexing -------------------------------------------------------
    def rebuild(self) -> dict:
        documents = load_documents(self.knowledge_dir)
        chunks = chunk_documents(documents, self.chunk_size, self.chunk_overlap)
        keyword = KeywordIndex()
        keyword.build(chunks)
        if self._semantic is not None:
            try:
                self._semantic.build(chunks)
            except Exception as exc:
                logger.warning("Semantic index build failed (%s); falling back to keyword", type(exc).__name__)
                self._semantic = None
                self.backend = "keyword"
        with self._lock:
            self._documents, self._chunks, self._keyword = documents, chunks, keyword
        return self.status()

    def status(self) -> dict:
        return {
            "backend": self.backend,
            "documents": [{"doc_id": d.doc_id, "title": d.title, "category": d.category} for d in self._documents],
            "chunks": len(self._chunks),
        }

    @property
    def documents(self) -> list[Document]:
        return list(self._documents)

    def get_document(self, doc_id: str) -> Document | None:
        return next((d for d in self._documents if d.doc_id == doc_id), None)

    def all_text(self) -> str:
        return "\n".join(c.text for c in self._chunks)

    # --- retrieval ------------------------------------------------------
    def search(self, query: str, k: int | None = None) -> list[RetrievedChunk]:
        k = k or self.top_k
        query = (query or "").strip()[:500]
        if not query:
            return []
        hits: list[RetrievedChunk] = []
        if self._semantic is not None:
            try:
                hits = self._semantic.query(query, k * 2)
            except Exception as exc:
                logger.warning("Semantic search failed (%s); using keyword results", type(exc).__name__)
        if not hits:
            hits = self._keyword.query(query, k * 2)
        return deduplicate(hits)[:k]


def deduplicate(hits: list[RetrievedChunk]) -> list[RetrievedChunk]:
    seen_ids: set[str] = set()
    seen_text: set[str] = set()
    unique: list[RetrievedChunk] = []
    for hit in hits:
        fingerprint = hashlib.sha1(re.sub(r"\W+", " ", hit.text.lower()).strip().encode()).hexdigest()
        if hit.id in seen_ids or fingerprint in seen_text:
            continue
        seen_ids.add(hit.id)
        seen_text.add(fingerprint)
        unique.append(hit)
    return unique
