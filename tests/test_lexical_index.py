"""Tests for ContextualizedFTS5Index and deterministic alias expansion."""

import hashlib
import json
import sqlite3
import tempfile
import unittest
from pathlib import Path

from graphyra_core.corpus import ReadOnlyCorpus
from graphyra_core.lexical_index import (
    VERIFIED_CORPUS_ALIASES,
    ContextualizedFTS5Index,
    expand_query_with_aliases,
)


def _create_test_db(path: Path) -> None:
    with sqlite3.connect(path) as conn:
        conn.executescript(
            """
            CREATE TABLE artifacts (id TEXT PRIMARY KEY, title TEXT NOT NULL, source_type TEXT NOT NULL, source TEXT, metadata TEXT);
            CREATE TABLE chunks (id TEXT PRIMARY KEY, artifact_id TEXT NOT NULL, content TEXT NOT NULL, embedding TEXT, metadata TEXT);
            CREATE TABLE entities (id TEXT PRIMARY KEY, canonical_name TEXT NOT NULL, entity_type TEXT NOT NULL, metadata TEXT);
            CREATE TABLE aliases (entity_id TEXT NOT NULL, alias TEXT NOT NULL);
            """
        )
        conn.executemany(
            "INSERT INTO artifacts VALUES (?, ?, 'wiki', 'fandom', '{}')",
            [("ART_ZL", "Zhongli"), ("ART_EI", "Ei")],
        )
        conn.executemany(
            "INSERT INTO chunks VALUES (?, ?, ?, NULL, ?)",
            [
                ("CHK_5096", "ART_ZL", "A consultant of the Wangsheng Funeral Parlor.", json.dumps({"section_id": "Introduction"})),
                ("CHK_001", "ART_EI", "Raiden Ei is the God of Eternity and Electro Archon.", json.dumps({"section_id": "Introduction"})),
                ("CHK_003", "ART_EI", "Ei and Makoto were twin gods; Makoto ruled under the name Baal.", json.dumps({"section_id": "Introduction"})),
            ],
        )
        conn.commit()


class TestLexicalIndex(unittest.TestCase):
    def test_contextualized_fts5_determinism_and_page_title_hit(self):
        with tempfile.TemporaryDirectory() as tmp:
            db_path = Path(tmp) / "corpus.db"
            fts_path = Path(tmp) / "fts.db"
            _create_test_db(db_path)
            before = hashlib.sha256(db_path.read_bytes()).hexdigest()

            corpus = ReadOnlyCorpus(db_path)
            fts = ContextualizedFTS5Index(fts_path)
            n = fts.build_from_corpus(corpus, contextualize=True)
            self.assertEqual(n, 3)

            # Query names 'Zhongli' + 'Wangsheng Funeral Parlor', which requires Page: Zhongli context
            hits1 = fts.search("Zhongli Wangsheng Funeral Parlor", top_k=5)
            hits2 = fts.search("Zhongli Wangsheng Funeral Parlor", top_k=5)
            self.assertEqual(hits1, hits2)
            self.assertEqual(hits1[0].chunk_id, "CHK_5096")
            self.assertEqual(hashlib.sha256(db_path.read_bytes()).hexdigest(), before)

    def test_alias_expansion_traceability_and_distinction(self):
        q = "Who is Beelzebul, and what was her relationship to Baal?"
        exp_q, matched = expand_query_with_aliases(q, VERIFIED_CORPUS_ALIASES)
        self.assertIn("Ei", exp_q)
        self.assertIn("Makoto", exp_q)
        self.assertEqual([(m.alias, m.canonical, m.source) for m in matched], [
            ("Beelzebul", "Ei", "CHK_001"),
            ("Baal", "Makoto", "CHK_003"),
        ])

    def test_search_with_aliases_fuses_deterministically(self):
        with tempfile.TemporaryDirectory() as tmp:
            db_path = Path(tmp) / "corpus.db"
            fts_path = Path(tmp) / "fts.db"
            _create_test_db(db_path)
            fts = ContextualizedFTS5Index(fts_path)
            fts.build_from_corpus(ReadOnlyCorpus(db_path), contextualize=True)

            hits, matched = fts.search_with_aliases("Who is Beelzebul, and what was her relationship to Baal?", top_k=5)
            self.assertEqual(len(matched), 2)
            self.assertTrue(any(h.chunk_id == "CHK_003" for h in hits))
            self.assertTrue(any("alias_expanded" in h.matched_via for h in hits))


if __name__ == "__main__":
    unittest.main()
