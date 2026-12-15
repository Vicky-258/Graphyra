"""Isolated SQLite corpus store and end-to-end Phase 2B corpus construction pipeline."""

from __future__ import annotations

import json
import os
import sqlite3
from dataclasses import dataclass
from pathlib import Path
from typing import Iterable, List, Optional, Tuple

from graphyra_core.chunking import ProvenanceChunk, StructuralChunker
from graphyra_core.corpus import ReadOnlyCorpus
from graphyra_core.document import Document
from graphyra_core.lexical_index import ContextualizedFTS5Index
from graphyra_core.narrative_filter import FilterDecision, NarrativeFilter
from graphyra_core.validation import validate_document


@dataclass(frozen=True)
class BuildReport:
    documents_ingested: int
    chunks_stored: int
    fts_indexed: int
    decisions: Tuple[FilterDecision, ...]


class CorpusStore:
    """Standalone SQLite store for Graphyra-Core documents and provenance chunks."""

    def __init__(self, db_path: str | os.PathLike[str]) -> None:
        self.db_path = Path(db_path)
        self._init_schema()

    def _init_schema(self) -> None:
        with sqlite3.connect(self.db_path) as conn:
            conn.executescript(
                """
                CREATE TABLE IF NOT EXISTS artifacts (
                    id TEXT PRIMARY KEY,
                    title TEXT NOT NULL,
                    source_type TEXT NOT NULL,
                    source TEXT,
                    metadata TEXT
                );
                CREATE TABLE IF NOT EXISTS chunks (
                    id TEXT PRIMARY KEY,
                    artifact_id TEXT NOT NULL,
                    content TEXT NOT NULL,
                    embedding TEXT,
                    metadata TEXT
                );
                CREATE TABLE IF NOT EXISTS entities (
                    id TEXT PRIMARY KEY,
                    canonical_name TEXT NOT NULL,
                    entity_type TEXT NOT NULL,
                    metadata TEXT
                );
                CREATE TABLE IF NOT EXISTS aliases (
                    entity_id TEXT NOT NULL,
                    alias TEXT NOT NULL
                );
                CREATE INDEX IF NOT EXISTS idx_chunks_artifact ON chunks(artifact_id);
                """
            )
            conn.commit()

    def write_corpus(self, documents: Iterable[Document], chunks: Iterable[ProvenanceChunk]) -> Tuple[int, int]:
        doc_rows = []
        for doc in documents:
            validate_document(doc)
            doc_rows.append((
                doc.id,
                doc.title,
                doc.source_type,
                None,
                json.dumps(dict(doc.metadata), sort_keys=True, ensure_ascii=False),
            ))

        chk_rows = []
        for ch in chunks:
            rec = ch.to_chunk_record()
            chk_rows.append((
                rec.id,
                rec.artifact_id,
                rec.content,
                None,
                json.dumps(dict(rec.metadata), sort_keys=True, ensure_ascii=False),
            ))

        with sqlite3.connect(self.db_path) as conn:
            conn.executemany(
                "INSERT OR REPLACE INTO artifacts (id, title, source_type, source, metadata) VALUES (?, ?, ?, ?, ?)",
                doc_rows,
            )
            conn.executemany(
                "INSERT OR REPLACE INTO chunks (id, artifact_id, content, embedding, metadata) VALUES (?, ?, ?, ?, ?)",
                chk_rows,
            )
            conn.commit()
        return len(doc_rows), len(chk_rows)

    def as_read_only(self) -> ReadOnlyCorpus:
        return ReadOnlyCorpus(self.db_path)


def build_independent_corpus(
    documents: Iterable[Document],
    corpus_db_path: str | os.PathLike[str],
    fts_db_path: str | os.PathLike[str],
    narrative_filter: Optional[NarrativeFilter] = None,
    chunker: Optional[StructuralChunker] = None,
) -> BuildReport:
    """
    End-to-end Phase 2B pipeline:
      Document -> NarrativeFilter -> StructuralChunker -> CorpusStore -> ContextualizedFTS5Index
    """
    nf = narrative_filter or NarrativeFilter()
    sc = chunker or StructuralChunker()

    raw_docs: List[Document] = []
    all_chunks: List[ProvenanceChunk] = []
    all_decisions: List[FilterDecision] = []

    for doc in documents:
        validate_document(doc)
        raw_docs.append(doc)
        filtered = nf.apply(doc)
        all_decisions.extend(filtered.decisions)
        all_chunks.extend(sc.chunk_document(filtered.document))

    store = CorpusStore(corpus_db_path)
    n_docs, n_chks = store.write_corpus(raw_docs, all_chunks)

    fts = ContextualizedFTS5Index(fts_db_path)
    n_fts = fts.build_from_corpus(store.as_read_only(), contextualize=True)

    return BuildReport(
        documents_ingested=n_docs,
        chunks_stored=n_chks,
        fts_indexed=n_fts,
        decisions=tuple(all_decisions),
    )
