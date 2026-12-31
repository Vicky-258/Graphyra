"""Unit tests for Part A Balanced Rare-Entity Seeding and Part C1 DenseIndex / hybrid RRF."""

import json
import tempfile
import unittest
from pathlib import Path

from graphyra_core.dense_index import DenseIndex, hybrid_rrf_fuse
from graphyra_core.lexical_index import (
    build_bridge_fts_queries,
    rare_entity_seeded_rrf,
    soft_source_cap,
    xquad_aspect_diversify,
)


class TestRareEntitySeeding(unittest.TestCase):
    def test_balanced_seeding_prevents_entity_starvation(self):
        # Combined OR list is 100% dominated by entity A chunks
        combined = [f"A_{i}" for i in range(1, 16)]
        probe_a = [f"A_{i}" for i in range(1, 10)]
        probe_b = [f"B_{i}" for i in range(1, 10)]
        seeded = rare_entity_seeded_rrf(
            combined, [probe_a, probe_b], rrf_k=60, seat_per_probe=3, top_k=10
        )
        ids = [cid for cid, _sc in seeded]
        self.assertEqual(len(ids), len(set(ids)))
        # Both entities must have top-6 representation (round-robin interleaved)
        self.assertIn("A_1", ids[:6])
        self.assertIn("B_1", ids[:6])
        self.assertIn("B_2", ids[:6])
        self.assertIn("B_3", ids[:6])

    def test_single_probe_skips_round_robin(self):
        combined = ["X_1", "X_2", "X_3"]
        seeded = rare_entity_seeded_rrf(combined, [["X_1", "X_2"]], top_k=3)
        self.assertEqual([cid for cid, _ in seeded], ["X_1", "X_2", "X_3"])

    def test_xquad_preserves_joint_hits_and_never_evicts_tail(self):
        # 50 combined docs; J_1..J_3 match BOTH aspects alpha and beta
        combined = ["J_1", "J_2", "J_3"] + [f"T_{i}" for i in range(4, 51)]
        probes = {
            "alpha": ["J_1", "A_1", "A_2", "A_3"],
            "beta": ["J_1", "B_1", "B_2", "B_3"],
        }
        doc_texts = {
            "J_1": "alpha beta joint",
            "J_2": "alpha beta joint",
            "J_3": "alpha beta joint",
        }
        ranked = xquad_aspect_diversify(
            combined, probes, doc_texts=doc_texts, diversify_k=20, top_k=50, lam=0.35, gamma=0.35
        )
        ids = [cid for cid, _ in ranked]
        self.assertEqual(len(ids), 50)
        self.assertEqual(len(set(ids)), 50)
        # Joint hit J_1 stays #1
        self.assertEqual(ids[0], "J_1")
        # Tail items T_21..T_50 are never evicted
        self.assertTrue(set(f"T_{i}" for i in range(21, 51)).issubset(set(ids)))

    def test_build_bridge_fts_queries_tiers_and_malformed_quotes(self):
        tiers = build_bridge_fts_queries('"Mother of Khaenri\'ah" Dainsleif')
        names = [t[0] for t in tiers]
        self.assertEqual(names, ["tier1_phrase_and", "tier2_all_and", "tier3_or"])
        self.assertEqual(tiers[0][1], '"mother of khaenri ah" AND "dainsleif"')
        # Odd quotes / punctuation degrade safely without raising
        odd = build_bridge_fts_queries('"unclosed phrase?! ...')
        self.assertTrue(len(odd) >= 1)
        self.assertEqual(build_bridge_fts_queries("?! ..."), [])

    def test_soft_source_cap_pushes_extras_to_tail(self):
        items = [(f"Q1_{i}", 10.0 - i) for i in range(6)] + [("B1_0", 3.0), ("B2_0", 2.0)]
        skeys = {f"Q1_{i}": ("quest", "Q1") for i in range(6)}
        skeys["B1_0"] = ("book", "B1")
        skeys["B2_0"] = ("book", "B2")
        capped = soft_source_cap(items, skeys, max_per_source=3, top_k=8)
        ids = [cid for cid, _ in capped]
        # Top 5 contain 3 from Q1 + both books; remaining 3 from Q1 move to tail (never deleted)
        self.assertEqual(ids[:5], ["Q1_0", "Q1_1", "Q1_2", "B1_0", "B2_0"])
        self.assertEqual(len(ids), 8)
        self.assertEqual(set(ids), {cid for cid, _ in items})

    def test_soft_source_cap_subtitle_grouping_preserves_distinct_volumes(self):
        # 4 chunks from Book 1036 Volume A + 2 chunks from Book 1036 Volume B
        items = [(f"A_{i}", 10.0 - i) for i in range(4)] + [("B_0", 5.0), ("B_1", 4.0)]
        subkeys = {
            **{f"A_{i}": ("book", "1036", "Vol A") for i in range(4)},
            "B_0": ("book", "1036", "Vol B"),
            "B_1": ("book", "1036", "Vol B"),
        }
        capped = soft_source_cap(items, subkeys, max_per_source=3, top_k=6)
        ids = [cid for cid, _ in capped]
        self.assertEqual(ids, ["A_0", "A_1", "A_2", "B_0", "B_1", "A_3"])


class TestHybridDenseIndex(unittest.TestCase):
    def test_hybrid_rrf_fuse_stdlib(self):
        fused = hybrid_rrf_fuse(["c1", "c2", "c3"], ["c3", "c4", "c1"], rrf_k=60, top_k=4)
        ids = [cid for cid, _ in fused]
        # c1 and c3 appear in both -> top 2
        self.assertEqual(set(ids[:2]), {"c1", "c3"})
        self.assertEqual(len(ids), 4)

    def test_dense_index_cosine_and_dim_mismatch(self):
        try:
            import numpy as np
        except ImportError:
            self.skipTest("numpy not installed in base stdlib-only environment")

        with tempfile.TemporaryDirectory() as tmp:
            vec_path = Path(tmp) / "emb.npy"
            meta_path = Path(tmp) / "emb_meta.json"
            mat = np.array(
                [
                    [1.0, 0.0, 0.0, 0.0],
                    [0.0, 1.0, 0.0, 0.0],
                    [0.7071, 0.7071, 0.0, 0.0],
                ],
                dtype=np.float16,
            )
            np.save(vec_path, mat)
            meta_path.write_text(
                json.dumps(
                    {
                        "model_name": "test-emb",
                        "dimensions": 4,
                        "chunk_count": 3,
                        "corpus_version": "v1",
                        "chunk_ids": ["d0", "d1", "d2"],
                    }
                ),
                encoding="utf-8",
            )
            idx = DenseIndex(vec_path, meta_path)
            hits = idx.search([1.0, 0.0, 0.0, 0.0], top_k=2)
            self.assertEqual(hits[0][0], "d0")
            self.assertGreater(hits[0][1], 0.99)
            self.assertEqual(hits[1][0], "d2")

            with self.assertRaises(ValueError):
                idx.search([1.0, 0.0], top_k=2)


if __name__ == "__main__":
    unittest.main()
