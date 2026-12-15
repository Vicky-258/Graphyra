"""Tests for Phase 4B.1R retrieval prerequisites and evidence mapping."""

import json
import sqlite3
import tempfile
import unittest
from pathlib import Path

from graphyra_core.chunking import ChunkPolicy, StructuralChunker
from graphyra_core.corpus import ReadOnlyCorpus
from graphyra_core.corpus_builder import CorpusStore, build_independent_corpus
from graphyra_core.document import Block, BlockKind, Document, Section
from graphyra_core.extraction.base import ExtractionRequest
from graphyra_core.extraction.deterministic import DeterministicExtractionProvider
from graphyra_core.knowledge.assertions import (
    Assertion,
    AssertionOrigin,
    AssertionPolarity,
    AssertionStatus,
    EvidenceSpan,
)
from graphyra_core.knowledge.entities import Entity, EntityType
from graphyra_core.knowledge.relationships import Directionality, Relationship
from graphyra_core.knowledge.resolution import (
    EntityMention,
    MentionEntityLink,
    MentionLinkKind,
)
from graphyra_core.knowledge.sqlite_store import (
    KNOWLEDGE_SCHEMA_VERSION,
    DuplicateRecordError,
    SQLiteKnowledgeStore,
    UnsupportedKnowledgeSchemaError,
)
from graphyra_core.knowledge.validation import KnowledgeValidationError
from graphyra_core.lexical_index import AliasEntry, ContextualizedFTS5Index


