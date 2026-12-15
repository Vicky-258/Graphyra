"""Structural adapter for legacy KnowledgeDocument-shaped objects and dicts."""

from __future__ import annotations

from typing import Any, Dict, Mapping

from graphyra_core.adapters.base import DocumentAdapter
from graphyra_core.document import Block, BlockKind, Document, Section
from graphyra_core.validation import validate_document

_KIND_ALIASES: Dict[str, str] = {
    "paragraph": BlockKind.PARAGRAPH,
    "para": BlockKind.PARAGRAPH,
    "text": BlockKind.PARAGRAPH,
    "prose": BlockKind.PARAGRAPH,
    "p": BlockKind.PARAGRAPH,
    "narrativetext": BlockKind.PARAGRAPH,
    "list": BlockKind.LIST,
    "bullet_list": BlockKind.LIST,
    "ordered_list": BlockKind.LIST,
    "ul": BlockKind.LIST,
    "ol": BlockKind.LIST,
    "listitem": BlockKind.LIST,
    "table": BlockKind.TABLE,
    "infobox": BlockKind.INFOBOX,
    "quote": BlockKind.QUOTE,
    "blockquote": BlockKind.QUOTE,
}


def _get(obj: Any, key: str, default: Any = None) -> Any:
    if isinstance(obj, Mapping):
        return obj.get(key, default)
    return getattr(obj, key, default)


def _normalize_kind(raw_kind: Any) -> str:
    if not isinstance(raw_kind, str) or not raw_kind.strip():
        return BlockKind.PARAGRAPH
    cleaned = raw_kind.strip()
    return _KIND_ALIASES.get(cleaned.lower(), cleaned)


class LegacyKnowledgeDocumentAdapter(DocumentAdapter):
    """
    Converts KnowledgeDocument-shaped objects or dicts into canonical Documents
    purely via structural access (zero legacy imports, ignoring ingestion_directives/references).
    """

    def adapt(self, source: Any) -> Document:
        doc_id = str(_get(source, "id", ""))
        title = str(_get(source, "title", ""))
        source_type = str(_get(source, "source_type", "unknown"))
        raw_doc_meta = _get(source, "metadata") or {}
        doc_meta = dict(raw_doc_meta) if isinstance(raw_doc_meta, Mapping) else {}

        raw_sections = _get(source, "sections") or []
        sections = []
        for s_idx, raw_sec in enumerate(raw_sections):
            sec_id = str(_get(raw_sec, "id") or f"{doc_id}:sec_{s_idx}")
            sec_title = str(_get(raw_sec, "title") or sec_id)
            raw_order = _get(raw_sec, "order")
            order = raw_order if isinstance(raw_order, int) and not isinstance(raw_order, bool) else s_idx
            raw_sec_meta = _get(raw_sec, "metadata") or {}
            sec_meta = dict(raw_sec_meta) if isinstance(raw_sec_meta, Mapping) else {}

            raw_blocks = _get(raw_sec, "blocks")
            if raw_blocks is None:
                raw_blocks = _get(raw_sec, "content_blocks") or []

            blocks = []
            for b_idx, raw_blk in enumerate(raw_blocks):
                blk_id = str(_get(raw_blk, "id") or f"{sec_id}:blk_{b_idx}")
                raw_kind = _get(raw_blk, "kind")
                if raw_kind is None:
                    raw_kind = _get(raw_blk, "type")
                kind = _normalize_kind(raw_kind)
                content = _get(raw_blk, "content")
                if content is None:
                    content = ""
                raw_blk_meta = _get(raw_blk, "metadata") or {}
                blk_meta = dict(raw_blk_meta) if isinstance(raw_blk_meta, Mapping) else {}
                blocks.append(Block(id=blk_id, kind=kind, content=content, metadata=blk_meta))

            sections.append(
                Section(id=sec_id, title=sec_title, blocks=tuple(blocks), order=order, metadata=sec_meta)
            )

        doc = Document(
            id=doc_id,
            title=title,
            source_type=source_type,
            sections=tuple(sections),
            metadata=doc_meta,
        )
        validate_document(doc)
        return doc
