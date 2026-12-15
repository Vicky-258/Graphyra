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
