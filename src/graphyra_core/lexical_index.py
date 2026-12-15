"""Contextualized SQLite FTS5 BM25 lexical index and deterministic alias expansion."""

from __future__ import annotations

import os
import re
import sqlite3
from dataclasses import dataclass
from pathlib import Path
from typing import Dict, Iterable, List, Optional, Sequence, Tuple

from graphyra_core.corpus import ChunkRecord, ReadOnlyCorpus, format_contextualized_text

_STOPWORDS = frozenset({
    "a", "about", "above", "after", "again", "against", "all", "am", "an", "and", "any", "are",
    "as", "at", "be", "because", "been", "before", "being", "below", "between", "both", "but", "by",
    "can", "could", "did", "do", "does", "doing", "down", "during", "each", "few", "for", "from",
    "further", "had", "has", "have", "having", "he", "her", "here", "hers", "herself", "him",
    "himself", "his", "how", "i", "if", "in", "into", "is", "it", "its", "itself", "me", "more",
    "most", "my", "myself", "no", "nor", "not", "of", "off", "on", "once", "only", "or", "other",
    "ought", "our", "ours", "ourselves", "out", "over", "own", "same", "she", "should", "so",
    "some", "such", "than", "that", "the", "their", "theirs", "them", "themselves", "then",
    "there", "these", "they", "this", "those", "through", "to", "too", "under", "until", "up",
    "very", "was", "we", "were", "what", "when", "where", "which", "while", "who", "whom", "why",
    "with", "would", "you", "your", "yours", "yourself", "yourselves", "tell", "explain",
})


@dataclass(frozen=True)
class AliasEntry:
    alias: str
    canonical: str
    source: str
    rationale: str


# Verified benchmark-grounded deterministic alias entries (D1.6.3)
VERIFIED_CORPUS_ALIASES: Tuple[AliasEntry, ...] = (
    AliasEntry("Beelzebul", "Ei", "CHK_001", "Deterministic divine-name identity for Raiden Ei."),
    AliasEntry("Rex Lapis", "Zhongli", "CHK_5096", "Canonical archon title for Zhongli."),
    AliasEntry("Goddess of Flowers", "Nabu Malikata", "CHK_12670", "Canonical title for Nabu Malikata."),
    AliasEntry("Baal", "Makoto", "CHK_003", "Distinct entity: Baal originally named Makoto, not Ei."),
    AliasEntry("Makoto", "Makoto", "CHK_003", "Distinct entity preserved separately from Ei."),
)


@dataclass(frozen=True)
class LexicalHit:
    chunk_id: str
    score: float
    rank: int
    matched_via: Tuple[str, ...] = ("original",)


def expand_query_with_aliases(
    query: str,
    aliases: Sequence[AliasEntry] = VERIFIED_CORPUS_ALIASES,
) -> Tuple[str, List[AliasEntry]]:
    """Deterministically append canonical entity names for recognized aliases without mutating query."""
    matched: List[AliasEntry] = []
    additions: List[str] = []
    q_low = (query or "").lower()
    for entry in aliases:
        if re.search(rf"\b{re.escape(entry.alias)}\b", query or "", flags=re.IGNORECASE):
            matched.append(entry)
            if entry.canonical.lower() not in q_low and entry.canonical not in additions:
                additions.append(entry.canonical)
    expanded = f"{query} {' '.join(additions)}".strip() if additions else (query or "")
    return expanded, matched


