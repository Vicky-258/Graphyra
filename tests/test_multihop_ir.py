"""Unit tests for query normalization, OOV typo recovery, tiered planner context, and delta-only multi-hop."""

import sqlite3
import tempfile
import unittest
from pathlib import Path
from typing import List, Sequence, Tuple

from graphyra_core.corpus import ReadOnlyCorpus
from graphyra_core.corpus_builder import build_independent_corpus
from graphyra_core.document import Block, BlockKind, Document, Section
from graphyra_core.iterative_retriever import (
    BridgePlan,
    IterativeBridgeRetriever,
    PlannerEvidenceChunk,
    _parse_bridge_plan_json,
    build_planner_context,
    max_pooled_weighted_rrf,
)
from graphyra_core.lexical_index import (
    ContextualizedFTS5Index,
    clean_query_tokens,
    damerau_levenshtein,
    expand_oov_typos,
)


class TestQueryNormalizationAndTypoRecovery(unittest.TestCase):
    def test_possessive_and_stopword_stripping(self):
        self.assertEqual(
            clean_query_tokens("Dainslief's relation to Anastasya"),
            ["dainslief", "anastasya"],
        )
        self.assertEqual(
            clean_query_tokens("What is the relationship between Dainslief’s oath and Anastasya?"),
            ["dainslief", "oath", "anastasya"],
        )
        # Fallback: when everything is a stopword, retain len >= 2 tokens
        self.assertEqual(clean_query_tokens("what is between"), ["what", "is", "between"])
        # Pure punctuation returns empty
        self.assertEqual(clean_query_tokens("?! ..."), [])

    def test_damerau_levenshtein_transposition(self):
        self.assertEqual(damerau_levenshtein("dainslief", "dainsleif"), 1)
        self.assertEqual(damerau_levenshtein("ab", "ba"), 1)
        self.assertEqual(damerau_levenshtein("same", "same"), 0)
        self.assertEqual(damerau_levenshtein("kitten", "sitting"), 3)

    def test_oov_typo_recovery_with_and_without_term_vocab(self):
        with tempfile.TemporaryDirectory() as tmp:
            db_path = Path(tmp) / "vocab.db"
            conn = sqlite3.connect(db_path)
            conn.execute(
                "CREATE VIRTUAL TABLE chunks_fts USING fts5(chunk_id UNINDEXED, content, tokenize='porter unicode61')"
            )
            conn.executemany(
                "INSERT INTO chunks_fts (chunk_id, content) VALUES (?, ?)",
                [
                    ("c1", "Dainsleif watched over Khaenri'ah."),
                    ("c2", "Dainsleif spoke of the Abyss."),
                    ("c3", "Abcd is a short word."),
                ],
            )
            conn.commit()
            conn.close()

            # Read-only DB WITHOUT term_vocab degrades safely
            ro_no_vocab = sqlite3.connect(f"file:{db_path}?mode=ro", uri=True)
            try:
                toks, corrs = expand_oov_typos(["dainslief", "abce"], ro_no_vocab, fts_table="chunks_fts")
                self.assertEqual(toks, ["dainslief", "abce"])
                self.assertEqual(corrs, [])
            finally:
                ro_no_vocab.close()

            # Materialize term_vocab and test read-only recovery
            rw = sqlite3.connect(db_path)
            rw.execute("CREATE TABLE term_vocab (term TEXT PRIMARY KEY, doc_freq INTEGER NOT NULL)")
            rw.executemany(
                "INSERT INTO term_vocab (term, doc_freq) VALUES (?, ?)",
                [("dainsleif", 2), ("abcd", 1)],
            )
            rw.commit()
            rw.close()

            ro = sqlite3.connect(f"file:{db_path}?mode=ro", uri=True)
            try:
                # len < 5 ("abce") stays untouched; "dainslief" recovers to "dainsleif" (distance 1)
                toks, corrs = expand_oov_typos(["dainslief", "abce"], ro, fts_table="chunks_fts")
                self.assertIn("dainsleif", toks)
                self.assertEqual(len(corrs), 1)
                self.assertEqual(corrs[0].original, "dainslief")
                self.assertEqual(corrs[0].corrected, "dainsleif")
                self.assertEqual(corrs[0].distance, 1)
                self.assertEqual(corrs[0].doc_freq, 2)
            finally:
                ro.close()


