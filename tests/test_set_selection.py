"""Unit tests for Upgrade 3 SetR pool building, validation, deduplication, and fail-open backfill."""

import unittest

from graphyra_core.iterative_retriever import (
    SelectedChunk,
    SetSelectionResult,
    apply_set_selection,
    assemble_selector_pool,
    build_selector_pool,
)


class TestSetSelection(unittest.TestCase):
    def test_build_selector_pool_centers_snippets_and_enforces_budget(self):
        long_text = ("a " * 600) + "Mother of Khaenri'ah" + (" b" * 100)
        candidates = [
            (f"C_{i}", f"[Quest | Scene {i}]", "hop1" if i <= 30 else "hop2", i, long_text)
            for i in range(1, 51)
        ]
        pool = build_selector_pool(
            "What links Dainsleif to Mother of Khaenri'ah?",
            candidates,
            pool_size=50,
            snippet_chars=300,
            total_char_budget=19000,
        )
        self.assertEqual(len(pool), 50)
        self.assertIn("Mother of Khaenri'ah", pool[0].snippet)
        total_chars = sum(len(c.chunk_id) + len(c.header_context) + len(c.snippet) for c in pool)
        self.assertLessEqual(total_chars, 19500)

    def test_apply_set_selection_strips_hallucinations_dedups_and_backfills(self):
        pool = [f"C_{i}" for i in range(1, 51)]
        sel = SetSelectionResult(
            requirements=("req1", "req2"),
            bridge_entities=("Mother of Khaenri'ah",),
            selected=(
                SelectedChunk(chunk_id="C_44", covers_requirement="req2", slot_reason="Final link"),
                SelectedChunk(chunk_id="FAKE_999", covers_requirement="req1", slot_reason="Hallucinated"),
                SelectedChunk(chunk_id="C_44", covers_requirement="req2", slot_reason="Duplicate"),
                SelectedChunk(chunk_id="C_27", covers_requirement="req1", slot_reason="Bridge chunk"),
            ),
            degraded=False,
        )
        reordered, reasons, valid = apply_set_selection(pool, sel, target_k=8)
        # All 50 unique pool IDs preserved (R@25 / R@50 intact)
        self.assertEqual(len(reordered), 50)
        self.assertEqual(len(set(reordered)), 50)
        # Hallucination stripped & duplicate collapsed
        self.assertEqual(valid, ["C_44", "C_27"])
        # Promoted to #1 and #2, backfilled to 8 in exact RRF order
        self.assertEqual(reordered[:8], ["C_44", "C_27", "C_1", "C_2", "C_3", "C_4", "C_5", "C_6"])
        self.assertEqual(reasons["C_44"], "Final link")
        self.assertNotIn("FAKE_999", reasons)

    def test_apply_set_selection_fail_open_on_degraded_or_none(self):
        pool = [f"C_{i}" for i in range(1, 15)]
        reordered_none, reasons_none, valid_none = apply_set_selection(pool, None, target_k=8)
        self.assertEqual(reordered_none, pool)
        self.assertEqual(reasons_none, {})
        self.assertEqual(valid_none, [])

        deg = SetSelectionResult(
            selected=(SelectedChunk(chunk_id="C_12"),),
            degraded=True,
        )
        reordered_deg, _, valid_deg = apply_set_selection(pool, deg, target_k=8)
        self.assertEqual(reordered_deg, pool)
        self.assertEqual(valid_deg, [])

    def test_assemble_selector_pool_protects_hop1_reserve_against_hop2_flood(self):
        # 40 high-scoring novel Hop-2 chunks sit ahead of Hop-1 #24 in raw RRF order
        hop2_flood = [f"H2_{i}" for i in range(1, 41)]
        hop1_ids = [f"H1_{i}" for i in range(1, 51)]
        fused_rrf = hop2_flood + hop1_ids
        baseline_map = {f"H1_{i}": i for i in range(1, 51)}

        balanced = assemble_selector_pool(fused_rrf, baseline_map, hop1_pool_reserve=30, pool_size=50)
        self.assertEqual(len(balanced), 50)
        self.assertEqual(len(set(balanced)), 50)
        # Hop-1 #24 survives inside the 50-slot selector pool
        self.assertIn("H1_24", balanced)
        # Top novel Hop-2 discoveries also enter the pool and can be promoted to #1 by SetR
        self.assertIn("H2_1", balanced)
        sel = SetSelectionResult(selected=(SelectedChunk(chunk_id="H2_1", slot_reason="Bridge"),))
        reordered, _, valid = apply_set_selection(balanced, sel, target_k=8)
        self.assertEqual(valid, ["H2_1"])
        self.assertEqual(reordered[0], "H2_1")

    def test_dual_anchor_snippet_exposes_early_query_and_late_fact(self):
        # Query term near char 80; discovered-fact term near char 1230
        prefix = ("p " * 40) + "Anastasya "
        middle = "m " * ((1230 - len(prefix)) // 2)
        text = prefix + middle
        text = text.ljust(1230, "x") + "Mother of Khaenri'ah" + (" z" * 40)
        cands = [("Q_16", "[Quest | Test]", "hop2", 1, text)]
        pool = build_selector_pool(
            "What is Dainsleif's relation to Anastasya?",
            cands,
            discovered_facts=("She is titled Mother of Khaenri'ah.",),
            snippet_chars=340,
        )
        snip = pool[0].snippet
        self.assertIn("Anastasya", snip)
        self.assertIn("Mother", snip)
        self.assertLessEqual(len(snip), 360)


if __name__ == "__main__":
    unittest.main()