class TestMentionEntityLinkageAndMigration(unittest.TestCase):
    def test_mention_links_queries_coexistence_and_errors(self):
        with tempfile.TemporaryDirectory() as tmp:
            db_path = Path(tmp) / "knowledge.db"
            with SQLiteKnowledgeStore(db_path) as ks:
                e1 = Entity(id="ent_doc1_ei", canonical_name="Ei", entity_type=EntityType.PERSON)
                e2 = Entity(id="ent_doc2_ei", canonical_name="Ei", entity_type=EntityType.PERSON)
                e_canon = Entity(id="ent_canon_ei", canonical_name="Ei", entity_type=EntityType.PERSON)
                for e in (e1, e2, e_canon):
                    ks.put_entity(e)

                m1 = EntityMention(
                    id="mnt_1",
                    surface_text="Ei",
                    evidence=EvidenceSpan("doc_1", "sec_1", "blk_1", 0, 2, "Ei"),
                )
                m2 = EntityMention(
                    id="mnt_2",
                    surface_text="Ei",
                    evidence=EvidenceSpan("doc_1", "sec_1", "blk_1", 10, 12, "Ei"),
                )
                m3 = EntityMention(
                    id="mnt_3",
                    surface_text="Ei",
                    evidence=EvidenceSpan("doc_2", "sec_1", "blk_1", 0, 2, "Ei"),
                )
                for m in (m1, m2, m3):
                    ks.put_mention(m)

                ks.link_mention_to_entity(MentionEntityLink("mnt_1", "ent_doc1_ei", MentionLinkKind.PROVISIONAL, provenance="ext_v1"))
                ks.link_mention_to_entity(MentionEntityLink("mnt_2", "ent_doc1_ei", MentionLinkKind.PROVISIONAL, provenance="ext_v1"))
                ks.link_mention_to_entity(MentionEntityLink("mnt_3", "ent_doc2_ei", MentionLinkKind.PROVISIONAL, provenance="ext_v1"))
                # Coexistence of provisional and resolved link for the same mention
                ks.link_mention_to_entity(MentionEntityLink("mnt_1", "ent_canon_ei", MentionLinkKind.RESOLVED, provenance="resolver_v1"))

                # Duplicate link rejected
                with self.assertRaises(DuplicateRecordError):
                    ks.link_mention_to_entity(MentionEntityLink("mnt_1", "ent_doc1_ei", MentionLinkKind.PROVISIONAL))

                # Missing mention / entity rejected
                with self.assertRaises(KnowledgeValidationError):
                    ks.link_mention_to_entity(MentionEntityLink("mnt_missing", "ent_doc1_ei", MentionLinkKind.PROVISIONAL))
                with self.assertRaises(KnowledgeValidationError):
                    ks.link_mention_to_entity(MentionEntityLink("mnt_1", "ent_missing", MentionLinkKind.PROVISIONAL))

                # Deterministic block mention lookup
                blk_mentions = ks.list_mentions_by_block("doc_1", "blk_1")
                self.assertEqual([m.id for m in blk_mentions], ["mnt_1", "mnt_2"])

                # Different document-local entities with identical names stay distinct
                self.assertEqual([m.id for m in ks.list_mentions_for_entity("ent_doc1_ei")], ["mnt_1", "mnt_2"])
                self.assertEqual([m.id for m in ks.list_mentions_for_entity("ent_doc2_ei")], ["mnt_3"])
                self.assertEqual(
                    [m.id for m in ks.list_mentions_for_entity("ent_canon_ei", link_kind=MentionLinkKind.RESOLVED)],
                    ["mnt_1"],
                )
                self.assertEqual(
                    [(l.link_kind, l.entity_id) for l in ks.get_entity_links_for_mention("mnt_1")],
                    [("provisional", "ent_doc1_ei"), ("resolved", "ent_canon_ei")],
                )
                self.assertEqual(ks.check_integrity(), ("ok", []))

    def test_v1_to_v2_migration_preserves_records_and_rejects_future_version(self):
        with tempfile.TemporaryDirectory() as tmp:
            db_path = Path(tmp) / "v1_knowledge.db"
            # Build a genuine v1.0 database fixture
            with sqlite3.connect(db_path) as conn:
                conn.executescript(
                    """
                    PRAGMA foreign_keys = ON;
                    CREATE TABLE schema_metadata (key TEXT PRIMARY KEY, value TEXT NOT NULL);
                    CREATE TABLE entities (id TEXT PRIMARY KEY, canonical_name TEXT NOT NULL, entity_type TEXT NOT NULL, metadata_json TEXT NOT NULL);
                    CREATE TABLE entity_aliases (entity_id TEXT NOT NULL REFERENCES entities(id) ON DELETE CASCADE, alias TEXT NOT NULL, PRIMARY KEY (entity_id, alias));
                    CREATE TABLE mentions (
                        id TEXT PRIMARY KEY, surface_text TEXT NOT NULL, entity_type_hint TEXT,
                        document_id TEXT NOT NULL, section_id TEXT NOT NULL, block_id TEXT NOT NULL, chunk_id TEXT,
                        start_offset INTEGER NOT NULL, end_offset INTEGER NOT NULL, quoted_text TEXT NOT NULL,
                        offset_unit TEXT NOT NULL, metadata_json TEXT NOT NULL
                    );
                    CREATE TABLE assertions (
                        id TEXT PRIMARY KEY, subject_id TEXT NOT NULL REFERENCES entities(id), predicate TEXT NOT NULL,
                        object_id TEXT NOT NULL REFERENCES entities(id), polarity TEXT NOT NULL, origin TEXT NOT NULL,
                        qualifiers_json TEXT NOT NULL, confidence REAL, status TEXT NOT NULL, metadata_json TEXT NOT NULL
                    );
                    CREATE TABLE assertion_evidence (
                        assertion_id TEXT NOT NULL REFERENCES assertions(id) ON DELETE CASCADE, span_order INTEGER NOT NULL,
                        document_id TEXT NOT NULL, section_id TEXT NOT NULL, block_id TEXT NOT NULL, chunk_id TEXT,
                        start_offset INTEGER NOT NULL, end_offset INTEGER NOT NULL, quoted_text TEXT NOT NULL, offset_unit TEXT NOT NULL,
                        PRIMARY KEY (assertion_id, span_order)
                    );
                    CREATE TABLE relationships (
                        id TEXT PRIMARY KEY, subject_id TEXT NOT NULL REFERENCES entities(id), predicate TEXT NOT NULL,
                        object_id TEXT NOT NULL REFERENCES entities(id), directionality TEXT NOT NULL,
                        originating_assertion_id TEXT REFERENCES assertions(id), qualifiers_json TEXT NOT NULL, metadata_json TEXT NOT NULL
                    );
                    INSERT INTO schema_metadata VALUES ('schema_version', '1.0');
                    INSERT INTO entities VALUES ('ent_1', 'Skirk', 'person', '{}');
                    INSERT INTO entities VALUES ('ent_2', 'Surtalogi', 'person', '{}');
                    INSERT INTO mentions VALUES (
                        'mnt_1', 'Skirk', 'person', 'doc_1', 'sec_1', 'blk_1', NULL,
                        0, 5, 'Skirk', 'char_codepoint', '{"provisional_entity_id":"ent_1"}'
                    );
                    INSERT INTO assertions VALUES (
                        'asr_1', 'ent_1', 'trained_by', 'ent_2', 'positive', 'direct', '{}', 1.0, 'supported', '{}'
                    );
                    INSERT INTO assertion_evidence VALUES (
                        'asr_1', 0, 'doc_1', 'sec_1', 'blk_1', NULL, 0, 30, 'Skirk was trained by Surtalogi.', 'char_codepoint'
                    );
                    INSERT INTO relationships VALUES (
                        'rel_1', 'ent_1', 'trained_by', 'ent_2', 'directed', 'asr_1', '{}', '{}'
                    );
                    """
                )

            with SQLiteKnowledgeStore(db_path) as ks:
                self.assertEqual(ks.get_schema_version(), KNOWLEDGE_SCHEMA_VERSION)
                self.assertEqual(ks.check_integrity(), ("ok", []))
                self.assertEqual(len(ks.list_entities()), 2)
                self.assertEqual(len(ks.list_assertions()), 1)
                self.assertEqual(len(ks.list_relationships()), 1)
                links = ks.get_entity_links_for_mention("mnt_1")
                self.assertEqual(len(links), 1)
                self.assertEqual(links[0].entity_id, "ent_1")
                self.assertEqual(links[0].link_kind, MentionLinkKind.PROVISIONAL)
                with self.assertRaises(DuplicateRecordError):
                    ks.link_mention_to_entity(MentionEntityLink("mnt_1", "ent_1", MentionLinkKind.PROVISIONAL))

            # Unsupported future schema version rejected
            future_db = Path(tmp) / "v3_knowledge.db"
            with sqlite3.connect(future_db) as conn:
                conn.execute("CREATE TABLE schema_metadata (key TEXT PRIMARY KEY, value TEXT NOT NULL)")
                conn.execute("INSERT INTO schema_metadata VALUES ('schema_version', '99.0')")
            with self.assertRaises(UnsupportedKnowledgeSchemaError):
                SQLiteKnowledgeStore(future_db)


