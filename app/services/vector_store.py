from __future__ import annotations

import math
import re
import shutil
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path

import httpx

from app.core.config import Settings
from app.models.entities import KnowledgeChunk


PRIMARY_RETRIEVAL_LABEL = "Chroma vector + BM25 hybrid + local reranker"
FALLBACK_RETRIEVAL_LABEL = "local BM25 + lexical reranker"
SNAPSHOT_NAME = re.compile(r"^\d{8}-\d{6}-\d{6}$")
EMBEDDING_BATCH_SIZE = 64
CHROMA_BATCH_SIZE = 256


class VectorStoreUnavailable(RuntimeError):
    pass


@dataclass
class VectorSearchHit:
    chunk_id: int | None
    source: str
    source_index: int
    content: str
    score: float


class ChromaKnowledgeStore:
    """Primary RAG path: OpenAI text-embedding-3-small embeddings stored and queried in Chroma."""

    def __init__(self, settings: Settings):
        self.settings = settings
        self.can_embed = False
        self.error = ""
        if not settings.knowledge_vector_enabled:
            self.error = "Chroma 向量库未启用"
            return
        if not settings.openai_api_key:
            if settings.knowledge_vector_required:
                raise VectorStoreUnavailable("缺少 OPENAI_API_KEY，无法启用 Chroma + text-embedding-3-small 主检索方案")
            self.error = f"缺少 OPENAI_API_KEY，Chroma + text-embedding-3-small 不可用，已回退到{FALLBACK_RETRIEVAL_LABEL}"
            return
        try:
            import chromadb
            from chromadb.config import Settings as ChromaSettings

            self.persist_dir = self._resolve_path(settings.chroma_persist_dir)
            self.persist_dir.mkdir(parents=True, exist_ok=True)
            self.client = chromadb.PersistentClient(
                path=str(self.persist_dir), settings=ChromaSettings(anonymized_telemetry=False)
            )
            self.collection = self.client.get_or_create_collection(
                name=settings.chroma_collection_name,
                embedding_function=None,
                metadata={"hnsw:space": "cosine", "embedding_model": settings.openai_embedding_model},
            )
        except Exception as exc:
            self.error = f"Chroma 初始化失败 ({type(exc).__name__})"
            if settings.knowledge_vector_required:
                raise VectorStoreUnavailable(self.error) from exc
            return

        self.can_embed = True

    def upsert_chunks(self, chunks: list[KnowledgeChunk], embeddings: list[list[float]]) -> int:
        if len(chunks) != len(embeddings):
            raise VectorStoreUnavailable("向量数量与知识分块不匹配")
        rows = [(chunk, vector) for chunk, vector in zip(chunks, embeddings) if chunk.id is not None and chunk.content.strip()]
        if not rows:
            return 0
        for offset in range(0, len(rows), CHROMA_BATCH_SIZE):
            batch = rows[offset:offset + CHROMA_BATCH_SIZE]
            self.collection.upsert(
                ids=[self._id(chunk.id) for chunk, _ in batch],
                documents=[chunk.content for chunk, _ in batch],
                metadatas=[
                    {"db_id": chunk.id, "source": chunk.source, "source_index": chunk.source_index}
                    for chunk, _ in batch
                ],
                embeddings=[vector for _, vector in batch],
            )
        return len(rows)

    def sync_chunks(self, chunks: list[KnowledgeChunk], embeddings: list[list[float]]) -> int:
        return self._sync(self.collection.get(include=[])["ids"], chunks, embeddings)

    def sync_source(self, source: str, chunks: list[KnowledgeChunk], embeddings: list[list[float]]) -> int:
        return self._sync(self.collection.get(where={"source": source}, include=[])["ids"], chunks, embeddings)

    def _sync(self, ids: list[str], chunks: list[KnowledgeChunk], embeddings: list[list[float]]) -> int:
        valid_ids = {self._id(chunk.id) for chunk in chunks if chunk.id is not None}
        current_ids = set(ids)
        stale_ids = sorted(current_ids - valid_ids)
        indexed = self.upsert_chunks(chunks, embeddings)
        for offset in range(0, len(stale_ids), CHROMA_BATCH_SIZE):
            self.collection.delete(ids=stale_ids[offset:offset + CHROMA_BATCH_SIZE])
        return indexed

    def matches_chunks(self, chunks: list[KnowledgeChunk]) -> bool:
        expected = {self._id(chunk.id): (chunk.source, chunk.source_index, chunk.content) for chunk in chunks}
        stored = self.collection.get(include=["documents", "metadatas"])
        actual = {
            key: (metadata.get("source"), metadata.get("source_index"), content)
            for key, content, metadata in zip(stored["ids"], stored["documents"] or [], stored["metadatas"] or [])
        }
        return actual == expected

    def query(self, query_embedding: list[float], top_k: int) -> list[VectorSearchHit]:
        result = self.collection.query(
            query_embeddings=[query_embedding],
            n_results=top_k,
            include=["documents", "metadatas", "distances"],
        )
        documents = (result.get("documents") or [[]])[0]
        metadatas = (result.get("metadatas") or [[]])[0]
        distances = (result.get("distances") or [[]])[0]
        hits = []
        for index, document in enumerate(documents):
            metadata = metadatas[index] if index < len(metadatas) else {}
            distance = float(distances[index]) if index < len(distances) else 1.0
            hits.append(
                VectorSearchHit(
                    chunk_id=int(metadata["db_id"]) if metadata.get("db_id") is not None else None,
                    source=str(metadata.get("source", "")),
                    source_index=int(metadata.get("source_index", 0)),
                    content=document or "",
                    score=1.0 / (1.0 + max(0.0, distance)),
                )
            )
        return hits

    def embed_texts(self, texts: list[str]) -> list[list[float]]:
        if not self.can_embed:
            raise VectorStoreUnavailable(self.error or "Chroma + text-embedding-3-small 主检索方案不可用")
        embeddings = []
        for offset in range(0, len(texts), EMBEDDING_BATCH_SIZE):
            embeddings.extend(self._embed(texts[offset:offset + EMBEDDING_BATCH_SIZE]))
        if embeddings and any(len(vector) != len(embeddings[0]) for vector in embeddings):
            raise VectorStoreUnavailable("同一批知识分块的向量维度不一致")
        return embeddings

    def snapshot(self) -> str | None:
        if not self.can_embed:
            return None
        if not self.persist_dir.exists():
            return None
        snapshot_root = self._resolve_path(self.settings.chroma_snapshot_dir).resolve()
        if snapshot_root.is_relative_to(self.persist_dir.resolve()):
            raise VectorStoreUnavailable("快照目录必须位于 Chroma 数据目录之外")
        snapshot_root.mkdir(parents=True, exist_ok=True)
        destination = snapshot_root / datetime.now(timezone.utc).strftime("%Y%m%d-%H%M%S-%f")
        shutil.copytree(self.persist_dir, destination)
        self._prune_snapshots(snapshot_root)
        return str(destination)

    def count(self) -> int:
        if not self.can_embed:
            return 0
        return int(self.collection.count())

    def _embed(self, texts: list[str]) -> list[list[float]]:
        payload = {
            "model": self.settings.openai_embedding_model,
            "input": [text if text.strip() else " " for text in texts],
        }
        headers = {"Authorization": f"Bearer {self.settings.openai_api_key}"}
        response = httpx.post(
            f"{self.settings.openai_base_url.rstrip('/')}/embeddings",
            headers=headers,
            json=payload,
            timeout=self.settings.embedding_timeout_seconds,
        )
        response.raise_for_status()
        data = response.json()
        rows = data.get("data") if isinstance(data, dict) else None
        if not isinstance(rows, list) or len(rows) != len(texts):
            raise VectorStoreUnavailable("OpenAI embeddings 接口返回向量数量不匹配")
        indexed = {}
        for row in rows:
            index = row.get("index") if isinstance(row, dict) else None
            if type(index) is not int or not 0 <= index < len(texts) or index in indexed:
                raise VectorStoreUnavailable("OpenAI embeddings 接口返回重复或无效的向量索引")
            vector = validated_embedding(row.get("embedding"))
            if vector is None:
                raise VectorStoreUnavailable("OpenAI embeddings 接口返回无效的向量")
            indexed[index] = vector
        return [indexed[index] for index in range(len(texts))]

    def _resolve_path(self, value: str) -> Path:
        path = Path(value)
        return path if path.is_absolute() else self.settings.project_root / path

    def _prune_snapshots(self, snapshot_root: Path) -> None:
        keep = max(1, self.settings.chroma_snapshot_keep)
        snapshots = sorted(
            [path for path in snapshot_root.iterdir()
             if SNAPSHOT_NAME.fullmatch(path.name) and path.is_dir() and not path.is_symlink()],
            reverse=True,
        )
        for stale in snapshots[keep:]:
            shutil.rmtree(stale, ignore_errors=True)

    def _id(self, chunk_id: int) -> str:
        return f"knowledge-chunk-{chunk_id}"


ChromaKnowledgeVectorStore = ChromaKnowledgeStore


def validated_embedding(value: object) -> list[float] | None:
    if not isinstance(value, list) or not value:
        return None
    try:
        if all(type(item) in (int, float) and math.isfinite(item) for item in value):
            return [float(item) for item in value]
    except OverflowError:
        return None
    return None