class ContextualizedFTS5Index:
    """Isolated SQLite FTS5 BM25 index over contextualized '[Page | Section]' documents."""

    def __init__(self, db_path: str | os.PathLike[str]) -> None:
        self.db_path = Path(db_path)
        self._initialize_db()

    def _initialize_db(self) -> None:
        with sqlite3.connect(self.db_path) as conn:
            conn.execute(
                "CREATE VIRTUAL TABLE IF NOT EXISTS chunks_fts USING fts5(chunk_id UNINDEXED, content, tokenize='porter unicode61')"
            )
            conn.execute(
                "CREATE TABLE IF NOT EXISTS fts_metadata (key TEXT PRIMARY KEY, value TEXT NOT NULL)"
            )
            conn.commit()

    def build(
        self,
        chunks: Iterable[ChunkRecord],
        title_map: Optional[Dict[str, str]] = None,
        contextualize: bool = True,
    ) -> int:
        seen = set()
        rows: List[Tuple[str, str]] = []
        for chunk in chunks:
            if not chunk.id or chunk.id in seen:
                continue
            seen.add(chunk.id)
            title = title_map.get(chunk.artifact_id) if title_map else None
            text = format_contextualized_text(chunk, title) if contextualize else (chunk.content or "")
            rows.append((chunk.id, text))

        with sqlite3.connect(self.db_path) as conn:
            conn.execute("DELETE FROM chunks_fts")
            conn.executemany("INSERT INTO chunks_fts (chunk_id, content) VALUES (?, ?)", rows)
            conn.execute("INSERT OR REPLACE INTO fts_metadata (key, value) VALUES ('contextualized', ?)", (str(contextualize),))
            conn.execute("INSERT OR REPLACE INTO fts_metadata (key, value) VALUES ('doc_count', ?)", (str(len(rows)),))
            conn.commit()
        return len(rows)

    def build_from_corpus(self, corpus: ReadOnlyCorpus, contextualize: bool = True) -> int:
        return self.build(corpus.list_chunks(), title_map=corpus.get_artifact_title_map(), contextualize=contextualize)

    @staticmethod
    def build_fts_query(query: str) -> str:
        tokens = re.findall(r"[^\W_]+", (query or "").lower(), re.UNICODE)
        if not tokens:
            return ""
        filtered = [t for t in tokens if t not in _STOPWORDS]
        terms = filtered if filtered else tokens
        unique_terms = list(dict.fromkeys(terms))
        return " OR ".join(f'"{t}"' for t in unique_terms)

    def search(self, query: str, top_k: int = 50) -> List[LexicalHit]:
        if top_k <= 0:
            return []
        fts_query = self.build_fts_query(query)
        if not fts_query:
            return []
        with sqlite3.connect(self.db_path) as conn:
            rows = conn.execute(
                """
                SELECT chunk_id, -bm25(chunks_fts) AS score
                FROM chunks_fts
                WHERE chunks_fts MATCH ?
                ORDER BY score DESC, chunk_id ASC
                LIMIT ?
                """,
                (fts_query, top_k),
            ).fetchall()
        return [LexicalHit(chunk_id=r[0], score=float(r[1]), rank=i, matched_via=("original",)) for i, r in enumerate(rows, 1)]

    def search_with_aliases(
        self,
        query: str,
        top_k: int = 50,
        aliases: Sequence[AliasEntry] = VERIFIED_CORPUS_ALIASES,
        rrf_k: int = 60,
    ) -> Tuple[List[LexicalHit], List[AliasEntry]]:
        """
        Retrieve original query and alias-expanded query independently, then fuse via RRF(k=60).
        If no alias matches, returns original search results directly without overhead.
        """
        expanded_q, matched = expand_query_with_aliases(query, aliases=aliases)
        if top_k <= 0:
            return [], matched
        orig_hits = self.search(query, top_k=top_k)
        if expanded_q == (query or ""):
            return orig_hits, matched

        exp_hits = self.search(expanded_q, top_k=top_k)
        rrf_scores: Dict[str, float] = {}
        via: Dict[str, List[str]] = {}

        for h in orig_hits:
            rrf_scores[h.chunk_id] = rrf_scores.get(h.chunk_id, 0.0) + 1.0 / (rrf_k + h.rank)
            via.setdefault(h.chunk_id, []).append("original")
        for h in exp_hits:
            rrf_scores[h.chunk_id] = rrf_scores.get(h.chunk_id, 0.0) + 1.0 / (rrf_k + h.rank)
            via.setdefault(h.chunk_id, []).append("alias_expanded")

        ordered = sorted(rrf_scores.items(), key=lambda kv: (-kv[1], kv[0]))[:top_k]
        fused = [
            LexicalHit(
                chunk_id=cid,
                score=sc,
                rank=idx,
                matched_via=tuple(dict.fromkeys(via[cid])),
            )
            for idx, (cid, sc) in enumerate(ordered, 1)
        ]
        return fused, matched
