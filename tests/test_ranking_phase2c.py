import unittest
import numpy as np
from graphyra.storage.sqlite_storage import SQLiteStorage
from graphyra.engine import Graphyra
from graphyra.models.chunk import Chunk
from graphyra.models.traversal_models import CandidateEvidence, RetrievalConfig
from graphyra.retrieval.ranking.ranker import EvidenceRanker
from graphyra.retrieval.ranking.policy import RankingPolicy
from graphyra.retrieval.ranking.reranker import RerankerProvider
from graphyra.retrieval.ranking.semantic import SemanticScorer


class _FakeProvider:
    def embed_text(self, text: str):
        return [1.0, 0.0]


class _FakeVectorIndex:
    def __init__(self, ids, vectors):
        self.ids = ids
        self.vectors = np.array(vectors, dtype=np.float32)


class _StubReranker(RerankerProvider):
    def __init__(self):
        self.last_count = 0

    def rerank(self, query, candidates):
        self.last_count = len(candidates)
        for idx, c in enumerate(candidates):
            c.reranker_score = float(len(candidates) - idx)
        return sorted(candidates, key=lambda c: (c.reranker_score, c.id), reverse=True)


class TestRankingPhase2C(unittest.TestCase):
    def _make_cand(self, cid: str, content: str, trav: float) -> CandidateEvidence:
        return CandidateEvidence(
            chunk=Chunk(id=cid, artifact_id="ART_1", content=content),
            best_traversal_score=trav,
            min_depth=1,
            discovered_by=["ENT_1"],
            paths=[],
        )

    def test_semantic_scorer_o1_lookup_missing_and_duplicate_ids(self):
        # Duplicate ID "CHK_1" should resolve to first occurrence [1.0, 0.0]
        idx = _FakeVectorIndex(
            ids=["CHK_1", "CHK_1", "CHK_2"],
            vectors=[[1.0, 0.0], [0.0, 1.0], [0.0, 1.0]],
        )
        scorer = SemanticScorer(_FakeProvider(), idx)
        c1 = self._make_cand("CHK_1", "a", 0.5)
        c_missing = self._make_cand("CHK_MISSING", "b", 0.5)
        scorer.score("q", [c1, c_missing])
        self.assertAlmostEqual(c1.semantic_score, 1.0, places=5)
        self.assertAlmostEqual(c_missing.semantic_score, 1.0, places=5)

    def test_normalization_edge_cases_and_deterministic_tie_breaking(self):
        ranker = EvidenceRanker()
        # Equal / all-zero scores
        c_a = self._make_cand("CHK_A", "alpha", 0.0)
        c_b = self._make_cand("CHK_B", "alpha", 0.0)
        res1 = ranker.rank("unrelated", [c_a, c_b], policy=RankingPolicy(strategy="rrf", enable_semantic=False))
        res2 = ranker.rank("unrelated", [c_a, c_b], policy=RankingPolicy(strategy="rrf", enable_semantic=False))
        self.assertEqual([c.id for c in res1], [c.id for c in res2])

        # Single-candidate batch
        c_single = self._make_cand("CHK_1", "only one", 0.5)
        res_single = ranker.rank("only", [c_single], policy=RankingPolicy(strategy="graph_centric", enable_semantic=False))
        self.assertEqual(len(res_single), 1)

        # Extreme outlier
        c_low = self._make_cand("CHK_LOW", "beta", 0.01)
        c_high = self._make_cand("CHK_HIGH", "gamma", 1000.0)
        res_out = ranker.rank("beta", [c_low, c_high], policy=RankingPolicy(strategy="graph_centric", enable_semantic=False))
        self.assertEqual(res_out[0].id, "CHK_HIGH")

    def test_missing_channels_and_reranker_depth(self):
        reranker = _StubReranker()
        ranker = EvidenceRanker(reranker_provider=reranker)
        cands = [self._make_cand(f"CHK_{i}", f"text {i}", float(i)) for i in range(5)]

        # Disabled
        ranker.rank("text", cands, policy=RankingPolicy(strategy="rrf", enable_bm25=False, enable_semantic=False, enable_reranker=False))
        self.assertEqual(reranker.last_count, 0)

        # Enabled with rerank_top_k=3
        ranker.rank("text", cands, policy=RankingPolicy(strategy="rrf", enable_bm25=False, enable_semantic=False, enable_reranker=True, rerank_top_k=3))
        self.assertEqual(reranker.last_count, 3)

    def test_engine_respects_ranking_policy_and_reranker(self):
        storage = SQLiteStorage(":memory:")
        storage.initialize_database()
        from graphyra.storage.artifact_repository import ArtifactRepository
        from graphyra.storage.chunk_repository import ChunkRepository
        art = ArtifactRepository(storage).create(title="T", source_type="wiki")
        c1 = ChunkRepository(storage).create(artifact_id=art.id, content="alpha beta")

        class _FakeEmb:
            def get_query_embedding(self, q): return [1.0, 0.0]
        class _FakeVec:
            def search(self, q, top_k=5, threshold=0.0):
                from graphyra.semantic.index import SearchResult
                return [SearchResult(id=c1.id, score=0.9)]
        class _FakeFus:
            def fuse_candidates(self, d, s): return []

        reranker = _StubReranker()
        ranker = EvidenceRanker(reranker_provider=reranker)
        engine = Graphyra(storage, embedding_engine=_FakeEmb(), vector_index=_FakeVec(), fusion_engine=_FakeFus(), evidence_ranker=ranker)

        engine.retrieve("alpha", config=RetrievalConfig(enable_semantic_candidates=True), ranking_policy=RankingPolicy(strategy="rrf", enable_semantic=False, enable_reranker=True, rerank_top_k=5))
        self.assertEqual(reranker.last_count, 1)


if __name__ == "__main__":
    unittest.main()
