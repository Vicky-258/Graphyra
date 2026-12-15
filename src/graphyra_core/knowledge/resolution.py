"""Entity resolution contracts separating alias matching from identity disambiguation."""

from __future__ import annotations

from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from types import MappingProxyType
from typing import Any, Mapping, Optional, Sequence, Tuple

from graphyra_core.knowledge.assertions import EvidenceSpan
from graphyra_core.knowledge.entities import Entity


class ResolutionOutcome:
    RESOLVED = "resolved"
    AMBIGUOUS = "ambiguous"
    UNRESOLVED = "unresolved"
    ABSTAINED = "abstained"
    VALID = frozenset({RESOLVED, AMBIGUOUS, UNRESOLVED, ABSTAINED})


class MentionLinkKind:
    PROVISIONAL = "provisional"
    RESOLVED = "resolved"
    VALID = frozenset({PROVISIONAL, RESOLVED})


def _freeze_map(meta: Optional[Mapping[str, Any]]) -> Mapping[str, Any]:
    return MappingProxyType(dict(meta)) if meta else MappingProxyType({})


@dataclass(frozen=True)
class EntityMention:
    """A surface mention extracted from a source span prior to identity resolution."""

    id: str
    surface_text: str
    evidence: EvidenceSpan
    entity_type_hint: Optional[str] = None
    metadata: Mapping[str, Any] = field(default_factory=lambda: MappingProxyType({}))

    def __post_init__(self) -> None:
        if not isinstance(self.metadata, MappingProxyType):
            object.__setattr__(self, "metadata", _freeze_map(self.metadata))


@dataclass(frozen=True)
class MentionEntityLink:
    """First-class linkage between an EntityMention and an Entity."""

    mention_id: str
    entity_id: str
    link_kind: str = MentionLinkKind.PROVISIONAL
    status: str = "active"
    provenance: str = ""
    metadata: Mapping[str, Any] = field(default_factory=lambda: MappingProxyType({}))

    def __post_init__(self) -> None:
        if not isinstance(self.metadata, MappingProxyType):
            object.__setattr__(self, "metadata", _freeze_map(self.metadata))


@dataclass(frozen=True)
class ResolutionDecision:
    """Explicit outcome of attempting to resolve an EntityMention to canonical Entities."""

    mention_id: str
    outcome: str
    selected_entity_id: Optional[str] = None
    candidate_entity_ids: Tuple[str, ...] = ()
    reason: str = ""
    metadata: Mapping[str, Any] = field(default_factory=lambda: MappingProxyType({}))

    def __post_init__(self) -> None:
        if not isinstance(self.candidate_entity_ids, tuple):
            object.__setattr__(self, "candidate_entity_ids", tuple(self.candidate_entity_ids))
        if not isinstance(self.metadata, MappingProxyType):
            object.__setattr__(self, "metadata", _freeze_map(self.metadata))


class AliasMatcher(ABC):
    """Matches surface text against entity aliases without claiming identity resolution."""

    @abstractmethod
    def match_aliases(self, surface_text: str, entities: Sequence[Entity]) -> Tuple[Entity, ...]:
        """Return candidate entities whose canonical_name or aliases match surface_text."""


class CandidateGenerator(ABC):
    """Generates candidate canonical Entity IDs for a given EntityMention."""

    @abstractmethod
    def generate_candidates(
        self, mention: EntityMention, entities: Sequence[Entity]
    ) -> Tuple[str, ...]:
        """Return candidate entity IDs without merging or committing identity."""


class EntityDisambiguator(ABC):
    """Selects a canonical entity or explicitly abstains/flags ambiguity."""

    @abstractmethod
    def disambiguate(
        self,
        mention: EntityMention,
        candidates: Sequence[Entity],
        context_text: str = "",
    ) -> ResolutionDecision:
        """Return a ResolutionDecision (resolved, ambiguous, unresolved, or abstained)."""


class EntityResolver(ABC):
    """End-to-end resolution contract composing candidate generation and disambiguation."""

    @abstractmethod
    def resolve(
        self,
        mention: EntityMention,
        entities: Sequence[Entity],
        context_text: str = "",
    ) -> ResolutionDecision:
        """Resolve a mention or explicitly return ambiguous/unresolved/abstained."""
