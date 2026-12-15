"""Canonical, immutable document representation for Graphyra-Core."""

from __future__ import annotations

from dataclasses import dataclass, field
from types import MappingProxyType
from typing import Any, Dict, Iterable, Mapping, Tuple


class BlockKind:
    """Normalized block kinds; unknown kinds remain representable as strings."""

    PARAGRAPH = "paragraph"
    LIST = "list"
    TABLE = "table"
    INFOBOX = "infobox"
    QUOTE = "quote"

    STANDARD = frozenset({PARAGRAPH, LIST, TABLE, INFOBOX, QUOTE})


def _freeze_metadata(meta: OptionalMapping) -> Mapping[str, Any]:
    if meta is None:
        return MappingProxyType({})
    return MappingProxyType(dict(meta))


OptionalMapping = Mapping[str, Any] | None


@dataclass(frozen=True)
class Block:
    id: str
    kind: str
    content: Any
    metadata: Mapping[str, Any] = field(default_factory=lambda: MappingProxyType({}))

    def __post_init__(self) -> None:
        if not isinstance(self.metadata, MappingProxyType):
            object.__setattr__(self, "metadata", _freeze_metadata(self.metadata))


@dataclass(frozen=True)
class Section:
    id: str
    title: str
    blocks: Tuple[Block, ...] = ()
    order: int = 0
    metadata: Mapping[str, Any] = field(default_factory=lambda: MappingProxyType({}))

    def __post_init__(self) -> None:
        if not isinstance(self.blocks, tuple):
            object.__setattr__(self, "blocks", tuple(self.blocks))
        if not isinstance(self.metadata, MappingProxyType):
            object.__setattr__(self, "metadata", _freeze_metadata(self.metadata))


@dataclass(frozen=True)
class Document:
    id: str
    title: str
    source_type: str
    sections: Tuple[Section, ...] = ()
    metadata: Mapping[str, Any] = field(default_factory=lambda: MappingProxyType({}))

    def __post_init__(self) -> None:
        if not isinstance(self.sections, tuple):
            object.__setattr__(self, "sections", tuple(self.sections))
        if not isinstance(self.metadata, MappingProxyType):
            object.__setattr__(self, "metadata", _freeze_metadata(self.metadata))

    def to_dict(self) -> Dict[str, Any]:
        from graphyra_core.serialization import document_to_dict

        return document_to_dict(self)

    @classmethod
    def from_dict(cls, data: Mapping[str, Any]) -> "Document":
        from graphyra_core.serialization import document_from_dict

        return document_from_dict(data)
