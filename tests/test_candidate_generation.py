import unittest
from graphyra.storage.sqlite_storage import SQLiteStorage
from graphyra.engine import Graphyra
from graphyra.models.traversal_models import RetrievalConfig, SearchState, TraversalPolicy
from graphyra.models.chunk import Chunk
from graphyra.retrieval.retrieval_engine import EvidenceEvaluator, MRVCombiner
from graphyra.semantic.index import SearchResult


class _FakeEmbeddingEngine:
    def get_query_embedding(self, text: str):
        return [1.0, 0.0, 0.0]


class _FakeVectorIndex:
    def __init__(self, results):
        self._results = results

    def search(self, query_vector, top_k=5, threshold=0.0):
        return [r for r in self._results if r.score >= threshold][:top_k]


class _FakeFusionEngine:
    def fuse_candidates(self, direct_entities, semantic_entities):
        fused = [(e, 1.0) for e in direct_entities]
        seen = {e.id for e in direct_entities}
        for e, s in semantic_entities:
            if e.id not in seen:
                fused.append((e, s))
                seen.add(e.id)
        return fused


class _ConstQAScorer:
    def __init__(self, score_map):
        self.score_map = score_map

    def score(self, query, query_embedding, chunk):
        return self.score_map.get(chunk.id, 0.0)


class _ZeroScorer:
    def score(self, *args, **kwargs):
        return 0.0


class TestCandidateGenerationPhase2B(unittest.TestCase):
    def setUp(self):
        self.storage = SQLiteStorage(":memory:")
        self.storage.initialize_database()
        from graphyra.storage.artifact_repository import ArtifactRepository
        from graphyra.storage.chunk_repository import ChunkRepository
        self.art_repo = ArtifactRepository(self.storage)
        self.chunk_repo = ChunkRepository(self.storage)
        art = self.art_repo.create(title="Test Page", source_type="wiki")
        self.c1 = self.chunk_repo.create(artifact_id=art.id, content="Unlinked semantic evidence chunk.")
        self.c2 = self.chunk_repo.create(artifact_id=art.id, content="Another semantic chunk.")

    def test_semantic_chunks_enter_candidate_pool_with_provenance_and_dedup(self):
        vec_index = _FakeVectorIndex([
            SearchResult(id=self.c1.id, score=0.92),
            SearchResult(id=self.c1.id, score=0.92),  # duplicate hit
            SearchResult(id=self.c2.id, score=0.81),
        ])
        engine = Graphyra(
            storage=self.storage,
            embedding_engine=_FakeEmbeddingEngine(),
            vector_index=vec_index,
            fusion_engine=_FakeFusionEngine(),
        )
        res = engine.retrieve(
            "conceptual query with no entity match",
            config=RetrievalConfig(
                return_candidates=True,
                enable_semantic_candidates=True,
                semantic_candidate_top_k=10,
            ),
        )
        cands = res["candidate_chunks"]
        ids = [c.id for c in cands]
        self.assertEqual(ids, [self.c1.id, self.c2.id])
        self.assertEqual(len(ids), len(set(ids)))
        self.assertIn("SemanticSearch", cands[0].discovered_by)

    def test_semantic_candidates_can_be_disabled(self):
        vec_index = _FakeVectorIndex([SearchResult(id=self.c1.id, score=0.92)])
        engine = Graphyra(
            storage=self.storage,
            embedding_engine=_FakeEmbeddingEngine(),
            vector_index=vec_index,
            fusion_engine=_FakeFusionEngine(),
        )
        res = engine.retrieve(
            "conceptual query",
            config=RetrievalConfig(return_candidates=True, enable_semantic_candidates=False),
        )
        self.assertEqual(res["candidate_chunks"], [])

    def test_ecb_vs_floor_topk_hybrid_on_uniformly_good_batch(self):
        chunks = [
            Chunk(id=f"CHK_{i}", artifact_id="ART_1", content=f"chunk {i}")
            for i in range(4)
        ]
        scores = {c.id: 0.80 for c in chunks}
        state = SearchState(current_entity="ENT_1", evidence_context=[], traversal_path=["ENT_1"])
        combiner = MRVCombiner(qw=1.0, cw=0.0, nw=0.0, ew=0.0)

        # ECB rejects all 4 uniformly good chunks (0.80 - 0.80 = 0.0 <= 0.05)
        ecb_eval = EvidenceEvaluator(
            _ConstQAScorer(scores), _ZeroScorer(), _ZeroScorer(), _ZeroScorer(), combiner,
            acceptance_margin=0.05, acceptance_mode="ecb"
        )
        self.assertEqual(sum(1 for _, _, _, acc in ecb_eval.evaluate_candidates("q", None, state, chunks) if acc), 0)

        # Floor accepts all 4
        floor_eval = EvidenceEvaluator(
            _ConstQAScorer(scores), _ZeroScorer(), _ZeroScorer(), _ZeroScorer(), combiner,
            acceptance_margin=0.05, acceptance_mode="floor", min_mrv_threshold=0.35
        )
        self.assertEqual(sum(1 for _, _, _, acc in floor_eval.evaluate_candidates("q", None, state, chunks) if acc), 4)

        # Top-K (k=2) accepts 2
        topk_eval = EvidenceEvaluator(
            _ConstQAScorer(scores), _ZeroScorer(), _ZeroScorer(), _ZeroScorer(), combiner,
            acceptance_margin=0.05, acceptance_mode="top_k", expansion_top_k=2
        )
        self.assertEqual(sum(1 for _, _, _, acc in topk_eval.evaluate_candidates("q", None, state, chunks) if acc), 2)

        # Hybrid (floor=0.35, k=2) accepts 2
        hyb_eval = EvidenceEvaluator(
            _ConstQAScorer(scores), _ZeroScorer(), _ZeroScorer(), _ZeroScorer(), combiner,
            acceptance_margin=0.05, acceptance_mode="hybrid", min_mrv_threshold=0.35, expansion_top_k=2
        )
        self.assertEqual(sum(1 for _, _, _, acc in hyb_eval.evaluate_candidates("q", None, state, chunks) if acc), 2)


if __name__ == "__main__":
    unittest.main()
