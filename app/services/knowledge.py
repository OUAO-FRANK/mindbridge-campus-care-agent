from __future__ import annotations

import json
import logging
import math
import re
from heapq import nsmallest
import uuid
from dataclasses import dataclass, replace

from pypdf import PdfReader
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.core.config import Settings
from app.models.entities import KnowledgeChunk, KnowledgeRevision
from app.services.lexical_index import KEYWORD_SEPARATOR, Chunk, LexicalIndex, LexicalIndexCache, prepare_text, tokenize
from app.services.vector_store import (
    FALLBACK_RETRIEVAL_LABEL, PRIMARY_RETRIEVAL_LABEL, ChromaKnowledgeStore, VectorStoreUnavailable, validated_embedding,
)


logger = logging.getLogger(__name__)
lexical_cache = LexicalIndexCache()
ALLOWED_KNOWLEDGE_EXTENSIONS = {".md", ".markdown", ".txt", ".pdf"}


def validate_knowledge_upload(filename: str, data: bytes, max_bytes: int = 5_000_000) -> str:
    normalized = (filename or "uploaded-file").strip()
    suffix = re.sub(r".*(\.[^.]+)$", r"\1", normalized.lower()) if "." in normalized else ""
    if suffix not in ALLOWED_KNOWLEDGE_EXTENSIONS:
        raise ValueError("只支持 .md、.markdown、.txt 和 .pdf 知识库文件")
    if not data:
        raise ValueError("知识库文件不能为空")
    if len(data) > max_bytes:
        raise ValueError(f"知识库文件不能超过 {max_bytes} bytes")
    return normalized


@dataclass
class SearchResult:
    chunk_id: int | None
    source: str
    content: str
    score: float


