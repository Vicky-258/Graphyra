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

    def test_acceptance_policy_edge_cases(self):
        state = SearchState(current_entity="ENT_1", evidence_context=[], traversal_path=["ENT_1"])
        combiner = MRVCombiner(qw=1.0, cw=0.0, nw=0.0, ew=0.0)

        # 1. Empty batch
        ev = EvidenceEvaluator(_ConstQAScorer({}), _ZeroScorer(), _ZeroScorer(), _ZeroScorer(), combiner, 0.05, "floor", 0.35, 2)
        self.assertEqual(ev.evaluate_candidates("q", None, state, []), [])

        # 2. All candidates below floor
        c_low = [Chunk(id=f"L_{i}", artifact_id="A", content="x") for i in range(3)]
        ev_low = EvidenceEvaluator(_ConstQAScorer({c.id: 0.20 for c in c_low}), _ZeroScorer(), _ZeroScorer(), _ZeroScorer(), combiner, 0.05, "floor", 0.35, 2)
        self.assertEqual(sum(1 for _, _, _, acc in ev_low.evaluate_candidates("q", None, state, c_low) if acc), 0)

        # 3. Mixed-quality + fewer than K + more than K + deterministic tied scores
        c_mix = [Chunk(id=f"M_{i}", artifact_id="A", content="x") for i in range(4)]
        mix_scores = {"M_0": 0.50, "M_1": 0.50, "M_2": 0.90, "M_3": 0.10}
        ev_topk_large = EvidenceEvaluator(_ConstQAScorer(mix_scores), _ZeroScorer(), _ZeroScorer(), _ZeroScorer(), combiner, 0.05, "top_k", 0.35, 10)
        self.assertEqual(sum(1 for _, _, _, acc in ev_topk_large.evaluate_candidates("q", None, state, c_mix) if acc), 4)

        ev_hyb = EvidenceEvaluator(_ConstQAScorer(mix_scores), _ZeroScorer(), _ZeroScorer(), _ZeroScorer(), combiner, 0.05, "hybrid", 0.35, 2)
        res1 = [c.id for c, _, _, acc in ev_hyb.evaluate_candidates("q", None, state, c_mix) if acc]
        res2 = [c.id for c, _, _, acc in ev_hyb.evaluate_candidates("q", None, state, c_mix) if acc]
        self.assertEqual(res1, res2)
        self.assertEqual(len(res1), 2)
        self.assertIn("M_2", res1)

        # 4. Multi-batch survival across expansion steps
        batch1 = [Chunk(id="B1_0", artifact_id="A", content="x"), Chunk(id="B1_1", artifact_id="A", content="y")]
        batch2 = [Chunk(id="B2_0", artifact_id="A", content="z")]
        ev_multi = EvidenceEvaluator(_ConstQAScorer({"B1_0": 0.8, "B1_1": 0.1, "B2_0": 0.7}), _ZeroScorer(), _ZeroScorer(), _ZeroScorer(), combiner, 0.05, "floor", 0.35, 2)
        acc1 = [c.id for c, _, _, acc in ev_multi.evaluate_candidates("q", None, state, batch1) if acc]
        acc2 = [c.id for c, _, _, acc in ev_multi.evaluate_candidates("q", None, state, batch2) if acc]
        self.assertEqual(acc1 + acc2, ["B1_0", "B2_0"])


if __name__ == "__main__":
    unittest.main()