class TestRelationshipEligibility(unittest.TestCase):
    def test_eligibility_filters_ungrounded_negative_and_non_supported(self):
        with tempfile.TemporaryDirectory() as tmp:
            db_path = Path(tmp) / "rel.db"
            with SQLiteKnowledgeStore(db_path) as ks:
                e1 = Entity("e1", "Nabu Malikata", EntityType.PERSON)
                e2 = Entity("e2", "Khvarena", EntityType.CONCEPT)
                e3 = Entity("e3", "Simurgh", EntityType.CREATURE)
                for e in (e1, e2, e3):
                    ks.put_entity(e)

                ev = EvidenceSpan("doc_1", "sec_1", "blk_1", 0, 20, "Nabu Malikata created")

                # Supported positive with evidence -> eligible
                ks.put_assertion(Assertion("a_sup", "e1", "created", "e2", AssertionPolarity.POSITIVE, AssertionOrigin.DIRECT, evidence=(ev,), status=AssertionStatus.SUPPORTED))
                ks.promote_assertion("a_sup", "rel_ok")

                # Proposed -> not eligible even if directly inserted as relationship
                ks.put_assertion(Assertion("a_prop", "e2", "part_of", "e3", AssertionPolarity.POSITIVE, AssertionOrigin.DIRECT, evidence=(ev,), status=AssertionStatus.PROPOSED))
                ks.put_relationship(Relationship("rel_ungrounded", "e2", "part_of", "e3"))

                # Manually insert relationships pointing to proposed / negative / missing-evidence assertions
                ks._conn.execute("INSERT INTO assertions VALUES ('a_neg', 'e1', 'created', 'e3', 'negative', 'direct', '{}', NULL, 'supported', '{}')")
                ks._conn.execute("INSERT INTO assertion_evidence VALUES ('a_neg', 0, 'doc_1', 'sec_1', 'blk_1', NULL, 0, 5, 'quote', 'char_codepoint')")
                ks._conn.execute("INSERT INTO assertions VALUES ('a_noev', 'e1', 'created', 'e3', 'positive', 'direct', '{}', NULL, 'supported', '{}')")
                ks._conn.execute("INSERT INTO relationships VALUES ('rel_prop', 'e2', 'part_of', 'e3', 'directed', 'a_prop', '{}', '{}')")
                ks._conn.execute("INSERT INTO relationships VALUES ('rel_neg', 'e1', 'created', 'e3', 'directed', 'a_neg', '{}', '{}')")
                ks._conn.execute("INSERT INTO relationships VALUES ('rel_noev', 'e1', 'created', 'e3', 'directed', 'a_noev', '{}', '{}')")
                ks._conn.commit()

                self.assertTrue(ks.is_relationship_retrieval_eligible("rel_ok"))
                self.assertFalse(ks.is_relationship_retrieval_eligible("rel_ungrounded"))
                self.assertFalse(ks.is_relationship_retrieval_eligible("rel_prop"))
                self.assertFalse(ks.is_relationship_retrieval_eligible("rel_neg"))
                self.assertFalse(ks.is_relationship_retrieval_eligible("rel_noev"))
                self.assertFalse(ks.is_relationship_retrieval_eligible("rel_missing"))

                self.assertEqual([r.id for r in ks.list_retrieval_eligible_relationships()], ["rel_ok"])
                self.assertEqual([r.id for r in ks.list_retrieval_eligible_relationships("e1", direction="outgoing")], ["rel_ok"])
                self.assertEqual([r.id for r in ks.list_retrieval_eligible_relationships("e1", direction="incoming")], [])
                self.assertEqual([r.id for r in ks.list_retrieval_eligible_relationships("e2", direction="incoming")], ["rel_ok"])
                # Stored subject/predicate/object remain intact
                rel = ks.list_retrieval_eligible_relationships("e2", direction="incoming")[0]
                self.assertEqual((rel.subject_id, rel.predicate, rel.object_id), ("e1", "created", "e2"))


