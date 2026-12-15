"""Deterministic structural chunker preserving section and block provenance."""

from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass, field
from types import MappingProxyType
from typing import Any, List, Mapping, Tuple

from graphyra_core.corpus import ChunkRecord, format_contextualized_text
from graphyra_core.document import Block, Document, Section


def _block_to_text(block: Block) -> str:
    if isinstance(block.content, str):
        return block.content.strip()
    if isinstance(block.content, (list, tuple)):
        return "\n".join(str(item).strip() for item in block.content if str(item).strip())
    if isinstance(block.content, Mapping):
        return json.dumps(
            {k: block.content[k] for k in sorted(block.content.keys())},
            ensure_ascii=False,
            sort_keys=True,
        )
    return str(block.content).strip()


def _block_to_text_with_offset(block: Block) -> Tuple[str, int]:
    if isinstance(block.content, str):
        raw = block.content
        trimmed = raw.strip()
        base_offset = len(raw) - len(raw.lstrip()) if trimmed else 0
        return trimmed, base_offset
    return _block_to_text(block), 0


def _deterministic_chunk_id(doc_id: str, section_id: str, chunk_index: int, raw_content: str) -> str:
    payload = f"{doc_id}|{section_id}|{chunk_index}|{raw_content}".encode("utf-8")
    digest = hashlib.sha256(payload).hexdigest()[:16]
    return f"CHK_{digest}"


@dataclass(frozen=True)
class ChunkPolicy:
    max_chars: int = 1200
    min_chunk_chars: int = 1
    separator: str = "\n\n"

    def __post_init__(self) -> None:
        if self.max_chars <= 0:
            raise ValueError("ChunkPolicy.max_chars must be positive.")


@dataclass(frozen=True)
class ProvenanceChunk:
    """Chunk with separated raw_content, contextualized_text, and full source provenance."""

    id: str
    document_id: str
    document_title: str
    section_id: str
    section_title: str
    section_order: int
    chunk_index: int
    source_block_ids: Tuple[str, ...]
    block_kinds: Tuple[str, ...]
    raw_content: str
    contextualized_text: str
    source_block_ranges: Tuple[Mapping[str, Any], ...] = ()
    metadata: Mapping[str, Any] = field(default_factory=lambda: MappingProxyType({}))

    def to_chunk_record(self) -> ChunkRecord:
        meta = dict(self.metadata)
        meta.update({
            "section_id": self.section_id,
            "section_title": self.section_title,
            "section_order": self.section_order,
            "chunk_index": self.chunk_index,
            "source_block_ids": list(self.source_block_ids),
            "block_kinds": list(self.block_kinds),
            "source_block_ranges": [dict(r) for r in self.source_block_ranges],
        })
        return ChunkRecord(
            id=self.id,
            artifact_id=self.document_id,
            content=self.raw_content,
            metadata=meta,
        )


class StructuralChunker:
    """Packs ordered section blocks into deterministic, provenance-preserving chunks."""

    def __init__(self, policy: ChunkPolicy | None = None) -> None:
        self.policy = policy or ChunkPolicy()

    def chunk_document(self, doc: Document) -> Tuple[ProvenanceChunk, ...]:
        chunks: List[ProvenanceChunk] = []
        for sec in sorted(doc.sections, key=lambda s: s.order):
            chunks.extend(self._chunk_section(doc, sec))
        return tuple(chunks)

    def _chunk_section(self, doc: Document, sec: Section) -> List[ProvenanceChunk]:
        buf_texts: List[str] = []
        buf_bids: List[str] = []
        buf_kinds: List[str] = []
        buf_ranges: List[Dict[str, Any]] = []
        out: List[ProvenanceChunk] = []
        chunk_idx = 0

        def flush() -> None:
            nonlocal chunk_idx, buf_texts, buf_bids, buf_kinds, buf_ranges
            raw = self.policy.separator.join(buf_texts).strip()
            if len(raw) >= self.policy.min_chunk_chars:
                cid = _deterministic_chunk_id(doc.id, sec.id, chunk_idx, raw)
                rec = ChunkRecord(
                    id=cid,
                    artifact_id=doc.id,
                    content=raw,
                    metadata={"section_id": sec.id, "section_title": sec.title},
                )
                ctx_text = format_contextualized_text(rec, artifact_title=doc.title)
                out.append(
                    ProvenanceChunk(
                        id=cid,
                        document_id=doc.id,
                        document_title=doc.title,
                        section_id=sec.id,
                        section_title=sec.title,
                        section_order=sec.order,
                        chunk_index=chunk_idx,
                        source_block_ids=tuple(buf_bids),
                        block_kinds=tuple(buf_kinds),
                        raw_content=raw,
                        contextualized_text=ctx_text,
                        source_block_ranges=tuple(buf_ranges),
                        metadata=MappingProxyType({"source_type": doc.source_type}),
                    )
                )
                chunk_idx += 1
            buf_texts = []
            buf_bids = []
            buf_kinds = []
            buf_ranges = []

        for blk in sec.blocks:
            btxt, base_offset = _block_to_text_with_offset(blk)
            if not btxt:
                continue

            # If single block exceeds max_chars, flush buffer then split cleanly on boundaries
            if len(btxt) > self.policy.max_chars:
                if buf_texts:
                    flush()
                for part, rel_start, rel_end in self._split_oversized_with_spans(btxt):
                    buf_texts = [part]
                    buf_bids = [blk.id]
                    buf_kinds = [blk.kind]
                    buf_ranges = [{
                        "block_id": blk.id,
                        "start_offset": base_offset + rel_start,
                        "end_offset": base_offset + rel_end,
                    }]
                    flush()
                continue

            candidate_len = len(self.policy.separator.join(buf_texts + [btxt]))
            if buf_texts and candidate_len > self.policy.max_chars:
                flush()

            buf_texts.append(btxt)
            buf_bids.append(blk.id)
            buf_kinds.append(blk.kind)
            buf_ranges.append({
                "block_id": blk.id,
                "start_offset": base_offset,
                "end_offset": base_offset + len(btxt),
            })

        if buf_texts:
            flush()
        return out

    def _split_oversized_with_spans(self, text: str) -> List[Tuple[str, int, int]]:
        limit = self.policy.max_chars
        parts: List[Tuple[str, int, int]] = []
        n = len(text)
        cursor = 0
        while cursor < n:
            while cursor < n and text[cursor].isspace():
                cursor += 1
            if cursor >= n:
                break
            if n - cursor <= limit:
                part = text[cursor:].rstrip()
                if part:
                    parts.append((part, cursor, cursor + len(part)))
                break
            cut = text.rfind(" ", cursor, cursor + limit + 1)
            if cut <= cursor:
                cut = cursor + limit
            raw_slice = text[cursor:cut]
            part = raw_slice.rstrip()
            if part:
                parts.append((part, cursor, cursor + len(part)))
            cursor = cut
        return parts

    def _split_oversized(self, text: str) -> List[str]:
        return [part for part, _, _ in self._split_oversized_with_spans(text)]
