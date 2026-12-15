"""Read-only SQLite corpus reader and contextualization formatter."""

from __future__ import annotations

import json
import os
import sqlite3
from dataclasses import dataclass
from pathlib import Path
from typing import Dict, List, Optional, Tuple


@dataclass(frozen=True)
class ArtifactRecord:
    id: str
    title: str
    source_type: str
    source: Optional[str]
    metadata: Dict[str, object]


@dataclass(frozen=True)
class ChunkRecord:
    id: str
    artifact_id: str
    content: str
    metadata: Dict[str, object]

    @property
    def section(self) -> Optional[str]:
        val = self.metadata.get("section_title") or self.metadata.get("section_id")
        return str(val).strip() if val and str(val).strip() else None


@dataclass(frozen=True)
class BlockChunkMatch:
    chunk_id: str
    artifact_id: str
    block_id: str
    mapping_precision: str
    chunk_block_start: Optional[int] = None
    chunk_block_end: Optional[int] = None
    overlap_start: Optional[int] = None
    overlap_end: Optional[int] = None


@dataclass(frozen=True)
class BlockChunkLookupResult:
    artifact_id: str
    block_id: str
    mapping_status: str
    matches: Tuple[BlockChunkMatch, ...] = ()
    start_offset: Optional[int] = None
    end_offset: Optional[int] = None


def _parse_json(raw: Optional[str]) -> Dict[str, object]:
    if not raw:
        return {}
    try:
        parsed = json.loads(raw)
        return parsed if isinstance(parsed, dict) else {}
    except json.JSONDecodeError:
        return {}


def format_contextualized_text(chunk: ChunkRecord, artifact_title: Optional[str] = None) -> str:
    """
    Format a chunk with '[Page: <title> | Section: <section>]' context without mutating content.
    Reproduces the verified contextualization convention from legacy contextualize.py.
    """
    content = chunk.content or ""
    if content.startswith("[Page:"):
        return content

    parts: List[str] = []
    if artifact_title and str(artifact_title).strip():
        parts.append(f"Page: {str(artifact_title).strip()}")
    if chunk.section:
        parts.append(f"Section: {chunk.section}")

    if not parts:
        return content

    header = "[" + " | ".join(parts) + "]"
    return f"{header}\n{content}" if content else header


