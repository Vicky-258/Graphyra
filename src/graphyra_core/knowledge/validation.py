"""Validation functions for Phase 3A canonical knowledge representations."""

from __future__ import annotations

from typing import Any, Iterable, List, Mapping, Optional, Set

from graphyra_core.knowledge.assertions import (
    Assertion,
    AssertionOrigin,
    AssertionPolarity,
    AssertionStatus,
    EvidenceSpan,
    OffsetUnit,
)
from graphyra_core.knowledge.entities import Entity
from graphyra_core.knowledge.relationships import Directionality, Relationship
from graphyra_core.knowledge.resolution import ResolutionDecision, ResolutionOutcome


class KnowledgeValidationError(ValueError):
    """Raised when an entity, relationship, assertion, or evidence span fails validation."""


def _is_json_compatible(value: Any) -> bool:
    if value is None or isinstance(value, (bool, int, float, str)):
        return True
    if isinstance(value, (list, tuple)):
        return all(_is_json_compatible(v) for v in value)
    if isinstance(value, Mapping):
        return all(isinstance(k, str) and _is_json_compatible(v) for k, v in value.items())
    return False


def _check_mapping(mapping: Any, label: str, errors: List[str]) -> None:
    if not isinstance(mapping, Mapping):
        errors.append(f"{label} must be a mapping.")
        return
    for k, v in mapping.items():
        if not isinstance(k, str) or not k.strip():
            errors.append(f"{label} keys must be non-empty strings (got {k!r}).")
        elif not _is_json_compatible(v):
            errors.append(f"{label}['{k}'] contains unsupported non-JSON-compatible value.")


def validate_entity(entity: Entity) -> None:
    errors: List[str] = []
    if not isinstance(entity, Entity):
        raise KnowledgeValidationError(f"Expected Entity, got {type(entity).__name__}.")
    if not isinstance(entity.id, str) or not entity.id.strip():
        errors.append("Entity.id must be a non-empty string.")
    if not isinstance(entity.canonical_name, str) or not entity.canonical_name.strip():
        errors.append("Entity.canonical_name must be a non-empty string.")
    if not isinstance(entity.entity_type, str) or not entity.entity_type.strip():
        errors.append("Entity.entity_type must be a non-empty string.")
    for al in entity.aliases:
        if not isinstance(al, str) or not al.strip():
            errors.append(f"Entity '{entity.id}': alias must be a non-empty string (got {al!r}).")
    _check_mapping(entity.metadata, f"Entity('{entity.id}').metadata", errors)
    if errors:
        raise KnowledgeValidationError("; ".join(errors))


def validate_evidence_span(span: EvidenceSpan, source_block_text: Optional[str] = None) -> None:
    errors: List[str] = []
    if not isinstance(span, EvidenceSpan):
        raise KnowledgeValidationError(f"Expected EvidenceSpan, got {type(span).__name__}.")
    for field_name in ("document_id", "section_id", "block_id"):
        val = getattr(span, field_name)
        if not isinstance(val, str) or not val.strip():
            errors.append(f"EvidenceSpan.{field_name} must be a non-empty string.")
    if span.offset_unit not in OffsetUnit.VALID:
        errors.append(f"EvidenceSpan.offset_unit {span.offset_unit!r} is unsupported.")
    if isinstance(span.start_offset, bool) or not isinstance(span.start_offset, int) or span.start_offset < 0:
        errors.append(f"EvidenceSpan.start_offset must be a non-negative int (got {span.start_offset!r}).")
    if isinstance(span.end_offset, bool) or not isinstance(span.end_offset, int) or span.end_offset <= span.start_offset:
        errors.append(f"EvidenceSpan.end_offset ({span.end_offset!r}) must be > start_offset ({span.start_offset!r}).")
    if not isinstance(span.quoted_text, str) or not span.quoted_text:
        errors.append("EvidenceSpan.quoted_text must be a non-empty string.")
    if source_block_text is not None:
        if span.end_offset > len(source_block_text):
            errors.append(
                f"EvidenceSpan end_offset {span.end_offset} exceeds source block length {len(source_block_text)}."
            )
        elif source_block_text[span.start_offset : span.end_offset] != span.quoted_text:
            errors.append("EvidenceSpan.quoted_text does not match source_block_text[start_offset:end_offset].")
    if errors:
        raise KnowledgeValidationError("; ".join(errors))


