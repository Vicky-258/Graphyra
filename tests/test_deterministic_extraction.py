"""Comprehensive Phase 3B tests & synthetic evaluation for DeterministicExtractionProvider."""

import unittest

from graphyra_core.document import Block, BlockKind, Document, Section
from graphyra_core.extraction.base import ExtractionError, ExtractionProvider, ExtractionRequest
from graphyra_core.extraction.deterministic import DeterministicExtractionProvider
from graphyra_core.knowledge.assertions import AssertionOrigin, AssertionPolarity, AssertionStatus
from graphyra_core.knowledge.validation import validate_evidence_span


class TestDeterministicExtraction(unittest.TestCase):
    def setUp(self) -> None:
        self.provider = DeterministicExtractionProvider()

    def test_implements_extraction_provider_contract(self):
        self.assertIsInstance(self.provider, ExtractionProvider)
        self.assertEqual(self.provider.provider_id, "deterministic_rule_extractor_v1.0")

    def test_all_six_supported_patterns_and_predicate_normalization(self):
        doc = Document(
            id="doc_patterns",
            title="Patterns",
            source_type="synthetic",
            sections=(
                Section(
                    id="s1",
                    title="Overview",
                    order=0,
                    blocks=(
                        Block(
                            id="b1",
                            kind=BlockKind.PARAGRAPH,
                            content=(
                                "Atlas Division is part of Orion Corp. "
                                "Helios Engine was developed by Vega Labs. "
                                "Vega Labs was founded by Mara Lin. "
                                "Vega Labs is located in Zurich. "
                                "Mara Lin created Starlight. "
                                "Dawn Protocol was created by Mara Lin."
                            ),
                        ),
                    ),
                ),
            ),
        )
        res = self.provider.extract(ExtractionRequest(document=doc))
        preds = [a.predicate for a in res.assertions]
        self.assertEqual(
            preds,
            ["part_of", "developed_by", "founded_by", "located_in", "created", "created_by"],
        )
        for a in res.assertions:
            self.assertEqual(a.status, AssertionStatus.PROPOSED)
            self.assertEqual(a.origin, AssertionOrigin.DIRECT)
            self.assertEqual(a.polarity, AssertionPolarity.POSITIVE)

    def test_subject_object_repeated_mentions_and_same_name_cross_doc(self):
        doc1 = Document(
            id="doc_alpha",
            title="Alpha",
            source_type="synthetic",
            sections=(
                Section(
                    id="s1",
                    title="Bio",
                    order=0,
                    blocks=(
                        Block(
                            id="b1",
                            kind=BlockKind.PARAGRAPH,
                            content="Alex Mercer founded Nexus. Alex Mercer created Pulse."
                            .replace("founded", "was founded by"),  # unused, use explicit created
                        ),
                    ),
                ),
            ),
        )
        # Clean repeated mentions in doc1 + same-name entity in doc2
        doc_a = Document(
            id="doc_a",
            title="A",
            source_type="synthetic",
            sections=(
                Section(
                    id="s1",
                    title="S1",
                    order=0,
                    blocks=(
                        Block(id="b1", kind=BlockKind.PARAGRAPH, content="Orion Lab was founded by Mara Lin. Mara Lin created Nova."),
                    ),
                ),
            ),
        )
        doc_b = Document(
            id="doc_b",
            title="B",
            source_type="synthetic",
            sections=(
                Section(
                    id="s1",
                    title="S1",
                    order=0,
                    blocks=(
                        Block(id="b1", kind=BlockKind.PARAGRAPH, content="Nova is located in Kyoto."),
                    ),
                ),
            ),
        )
        res_a = self.provider.extract(ExtractionRequest(document=doc_a))
        res_b = self.provider.extract(ExtractionRequest(document=doc_b))

        # Repeated Mara Lin in doc_a shares one provisional ID
        mara_ids = {m.metadata["provisional_entity_id"] for m in res_a.mentions if m.surface_text == "Mara Lin"}
        self.assertEqual(len(mara_ids), 1)
        # Same-name 'Nova' in doc_a vs doc_b remains distinct
        nova_a = {e.id for e in res_a.entities if e.canonical_name == "Nova"}
        nova_b = {e.id for e in res_b.entities if e.canonical_name == "Nova"}
        self.assertEqual(len(nova_a), 1)
        self.assertEqual(len(nova_b), 1)
        self.assertNotEqual(nova_a, nova_b)

    def test_abstentions_negation_ambiguity_pronouns_and_structured_blocks(self):
        doc = Document(
            id="doc_abstain",
            title="Abstain",
            source_type="synthetic",
            sections=(
                Section(
                    id="s1",
                    title="Mixed",
                    order=0,
                    blocks=(
                        Block(
                            id="b_text",
                            kind=BlockKind.PARAGRAPH,
                            content=(
                                "He created Shadow. "
                                "Mara Lin did not create Shadow. "
                                "Orion Lab was not founded by Mara Lin. "
                                "Mara Lin may have created Shadow. "
                                "Alice and Bob created Gamma. "
                                "Solaris collaborates with Helios."
                            ),
                        ),
                        Block(id="b_struct", kind=BlockKind.TABLE, content={"rows": [["X", "created", "Y"]]}),
                    ),
                ),
            ),
        )
        res = self.provider.extract(ExtractionRequest(document=doc))
        self.assertEqual(len(res.assertions), 0)
        self.assertEqual(len(res.mentions), 0)

    def test_exact_offsets_unicode_multi_section_and_punctuation(self):
        b1_text = "Café Müller created Système Éclair! Is it popular?"
        b2_text = "Ōkami Shrine is located in Narukami Island."
        doc = Document(
            id="doc_uni",
            title="Unicode",
            source_type="synthetic",
            sections=(
                Section(id="sec_1", title="One", order=0, blocks=(Block(id="blk_1", kind=BlockKind.PARAGRAPH, content=b1_text),)),
                Section(id="sec_2", title="Two", order=1, blocks=(Block(id="blk_2", kind=BlockKind.PARAGRAPH, content=b2_text),)),
            ),
        )
        res = self.provider.extract(ExtractionRequest(document=doc))
        self.assertEqual(len(res.assertions), 2)

        a0, a1 = res.assertions
        self.assertEqual(a0.evidence[0].section_id, "sec_1")
        self.assertEqual(a0.evidence[0].block_id, "blk_1")
        validate_evidence_span(a0.evidence[0], source_block_text=b1_text)
        self.assertEqual(a0.evidence[0].quoted_text, "Café Müller created Système Éclair!")

        self.assertEqual(a1.evidence[0].section_id, "sec_2")
        self.assertEqual(a1.evidence[0].block_id, "blk_2")
        validate_evidence_span(a1.evidence[0], source_block_text=b2_text)
        self.assertEqual(a1.evidence[0].quoted_text, "Ōkami Shrine is located in Narukami Island.")

    def test_determinism_batch_and_explicit_per_document_error(self):
        valid_doc = Document(
            id="doc_ok",
            title="OK",
            source_type="synthetic",
            sections=(Section(id="s1", title="S1", order=0, blocks=(Block(id="b1", kind=BlockKind.PARAGRAPH, content="Orion Lab is located in Zurich."),)),),
        )
        bad_doc = Document(id=" ", title="Bad", source_type="synthetic")

        r1 = self.provider.extract(ExtractionRequest(document=valid_doc))
        r2 = self.provider.extract(ExtractionRequest(document=valid_doc))
        self.assertEqual(r1, r2)

        with self.assertRaises(ExtractionError):
            self.provider.extract(ExtractionRequest(document=bad_doc))

        outcomes = self.provider.extract_batch_with_outcomes([
            ExtractionRequest(document=valid_doc),
            ExtractionRequest(document=bad_doc),
        ])
        self.assertEqual(len(outcomes), 2)
        self.assertIsNotNone(outcomes[0].result)
        self.assertIsNone(outcomes[0].error)
        self.assertIsNone(outcomes[1].result)
        self.assertIsNotNone(outcomes[1].error)

        # Base extract_batch preserves deterministic ordering on valid batch
        batch = self.provider.extract_batch([ExtractionRequest(document=valid_doc)])
        self.assertEqual(batch, (r1,))


if __name__ == "__main__":
    unittest.main()
