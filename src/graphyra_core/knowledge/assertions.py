"""Extracted Assertion and EvidenceSpan provenance models for Graphyra-Core."""

from __future__ import annotations

from dataclasses import dataclass, field
from types import MappingProxyType
from typing import Any, Mapping, Optional, Tuple


class AssertionPolarity:
    POSITIVE = "positive"
    NEGATIVE = "negative"
    VALID = frozenset({POSITIVE, NEGATIVE})


class AssertionStatus:
    PROPOSED = "proposed"
    SUPPORTED = "supported"
    AMBIGUOUS = "ambiguous"
    REJECTED = "rejected"
    UNRESOLVED = "unresolved"
    VALID = frozenset({PROPOSED, SUPPORTED, AMBIGUOUS, REJECTED, UNRESOLVED})


class AssertionOrigin:
    DIRECT = "direct"
    COREFERENTIAL = "coreferential"
    INFERRED = "inferred"
    VALID = frozenset({DIRECT, COREFERENTIAL, INFERRED})


class OffsetUnit:
    """Coordinate system for EvidenceSpan offsets (Python 0-based Unicode codepoint slice)."""

    CHAR_CODEPOINT = "char_codepoint"
    VALID = frozenset({CHAR_CODEPOINT})


def _freeze_map(meta: Optional[Mapping[str, Any]]) -> Mapping[str, Any]:
    return MappingProxyType(dict(meta)) if meta else MappingProxyType({})


@dataclass(frozen=True)
class EvidenceSpan:
    """
    Exact provenance pointer to a source block (and optional chunk).
    Offsets use 0-based half-open [start_offset, end_offset) character codepoint coordinates.
    """

    document_id: str
    section_id: str
    block_id: str
    start_offset: int
    end_offset: int
    quoted_text: str
    chunk_id: Optional[str] = None
    offset_unit: str = OffsetUnit.CHAR_CODEPOINT


@dataclass(frozen=True)
class Assertion:
    """
    An extracted claim with explicit polarity, origin, status, and supporting EvidenceSpans.
    Distinguishable from a validated Relationship until verified as SUPPORTED.
    """

    id: str
    subject_id: str
    predicate: str
    object_id: str
    polarity: str = AssertionPolarity.POSITIVE
    origin: str = AssertionOrigin.DIRECT
    qualifiers: Mapping[str, Any] = field(default_factory=lambda: MappingProxyType({}))
    confidence: Optional[float] = None
    evidence: Tuple[EvidenceSpan, ...] = ()
    status: str = AssertionStatus.PROPOSED
    metadata: Mapping[str, Any] = field(default_factory=lambda: MappingProxyType({}))

    def __post_init__(self) -> None:
        if not isinstance(self.evidence, tuple):
            object.__setattr__(self, "evidence", tuple(self.evidence))
        if not isinstance(self.qualifiers, MappingProxyType):
            object.__setattr__(self, "qualifiers", _freeze_map(self.qualifiers))
        if not isinstance(self.metadata, MappingProxyType):
            object.__setattr__(self, "metadata", _freeze_map(self.metadata))