class TestBlockToChunkMapping(unittest.TestCase):
    def test_split_block_unicode_multi_block_and_legacy_fallback(self):
        # Unicode block exceeding max_chars=45 so it splits into 2 chunks
        text = "  Alpha — created Beta. Gamma was founded by Delta."
        doc = Document(
            id="doc_u",
            title="UnicodeDoc",
            source_type="wiki",
            sections=(
                Section(
                    id="sec_1",
                    title="Lore",
                    order=0,
                    blocks=(
                        Block(id="blk_split", kind=BlockKind.PARAGRAPH, content=text),
                        Block(id="blk_m1", kind=BlockKind.PARAGRAPH, content="Short A."),
                        Block(id="blk_m2", kind=BlockKind.PARAGRAPH, content="Short B."),
                    ),
                ),
            ),
        )
        with tempfile.TemporaryDirectory() as tmp:
            cdb = Path(tmp) / "corpus.db"
            fdb = Path(tmp) / "fts.db"
            build_independent_corpus([doc], cdb, fdb, chunker=StructuralChunker(ChunkPolicy(max_chars=30)))
            corpus = ReadOnlyCorpus(cdb)

            # Mention entirely in first split part ("Alpha")
            alpha_s = text.index("Alpha")
            alpha_res = corpus.find_chunks_for_block_span("doc_u", "blk_split", alpha_s, alpha_s + 5)
            self.assertEqual(alpha_res.mapping_status, "exact_span")
            self.assertEqual(len(alpha_res.matches), 1)
            c_first = alpha_res.matches[0].chunk_id

            # Mention entirely in second split part ("Delta")
            delta_s = text.index("Delta")
            delta_res = corpus.find_chunks_for_block_span("doc_u", "blk_split", delta_s, delta_s + 5)
            self.assertEqual(delta_res.mapping_status, "exact_span")
            self.assertEqual(len(delta_res.matches), 1)
            c_second = delta_res.matches[0].chunk_id
            self.assertNotEqual(c_first, c_second)

            # Mention crossing split boundary
            cross_res = corpus.find_chunks_for_block_span("doc_u", "blk_split", alpha_s, delta_s + 5)
            self.assertEqual(cross_res.mapping_status, "exact_span")
            self.assertEqual(len(cross_res.matches), 2)

            # Multi-block chunk lookup
            m2_res = corpus.find_chunks_for_block_span("doc_u", "blk_m2", 0, 5)
            self.assertEqual(m2_res.mapping_status, "exact_span")
            self.assertEqual(len(m2_res.matches), 1)

            # Unavailable when block doesn't exist
            miss_res = corpus.find_chunks_for_block_span("doc_u", "blk_none", 0, 5)
            self.assertEqual(miss_res.mapping_status, "unavailable")

            # Invalid spans rejected
            with self.assertRaises(ValueError):
                corpus.find_chunks_for_block_span("doc_u", "blk_split", 5, 5)
            with self.assertRaises(ValueError):
                corpus.find_chunks_for_block_span("doc_u", "blk_split", -1, 5)

            # Legacy DB without source_block_ranges returns block_only
            leg_db = Path(tmp) / "legacy.db"
            store = CorpusStore(leg_db)
            with sqlite3.connect(leg_db) as conn:
                conn.execute("INSERT INTO artifacts VALUES ('art_1', 'Title', 'wiki', NULL, '{}')")
                conn.execute("INSERT INTO chunks VALUES ('chk_leg', 'art_1', 'Legacy text', NULL, ?)", (json.dumps({"source_block_ids": ["blk_leg"]}),))
            leg_corpus = store.as_read_only()
            leg_res = leg_corpus.find_chunks_for_block_span("art_1", "blk_leg", 0, 6)
            self.assertEqual(leg_res.mapping_status, "block_only")
            self.assertEqual(leg_res.matches[0].chunk_id, "chk_leg")
            self.assertEqual(leg_res.matches[0].mapping_precision, "block_only")


