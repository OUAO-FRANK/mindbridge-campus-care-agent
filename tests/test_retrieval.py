import math
import unittest
from unittest.mock import patch

from sqlalchemy import create_engine
from sqlalchemy.orm import Session

from app.core.config import Settings
from app.models.entities import KnowledgeChunk
from app.rag_eval.runner import evaluate_case
from app.services.knowledge import KnowledgeService, SearchResult
from app.services.vector_store import VectorSearchHit, VectorStoreUnavailable


class RetrievalTests(unittest.TestCase):
    def setUp(self):
        engine = create_engine("sqlite://")
        self.addCleanup(engine.dispose)
        KnowledgeChunk.metadata.create_all(engine)
        self.db = Session(engine)
        self.addCleanup(self.db.close)
        self.settings = Settings(_env_file=None, knowledge_vector_enabled=False)
        self.service = KnowledgeService(self.db, self.settings)

    def test_prefers_distinct_sources_and_refreshes_after_replacement(self):
        self.service.ingest("a", "sleep routine " * 100)
        self.service.ingest("b", "sleep tips in campus")
        self.assertEqual({result.source for result in self.service.retrieve("sleep", 2)}, {"a", "b"})
        self.service.ingest("a", "examination guidance")
        other_service = KnowledgeService(self.db, self.settings)
        self.assertEqual([result.source for result in other_service.retrieve("sleep", 2)], ["b"])
        self.assertEqual([result.source for result in other_service.retrieve("examination", 2)], ["a"])

    def test_missing_or_stale_vector_chunks_cannot_be_returned(self):
        self.service.ingest("a", "new content")
        stored = self.db.query(KnowledgeChunk).one()
        hits = [
            VectorSearchHit(stored.id, "a", 0, "old content", 1.0),
            VectorSearchHit(stored.id + 1, "removed", 0, "stale", 0.9),
        ]
        with patch.object(self.service.vector_store, "can_embed", True), patch.object(
            self.service.vector_store, "embed_texts", return_value=[[1.0]]
        ), patch.object(self.service.vector_store, "query", return_value=hits) as query:
            self.assertEqual(self.service.retrieve("unmatched"), [])
        query.assert_called_once()

    def test_relevance_uses_labeled_sources_and_respects_missing_documents(self):
        case = {"id": "case", "question": "sleep", "expectedSources": ["a", "b"], "expectedTerms": ["sleep"]}
        hits = [SearchResult(1, "other", "sleep", 1.0), SearchResult(2, "a", "x", 0.9), SearchResult(3, "a", "x", 0.8)]
        with patch.object(self.service, "retrieve", return_value=hits):
            result = evaluate_case(self.service, case, 4)
        self.assertEqual(result["recallAtK"], 0.5)
        self.assertEqual(result["precisionAtK"], 0.25)
        self.assertEqual(result["reciprocalRank"], 0.5)
        self.assertAlmostEqual(result["ndcgAtK"], 1 / (1 + math.log2(3)))

    def test_explicit_vector_rebuild_reports_adapter_failure(self):
        self.service.ingest("a", "example")
        with patch.object(self.service.vector_store, "can_embed", True), patch.object(
            self.service.vector_store, "embed_texts", return_value=[[1.0]]
        ), patch.object(self.service.vector_store, "sync_chunks", side_effect=RuntimeError("unavailable")):
            with self.assertRaises(VectorStoreUnavailable):
                self.service.rebuild_vector_index()

    @patch("app.services.vector_store.httpx.post")
    def test_vector_embedding_rejects_duplicate_result_indexes(self, post):
        post.return_value.json.return_value = {
            "data": [{"index": 0, "embedding": [1.0]}, {"index": 0, "embedding": [2.0]}],
        }
        with self.assertRaises(VectorStoreUnavailable):
            self.service.vector_store._embed(["first", "second"])
