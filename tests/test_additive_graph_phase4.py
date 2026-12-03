import unittest
from unittest.mock import patch

from graphyra.storage.sqlite_storage import SQLiteStorage
from graphyra.storage.artifact_repository import ArtifactRepository
from graphyra.storage.chunk_repository import ChunkRepository
from graphyra.storage.entity_repository import EntityRepository
from graphyra.storage.mention_repository import MentionRepository
from graphyra.storage.relation_repository import RelationRepository
from graphyra.storage.alias_manager import AliasManager
from graphyra.utils.entity_type import EntityType
from graphyra.retrieval.additive_graph import AdditiveGraphRetriever
from graphyra.engine import Graphyra
from graphyra.models.traversal_models import RetrievalConfig
from graphyra.semantic.index import SearchResult


class _FakeEmb:
    def get_query_embedding(self, q):
        return [1.0, 0.0]


class _FakeVec:
    def __init__(self, results):
        self._results = results

    def search(self, q, top_k=5, threshold=0.0):
        return self._results[:top_k]


class _FakeLex:
    def __init__(self, results):
        self._results = results

    def search(self, q, top_k=50):
        return self._results[:top_k]


class TestAdditiveGraphPhase4(unittest.TestCase):
    def setUp(self):
        self.storage = SQLiteStorage(":memory:")
        self.storage.initialize_database()
        self.art_repo = ArtifactRepository(self.storage)
        self.chunk_repo = ChunkRepository(self.storage)
        self.ent_repo = EntityRepository(self.storage)
        self.mention_repo = MentionRepository(self.storage)
        self.rel_repo = RelationRepository(self.storage)
        self.alias_mgr = AliasManager(self.storage)

        self.e_venti = self.ent_repo.create(canonical_name="Venti", entity_type=EntityType.PERSON)
        self.alias_mgr.add_alias(self.e_venti.id, "Barbatos")
        self.e_zhongli = self.ent_repo.create(canonical_name="Zhongli", entity_type=EntityType.PERSON)
        self.e_geo = self.ent_repo.create(canonical_name="Geo Archon", entity_type=EntityType.CONCEPT)
        self.e_isolated = self.ent_repo.create(canonical_name="Isolated", entity_type=EntityType.CONCEPT)

        self.rel_repo.create(self.e_zhongli.id, self.e_geo.id, "is_a")

        self.art_venti = self.art_repo.create(title="Venti", source_type="wiki", metadata={"entity_id": self.e_venti.id})
        self.art_zhongli = self.art_repo.create(title="Zhongli", source_type="wiki", metadata={"entity_id": self.e_zhongli.id})

        self.c_venti = self.chunk_repo.create(artifact_id=self.art_venti.id, content="Venti is Barbatos.")
        self.c_zhongli = self.chunk_repo.create(artifact_id=self.art_zhongli.id, content="Morax is the Geo Archon.")
        self.c_other = self.chunk_repo.create(artifact_id=self.art_zhongli.id, content="Other unrelated chunk.")

        self.mention_repo.add(self.e_venti.id, self.c_venti.id)
        self.mention_repo.add(self.e_zhongli.id, self.c_zhongli.id)
        self.mention_repo.add(self.e_geo.id, self.c_zhongli.id)

    def test_alias_resolution_and_graph_only_and_budget(self):
        retriever = AdditiveGraphRetriever(self.storage)
        cands, stats = retriever.retrieve("Who is Barbatos?", top_k=1)
        self.assertEqual([c.id for c in cands], [self.c_venti.id])
        self.assertEqual(cands[0].discovered_by, ["GraphAdditive"])
        self.assertEqual(stats["seeds"][0]["kind"], "alias")

    def test_multihop_traversal_and_disconnected_and_missing_seeds(self):
        retriever = AdditiveGraphRetriever(self.storage)
        # Multi-hop: Geo Archon -> Zhongli
        cands, _ = retriever.retrieve("Who is the Geo Archon?", top_k=10, max_depth=2)
        self.assertIn(self.c_zhongli.id, [c.id for c in cands])

        # Disconnected entity with 0 chunks
        c_iso, _ = retriever.retrieve("Isolated", top_k=10)
        self.assertEqual(c_iso, [])

        # Missing seed
        c_miss, stats = retriever.retrieve("UnknownEntityXYZ", top_k=10)
        self.assertEqual(c_miss, [])
        self.assertEqual(stats["seeds"], [])

    def test_deterministic_ordering_dedup_provenance_and_3channel_rrf(self):
        vec = _FakeVec([SearchResult(id=self.c_other.id, score=0.9), SearchResult(id=self.c_venti.id, score=0.7)])
        lex = _FakeLex([SearchResult(id=self.c_other.id, score=5.0), SearchResult(id=self.c_venti.id, score=3.0)])
        engine = Graphyra(self.storage, embedding_engine=_FakeEmb(), vector_index=vec, lexical_index=lex)

        with patch("graphyra.retrieval.retrieval_engine.EvidenceEvaluator.evaluate_candidates", side_effect=AssertionError("No ECB/MRV")), \
             patch("graphyra.retrieval.ranking.strategy.GraphCentricStrategy.score", side_effect=AssertionError("No GraphCentric")):
            res = engine.retrieve(
                "Who is Barbatos?",
                config=RetrievalConfig(
                    retrieval_mode="conventional",
                    enable_graph_candidates=True,
                    graph_candidate_top_k=50,
                    return_candidates=True,
                    return_ranked=True,
                ),
            )
            res2 = engine.retrieve(
                "Who is Barbatos?",
                config=RetrievalConfig(
                    retrieval_mode="conventional",
                    enable_graph_candidates=True,
                    graph_candidate_top_k=50,
                    return_candidates=True,
                    return_ranked=True,
                ),
            )

        self.assertEqual([c.id for c in res["ranked_chunks"]], [c.id for c in res2["ranked_chunks"]])
        ids = [c.id for c in res["candidate_chunks"]]
        self.assertEqual(len(ids), len(set(ids)))
        by_id = {c.id: c for c in res["candidate_chunks"]}
        self.assertEqual(set(by_id[self.c_venti.id].discovered_by), {"SemanticSearch", "FTS5_BM25", "GraphAdditive"})

        # Conventional baseline unchanged when enable_graph_candidates=False (default)
        base_res = engine.retrieve(
            "Who is Barbatos?",
            config=RetrievalConfig(retrieval_mode="conventional", return_candidates=True),
        )
        self.assertNotIn("GraphAdditive", base_res["candidate_chunks"][0].discovered_by)


if __name__ == "__main__":
    unittest.main()
