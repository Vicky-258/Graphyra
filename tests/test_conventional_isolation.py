import unittest
from unittest.mock import patch
from graphyra.storage.sqlite_storage import SQLiteStorage
from graphyra.storage.artifact_repository import ArtifactRepository
from graphyra.storage.chunk_repository import ChunkRepository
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
        return [r for r in self._results if r.score >= threshold][:top_k]


class TestConventionalIsolationGate1(unittest.TestCase):
    def setUp(self):
        self.storage = SQLiteStorage(":memory:")
        self.storage.initialize_database()
        art = ArtifactRepository(self.storage).create(title="Mondstadt", source_type="wiki")
        self.c1 = ChunkRepository(self.storage).create(artifact_id=art.id, content="Mondstadt is the city of freedom.")
        self.c2 = ChunkRepository(self.storage).create(artifact_id=art.id, content="Venti is the Anemo Archon.")

    def test_default_retrieval_mode_is_experimental(self):
        self.assertEqual(RetrievalConfig().retrieval_mode, "experimental")

    def test_conventional_path_never_invokes_traversal_or_experimental_scorers(self):
        vec = _FakeVec([SearchResult(id=self.c1.id, score=0.91), SearchResult(id=self.c2.id, score=0.77)])
        engine = Graphyra(self.storage, embedding_engine=_FakeEmb(), vector_index=vec)

        with patch("graphyra.traversal_engine.TraversalEngine.traverse", side_effect=AssertionError("TraversalEngine must not be called")), \
             patch("graphyra.retrieval.ranking.strategy.GraphCentricStrategy.score", side_effect=AssertionError("GraphCentricStrategy must not be called")), \
             patch("graphyra.retrieval.ranking.structural_scorer.StructuralQualityScorer.calculate_score", side_effect=AssertionError("StructuralQualityScorer must not be called")):
            res = engine.retrieve(
                "What is Mondstadt?",
                config=RetrievalConfig(retrieval_mode="conventional", return_candidates=True, return_ranked=True),
            )

        self.assertEqual(res["retrieval_mode"], "conventional")
        self.assertEqual([c.id for c in res["selected_chunks"]], [self.c1.id, self.c2.id])
        self.assertEqual(res["candidate_chunks"][0].discovered_by, ["SemanticSearch"])
        self.assertEqual(len(res["artifacts"]), 1)

    def test_experimental_path_still_works_by_default(self):
        engine = Graphyra(self.storage)
        res = engine.retrieve("What is Mondstadt?", config=RetrievalConfig(return_candidates=True))
        self.assertNotIn("retrieval_mode", res)
        self.assertEqual(res["candidate_chunks"], [])


if __name__ == "__main__":
    unittest.main()