class ReadOnlyCorpus:
    """Strict SQLite read-only URI reader for Graphyra corpus databases."""

    def __init__(self, db_path: str | os.PathLike[str]) -> None:
        resolved = Path(db_path).resolve()
        if not resolved.exists():
            raise FileNotFoundError(f"Corpus database not found: {resolved}")
        self.db_path = resolved
        self._uri = f"file:{resolved}?mode=ro"

    def _connect(self) -> sqlite3.Connection:
        return sqlite3.connect(self._uri, uri=True)

    def count_artifacts(self) -> int:
        with self._connect() as conn:
            return int(conn.execute("SELECT COUNT(*) FROM artifacts").fetchone()[0])

    def count_chunks(self) -> int:
        with self._connect() as conn:
            return int(conn.execute("SELECT COUNT(*) FROM chunks").fetchone()[0])

    def get_artifact(self, artifact_id: str) -> Optional[ArtifactRecord]:
        with self._connect() as conn:
            row = conn.execute(
                "SELECT id, title, source_type, source, metadata FROM artifacts WHERE id = ?",
                (artifact_id,),
            ).fetchone()
        if not row:
            return None
        return ArtifactRecord(row[0], row[1], row[2], row[3], _parse_json(row[4]))

    def list_artifacts(self) -> List[ArtifactRecord]:
        with self._connect() as conn:
            rows = conn.execute(
                "SELECT id, title, source_type, source, metadata FROM artifacts ORDER BY id"
            ).fetchall()
        return [ArtifactRecord(r[0], r[1], r[2], r[3], _parse_json(r[4])) for r in rows]

    def get_artifact_title_map(self) -> Dict[str, str]:
        with self._connect() as conn:
            rows = conn.execute("SELECT id, title FROM artifacts").fetchall()
        return {r[0]: r[1] for r in rows}

    def get_chunk(self, chunk_id: str) -> Optional[ChunkRecord]:
        with self._connect() as conn:
            row = conn.execute(
                "SELECT id, artifact_id, content, metadata FROM chunks WHERE id = ?",
                (chunk_id,),
            ).fetchone()
        if not row:
            return None
        return ChunkRecord(row[0], row[1], row[2], _parse_json(row[3]))

    def list_chunks(self) -> List[ChunkRecord]:
        with self._connect() as conn:
            rows = conn.execute(
                "SELECT id, artifact_id, content, metadata FROM chunks ORDER BY id"
            ).fetchall()
        return [ChunkRecord(r[0], r[1], r[2], _parse_json(r[3])) for r in rows]

    def list_non_canonical_aliases(self) -> List[Tuple[str, str]]:
        """Return (alias, canonical_name) pairs from the DB where alias differs from canonical_name."""
        with self._connect() as conn:
            rows = conn.execute(
                """
                SELECT a.alias, e.canonical_name
                FROM aliases a
                JOIN entities e ON a.entity_id = e.id
                WHERE LOWER(TRIM(a.alias)) != LOWER(TRIM(e.canonical_name))
                ORDER BY e.id, a.alias
                """
            ).fetchall()
        return [(r[0], r[1]) for r in rows]

    def _list_chunks_for_artifact(self, artifact_id: str) -> List[ChunkRecord]:
        with self._connect() as conn:
            rows = conn.execute(
                "SELECT id, artifact_id, content, metadata FROM chunks WHERE artifact_id = ? ORDER BY id ASC",
                (artifact_id,),
            ).fetchall()
        return [ChunkRecord(r[0], r[1], r[2], _parse_json(r[3])) for r in rows]

    @staticmethod
    def _chunk_references_block(chunk: ChunkRecord, block_id: str) -> bool:
        sb_ids = chunk.metadata.get("source_block_ids")
        if isinstance(sb_ids, list) and block_id in sb_ids:
            return True
        if chunk.metadata.get("block_id") == block_id:
            return True
        return False

    @staticmethod
    def _extract_block_ranges(chunk: ChunkRecord, block_id: str) -> List[Tuple[int, int]]:
        raw_ranges = chunk.metadata.get("source_block_ranges")
        if not isinstance(raw_ranges, list):
            return []
        ranges: List[Tuple[int, int]] = []
        for entry in raw_ranges:
            if not isinstance(entry, dict) or entry.get("block_id") != block_id:
                continue
            s = entry.get("start_offset")
            e = entry.get("end_offset")
            if (
                not isinstance(s, bool)
                and not isinstance(e, bool)
                and isinstance(s, int)
                and isinstance(e, int)
                and s >= 0
                and e > s
            ):
                ranges.append((s, e))
        return ranges

    def find_chunks_for_block(self, artifact_id: str, block_id: str) -> Tuple[BlockChunkMatch, ...]:
        """Deterministically return chunks referencing (artifact_id, block_id), with exact ranges when available."""
        if not artifact_id or not block_id:
            return ()
        matches: List[BlockChunkMatch] = []
        for chunk in self._list_chunks_for_artifact(artifact_id):
            ranges = self._extract_block_ranges(chunk, block_id)
            if ranges:
                for cs, ce in ranges:
                    matches.append(
                        BlockChunkMatch(
                            chunk_id=chunk.id,
                            artifact_id=artifact_id,
                            block_id=block_id,
                            mapping_precision="exact_span",
                            chunk_block_start=cs,
                            chunk_block_end=ce,
                        )
                    )
            elif self._chunk_references_block(chunk, block_id):
                matches.append(
                    BlockChunkMatch(
                        chunk_id=chunk.id,
                        artifact_id=artifact_id,
                        block_id=block_id,
                        mapping_precision="block_only",
                    )
                )
        return tuple(matches)

    def find_chunks_for_block_span(
        self,
        artifact_id: str,
        block_id: str,
        start_offset: int,
        end_offset: int,
    ) -> BlockChunkLookupResult:
        """
        Deterministically map [start_offset, end_offset) in (artifact_id, block_id) to overlapping chunk(s).
        Distinguishes 'exact_span', 'block_only' (legacy records lacking offsets), and 'unavailable'.
        """
        if isinstance(start_offset, bool) or not isinstance(start_offset, int) or start_offset < 0:
            raise ValueError(f"start_offset must be a non-negative int (got {start_offset!r}).")
        if isinstance(end_offset, bool) or not isinstance(end_offset, int) or end_offset <= start_offset:
            raise ValueError(f"end_offset ({end_offset!r}) must be > start_offset ({start_offset!r}).")
        if not artifact_id or not block_id:
            return BlockChunkLookupResult(
                artifact_id=artifact_id,
                block_id=block_id,
                mapping_status="unavailable",
                start_offset=start_offset,
                end_offset=end_offset,
            )

        exact_matches: List[BlockChunkMatch] = []
        block_only_matches: List[BlockChunkMatch] = []
        saw_any_exact_range_for_block = False

        for chunk in self._list_chunks_for_artifact(artifact_id):
            ranges = self._extract_block_ranges(chunk, block_id)
            if ranges:
                saw_any_exact_range_for_block = True
                for cs, ce in ranges:
                    if cs < end_offset and start_offset < ce:
                        exact_matches.append(
                            BlockChunkMatch(
                                chunk_id=chunk.id,
                                artifact_id=artifact_id,
                                block_id=block_id,
                                mapping_precision="exact_span",
                                chunk_block_start=cs,
                                chunk_block_end=ce,
                                overlap_start=max(start_offset, cs),
                                overlap_end=min(end_offset, ce),
                            )
                        )
            elif self._chunk_references_block(chunk, block_id):
                block_only_matches.append(
                    BlockChunkMatch(
                        chunk_id=chunk.id,
                        artifact_id=artifact_id,
                        block_id=block_id,
                        mapping_precision="block_only",
                    )
                )

        if exact_matches:
            return BlockChunkLookupResult(
                artifact_id=artifact_id,
                block_id=block_id,
                mapping_status="exact_span",
                matches=tuple(exact_matches),
                start_offset=start_offset,
                end_offset=end_offset,
            )
        if not saw_any_exact_range_for_block and block_only_matches:
            return BlockChunkLookupResult(
                artifact_id=artifact_id,
                block_id=block_id,
                mapping_status="block_only",
                matches=tuple(block_only_matches),
                start_offset=start_offset,
                end_offset=end_offset,
            )
        return BlockChunkLookupResult(
            artifact_id=artifact_id,
            block_id=block_id,
            mapping_status="unavailable",
            matches=(),
            start_offset=start_offset,
            end_offset=end_offset,
        )
