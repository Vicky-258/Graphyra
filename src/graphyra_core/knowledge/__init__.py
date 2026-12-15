"""Canonical knowledge representation contracts for Graphyra-Core."""

from graphyra_core.knowledge.assertions import (
    Assertion,
    AssertionOrigin,
    AssertionPolarity,
    AssertionStatus,
    EvidenceSpan,
    OffsetUnit,
)
from graphyra_core.knowledge.entities import Entity, EntityType
from graphyra_core.knowledge.relationships import Directionality, Relationship
from graphyra_core.knowledge.resolution import (
    AliasMatcher,
    CandidateGenerator,
    EntityDisambiguator,
    EntityMention,
    EntityResolver,
    MentionEntityLink,
    MentionLinkKind,
    ResolutionDecision,
    ResolutionOutcome,
)
from graphyra_core.knowledge.sqlite_store import (
    KNOWLEDGE_SCHEMA_VERSION,
    DuplicateRecordError,
    SQLiteKnowledgeStore,
    UnsupportedKnowledgeSchemaError,
)
from graphyra_core.knowledge.store import InMemoryKnowledgeStore, KnowledgeStore
from graphyra_core.knowledge.validation import (
    KnowledgeValidationError,
    validate_assertion,
    validate_entity,
    validate_evidence_span,
    validate_knowledge_collection,
    validate_relationship,
    validate_resolution_decision,
)

__all__ = [
    "EntityType",
    "Entity",
    "Directionality",
    "Relationship",
    "AssertionPolarity",
    "AssertionStatus",
    "AssertionOrigin",
    "OffsetUnit",
    "EvidenceSpan",
    "Assertion",
    "ResolutionOutcome",
    "EntityMention",
    "MentionEntityLink",
    "MentionLinkKind",
    "ResolutionDecision",
    "AliasMatcher",
    "CandidateGenerator",
    "EntityDisambiguator",
    "EntityResolver",
    "KnowledgeValidationError",
    "validate_entity",
    "validate_evidence_span",
    "validate_relationship",
    "validate_assertion",
    "validate_resolution_decision",
    "validate_knowledge_collection",
    "KnowledgeStore",
    "InMemoryKnowledgeStore",
    "KNOWLEDGE_SCHEMA_VERSION",
    "DuplicateRecordError",
    "UnsupportedKnowledgeSchemaError",
    "SQLiteKnowledgeStore",
]