def validate_relationship(rel: Relationship, known_entity_ids: Optional[Set[str]] = None) -> None:
    errors: List[str] = []
    if not isinstance(rel, Relationship):
        raise KnowledgeValidationError(f"Expected Relationship, got {type(rel).__name__}.")
    for fname in ("id", "subject_id", "predicate", "object_id"):
        val = getattr(rel, fname)
        if not isinstance(val, str) or not val.strip():
            errors.append(f"Relationship.{fname} must be a non-empty string.")
    if rel.directionality not in Directionality.VALID:
        errors.append(f"Relationship.directionality {rel.directionality!r} must be one of {sorted(Directionality.VALID)}.")
    if known_entity_ids is not None:
        if rel.subject_id not in known_entity_ids:
            errors.append(f"Relationship '{rel.id}': unknown subject_id '{rel.subject_id}'.")
        if rel.object_id not in known_entity_ids:
            errors.append(f"Relationship '{rel.id}': unknown object_id '{rel.object_id}'.")
    _check_mapping(rel.qualifiers, f"Relationship('{rel.id}').qualifiers", errors)
    _check_mapping(rel.metadata, f"Relationship('{rel.id}').metadata", errors)
    if errors:
        raise KnowledgeValidationError("; ".join(errors))


def validate_assertion(assertion: Assertion, known_entity_ids: Optional[Set[str]] = None) -> None:
    errors: List[str] = []
    if not isinstance(assertion, Assertion):
        raise KnowledgeValidationError(f"Expected Assertion, got {type(assertion).__name__}.")
    for fname in ("id", "subject_id", "predicate", "object_id"):
        val = getattr(assertion, fname)
        if not isinstance(val, str) or not val.strip():
            errors.append(f"Assertion.{fname} must be a non-empty string.")
    if assertion.polarity not in AssertionPolarity.VALID:
        errors.append(f"Assertion.polarity {assertion.polarity!r} invalid.")
    if assertion.origin not in AssertionOrigin.VALID:
        errors.append(f"Assertion.origin {assertion.origin!r} invalid.")
    if assertion.status not in AssertionStatus.VALID:
        errors.append(f"Assertion.status {assertion.status!r} invalid.")
    if assertion.confidence is not None:
        if isinstance(assertion.confidence, bool) or not isinstance(assertion.confidence, (int, float)):
            errors.append("Assertion.confidence must be a float between 0.0 and 1.0.")
        elif not (0.0 <= float(assertion.confidence) <= 1.0):
            errors.append(f"Assertion.confidence ({assertion.confidence}) out of bounds [0.0, 1.0].")
    if not assertion.evidence:
        errors.append(f"Assertion '{assertion.id}' must include at least one EvidenceSpan.")
    else:
        for ev in assertion.evidence:
            try:
                validate_evidence_span(ev)
            except KnowledgeValidationError as exc:
                errors.append(str(exc))
    if known_entity_ids is not None:
        if assertion.subject_id not in known_entity_ids:
            errors.append(f"Assertion '{assertion.id}': unknown subject_id '{assertion.subject_id}'.")
        if assertion.object_id not in known_entity_ids:
            errors.append(f"Assertion '{assertion.id}': unknown object_id '{assertion.object_id}'.")
    _check_mapping(assertion.qualifiers, f"Assertion('{assertion.id}').qualifiers", errors)
    _check_mapping(assertion.metadata, f"Assertion('{assertion.id}').metadata", errors)
    if errors:
        raise KnowledgeValidationError("; ".join(errors))


def validate_resolution_decision(decision: ResolutionDecision) -> None:
    errors: List[str] = []
    if decision.outcome not in ResolutionOutcome.VALID:
        errors.append(f"ResolutionDecision.outcome {decision.outcome!r} invalid.")
    if decision.outcome == ResolutionOutcome.RESOLVED and (
        not decision.selected_entity_id or not decision.selected_entity_id.strip()
    ):
        errors.append("Resolved decision must specify selected_entity_id.")
    if decision.outcome != ResolutionOutcome.RESOLVED and decision.selected_entity_id is not None:
        errors.append(f"Non-resolved decision ({decision.outcome}) must not set selected_entity_id.")
    if errors:
        raise KnowledgeValidationError("; ".join(errors))


def validate_knowledge_collection(
    entities: Iterable[Entity],
    relationships: Iterable[Relationship] = (),
    assertions: Iterable[Assertion] = (),
) -> None:
    entity_ids: Set[str] = set()
    for ent in entities:
        validate_entity(ent)
        if ent.id in entity_ids:
            raise KnowledgeValidationError(f"Duplicate Entity.id '{ent.id}'.")
        entity_ids.add(ent.id)

    rel_ids: Set[str] = set()
    for rel in relationships:
        validate_relationship(rel, known_entity_ids=entity_ids)
        if rel.id in rel_ids:
            raise KnowledgeValidationError(f"Duplicate Relationship.id '{rel.id}'.")
        rel_ids.add(rel.id)

    asr_ids: Set[str] = set()
    for asr in assertions:
        validate_assertion(asr, known_entity_ids=entity_ids)
        if asr.id in asr_ids:
            raise KnowledgeValidationError(f"Duplicate Assertion.id '{asr.id}'.")
        asr_ids.add(asr.id)
