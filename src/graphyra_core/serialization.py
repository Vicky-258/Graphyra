"""Versioned, deterministic JSON/dict serialization for Graphyra-Core documents."""

from __future__ import annotations

import json
from typing import Any, Dict, Mapping

from graphyra_core.document import Block, Document, Section
from graphyra_core.validation import validate_document

SCHEMA_VERSION = "1.0"


class UnsupportedSchemaVersionError(ValueError):
    """Raised when deserializing a document with an unsupported schema_version."""


def _plain(value: Any) -> Any:
    if isinstance(value, Mapping):
        return {k: _plain(value[k]) for k in sorted(value.keys())}
    if isinstance(value, (list, tuple)):
        return [_plain(v) for v in value]
    return value


def document_to_dict(doc: Document) -> Dict[str, Any]:
    validate_document(doc)
    ordered_sections = sorted(doc.sections, key=lambda s: s.order)
    return {
        "schema_version": SCHEMA_VERSION,
        "id": doc.id,
        "title": doc.title,
        "source_type": doc.source_type,
        "metadata": _plain(doc.metadata),
        "sections": [
            {
                "id": sec.id,
                "title": sec.title,
                "order": sec.order,
                "metadata": _plain(sec.metadata),
                "blocks": [
                    {
                        "id": blk.id,
                        "kind": blk.kind,
                        "content": _plain(blk.content),
                        "metadata": _plain(blk.metadata),
                    }
                    for blk in sec.blocks
                ],
            }
            for sec in ordered_sections
        ],
    }


def document_from_dict(data: Mapping[str, Any]) -> Document:
    if not isinstance(data, Mapping):
        raise ValueError("Document payload must be a mapping.")
    version = data.get("schema_version")
    if version != SCHEMA_VERSION:
        raise UnsupportedSchemaVersionError(
            f"Unsupported document schema_version {version!r}; expected {SCHEMA_VERSION!r}."
        )

    sections = []
    for raw_sec in data.get("sections", []):
        blocks = tuple(
            Block(
                id=raw_blk["id"],
                kind=raw_blk["kind"],
                content=raw_blk["content"],
                metadata=raw_blk.get("metadata") or {},
            )
            for raw_blk in raw_sec.get("blocks", [])
        )
        sections.append(
            Section(
                id=raw_sec["id"],
                title=raw_sec["title"],
                blocks=blocks,
                order=raw_sec["order"],
                metadata=raw_sec.get("metadata") or {},
            )
        )

    doc = Document(
        id=data["id"],
        title=data["title"],
        source_type=data["source_type"],
        sections=tuple(sections),
        metadata=data.get("metadata") or {},
    )
    validate_document(doc)
    return doc


def document_to_json(doc: Document) -> str:
    return json.dumps(document_to_dict(doc), sort_keys=True, ensure_ascii=False, separators=(",", ":"))


def document_from_json(raw: str) -> Document:
    return document_from_dict(json.loads(raw))