class TestPlannerContextBuilder(unittest.TestCase):
    def test_query_centered_excerpt_retains_late_target_phrase(self):
        filler_head = " filler" * 195  # ~1365 chars? Let's construct exact 1371-char text
        target = "Mother of Khaenri'ah"
        prefix = ("x " * 615) + " "  # 1231 chars
        text = prefix[:1231] + target + (" y" * 60)
        text = text[:1371]
        self.assertEqual(len(text), 1371)
        self.assertEqual(text.find(target), 1231)

        # Ranks 1..6 get full text; rank 7 gets query-centered window
        chunks = [
            PlannerEvidenceChunk(
                chunk_id=f"c{i}",
                rank=i,
                score=10.0 - i,
                contextualized_text=(text if i == 7 else f"Short chunk {i}."),
                source_hop=1,
            )
            for i in range(1, 8)
        ]
        ctx = build_planner_context(
            "What links Dainsleif to Mother of Khaenri'ah?",
            chunks,
            full_text_top_n=6,
            max_items=12,
        )
        self.assertIn(target, ctx)
        self.assertIn("[c7 | hop=1 | rank=7]", ctx)


class _DeltaTrackingPlanner:
    def __init__(self, plans: Sequence[BridgePlan]) -> None:
        self.plans = list(plans)
        self.seen_contexts: List[Tuple[str, ...]] = []

    def plan_next_hop(
        self,
        query: str,
        evidence_chunks: Sequence[PlannerEvidenceChunk],
        previous_queries: Sequence[str],
    ) -> BridgePlan:
        self.seen_contexts.append(tuple(c.chunk_id for c in evidence_chunks))
        idx = len(self.seen_contexts) - 1
        return self.plans[idx] if idx < len(self.plans) else BridgePlan(sufficient=True)


class TestIterativeDeltaBridging(unittest.TestCase):
    def _fixture(self, tmp_dir: Path):
        docs = [
            Document(
                id="d1",
                title="Alpha",
                source_type="lore",
                sections=(Section(id="s1", title="Sec", order=0, blocks=(Block(id="b1", kind=BlockKind.PARAGRAPH, content="Alpha mentions bridgeword Beta."),)),),
            ),
            Document(
                id="d2",
                title="Beta",
                source_type="lore",
                sections=(Section(id="s1", title="Sec", order=0, blocks=(Block(id="b2", kind=BlockKind.PARAGRAPH, content="Beta reveals keystone Gamma."),)),),
            ),
            Document(
                id="d3",
                title="Gamma",
                source_type="lore",
                sections=(Section(id="s1", title="Sec", order=0, blocks=(Block(id="b3", kind=BlockKind.PARAGRAPH, content="Gamma holds the final answer."),)),),
            ),
        ]
        cdb = tmp_dir / "corpus.db"
        fdb = tmp_dir / "fts.db"
        build_independent_corpus(docs, cdb, fdb)
        return ReadOnlyCorpus(cdb), ContextualizedFTS5Index(fdb)

    def test_hop3_receives_only_delta_chunks_and_early_exits_on_duplicate(self):
        with tempfile.TemporaryDirectory() as tmp:
            corpus, fts = self._fixture(Path(tmp))
            planner = _DeltaTrackingPlanner([
                BridgePlan(sufficient=False, follow_up_queries=("Beta keystone",), reasoning="Chase Beta."),
                BridgePlan(sufficient=False, follow_up_queries=("Gamma final",), reasoning="Chase Gamma."),
            ])
            retriever = IterativeBridgeRetriever(
                fts, corpus, planner, top_k=3, hop1_protected_k=1, planner_context_k=3, max_bridge_hops=2
            )
            hop_events = []
            res = retriever.retrieve("Alpha", on_hop_complete=hop_events.append)
            self.assertEqual(len(hop_events), 2)
            hop2_ctx = set(planner.seen_contexts[0])
            hop3_ctx = set(planner.seen_contexts[1])
            # Hop-3 context must contain newly discovered Beta chunk, NOT Alpha (already seen in Hop-1)
            self.assertTrue(len(hop3_ctx) > 0)
            self.assertTrue(hop3_ctx.isdisjoint(hop2_ctx))
            self.assertEqual(res.total_hops, 3)

            # Duplicate query triggers immediate early exit
            dup_planner = _DeltaTrackingPlanner([
                BridgePlan(sufficient=False, follow_up_queries=("Alpha",), reasoning="Dup."),
            ])
            r2 = IterativeBridgeRetriever(fts, corpus, dup_planner, top_k=3, hop1_protected_k=1, max_bridge_hops=2)
            res_dup = r2.retrieve("Alpha")
            self.assertEqual(res_dup.stop_reason, "no_new_queries")
            self.assertEqual(len(res_dup.hop_traces), 1)


