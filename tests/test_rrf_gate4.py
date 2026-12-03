import os
import sys
import unittest
from unittest.mock import patch

from graphyra.storage.sqlite_storage import SQLiteStorage
from graphyra.storage.artifact_repository import ArtifactRepository
from graphyra.storage.chunk_repository import ChunkRepository
from graphyra.engine import Graphyra
from graphyra.models.chunk import Chunk
from graphyra.models.traversal_models import CandidateEvidence, RetrievalConfig
from graphyra.retrieval.ranking.fusion import RankFusionEngine
from graphyra.retrieval.ranking.policy import RankingPolicy
from graphyra.retrieval.ranking.ranker import EvidenceRanker
from graphyra.retrieval.ranking.reranker import RerankerProvider
from graphyra.semantic.index import SearchResult


class _FakeEmb:
    def get_query_embedding(self, q):
        return [1.0, 0.0]


class _FakeVec:
    def __init__(self, results):
        self._results = results

    def search(self, q, top_k=5, threshold=0.0):
        return [r for r in self._results if r.score >= threshold][:top_k]


class _FakeLex:
    def __init__(self, results):
        self._results = results

    def search(self, q, top_k=50):
        return self._results[:top_k]


class _StubReranker(RerankerProvider):
    def __init__(self):
        self.called_with = 0

    def rerank(self, query, candidates):
        self.called_with = len(candidates)
        for c in candidates:
            c.reranker_score = 1.0 if "target" in c.content else 0.1
        return sorted(candidates, key=lambda c: (c.reranker_score, c.id), reverse=True)


class TestRRFGate4(unittest.TestCase):
    def setUp(self):
        self.storage = SQLiteStorage(":memory:")
        self.storage.initialize_database()
        art = ArtifactRepository(self.storage).create(title="Ei", source_type="wiki")
        self.c1 = ChunkRepository(self.storage).create(artifact_id=art.id, content="Raiden Ei is the Electro Archon.")
        self.c2 = ChunkRepository(self.storage).create(artifact_id=art.id, content="Target chunk about Beelzebul.")
        self.c3 = ChunkRepository(self.storage).create(artifact_id=art.id, content="Inazuma lore overview.")

    def test_rrf_rank_calculation_ordering_missing_and_ties(self):
        ce1 = CandidateEvidence(chunk=self.c1, best_traversal_score=0.0, min_depth=0, discovered_by=[], paths=[])
        ce2 = CandidateEvidence(chunk=self.c2, best_traversal_score=0.0, min_depth=0, discovered_by=[], paths=[])
        ce3 = CandidateEvidence(chunk=self.c3, best_traversal_score=0.0, min_depth=0, discovered_by=[], paths=[])

        # ce2 is rank 2 in dense and rank 1 in lexical -> (1/62 + 1/61) > ce1 (rank 1 in dense only -> 1/61)
        fused = RankFusionEngine(k=60).combine([ce1, ce2, ce3], [[ce1, ce2], [ce2]])
        self.assertEqual([c.id for c in fused], [self.c2.id, self.c1.id, self.c3.id])
        self.assertAlmostEqual(ce2.rrf_score, (1.0 / 62.0) + (1.0 / 61.0), places=8)
        self.assertAlmostEqual(ce1.rrf_score, 1.0 / 61.0, places=8)
        self.assertEqual(ce3.rrf_score, 0.0)

        # Deterministic tie-breaking
        fused2 = RankFusionEngine(k=60).combine([ce3, ce1], [[ce1], [ce3]])
        fused3 = RankFusionEngine(k=60).combine([ce1, ce3], [[ce1], [ce3]])
        self.assertEqual([c.id for c in fused2], [c.id for c in fused3])

    def test_conventional_rrf_dedup_provenance_empty_and_isolation(self):
        vec = _FakeVec([SearchResult(id=self.c1.id, score=0.9), SearchResult(id=self.c1.id, score=0.9), SearchResult(id=self.c2.id, score=0.8)])
        lex = _FakeLex([SearchResult(id=self.c2.id, score=5.0), SearchResult(id=self.c3.id, score=3.0)])
        engine = Graphyra(self.storage, embedding_engine=_FakeEmb(), vector_index=vec, lexical_index=lex)

        with patch("graphyra.traversal_engine.TraversalEngine.traverse", side_effect=AssertionError("No traversal")), \
             patch("graphyra.retrieval.ranking.strategy.GraphCentricStrategy.score", side_effect=AssertionError("No GraphCentric")):
            res = engine.retrieve(
                "Ei",
                config=RetrievalConfig(retrieval_mode="conventional", return_candidates=True, return_ranked=True),
            )

        cands = res["candidate_chunks"]
        ids = [c.id for c in cands]
        self.assertEqual(len(ids), len(set(ids)))  # deduplicated
        by_id = {c.id: c for c in cands}
        self.assertEqual(set(by_id[self.c2.id].discovered_by), {"SemanticSearch", "FTS5_BM25"})
        self.assertEqual(by_id[self.c1.id].discovered_by, ["SemanticSearch"])
        self.assertEqual(by_id[self.c3.id].discovered_by, ["FTS5_BM25"])
        # c2 is in both lists -> ranks first under RRF
        self.assertEqual(res["ranked_chunks"][0].id, self.c2.id)

        # Empty channels
        empty_eng = Graphyra(self.storage, embedding_engine=_FakeEmb(), vector_index=_FakeVec([]), lexical_index=_FakeLex([]))
        empty_res = empty_eng.retrieve("Ei", config=RetrievalConfig(retrieval_mode="conventional", return_ranked=True))
        self.assertEqual(empty_res["ranked_chunks"], [])

    def test_conventional_optional_reranker(self):
        vec = _FakeVec([SearchResult(id=self.c1.id, score=0.9), SearchResult(id=self.c2.id, score=0.8)])
        lex = _FakeLex([SearchResult(id=self.c1.id, score=5.0), SearchResult(id=self.c2.id, score=3.0)])
        reranker = _StubReranker()
        engine = Graphyra(
            self.storage,
            embedding_engine=_FakeEmb(),
            vector_index=vec,
            lexical_index=lex,
            evidence_ranker=EvidenceRanker(reranker_provider=reranker),
        )
        res = engine.retrieve(
            "Beelzebul",
            config=RetrievalConfig(retrieval_mode="conventional", return_ranked=True),
            ranking_policy=RankingPolicy(enable_reranker=True, rerank_top_k=2),
        )
        self.assertEqual(reranker.called_with, 2)
        self.assertEqual(res["ranked_chunks"][0].id, self.c2.id)


if __name__ == "__main__":
    unittest.main()
