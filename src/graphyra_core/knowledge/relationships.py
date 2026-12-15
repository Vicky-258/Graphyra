"""Canonical typed, directional Relationship model for Graphyra-Core."""

from __future__ import annotations

from dataclasses import dataclass, field
from types import MappingProxyType
from typing import Any, Mapping, Optional


class Directionality:
    DIRECTED = "directed"
    SYMMETRIC = "symmetric"
    VALID = frozenset({DIRECTED, SYMMETRIC})


def _freeze_map(meta: Optional[Mapping[str, Any]]) -> Mapping[str, Any]:
    return MappingProxyType(dict(meta)) if meta else MappingProxyType({})


@dataclass(frozen=True)
class Relationship:
    """
    Validated, typed semantic relationship between two resolved Entity IDs.
    Must not be conflated with unvalidated extracted Assertions.
    """

    id: str
    subject_id: str
    predicate: str
    object_id: str
    directionality: str = Directionality.DIRECTED
    qualifiers: Mapping[str, Any] = field(default_factory=lambda: MappingProxyType({}))
    metadata: Mapping[str, Any] = field(default_factory=lambda: MappingProxyType({}))

    def __post_init__(self) -> None:
        if not isinstance(self.qualifiers, MappingProxyType):
            object.__setattr__(self, "qualifiers", _freeze_map(self.qualifiers))
        if not isinstance(self.metadata, MappingProxyType):
            object.__setattr__(self, "metadata", _freeze_map(self.metadata))