class TestAliasSearchTopK(unittest.TestCase):
    def test_top_k_enforcement_dedup_ties_and_edge_cases(self):
        with tempfile.TemporaryDirectory() as tmp:
            cdb = Path(tmp) / "corpus.db"
            fdb = Path(tmp) / "fts.db"
            with sqlite3.connect(cdb) as conn:
                conn.executescript(
                    """
                    CREATE TABLE artifacts (id TEXT PRIMARY KEY, title TEXT NOT NULL, source_type TEXT NOT NULL, source TEXT, metadata TEXT);
                    CREATE TABLE chunks (id TEXT PRIMARY KEY, artifact_id TEXT NOT NULL, content TEXT NOT NULL, embedding TEXT, metadata TEXT);
                    CREATE TABLE entities (id TEXT PRIMARY KEY, canonical_name TEXT NOT NULL, entity_type TEXT NOT NULL, metadata TEXT);
                    CREATE TABLE aliases (entity_id TEXT NOT NULL, alias TEXT NOT NULL);
                    INSERT INTO artifacts VALUES ('A1', 'Ei', 'wiki', 'fandom', '{}');
                    INSERT INTO chunks VALUES ('CHK_A', 'A1', 'Beelzebul fought in Inazuma.', NULL, '{}');
                    INSERT INTO chunks VALUES ('CHK_B', 'A1', 'Ei ruled Inazuma.', NULL, '{}');
                    INSERT INTO chunks VALUES ('CHK_C', 'A1', 'Beelzebul and Ei shared a twin.', NULL, '{}');
                    INSERT INTO chunks VALUES ('CHK_D', 'A1', 'Beelzebul meditated in Plane of Euthymia.', NULL, '{}');
                    """
                )
            fts = ContextualizedFTS5Index(fdb)
            fts.build_from_corpus(ReadOnlyCorpus(cdb), contextualize=True)
            aliases = (AliasEntry("Beelzebul", "Ei", "CHK_C", "test"),)

            hits_k2, _ = fts.search_with_aliases("Beelzebul", top_k=2, aliases=aliases)
            self.assertEqual(len(hits_k2), 2)
            self.assertEqual(len({h.chunk_id for h in hits_k2}), 2)

            hits_k1, _ = fts.search_with_aliases("Beelzebul", top_k=1, aliases=aliases)
            self.assertEqual(len(hits_k1), 1)

            hits_k0, _ = fts.search_with_aliases("Beelzebul", top_k=0, aliases=aliases)
            self.assertEqual(hits_k0, [])
            hits_neg, _ = fts.search_with_aliases("Beelzebul", top_k=-3, aliases=aliases)
            self.assertEqual(hits_neg, [])

            # Stability across repeated runs
            hits_repeat, _ = fts.search_with_aliases("Beelzebul", top_k=2, aliases=aliases)
            self.assertEqual(hits_k2, hits_repeat)


