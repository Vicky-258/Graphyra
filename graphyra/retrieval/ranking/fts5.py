import re
import sqlite3
from typing import Dict, List, Optional
from graphyra.models.chunk import Chunk
from graphyra.semantic.index import SearchResult

_STOPWORDS = {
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
}


class FTS5LexicalIndex:
    """
    Isolated corpus-wide BM25 lexical index backed by SQLite FTS5.
    Does not mutate source chunk tables or embedding databases.
    """

    def __init__(self, db_path: str):
        self.db_path = db_path
        self._initialize_db()

    def _initialize_db(self) -> None:
        conn = sqlite3.connect(self.db_path)
        try:
            conn.execute(
                "CREATE VIRTUAL TABLE IF NOT EXISTS chunks_fts USING fts5(chunk_id UNINDEXED, content, tokenize='porter unicode61')"
            )
            conn.execute(
                "CREATE TABLE IF NOT EXISTS fts_metadata (key TEXT PRIMARY KEY, value TEXT NOT NULL)"
            )
            conn.commit()
        finally:
            conn.close()

    def build_index(
        self,
        chunks: List[Chunk],
        title_map: Optional[Dict[str, str]] = None,
        contextualize: bool = False,
    ) -> int:
        from graphyra.semantic.contextualize import format_contextualized_chunk

        seen = set()
        rows = []
        for c in chunks:
            if not c.id or c.id in seen:
                continue
            seen.add(c.id)
            if contextualize:
                title = title_map.get(c.artifact_id) if title_map else None
                text = format_contextualized_chunk(c, title)
            else:
                text = c.content or ""
            rows.append((c.id, text))

        conn = sqlite3.connect(self.db_path)
        try:
            conn.execute("DELETE FROM chunks_fts")
            conn.executemany("INSERT INTO chunks_fts (chunk_id, content) VALUES (?, ?)", rows)
            conn.execute("INSERT OR REPLACE INTO fts_metadata (key, value) VALUES ('contextualized', ?)", (str(contextualize),))
            conn.execute("INSERT OR REPLACE INTO fts_metadata (key, value) VALUES ('doc_count', ?)", (str(len(rows)),))
            conn.commit()
        finally:
            conn.close()
        return len(rows)

    def _build_fts_query(self, query: str) -> str:
        tokens = re.findall(r"[^\W_]+", (query or "").lower(), re.UNICODE)
        if not tokens:
            return ""
        filtered = [t for t in tokens if t not in _STOPWORDS]
        terms = filtered if filtered else tokens
        # Deduplicate while preserving order; quote each token for FTS5 safety
        unique_terms = list(dict.fromkeys(terms))
        return " OR ".join(f'"{t}"' for t in unique_terms)

    def search(self, query: str, top_k: int = 50) -> List[SearchResult]:
        if top_k <= 0:
            return []
        fts_query = self._build_fts_query(query)
        if not fts_query:
            return []

        conn = sqlite3.connect(self.db_path)
        try:
            # SQLite FTS5 bm25() returns negative scores where lower (more negative) is better.
            rows = conn.execute(
                """
                SELECT chunk_id, bm25(chunks_fts) AS score
                FROM chunks_fts
                WHERE chunks_fts MATCH ?
                ORDER BY score ASC, chunk_id ASC
                LIMIT ?
                """,
                (fts_query, top_k),
            ).fetchall()
        finally:
            conn.close()

        return [SearchResult(id=r[0], score=float(-r[1])) for r in rows]

    def count(self) -> int:
        conn = sqlite3.connect(self.db_path)
        try:
            row = conn.execute("SELECT COUNT(*) FROM chunks_fts").fetchone()
            return int(row[0]) if row else 0
        finally:
            conn.close()

    def verify_integrity(self) -> str:
        conn = sqlite3.connect(self.db_path)
        try:
            row = conn.execute("PRAGMA integrity_check").fetchone()
            return str(row[0]) if row else "unknown"
        finally:
            conn.close()
