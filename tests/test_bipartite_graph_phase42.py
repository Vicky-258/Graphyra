import unittest
from graphyra.storage.sqlite_storage import SQLiteStorage
from graphyra.storage.artifact_repository import ArtifactRepository
from graphyra.storage.chunk_repository import ChunkRepository
from graphyra.storage.entity_repository import EntityRepository
from graphyra.storage.mention_repository import MentionRepository
from graphyra.storage.alias_manager import AliasManager
from graphyra.utils.entity_type import EntityType
from graphyra.retrieval.bipartite_graph import BipartiteGraphRetriever
from graphyra.engine import Graphyra
from graphyra.models.traversal_models import RetrievalConfig


class TestBipartiteGraphPhase42(unittest.TestCase):
    def setUp(self):
        self.storage = SQLiteStorage(":memory:")
        self.storage.initialize_database()
        self.art_repo = ArtifactRepository(self.storage)
        self.chunk_repo = ChunkRepository(self.storage)
        self.ent_repo = EntityRepository(self.storage)
        self.mention_repo = MentionRepository(self.storage)
        self.alias_mgr = AliasManager(self.storage)

        self.e_liyue = self.ent_repo.create(canonical_name="Liyue", entity_type=EntityType.LOCATION)
        self.e_geo = self.ent_repo.create(canonical_name="Geo", entity_type=EntityType.CONCEPT)
        self.e_zhongli = self.ent_repo.create(canonical_name="Zhongli", entity_type=EntityType.PERSON)
        self.e_isolated = self.ent_repo.create(canonical_name="Isolated", entity_type=EntityType.CONCEPT)

        art_l = self.art_repo.create(title="Liyue", source_type="wiki")
        art_z = self.art_repo.create(title="Zhongli", source_type="wiki")

        # Bridge chunk: mentions Liyue AND Geo (and Zhongli cycle)
        self.c_bridge = self.chunk_repo.create(artifact_id=art_l.id, content="Liyue worships Geo.")
        self.c_bridge2 = self.chunk_repo.create(artifact_id=art_l.id, content="Liyue Geo bridge 2.")
        # Target 1-hop chunk: mentions ONLY Geo (no Liyue)
        self.c_target = self.chunk_repo.create(artifact_id=art_z.id, content="Morax is the Geo Archon.")

        self.mention_repo.add(self.e_liyue.id, self.c_bridge.id)
        self.mention_repo.add(self.e_geo.id, self.c_bridge.id)
        self.mention_repo.add(self.e_liyue.id, self.c_bridge2.id)
        self.mention_repo.add(self.e_geo.id, self.c_bridge2.id)
        self.mention_repo.add(self.e_geo.id, self.c_target.id)

    def test_bipartite_entity_chunk_entity_chunk_and_provenance(self):
        retriever = BipartiteGraphRetriever(self.storage)
        cands, stats = retriever.retrieve("Tell me about Liyue", top_k=50)
        ids = [c.id for c in cands]
        # Reaches c_target via Liyue -> c_bridge -> Geo -> c_target (no ENT->ENT edges!)
        self.assertIn(self.c_target.id, ids)
        target_ce = next(c for c in cands if c.id == self.c_target.id)
        self.assertEqual(target_ce.min_depth, 1)
        self.assertEqual(target_ce.discovered_by, ["BipartiteGraph"])
        self.assertEqual(len(target_ce.paths[0].hops), 4)
        self.assertEqual(stats["depth0_chunks"], 2)
        self.assertEqual(stats["depth1_new_chunks"], 1)

    def test_empty_missing_disconnected_and_determinism(self):
        retriever = BipartiteGraphRetriever(self.storage)
        self.assertEqual(retriever.retrieve("")[0], [])
        self.assertEqual(retriever.retrieve("UnknownAliasXYZ")[0], [])
        self.assertEqual(retriever.retrieve("Isolated")[0], [])

        r1, _ = retriever.retrieve("Liyue", top_k=50)
        r2, _ = retriever.retrieve("Liyue", top_k=50)
        self.assertEqual([c.id for c in r1], [c.id for c in r2])

    def test_top_k_enforcement_and_large_neighborhood(self):
        art = self.art_repo.create(title="Bulk", source_type="wiki")
        for i in range(65):
            chk = self.chunk_repo.create(artifact_id=art.id, content=f"Liyue bulk {i}")
            self.mention_repo.add(self.e_liyue.id, chk.id)

        retriever = BipartiteGraphRetriever(self.storage)
        cands, stats = retriever.retrieve("Liyue", top_k=50)
        self.assertEqual(len(cands), 50)
        self.assertGreater(stats["total_discovered"], 50)

    def test_conventional_baseline_unchanged(self):
        eng = Graphyra(self.storage)
        cfg = RetrievalConfig(retrieval_mode="conventional")
        self.assertFalse(cfg.enable_graph_candidates)
        res = eng.retrieve("Liyue", config=cfg)
        self.assertEqual(res["selected_chunks"], [])


if __name__ == "__main__":
    unittest.main()
