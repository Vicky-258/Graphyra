"""Unit and invariant tests for IterativeBridgeRetriever (no network calls)."""

import tempfile
import unittest
from pathlib import Path
from typing import Sequence

from graphyra_core.corpus import ReadOnlyCorpus
from graphyra_core.corpus_builder import build_independent_corpus
from graphyra_core.document import Block, BlockKind, Document, Section
from graphyra_core.iterative_retriever import (
    BridgePlan,
    IterativeBridgeRetriever,
    PlannerEvidenceChunk,
    _parse_bridge_plan_json,
)
from graphyra_core.lexical_index import ContextualizedFTS5Index


def _build_multihop_fixture(tmp_dir: Path):
    docs = [
        Document(
            id="doc_surtalogi",
            title="Surtalogi",
            source_type="wiki",
            sections=(
                Section(
                    id="sec_1",
                    title="Lore",
                    order=0,
                    blocks=(
                        Block(
                            id="b_s1",
                            kind=BlockKind.PARAGRAPH,
                            content="Surtalogi is a mysterious warrior from Khaenri'ah who trained Skirk in the Abyss.",
                        ),
                    ),
                ),
            ),
        ),
        Document(
            id="doc_skirk",
            title="Skirk",
            source_type="wiki",
            sections=(
                Section(
                    id="sec_1",
                    title="Biography",
                    order=0,
                    blocks=(
                        Block(
                            id="b_sk1",
                            kind=BlockKind.PARAGRAPH,
                            content="Skirk took Tartaglia as her apprentice when he fell into the Abyss.",
                        ),
                    ),
                ),
            ),
        ),
        Document(
            id="doc_tartaglia",
            title="Tartaglia",
            source_type="wiki",
            sections=(
                Section(
                    id="sec_1",
                    title="Affiliation",
                    order=0,
                    blocks=(
                        Block(
                            id="b_t1",
                            kind=BlockKind.PARAGRAPH,
                            content="Childe holds the eleventh seat among the Eleven Fatui Harbingers.",
                        ),
                    ),
                ),
            ),
        ),
        # Extra filler docs to test top_k / protected_k / overflow
        Document(
            id="doc_filler_1",
            title="Abyss Herald",
            source_type="wiki",
            sections=(
                Section(
                    id="sec_1",
                    title="Intro",
                    order=0,
                    blocks=(Block(id="b_f1", kind=BlockKind.PARAGRAPH, content="Abyss Heralds serve the Abyss Order."),),
                ),
            ),
        ),
        Document(
            id="doc_filler_2",
            title="Abyss Lector",
            source_type="wiki",
            sections=(
                Section(
                    id="sec_1",
                    title="Intro",
                    order=0,
                    blocks=(Block(id="b_f2", kind=BlockKind.PARAGRAPH, content="Abyss Lectors wield elemental powers of the Abyss."),),
                ),
            ),
        ),
    ]
    cdb = tmp_dir / "corpus.db"
    fdb = tmp_dir / "fts.db"
    build_independent_corpus(docs, cdb, fdb)
    return ReadOnlyCorpus(cdb), ContextualizedFTS5Index(fdb)


class _EarlyStopPlanner:
    def __init__(self) -> None:
        self.calls = 0

    def plan_next_hop(
        self,
        query: str,
        evidence_chunks: Sequence[PlannerEvidenceChunk],
        previous_queries: Sequence[str],
    ) -> BridgePlan:
        self.calls += 1
        return BridgePlan(sufficient=True, reasoning="Hop-1 already suffices.")


class _ThreeHopChainPlanner:
    def __init__(self) -> None:
        self.calls = 0

    def plan_next_hop(
        self,
        query: str,
        evidence_chunks: Sequence[PlannerEvidenceChunk],
        previous_queries: Sequence[str],
    ) -> BridgePlan:
        self.calls += 1
        joined = "\n".join(c.contextualized_text for c in evidence_chunks)
        if self.calls == 1:
            # Discovered Skirk from Surtalogi chunk, asks for Skirk apprentice
            return BridgePlan(
                sufficient=False,
                bridge_entities=("Skirk",),
                follow_up_queries=("Skirk apprentice Abyss",),
                reasoning="Need Skirk's apprentice.",
            )
        if self.calls == 2 and "Tartaglia" in joined:
            # Discovered Tartaglia, asks for Harbinger affiliation
            return BridgePlan(
                sufficient=False,
                bridge_entities=("Tartaglia",),
                follow_up_queries=("Childe Eleven Fatui Harbingers",),
                reasoning="Need Tartaglia's Harbinger seat.",
            )
        return BridgePlan(sufficient=True, reasoning="Chain complete.")