class TestMaxPooledWeightedRRF(unittest.TestCase):
    def test_identical_subqueries_get_single_hop_vote(self):
        # "dup" appears at rank 2 in 3 separate Hop-2 queries; "solo" appears at rank 1 in 1 Hop-2 query.
        # Under max-pooling (1 vote per hop), "solo" (rank 1) MUST outrank "dup" (best rank 2).
        fused = max_pooled_weighted_rrf(
            {
                2: [
                    ["solo", "dup"],
                    ["other1", "dup"],
                    ["other2", "dup"],
                ]
            },
            rrf_k=60,
            anchor_top_n=0,
        )
        by_id = {c.chunk_id: c for c in fused}
        self.assertEqual(len(by_id), len(fused))
        # "dup" got best rank 2 across 3 queries -> MUST score strictly 0.95/62, NOT 3 * 0.95/62
        self.assertAlmostEqual(by_id["solo"].rrf_score, 0.95 / 61.0, places=9)
        self.assertAlmostEqual(by_id["dup"].rrf_score, 0.95 / 62.0, places=9)
        self.assertGreater(by_id["solo"].rrf_score, by_id["dup"].rrf_score)

    def test_corroborated_multihop_outranks_single_hop_and_anchors_hold(self):
        # Build 10 Hop-1 chunks + Hop-2/Hop-3 chunks that push down Hop-1 #1/#2 if not anchored
        h1 = [f"h1_{i}" for i in range(1, 11)]
        # Make h1_5 corroborated across Hop-1, Hop-2, Hop-3 -> should jump above single-hop chunks
        hop2 = [["h1_5", "b1", "b2", "b3", "b4", "b5", "b6", "b7"]]
        hop3 = [["h1_5", "b1", "b2", "b3", "b4", "b5", "b6", "b7"]]
        fused = max_pooled_weighted_rrf(
            {1: [h1], 2: hop2, 3: hop3},
            rrf_k=60,
            anchor_top_n=2,
            anchor_window=8,
            top_k=8,
        )
        ids = [c.chunk_id for c in fused]
        self.assertEqual(len(ids), len(set(ids)))
        self.assertEqual(len(ids), 8)
        # h1_5 corroborated across all 3 hops ranks #1
        self.assertEqual(ids[0], "h1_5")
        self.assertEqual(fused[0].matched_hops, (1, 2, 3))
        # Anchor seatbelt keeps Hop-1 #1 ("h1_1") and #2 ("h1_2") inside Top-8
        self.assertIn("h1_1", ids)
        self.assertIn("h1_2", ids)

    def test_parse_bridge_plan_json_preserves_discovered_facts(self):
        plan = _parse_bridge_plan_json(
            '{"sufficient": false, "discovered_facts": ["Fact A"], "bridge_entities": ["E1"], "follow_up_queries": ["q1"], "reasoning": "ok"}'
        )
        self.assertEqual(plan.discovered_facts, ("Fact A",))


if __name__ == "__main__":
    unittest.main()
