"""Canonical Entity and EntityMention models for Graphyra-Core."""

from __future__ import annotations

from dataclasses import dataclass, field
from types import MappingProxyType
from typing import Any, Mapping, Optional, Tuple


class EntityType:
    """Extensible entity type constants; arbitrary string types remain valid."""

    PERSON = "person"
    ORGANIZATION = "organization"
    LOCATION = "location"
    SPECIES = "species"
    EVENT = "event"
    CONCEPT = "concept"
    ARTIFACT = "artifact"
    CREATURE = "creature"
    TITLE = "title"


def _freeze_map(meta: Optional[Mapping[str, Any]]) -> Mapping[str, Any]:
    return MappingProxyType(dict(meta)) if meta else MappingProxyType({})


@dataclass(frozen=True)
class Entity:
    """
    Canonical entity whose identity (id) is strictly independent of surface names/aliases.
    Two entities may share canonical_name or aliases without being merged.
    """

    id: str
    canonical_name: str
    entity_type: str
    aliases: Tuple[str, ...] = ()
    metadata: Mapping[str, Any] = field(default_factory=lambda: MappingProxyType({}))

    def __post_init__(self) -> None:
        if not isinstance(self.aliases, tuple):
            object.__setattr__(self, "aliases", tuple(self.aliases))
        if not isinstance(self.metadata, MappingProxyType):
            object.__setattr__(self, "metadata", _freeze_map(self.metadata))

    def all_names(self) -> Tuple[str, ...]:
        seen = {self.canonical_name}
        ordered = [self.canonical_name]
        for al in self.aliases:
            if al not in seen:
                seen.add(al)
                ordered.append(al)
        return tuple(ordered)
