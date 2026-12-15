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
        out: List[ProvenanceChunk] = []
        chunk_idx = 0

        def flush() -> None:
            nonlocal chunk_idx, buf_texts, buf_bids, buf_kinds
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
                        metadata=MappingProxyType({"source_type": doc.source_type}),
                    )
                )
                chunk_idx += 1
            buf_texts = []
            buf_bids = []
            buf_kinds = []

        for blk in sec.blocks:
            btxt = _block_to_text(blk)
            if not btxt:
                continue

            # If single block exceeds max_chars, flush buffer then split cleanly on boundaries
            if len(btxt) > self.policy.max_chars:
                if buf_texts:
                    flush()
                for part in self._split_oversized(btxt):
                    buf_texts = [part]
                    buf_bids = [blk.id]
                    buf_kinds = [blk.kind]
                    flush()
                continue

            candidate_len = len(self.policy.separator.join(buf_texts + [btxt]))
            if buf_texts and candidate_len > self.policy.max_chars:
                flush()

            buf_texts.append(btxt)
            buf_bids.append(blk.id)
            buf_kinds.append(blk.kind)

        if buf_texts:
            flush()
        return out

    def _split_oversized(self, text: str) -> List[str]:
        limit = self.policy.max_chars
        parts: List[str] = []
        remaining = text.strip()
        while len(remaining) > limit:
            cut = remaining.rfind(" ", 0, limit + 1)
            if cut <= 0:
                cut = limit
            parts.append(remaining[:cut].strip())
            remaining = remaining[cut:].strip()
        if remaining:
            parts.append(remaining)
        return parts
