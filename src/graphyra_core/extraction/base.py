"""Provider-independent extraction contracts for Graphyra-Core."""

from __future__ import annotations

from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from types import MappingProxyType
from typing import Any, Mapping, Optional, Sequence, Tuple

from graphyra_core.document import Document
from graphyra_core.knowledge.assertions import Assertion
from graphyra_core.knowledge.entities import Entity
from graphyra_core.knowledge.resolution import EntityMention


class ExtractionError(RuntimeError):
    """Explicit failure raised by an ExtractionProvider."""


def _freeze_map(meta: Optional[Mapping[str, Any]]) -> Mapping[str, Any]:
    return MappingProxyType(dict(meta)) if meta else MappingProxyType({})


@dataclass(frozen=True)
class ExtractionRequest:
    """Normalized extraction input wrapping a canonical Document."""

    document: Document
    options: Mapping[str, Any] = field(default_factory=lambda: MappingProxyType({}))

    def __post_init__(self) -> None:
        if not isinstance(self.options, MappingProxyType):
            object.__setattr__(self, "options", _freeze_map(self.options))


@dataclass(frozen=True)
class ExtractionResult:
    """Deterministic output contract preserving provenance and proposed status."""

    document_id: str
    provider_id: str
    entities: Tuple[Entity, ...] = ()
    mentions: Tuple[EntityMention, ...] = ()
    assertions: Tuple[Assertion, ...] = ()
    metadata: Mapping[str, Any] = field(default_factory=lambda: MappingProxyType({}))

    def __post_init__(self) -> None:
        if not isinstance(self.entities, tuple):
            object.__setattr__(self, "entities", tuple(self.entities))
        if not isinstance(self.mentions, tuple):
            object.__setattr__(self, "mentions", tuple(self.mentions))
        if not isinstance(self.assertions, tuple):
            object.__setattr__(self, "assertions", tuple(self.assertions))
        if not isinstance(self.metadata, MappingProxyType):
            object.__setattr__(self, "metadata", _freeze_map(self.metadata))


class ExtractionProvider(ABC):
    """Framework-agnostic contract for extracting proposed entities, mentions, and assertions."""

    @property
    @abstractmethod
    def provider_id(self) -> str:
        """Stable identifier and version of this extraction provider."""

    @abstractmethod
    def extract(self, request: ExtractionRequest) -> ExtractionResult:
        """Extract proposed entities, mentions, and assertions from one Document."""

    def extract_batch(self, requests: Sequence[ExtractionRequest]) -> Tuple[ExtractionResult, ...]:
        """Process a sequence of ExtractionRequests deterministically."""
        return tuple(self.extract(req) for req in requests)
