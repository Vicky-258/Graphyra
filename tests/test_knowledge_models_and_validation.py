"""Tests for Entity, Relationship, Assertion, EvidenceSpan, and Resolution contracts."""

import unittest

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
    ResolutionDecision,
    ResolutionOutcome,
)
from graphyra_core.knowledge.validation import (
    KnowledgeValidationError,
    validate_assertion,
    validate_entity,
    validate_evidence_span,
    validate_relationship,
    validate_resolution_decision,
)


class TestKnowledgeModels(unittest.TestCase):
    def test_entity_identity_vs_alias_and_duplicate_names(self):
        e1 = Entity(id="ent_durin_sim", canonical_name="Durin", entity_type=EntityType.CREATURE, aliases=("Mini Durin",))
        e2 = Entity(id="ent_durin_npc", canonical_name="Durin", entity_type=EntityType.CREATURE, aliases=("Abyssal Durin",))
        validate_entity(e1)
        validate_entity(e2)
        self.assertEqual(e1.canonical_name, e2.canonical_name)
        self.assertNotEqual(e1.id, e2.id)
        self.assertEqual(e1.all_names(), ("Durin", "Mini Durin"))

    def test_typed_and_directional_relationships(self):
        rel = Relationship(
            id="rel_1",
            subject_id="ent_nabu",
            predicate="created",
            object_id="ent_khv",
            directionality=Directionality.DIRECTED,
            qualifiers={"purpose": "oppose_cataclysm"},
        )
        validate_relationship(rel, known_entity_ids={"ent_nabu", "ent_khv"})
        bad_dir = Relationship(id="rel_bad", subject_id="a", predicate="p", object_id="b", directionality="undirected")
        with self.assertRaises(KnowledgeValidationError):
            validate_relationship(bad_dir, known_entity_ids={"a", "b"})

    def test_assertions_polarity_multiple_spans_and_offset_validation(self):
        block_text = "Alain refused to join the Ordo. Rene founded it."
        s1 = EvidenceSpan(document_id="d1", section_id="s1", block_id="b1", start_offset=0, end_offset=30, quoted_text=block_text[0:30])
        s2 = EvidenceSpan(document_id="d1", section_id="s1", block_id="b1", chunk_id="c1", start_offset=32, end_offset=48, quoted_text=block_text[32:48])
        validate_evidence_span(s1, source_block_text=block_text)
        validate_evidence_span(s2, source_block_text=block_text)

        bad_span = EvidenceSpan(document_id="d1", section_id="s1", block_id="b1", start_offset=0, end_offset=5, quoted_text="Wrong")
        with self.assertRaises(KnowledgeValidationError):
            validate_evidence_span(bad_span, source_block_text=block_text)

        neg_asr = Assertion(
            id="asr_neg",
            subject_id="ent_alain",
            predicate="joined",
            object_id="ent_ordo",
            polarity=AssertionPolarity.NEGATIVE,
            origin=AssertionOrigin.DIRECT,
            confidence=0.95,
            evidence=(s1, s2),
            status=AssertionStatus.SUPPORTED,
        )
        validate_assertion(neg_asr, known_entity_ids={"ent_alain", "ent_ordo"})

        bad_conf = Assertion(id="asr_bad", subject_id="a", predicate="p", object_id="b", confidence=1.5, evidence=(s1,))
        with self.assertRaises(KnowledgeValidationError):
            validate_assertion(bad_conf, known_entity_ids={"a", "b"})

    def test_ambiguous_and_unresolved_resolution_decisions(self):
        span = EvidenceSpan(document_id="d1", section_id="s1", block_id="b1", start_offset=0, end_offset=5, quoted_text="Durin")
        mention = EntityMention(id="m1", surface_text="Durin", evidence=span)
        amb = ResolutionDecision(mention_id=mention.id, outcome=ResolutionOutcome.AMBIGUOUS, candidate_entity_ids=("ent_durin_sim", "ent_durin_npc"), reason="Multiple Durin entities")
        unres = ResolutionDecision(mention_id=mention.id, outcome=ResolutionOutcome.UNRESOLVED, reason="No candidate")
        validate_resolution_decision(amb)
        validate_resolution_decision(unres)

        invalid = ResolutionDecision(mention_id="m1", outcome=ResolutionOutcome.ABSTAINED, selected_entity_id="ent_x")
        with self.assertRaises(KnowledgeValidationError):
            validate_resolution_decision(invalid)


if __name__ == "__main__":
    unittest.main()
