"""Tests for KnowledgeStore consistency and ExtractionProvider contracts."""

import unittest

from graphyra_core.document import Block, BlockKind, Document, Section
from graphyra_core.extraction.base import (
    ExtractionError,
    ExtractionProvider,
    ExtractionRequest,
    ExtractionResult,
)
from graphyra_core.knowledge.assertions import (
    Assertion,
    AssertionPolarity,
    AssertionStatus,
    EvidenceSpan,
)
from graphyra_core.knowledge.entities import Entity, EntityType
from graphyra_core.knowledge.store import InMemoryKnowledgeStore
from graphyra_core.knowledge.validation import KnowledgeValidationError


class _StubExtractionProvider(ExtractionProvider):
    @property
    def provider_id(self) -> str:
        return "stub_provider_v0"

    def extract(self, request: ExtractionRequest) -> ExtractionResult:
        if not request.document.sections:
            raise ExtractionError("Document has no sections to extract.")
        e1 = Entity(id="e_nabu", canonical_name="Nabu Malikata", entity_type=EntityType.PERSON)
        e2 = Entity(id="e_khv", canonical_name="Khvarena", entity_type=EntityType.CONCEPT)
        span = EvidenceSpan(document_id=request.document.id, section_id="s1", block_id="b1", start_offset=0, end_offset=20, quoted_text="Nabu created Khvarena"[:20])
        asr = Assertion(
            id="a1",
            subject_id=e1.id,
            predicate="created",
            object_id=e2.id,
            evidence=(span,),
            status=AssertionStatus.PROPOSED,
        )
        return ExtractionResult(
            document_id=request.document.id,
            provider_id=self.provider_id,
            entities=(e1, e2),
            assertions=(asr,),
        )


class TestKnowledgeStoreAndExtraction(unittest.TestCase):
    def test_store_separates_proposed_assertions_from_validated_relationships(self):
        store = InMemoryKnowledgeStore()
        e1 = Entity(id="e1", canonical_name="Nabu Malikata", entity_type=EntityType.PERSON)
        e2 = Entity(id="e2", canonical_name="Khvarena", entity_type=EntityType.CONCEPT)
        store.put_entity(e1)
        store.put_entity(e2)

        span = EvidenceSpan(document_id="d1", section_id="s1", block_id="b1", start_offset=0, end_offset=5, quoted_text="quote")
        proposed = Assertion(id="a_prop", subject_id="e1", predicate="created", object_id="e2", evidence=(span,), status=AssertionStatus.PROPOSED)
        store.put_assertion(proposed)

        # Proposed assertion cannot be promoted
        with self.assertRaises(KnowledgeValidationError):
            store.promote_assertion("a_prop", "rel_1")

        # Negative supported assertion cannot be promoted
        neg_sup = Assertion(id="a_neg", subject_id="e1", predicate="joined", object_id="e2", polarity=AssertionPolarity.NEGATIVE, evidence=(span,), status=AssertionStatus.SUPPORTED)
        store.put_assertion(neg_sup)
        with self.assertRaises(KnowledgeValidationError):
            store.promote_assertion("a_neg", "rel_neg")

        # Positive supported assertion promotes cleanly
        pos_sup = Assertion(id="a_sup", subject_id="e1", predicate="created", object_id="e2", polarity=AssertionPolarity.POSITIVE, evidence=(span,), status=AssertionStatus.SUPPORTED)
        store.put_assertion(pos_sup)
        rel = store.promote_assertion("a_sup", "rel_1")
        self.assertEqual(rel.subject_id, "e1")
        self.assertEqual(len(store.list_relationships()), 1)

    def test_extraction_provider_batch_and_error(self):
        doc = Document(
            id="d1", title="Nabu", source_type="wiki",
            sections=(Section(id="s1", title="Intro", order=0, blocks=(Block(id="b1", kind=BlockKind.PARAGRAPH, content="Nabu created Khvarena."),)),),
        )
        provider = _StubExtractionProvider()
        results = provider.extract_batch([ExtractionRequest(document=doc)])
        self.assertEqual(len(results), 1)
        self.assertEqual(results[0].assertions[0].status, AssertionStatus.PROPOSED)

        empty_doc = Document(id="d_empty", title="Empty", source_type="wiki")
        with self.assertRaises(ExtractionError):
            provider.extract(ExtractionRequest(document=empty_doc))


if __name__ == "__main__":
    unittest.main()
