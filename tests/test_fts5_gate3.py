import os
import tempfile
import unittest
from graphyra.models.chunk import Chunk
from graphyra.retrieval.ranking.fts5 import FTS5LexicalIndex


class TestFTS5Gate3(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.db_orig = os.path.join(self.tmp.name, "fts_orig.db")
        self.db_ctx = os.path.join(self.tmp.name, "fts_ctx.db")
        self.chunks = [
            Chunk(id="CHK_1", artifact_id="ART_1", content="Location: Mondstadt", metadata={"section_id": "Profile"}),
            Chunk(id="CHK_2", artifact_id="ART_2", content="Venti is the wandering bard of Mondstadt.", metadata={"section_id": "Lore"}),
            Chunk(id="CHK_2", artifact_id="ART_2", content="Duplicate ID should be ignored", metadata={}),
            Chunk(id="CHK_3", artifact_id="ART_3", content="Venti Venti Venti is mentioned repeatedly.", metadata={}),
            Chunk(id="CHK_4", artifact_id="ART_4", content="Raiden Ei is the Electro Archon of Inazuma.", metadata={}),
        ]
        self.titles = {"ART_1": "Alois", "ART_2": "Venti", "ART_3": "Venti", "ART_4": "Ei"}

        self.idx_orig = FTS5LexicalIndex(self.db_orig)
        self.count_orig = self.idx_orig.build_index(self.chunks, contextualize=False)

        self.idx_ctx = FTS5LexicalIndex(self.db_ctx)
        self.count_ctx = self.idx_ctx.build_index(self.chunks, title_map=self.titles, contextualize=True)

    def tearDown(self):
        self.tmp.cleanup()

    def test_document_count_and_duplicate_id_dedup(self):
        self.assertEqual(self.count_orig, 4)
        self.assertEqual(self.idx_orig.count(), 4)
        self.assertEqual(self.count_ctx, 4)
        self.assertEqual(self.idx_orig.verify_integrity(), "ok")

    def test_empty_and_malformed_queries(self):
        self.assertEqual(self.idx_orig.search(""), [])
        self.assertEqual(self.idx_orig.search("   "), [])
        self.assertEqual(self.idx_orig.search("!!! ??? --- () *"), [])
        self.assertEqual(self.idx_orig.search("AND OR NOT"), [])

    def test_exact_entity_and_repeated_terms_and_ascending_bm25_order(self):
        res = self.idx_orig.search("Raiden Ei Inazuma", top_k=5)
        self.assertGreaterEqual(len(res), 1)
        self.assertEqual(res[0].id, "CHK_4")
        # Scores are negated bm25(), so descending positive score == ascending bm25()
        scores = [r.score for r in res]
        self.assertEqual(scores, sorted(scores, reverse=True))

        res_rep = self.idx_orig.search("Venti Venti", top_k=5)
        self.assertGreaterEqual(len(res_rep), 2)
        self.assertIn("CHK_2", [r.id for r in res_rep])
        self.assertIn("CHK_3", [r.id for r in res_rep])

    def test_deterministic_tie_breaking_and_missing_match(self):
        r1 = self.idx_orig.search("Mondstadt", top_k=10)
        r2 = self.idx_orig.search("Mondstadt", top_k=10)
        self.assertEqual([r.id for r in r1], [r.id for r in r2])
        self.assertEqual(self.idx_orig.search("nonexistent_xyz_token"), [])

    def test_original_vs_contextualized_isolation(self):
        # "Alois" only exists in contextualized header of CHK_1, not in original text
        self.assertEqual(self.idx_orig.search("Alois"), [])
        res_ctx = self.idx_ctx.search("Alois")
        self.assertEqual([r.id for r in res_ctx], ["CHK_1"])


if __name__ == "__main__":
    unittest.main()
