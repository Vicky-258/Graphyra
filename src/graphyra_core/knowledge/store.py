"""Abstract KnowledgeStore contract and minimal in-memory reference implementation."""

from __future__ import annotations

from abc import ABC, abstractmethod
from typing import Dict, List, Optional, Tuple

from graphyra_core.knowledge.assertions import (
    Assertion,
    AssertionPolarity,
    AssertionStatus,
    EvidenceSpan,
)
from graphyra_core.knowledge.entities import Entity
from graphyra_core.knowledge.relationships import Directionality, Relationship
from graphyra_core.knowledge.validation import (
    KnowledgeValidationError,
    validate_assertion,
    validate_entity,
    validate_relationship,
)


class KnowledgeStore(ABC):
    """Contract separating entities, proposed/audited assertions, validated relationships, and evidence."""

    @abstractmethod
    def put_entity(self, entity: Entity) -> None:
        """Store or update a validated Entity."""

    @abstractmethod
    def get_entity(self, entity_id: str) -> Optional[Entity]:
        """Retrieve an Entity by canonical ID."""

    @abstractmethod
    def list_entities(self) -> Tuple[Entity, ...]:
        """Return all stored entities."""

    @abstractmethod
    def put_assertion(self, assertion: Assertion) -> None:
        """Store a validated Assertion (must reference known entities and valid evidence)."""

    @abstractmethod
    def get_assertion(self, assertion_id: str) -> Optional[Assertion]:
        """Retrieve an Assertion by ID."""

    @abstractmethod
    def list_assertions(self, status: Optional[str] = None) -> Tuple[Assertion, ...]:
        """List stored assertions, optionally filtered by AssertionStatus."""

    @abstractmethod
    def put_relationship(self, relationship: Relationship) -> None:
        """Store a validated Relationship."""

    @abstractmethod
    def list_relationships(self) -> Tuple[Relationship, ...]:
        """Return all validated Relationships."""

    @abstractmethod
    def promote_assertion(
        self,
        assertion_id: str,
        relationship_id: str,
        directionality: str = Directionality.DIRECTED,
    ) -> Relationship:
        """Promote a SUPPORTED, POSITIVE Assertion into a validated Relationship."""


class InMemoryKnowledgeStore(KnowledgeStore):
    """Minimal in-memory KnowledgeStore for contract verification and testing."""

    def __init__(self) -> None:
        self._entities: Dict[str, Entity] = {}
        self._assertions: Dict[str, Assertion] = {}
        self._relationships: Dict[str, Relationship] = {}
        self._evidence_by_assertion: Dict[str, Tuple[EvidenceSpan, ...]] = {}

    def put_entity(self, entity: Entity) -> None:
        validate_entity(entity)
        self._entities[entity.id] = entity

    def get_entity(self, entity_id: str) -> Optional[Entity]:
        return self._entities.get(entity_id)

    def list_entities(self) -> Tuple[Entity, ...]:
        return tuple(self._entities.values())

    def put_assertion(self, assertion: Assertion) -> None:
        validate_assertion(assertion, known_entity_ids=set(self._entities.keys()))
        self._assertions[assertion.id] = assertion
        self._evidence_by_assertion[assertion.id] = assertion.evidence

    def get_assertion(self, assertion_id: str) -> Optional[Assertion]:
        return self._assertions.get(assertion_id)

    def list_assertions(self, status: Optional[str] = None) -> Tuple[Assertion, ...]:
        if status is None:
            return tuple(self._assertions.values())
        return tuple(a for a in self._assertions.values() if a.status == status)

    def get_evidence_for_assertion(self, assertion_id: str) -> Tuple[EvidenceSpan, ...]:
        return self._evidence_by_assertion.get(assertion_id, ())

    def put_relationship(self, relationship: Relationship) -> None:
        validate_relationship(relationship, known_entity_ids=set(self._entities.keys()))
        self._relationships[relationship.id] = relationship

    def list_relationships(self) -> Tuple[Relationship, ...]:
        return tuple(self._relationships.values())

    def promote_assertion(
        self,
        assertion_id: str,
        relationship_id: str,
        directionality: str = Directionality.DIRECTED,
    ) -> Relationship:
        asr = self._assertions.get(assertion_id)
        if asr is None:
            raise KnowledgeValidationError(f"Unknown assertion_id '{assertion_id}'.")
        if asr.status != AssertionStatus.SUPPORTED:
            raise KnowledgeValidationError(
                f"Cannot promote assertion '{assertion_id}' with status '{asr.status}'; must be 'supported'."
            )
        if asr.polarity != AssertionPolarity.POSITIVE:
            raise KnowledgeValidationError(
                f"Cannot promote negative assertion '{assertion_id}' into an affirmative Relationship."
            )
        rel = Relationship(
            id=relationship_id,
            subject_id=asr.subject_id,
            predicate=asr.predicate,
            object_id=asr.object_id,
            directionality=directionality,
            qualifiers=asr.qualifiers,
            metadata={"promoted_from_assertion": asr.id},
        )
        self.put_relationship(rel)
        return rel