class _FailingPlanner:
    def plan_next_hop(
        self,
        query: str,
        evidence_chunks: Sequence[PlannerEvidenceChunk],
        previous_queries: Sequence[str],
    ) -> BridgePlan:
        raise RuntimeError("Simulated timeout or malformed JSON")


class TestIterativeBridgeRetriever(unittest.TestCase):
    def test_early_stop_matches_hop1_exactly(self):
        with tempfile.TemporaryDirectory() as tmp:
            corpus, fts = _build_multihop_fixture(Path(tmp))
            planner = _EarlyStopPlanner()
            retriever = IterativeBridgeRetriever(
                fts, corpus, planner, top_k=4, hop1_protected_k=2, max_bridge_hops=2
            )
            b1a_hits, _ = fts.search_with_aliases("Abyss Surtalogi", top_k=4)
            res = retriever.retrieve("Abyss Surtalogi")

            self.assertEqual(planner.calls, 1)
            self.assertEqual(res.stop_reason, "sufficient")
            self.assertEqual(len(res.hop_traces), 1)
            self.assertEqual(res.hop_traces[0].issued_queries, ())
            self.assertEqual([h.chunk_id for h in res.results], [h.chunk_id for h in b1a_hits])

    def test_three_hop_recovery_protected_slots_and_dedup(self):
        with tempfile.TemporaryDirectory() as tmp:
            corpus, fts = _build_multihop_fixture(Path(tmp))
            planner = _ThreeHopChainPlanner()
            # Query only mentions Surtalogi + Abyss; Tartaglia/Harbingers chunk is NOT in Hop-1 top 2
            query = "Which warrior was trained in the Abyss by Surtalogi?"
            b1a_hits, _ = fts.search_with_aliases(query, top_k=5)

            retriever = IterativeBridgeRetriever(
                fts,
                corpus,
                planner,
                top_k=6,
                hop1_protected_k=2,
                planner_context_k=3,
                max_bridge_hops=2,
                per_query_k=3,
            )
            res = retriever.retrieve(query)

            # Invariant 1: Top-2 Hop-1 anchor seatbelt keeps Hop-1 #1/#2 inside Top-8
            top_ids = [h.chunk_id for h in res.results]
            for anchor in b1a_hits[:2]:
                self.assertIn(anchor.chunk_id, top_ids)
            # Invariant 2: Strict chunk_id deduplication and top_k respected
            self.assertEqual(len(top_ids), len(set(top_ids)))
            self.assertLessEqual(len(top_ids), 6)

            # Invariant 3: 3-hop chain executed Hop-2 -> Hop-3 and discovered Tartaglia / Eleven Fatui Harbingers
            self.assertEqual(len(res.hop_traces), 2)
            hop3_new = set(res.hop_traces[1].new_chunk_ids)
            all_seen = {h.chunk_id for h in res.results} | hop3_new
            contents = [corpus.get_chunk(cid).content for cid in all_seen]
            self.assertTrue(any("Eleven Fatui Harbingers" in c for c in contents))
            self.assertEqual(res.hop_traces[1].hop, 3)

    def test_graceful_fallback_on_planner_error(self):
        with tempfile.TemporaryDirectory() as tmp:
            corpus, fts = _build_multihop_fixture(Path(tmp))
            retriever = IterativeBridgeRetriever(
                fts, corpus, _FailingPlanner(), top_k=4, hop1_protected_k=2, max_bridge_hops=2
            )
            b1a_hits, _ = fts.search_with_aliases("Abyss Surtalogi", top_k=4)
            res = retriever.retrieve("Abyss Surtalogi")

            self.assertEqual(res.stop_reason, "planner_error")
            self.assertEqual(len(res.hop_traces), 1)
            self.assertIsNotNone(res.hop_traces[0].error)
            self.assertEqual([h.chunk_id for h in res.results], [h.chunk_id for h in b1a_hits])

    def test_parse_bridge_plan_json_strips_fences_and_validates(self):
        plan = _parse_bridge_plan_json(
            '```json\n{"sufficient": false, "bridge_entities": ["Skirk"], "follow_up_queries": ["Skirk Tartaglia", "q2", "q3"], "reasoning": "ok"}\n```'
        )
        self.assertFalse(plan.sufficient)
        self.assertEqual(plan.bridge_entities, ("Skirk",))
        self.assertEqual(plan.follow_up_queries, ("Skirk Tartaglia", "q2"))

        with self.assertRaises(Exception):
            _parse_bridge_plan_json("not valid json")


if __name__ == "__main__":
    unittest.main()
