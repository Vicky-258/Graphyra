"""Comprehensive Phase 4A tests for SQLiteKnowledgeStore persistence and integrity."""

import sqlite3
import tempfile
import unittest
from pathlib import Path

from graphyra_core.document import Block, BlockKind, Document, Section
from graphyra_core.extraction import DeterministicExtractionProvider, ExtractionRequest
from graphyra_core.knowledge import (
    KNOWLEDGE_SCHEMA_VERSION,
    Assertion,
    AssertionOrigin,
    AssertionPolarity,
    AssertionStatus,
    Directionality,
    DuplicateRecordError,
    Entity,
    EntityMention,
    EntityType,
    EvidenceSpan,
    InMemoryKnowledgeStore,
    KnowledgeValidationError,
    Relationship,
    SQLiteKnowledgeStore,
    UnsupportedKnowledgeSchemaError,
)


class TestSQLiteKnowledgeStore(unittest.TestCase):
    def test_init_reopen_entity_alias_mention_and_queries(self):
        with tempfile.TemporaryDirectory() as tmp:
            db_path = Path(tmp) / "kg.db"
            e1 = Entity(id="ent_1", canonical_name="Durin", entity_type=EntityType.CREATURE, aliases=("Mini Durin",), metadata={"world": "Simulanka"})
            e2 = Entity(id="ent_2", canonical_name="Durin", entity_type=EntityType.CREATURE, aliases=("Abyssal Durin",), metadata={"world": "Teyvat"})
            span = EvidenceSpan(document_id="d1", section_id="s1", block_id="b1", chunk_id="chk_1", start_offset=0, end_offset=5, quoted_text="Durin")
            mnt = EntityMention(id="mnt_1", surface_text="Durin", evidence=span, entity_type_hint=EntityType.CREATURE, metadata={"score": 1})

            with SQLiteKnowledgeStore(db_path) as store:
                self.assertEqual(store.get_schema_version(), KNOWLEDGE_SCHEMA_VERSION)
                store.put_entity(e1)
                store.put_entity(e2)
                store.put_mention(mnt)

            # Reopen across store instances
            with SQLiteKnowledgeStore(db_path) as store2:
                self.assertEqual(store2.get_entity("ent_1"), e1)
                self.assertEqual(store2.get_entity("ent_2"), e2)
                self.assertEqual(len(store2.find_entities_by_name("Durin")), 2)
                self.assertEqual(store2.find_entities_by_alias("Mini Durin"), (e1,))
                self.assertEqual(store2.get_mention("mnt_1"), mnt)
                self.assertEqual(store2.list_mentions(), (mnt,))
                integrity, fks = store2.check_integrity()
                self.assertEqual(integrity, "ok")
                self.assertEqual(fks, [])

    def test_assertion_all_statuses_multi_span_and_promotion_lifecycle(self):
        with tempfile.TemporaryDirectory() as tmp:
            db_path = Path(tmp) / "kg.db"
            e1 = Entity(id="e_s", canonical_name="Skirk", entity_type=EntityType.PERSON)
            e2 = Entity(id="e_t", canonical_name="Tartaglia", entity_type=EntityType.PERSON)
            s1 = EvidenceSpan(document_id="d1", section_id="s1", block_id="b1", start_offset=0, end_offset=10, quoted_text="0123456789")
            s2 = EvidenceSpan(document_id="d1", section_id="s2", block_id="b2", chunk_id="chk_2", start_offset=2, end_offset=6, quoted_text="2345")

            statuses = [
                AssertionStatus.PROPOSED,
                AssertionStatus.SUPPORTED,
                AssertionStatus.AMBIGUOUS,
                AssertionStatus.REJECTED,
                AssertionStatus.UNRESOLVED,
            ]
            with SQLiteKnowledgeStore(db_path) as store:
                store.put_entity(e1)
                store.put_entity(e2)
                for idx, st in enumerate(statuses):
                    asr = Assertion(
                        id=f"asr_{st}",
                        subject_id="e_s",
                        predicate="master_of",
                        object_id="e_t",
                        polarity=AssertionPolarity.POSITIVE,
                        origin=AssertionOrigin.DIRECT,
                        qualifiers={"nested": {"idx": idx}},
                        confidence=0.9,
                        evidence=(s1, s2),
                        status=st,
                        metadata={"src": "unit"},
                    )
                    store.put_assertion(asr)

                neg_asr = Assertion(
                    id="asr_neg",
                    subject_id="e_s",
                    predicate="joined",
                    object_id="e_t",
                    polarity=AssertionPolarity.NEGATIVE,
                    evidence=(s1,),
                    status=AssertionStatus.SUPPORTED,
                )
                store.put_assertion(neg_asr)

                # Proposed/ambiguous/rejected/unresolved/negative promotions must fail cleanly
                for bad_id in ("asr_proposed", "asr_ambiguous", "asr_rejected", "asr_unresolved", "asr_neg"):
                    with self.assertRaises(KnowledgeValidationError):
                        store.promote_assertion(bad_id, f"rel_{bad_id}")
                self.assertEqual(len(store.list_relationships()), 0)

                # Supported positive promotes atomically & preserves provenance
                rel = store.promote_assertion("asr_supported", "rel_1", directionality=Directionality.SYMMETRIC)
                self.assertEqual(rel.directionality, Directionality.SYMMETRIC)
                self.assertEqual(store.get_evidence_for_relationship("rel_1"), (s1, s2))
                self.assertEqual(store.list_relationships_by_subject("e_s"), (rel,))
                self.assertEqual(store.list_relationships_by_object("e_t"), (rel,))
                self.assertEqual(store.list_relationships_by_predicate("master_of"), (rel,))
                self.assertEqual(len(store.list_assertions_for_entity("e_s")), 6)
                self.assertEqual(len(store.list_assertions(status=AssertionStatus.PROPOSED)), 1)

    def test_duplicate_rejection_fk_enforcement_and_rollback(self):
        with tempfile.TemporaryDirectory() as tmp:
            db_path = Path(tmp) / "kg.db"
            e1 = Entity(id="e1", canonical_name="A", entity_type=EntityType.PERSON)
            s1 = EvidenceSpan(document_id="d1", section_id="s1", block_id="b1", start_offset=0, end_offset=3, quoted_text="abc")
            with SQLiteKnowledgeStore(db_path) as store:
                store.put_entity(e1)
                with self.assertRaises(DuplicateRecordError):
                    store.put_entity(e1)

                # Unknown entity FK rejected
                bad_asr = Assertion(id="a_bad_fk", subject_id="e1", predicate="created", object_id="missing_ent", evidence=(s1,))
                with self.assertRaises(KnowledgeValidationError):
                    store.put_assertion(bad_asr)
                self.assertIsNone(store.get_assertion("a_bad_fk"))

                # Invalid offsets rejected
                bad_span = EvidenceSpan(document_id="d1", section_id="s1", block_id="b1", start_offset=5, end_offset=2, quoted_text="abc")
                with self.assertRaises(KnowledgeValidationError):
                    store.put_assertion(Assertion(id="a_bad_off", subject_id="e1", predicate="created", object_id="e1", evidence=(bad_span,)))

                # Duplicate relationship ID rollback on failed promote
                asr_ok = Assertion(id="a_ok", subject_id="e1", predicate="created", object_id="e1", evidence=(s1,), status=AssertionStatus.SUPPORTED)
                store.put_assertion(asr_ok)
                store.promote_assertion("a_ok", "rel_dup")
                with self.assertRaises(DuplicateRecordError):
                    store.promote_assertion("a_ok", "rel_dup")
                self.assertEqual(len(store.list_relationships()), 1)

    def test_unsupported_schema_version_rejected(self):
        with tempfile.TemporaryDirectory() as tmp:
            db_path = Path(tmp) / "future.db"
            with SQLiteKnowledgeStore(db_path):
                pass
            with sqlite3.connect(db_path) as conn:
                conn.execute("UPDATE schema_metadata SET value = '99.0' WHERE key = 'schema_version'")
                conn.commit()
            with self.assertRaises(UnsupportedKnowledgeSchemaError):
                SQLiteKnowledgeStore(db_path)

    def test_phase3b_extraction_round_trip_and_explicit_promotion(self):
        doc = Document(
            id="doc_p4a",
            title="Orion",
            source_type="synthetic",
            sections=(
                Section(
                    id="sec_1",
                    title="Intro",
                    order=0,
                    blocks=(Block(id="blk_1", kind=BlockKind.PARAGRAPH, content="Orion Lab was founded by Mara Lin. Mara Lin created Nova."),),
                ),
            ),
        )
        provider = DeterministicExtractionProvider()
        res = provider.extract(ExtractionRequest(document=doc))

        with tempfile.TemporaryDirectory() as tmp:
            db_path = Path(tmp) / "kg.db"
            with SQLiteKnowledgeStore(db_path) as store:
                store.persist_extraction_result(res)
                # All extracted assertions remain proposed
                self.assertEqual(len(store.list_assertions(status=AssertionStatus.PROPOSED)), 2)
                self.assertEqual(len(store.list_relationships()), 0)

                # Duplicate atomic persist rolls back completely
                with self.assertRaises(DuplicateRecordError):
                    store.persist_extraction_result(res)
                self.assertEqual(len(store.list_entities()), 3)

            # Reopen and verify exact round-trip, then explicitly promote one audited assertion
            with SQLiteKnowledgeStore(db_path) as store2:
                self.assertEqual(len(store2.list_entities()), 3)
                self.assertEqual(len(store2.list_mentions()), 4)
                assertions = store2.list_assertions()
                self.assertEqual(len(assertions), 2)
                target_id = assertions[0].id
                store2.update_assertion_status(target_id, AssertionStatus.SUPPORTED)
                rel = store2.promote_assertion(target_id, "rel_promoted_1")
                self.assertEqual(rel.metadata["promoted_from_assertion"], target_id)
                self.assertEqual(store2.get_evidence_for_relationship("rel_promoted_1"), assertions[0].evidence)

    def test_in_memory_store_behavior_intact(self):
        mem = InMemoryKnowledgeStore()
        e1 = Entity(id="e1", canonical_name="X", entity_type=EntityType.PERSON)
        e2 = Entity(id="e2", canonical_name="Y", entity_type=EntityType.CONCEPT)
        mem.put_entity(e1)
        mem.put_entity(e2)
        s1 = EvidenceSpan(document_id="d1", section_id="s1", block_id="b1", start_offset=0, end_offset=3, quoted_text="X Y")
        mem.put_assertion(Assertion(id="a1", subject_id="e1", predicate="created", object_id="e2", evidence=(s1,), status=AssertionStatus.SUPPORTED))
        rel = mem.promote_assertion("a1", "r1")
        self.assertEqual(rel.subject_id, "e1")


if __name__ == "__main__":
    unittest.main()