class KnowledgeService:
    def __init__(self, db: Session, settings: Settings):
        self.db = db
        self.settings = settings
        self.vector_store = ChromaKnowledgeStore(settings)

    def count(self) -> int:
        return self.db.query(KnowledgeChunk).count()

    def ensure_source(self, source: str, content: str) -> int:
        chunks = chunk_text(content, self.settings.knowledge_chunk_size, self.settings.knowledge_chunk_overlap)
        existing = [
            chunk.content
            for chunk in self.db.query(KnowledgeChunk.content)
            .filter(KnowledgeChunk.source == source)
            .order_by(KnowledgeChunk.source_index.asc())
            .all()
        ]
        if existing == chunks:
            return len(existing)
        return self._replace_source(source, chunks)

    def status(self) -> dict:
        vector_chunks = None
        vector_error = getattr(self.vector_store, "error", "")
        if self.vector_store.can_embed:
            try:
                vector_chunks = self.vector_store.count()
            except Exception as exc:
                vector_error = f"{type(exc).__name__}: {exc}"
        return {
            "retrievalOrder": [
                PRIMARY_RETRIEVAL_LABEL,
                f"{FALLBACK_RETRIEVAL_LABEL} when OPENAI_API_KEY/chromadb/vector call is unavailable",
            ],
            "primaryRetrieval": PRIMARY_RETRIEVAL_LABEL,
            "fallbackRetrieval": FALLBACK_RETRIEVAL_LABEL,
            "databaseChunks": self.count(),
            "vectorEnabled": self.settings.knowledge_vector_enabled,
            "vectorAvailable": self.vector_store.can_embed,
            "vectorRequired": self.settings.knowledge_vector_required,
            "embeddingModel": self.settings.openai_embedding_model,
            "vectorChunks": vector_chunks,
            "chromaPersistDir": self.settings.chroma_persist_dir,
            "chromaCollectionName": self.settings.chroma_collection_name,
            "chromaSnapshotDir": self.settings.chroma_snapshot_dir,
            "candidateK": self.settings.knowledge_candidate_k,
            "hybridVectorWeight": self.settings.knowledge_hybrid_vector_weight,
            "hybridBm25Weight": self.settings.knowledge_hybrid_bm25_weight,
            "rerankEnabled": self.settings.knowledge_rerank_enabled,
            "vectorError": vector_error,
        }

    def rebuild_vector_index(self) -> int:
        if not self.vector_store.can_embed:
            raise RuntimeError(getattr(self.vector_store, "error", "") or "Chroma 向量库不可用")
        rows = self.db.query(KnowledgeChunk).order_by(KnowledgeChunk.source.asc(), KnowledgeChunk.source_index.asc()).all()
        try:
            self._sync_vector_chunks(rows)
            self.db.commit()
        except Exception as exc:
            self.db.rollback()
            raise VectorStoreUnavailable(f"Chroma 索引重建失败 ({type(exc).__name__})") from exc
        return len(rows)

    def backup_vector_index(self) -> str:
        if not self.vector_store.can_embed:
            raise RuntimeError(getattr(self.vector_store, "error", "") or "Chroma 向量库不可用")
        snapshot = self.vector_store.snapshot()
        if snapshot is None:
            raise RuntimeError("Chroma 持久化目录不存在，无法生成快照")
        return snapshot

    def ingest(self, source: str, content: str) -> int:
        chunks = chunk_text(content, self.settings.knowledge_chunk_size, self.settings.knowledge_chunk_overlap)
        return self._replace_source(source, chunks)

    def _replace_source(self, source: str, chunks: list[str]) -> int:
        vectors = None
        if self.vector_store.can_embed:
            try:
                vectors = self.vector_store.embed_texts(chunks)
                if len(vectors) != len(chunks):
                    raise VectorStoreUnavailable("向量数量与知识分块不匹配")
            except Exception as exc:
                vectors = None
                self._handle_vector_error("embed source", exc)
        try:
            self.db.query(KnowledgeChunk).filter_by(source=source).delete()
            rows = [KnowledgeChunk(source=source, source_index=index, content=text) for index, text in enumerate(chunks)]
            self.db.add_all(rows)
            if vectors is not None:
                self.db.flush()
                try:
                    self.vector_store.sync_source(source, rows, vectors)
                except Exception as exc:
                    self._handle_vector_error("sync source", exc)
                else:
                    self._save_embeddings(rows, vectors)
            self._advance_revision()
            self.db.commit()
        except Exception:
            self.db.rollback()
            raise
        return len(rows)

    def _advance_revision(self) -> None:
        token = uuid.uuid4().hex
        revision = self.db.query(KnowledgeRevision).filter_by(id=1)
        if revision.update({KnowledgeRevision.token: token}):
            return
        try:
            with self.db.begin_nested():
                self.db.add(KnowledgeRevision(id=1, token=token))
                self.db.flush()
        except IntegrityError:
            revision.update({KnowledgeRevision.token: token})

    def _lexical_index(self) -> LexicalIndex:
        revision = self.db.query(KnowledgeRevision.token).filter_by(id=1)
        token = revision.scalar()
        if token is not None:
            key = (self.db.get_bind(), token)
            cached = lexical_cache.get(key)
            if cached is not None:
                return cached
        rows = self.db.query(
            KnowledgeChunk.id, KnowledgeChunk.source, KnowledgeChunk.source_index, KnowledgeChunk.content
        ).order_by(KnowledgeChunk.id).all()
        chunks = tuple(Chunk(*row) for row in rows)
        # Read-committed databases may see an import between these selects.
        if token is not None and revision.scalar() == token:
            return lexical_cache.store(key, chunks)
        return LexicalIndex(chunks)

    def ingest_file(self, filename: str, data: bytes) -> int:
        filename = validate_knowledge_upload(filename, data, self.settings.knowledge_upload_max_bytes)
        lower = filename.lower()
        if lower.endswith(".pdf"):
            text = extract_pdf(data, self.settings.knowledge_upload_max_pages)
        else:
            text = data.decode("utf-8", errors="ignore")
        if len(text) > self.settings.knowledge_upload_max_chars:
            raise ValueError(f"知识库文本不能超过 {self.settings.knowledge_upload_max_chars} 个字符")
        return self.ingest(filename, text)

    def retrieve(self, query: str, top_k: int | None = None) -> list[SearchResult]:
        top_k = self.settings.knowledge_top_k if top_k is None else top_k
        if top_k <= 0 or not query.strip():
            return []
        candidate_k = max(top_k, self.settings.knowledge_candidate_k)
        index = self._lexical_index()
        query_text = prepare_text(query)
        query_terms = tokenize(query_text)
        scores = index.scores(query_terms)
        lexical = self._rank_diverse(index.chunks, scores, candidate_k)
        vector = self._retrieve_vector(query, candidate_k, index.chunks)

        chunks = {chunk.id: chunk for chunk in [*lexical, *vector]}
        if not chunks:
            return []
        if vector and lexical:
            # Reciprocal rank fusion combines evidence on comparable scales.
            fused = {}
            for ranked, weight in (
                (lexical, max(0.0, self.settings.knowledge_hybrid_bm25_weight)),
                (vector, max(0.0, self.settings.knowledge_hybrid_vector_weight)),
            ):
                if weight:
                    for rank, chunk in enumerate(ranked, start=1):
                        fused[chunk.id] = fused.get(chunk.id, 0.0) + weight * 11 / (10 + rank)
            if fused:
                peak = max(fused.values())
                scores = {key: score / peak for key, score in fused.items()}
            else:
                peak = max(scores.values())
                scores = {chunk.id: scores[chunk.id] / peak for chunk in lexical}
        elif vector:
            scores = {chunk.id: 11 / (10 + rank) for rank, chunk in enumerate(vector, start=1)}
        else:
            peak = max(scores.values())
            scores = {chunk.id: scores[chunk.id] / peak for chunk in lexical}

        if self.settings.knowledge_rerank_enabled and query_terms:
            norm = math.sqrt(sum(count * count for count in query_terms.values()))
            keywords = [word for word in KEYWORD_SEPARATOR.split(query_text) if len(word) >= 2]
            for key, score in scores.items():
                terms = index.terms[key]
                shared = query_terms.keys() & terms.keys()
                cosine = sum(query_terms[term] * terms[term] for term in shared) / (norm * (index.norms[key] or 1.0))
                coverage = len(shared) / len(query_terms)
                phrase = sum(word in index.text[key] for word in keywords) / max(1, len(keywords))
                scores[key] = score * 0.65 + cosine * 0.15 + coverage * 0.10 + phrase * 0.10

        selected = self._rank_diverse(chunks, scores, top_k)
        results = [SearchResult(chunk.id, chunk.source, chunk.content, scores[chunk.id]) for chunk in selected]
        results[0] = replace(results[0], content=index.expanded_content(selected[0]))
        return results

    @staticmethod
    def _rank_diverse(chunks: dict[int, Chunk], scores: dict[int, float], limit: int) -> list[Chunk]:
        best_per_source = {}
        for key, score in scores.items():
            source = chunks[key].source
            rank = (-score, key)
            best = best_per_source.get(source)
            if best is None or rank < best:
                best_per_source[source] = rank
        selected = [key for _, key in nsmallest(limit, best_per_source.values())]
        if len(selected) < limit:
            remaining = scores.keys() - set(selected)
            selected += [key for _, key in nsmallest(limit - len(selected), ((-scores[key], key) for key in remaining))]
        return [chunks[key] for key in selected]

    def _retrieve_vector(self, query: str, top_k: int, chunks: dict[int, Chunk]) -> list[Chunk]:
        if not self.vector_store.can_embed or not chunks:
            return []
        try:
            query_embedding = self.vector_store.embed_texts([query])[0]
            hits = self.vector_store.query(query_embedding, min(top_k, len(chunks)))
        except Exception as exc:
            self._handle_vector_error("retrieve", exc)
            return []
        results = []
        for hit in hits:
            chunk = chunks.get(hit.chunk_id)
            if chunk and (chunk.source, chunk.source_index, chunk.content) == (hit.source, hit.source_index, hit.content):
                results.append(chunk)
        return results

    def initialize_indexes(self) -> None:
        if self.db.query(KnowledgeRevision.token).filter_by(id=1).scalar() is None:
            self._advance_revision()
            self.db.commit()
        if not self.vector_store.can_embed:
            return
        rows = self.db.query(KnowledgeChunk).order_by(KnowledgeChunk.source.asc(), KnowledgeChunk.source_index.asc()).all()
        try:
            if (
                self.vector_store.count() == len(rows)
                and all(row.embedding_json for row in rows)
                and self.vector_store.matches_chunks(rows)
            ):
                return
            self._sync_vector_chunks(rows)
            self.db.commit()
        except Exception as exc:
            self.db.rollback()
            self._handle_vector_error("ensure index", exc)

    def _sync_vector_chunks(self, chunks: list[KnowledgeChunk]) -> None:
        vectors = self._embeddings_for_chunks(chunks)
        self.vector_store.sync_chunks(chunks, vectors)
        self._save_embeddings(chunks, vectors)

    @staticmethod
    def _save_embeddings(chunks: list[KnowledgeChunk], embeddings: list[list[float]]) -> None:
        for chunk, embedding in zip(chunks, embeddings):
            chunk.embedding_json = json.dumps(embedding, separators=(",", ":"))

    def _embeddings_for_chunks(self, chunks: list[KnowledgeChunk]) -> list[list[float]]:
        embeddings: list[list[float] | None] = []
        missing_indexes = []
        missing_texts = []
        for index, chunk in enumerate(chunks):
            embedding = parse_embedding(chunk.embedding_json)
            embeddings.append(embedding)
            if embedding is None:
                missing_indexes.append(index)
                missing_texts.append(chunk.content)
        if missing_texts:
            new_embeddings = self.vector_store.embed_texts(missing_texts)
            for index, embedding in zip(missing_indexes, new_embeddings):
                embeddings[index] = embedding
        resolved = [embedding for embedding in embeddings if embedding is not None]
        if len(resolved) != len(chunks) or len({len(vector) for vector in resolved}) > 1:
            raise ValueError("Embedding response count did not match knowledge chunks.")
        return resolved

    def _handle_vector_error(self, action: str, exc: Exception) -> None:
        if self.settings.knowledge_vector_required:
            raise exc
        logger.warning(
            "%s %s failed (%s); using %s",
            PRIMARY_RETRIEVAL_LABEL,
            action,
            type(exc).__name__,
            FALLBACK_RETRIEVAL_LABEL,
        )


def chunk_text(content: str, size: int, overlap: int) -> list[str]:
    text = re.sub(r"\s+", " ", content or "").strip()
    if not text:
        return []
    chunks = []
    start = 0
    step = max(1, size - overlap)
    while start < len(text):
        chunks.append(text[start:start + size])
        start += step
    return chunks


def parse_embedding(raw: str | None) -> list[float] | None:
    if not raw:
        return None
    try:
        data = json.loads(raw)
    except json.JSONDecodeError:
        return None
    return validated_embedding(data)


def extract_pdf(data: bytes, max_pages: int | None = None) -> str:
    from io import BytesIO

    reader = PdfReader(BytesIO(data))
    if max_pages is not None and len(reader.pages) > max_pages:
        raise ValueError(f"PDF 页数不能超过 {max_pages} 页")
    return "\n".join(page.extract_text() or "" for page in reader.pages)
