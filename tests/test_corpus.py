"""Tests for ReadOnlyCorpus and contextualization formatting."""

import hashlib
import json
import sqlite3
import tempfile
import unittest
from pathlib import Path

from graphyra_core.corpus import ChunkRecord, ReadOnlyCorpus, format_contextualized_text


def _sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _create_sample_db(path: Path) -> None:
    with sqlite3.connect(path) as conn:
        conn.executescript(
            """
            CREATE TABLE artifacts (
                id TEXT PRIMARY KEY,
                title TEXT NOT NULL,
                source_type TEXT NOT NULL,
                source TEXT,
                metadata TEXT
            );
            CREATE TABLE chunks (
                id TEXT PRIMARY KEY,
                artifact_id TEXT NOT NULL,
                content TEXT NOT NULL,
                embedding TEXT,
                metadata TEXT
            );
            CREATE TABLE entities (
                id TEXT PRIMARY KEY,
                canonical_name TEXT NOT NULL,
                entity_type TEXT NOT NULL,
                metadata TEXT
            );
            CREATE TABLE aliases (
                entity_id TEXT NOT NULL,
                alias TEXT NOT NULL
            );
            """
        )
        conn.execute(
            "INSERT INTO artifacts VALUES (?, ?, ?, ?, ?)",
            ("ART_1", "Zhongli", "wiki", "fandom", "{}"),
        )
        conn.execute(
            "INSERT INTO chunks VALUES (?, ?, ?, ?, ?)",
            ("CHK_5096", "ART_1", "He is a consultant of the Wangsheng Funeral Parlor.", None, json.dumps({"section_id": "Introduction"})),
        )
        conn.execute(
            "INSERT INTO entities VALUES (?, ?, ?, ?)",
            ("ENT_1", "Beisht (Enemy)", "CONCEPT", "{}"),
        )
        conn.execute("INSERT INTO aliases VALUES (?, ?)", ("ENT_1", "Beisht"))
        conn.commit()


class TestReadOnlyCorpus(unittest.TestCase):
    def test_reads_and_preserves_db_hash(self):
        with tempfile.TemporaryDirectory() as tmp:
            db_path = Path(tmp) / "sample.db"
            _create_sample_db(db_path)
            before_hash = _sha256(db_path)

            corpus = ReadOnlyCorpus(db_path)
            self.assertEqual(corpus.count_artifacts(), 1)
            self.assertEqual(corpus.count_chunks(), 1)
            art = corpus.get_artifact("ART_1")
            self.assertIsNotNone(art)
            self.assertEqual(art.title, "Zhongli")

            chunk = corpus.get_chunk("CHK_5096")
            self.assertIsNotNone(chunk)
            self.assertEqual(chunk.section, "Introduction")
            self.assertEqual(corpus.list_non_canonical_aliases(), [("Beisht", "Beisht (Enemy)")])

            # Confirm read-only URI rejects writes
            with corpus._connect() as ro_conn:
                with self.assertRaises(sqlite3.OperationalError):
                    ro_conn.execute("DELETE FROM chunks")

            self.assertEqual(_sha256(db_path), before_hash)

    def test_format_contextualized_text_convention(self):
        chunk = ChunkRecord("CHK_5096", "ART_1", "Consultant of Wangsheng Funeral Parlor.", {"section_id": "Introduction"})
        ctx = format_contextualized_text(chunk, artifact_title="Zhongli")
        self.assertEqual(ctx, "[Page: Zhongli | Section: Introduction]\nConsultant of Wangsheng Funeral Parlor.")
        # Idempotent if already prefixed
        already = ChunkRecord("CHK_X", "ART_1", ctx, {"section_id": "Introduction"})
        self.assertEqual(format_contextualized_text(already, "Zhongli"), ctx)


if __name__ == "__main__":
    unittest.main()