class TestEndToEndEvidenceChain(unittest.TestCase):
    def test_document_to_exact_chunk_evidence_mapping(self):
        doc = Document(
            id="doc_chain",
            title="Skirk",
            source_type="wiki",
            sections=(
                Section(id="sec_1", title="Bio", order=0, blocks=(
                    Block(id="b1", kind=BlockKind.PARAGRAPH, content="Tartaglia is part of Fatui."),
                )),
                Section(id="sec_2", title="Origin", order=1, blocks=(
                    Block(id="b2", kind=BlockKind.PARAGRAPH, content="Fatui was founded by Pierro."),
                )),
            ),
        )
        with tempfile.TemporaryDirectory() as tmp:
            cdb = Path(tmp) / "corpus.db"
            fdb = Path(tmp) / "fts.db"
            kdb = Path(tmp) / "knowledge.db"
            build_independent_corpus([doc], cdb, fdb)
            corpus = ReadOnlyCorpus(cdb)
            ext = DeterministicExtractionProvider()
            res = ext.extract(ExtractionRequest(document=doc))

            with SQLiteKnowledgeStore(kdb) as ks:
                ks.persist_extraction_result(res)
                for a in res.assertions:
                    ks.update_assertion_status(a.id, AssertionStatus.SUPPORTED)
                    ks.promote_assertion(a.id, f"rel_{a.id}")

                b1_mentions = ks.list_mentions_by_block("doc_chain", "b1")
                fatui_mention = next(m for m in b1_mentions if m.surface_text == "Fatui")
                fatui_links = ks.get_entity_links_for_mention(fatui_mention.id)
                fatui_ent_id = fatui_links[0].entity_id
                rels = ks.list_retrieval_eligible_relationships(fatui_ent_id, direction="outgoing")
                self.assertEqual(len(rels), 1)
                ev_spans = ks.get_evidence_for_relationship(rels[0].id)
                lookup = corpus.find_chunks_for_block_span(
                    ev_spans[0].document_id, ev_spans[0].block_id,
                    ev_spans[0].start_offset, ev_spans[0].end_offset,
                )
                self.assertEqual(lookup.mapping_status, "exact_span")
                self.assertEqual(len(lookup.matches), 1)
                self.assertIn("Pierro", corpus.get_chunk(lookup.matches[0].chunk_id).content)


if __name__ == "__main__":
    unittest.main()
