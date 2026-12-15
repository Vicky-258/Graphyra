"""Tests for StructuralChunker and end-to-end Phase 2B corpus construction."""

import tempfile
import unittest
from pathlib import Path

from graphyra_core.chunking import ChunkPolicy, StructuralChunker
from graphyra_core.corpus_builder import build_independent_corpus
from graphyra_core.document import Block, BlockKind, Document, Section
from graphyra_core.lexical_index import ContextualizedFTS5Index


class TestChunkingAndCorpusBuilder(unittest.TestCase):
    def test_deterministic_chunking_and_provenance(self):
        doc = Document(
            id="doc_ei",
            title="Ei",
            source_type="wiki",
            sections=(
                Section(
                    id="Introduction",
                    title="Introduction",
                    order=0,
                    blocks=(
                        Block(id="b1", kind=BlockKind.PARAGRAPH, content="Raiden Ei is the Electro Archon."),
                        Block(id="b2", kind=BlockKind.PARAGRAPH, content="Makoto was her twin."),
                    ),
                ),
            ),
        )
        chunker = StructuralChunker(ChunkPolicy(max_chars=45))
        c1 = chunker.chunk_document(doc)
        c2 = chunker.chunk_document(doc)
        self.assertEqual(c1, c2)
        self.assertEqual(len(c1), 2)
        self.assertEqual(c1[0].source_block_ids, ("b1",))
        self.assertEqual(c1[0].section_id, "Introduction")
        self.assertFalse(c1[0].raw_content.startswith("[Page:"))
        self.assertTrue(c1[0].contextualized_text.startswith("[Page: Ei | Section: Introduction]\n"))

    def test_end_to_end_corpus_and_contextualized_fts_build(self):
        doc = Document(
            id="doc_zl",
            title="Zhongli",
            source_type="wiki",
            sections=(
                Section(
                    id="Introduction",
                    title="Introduction",
                    order=0,
                    blocks=(
                        Block(id="b_info", kind=BlockKind.INFOBOX, content={"title": "Zhongli"}),
                        Block(id="b_p", kind=BlockKind.PARAGRAPH, content="Consultant of Wangsheng Funeral Parlor."),
                    ),
                ),
                Section(
                    id="Stats",
                    title="Stats",
                    order=1,
                    blocks=(Block(id="b_s", kind=BlockKind.TABLE, content="| Lv | ATK |"),),
                ),
            ),
        )
        with tempfile.TemporaryDirectory() as tmp:
            cdb = Path(tmp) / "corpus.db"
            fdb = Path(tmp) / "fts.db"
            report = build_independent_corpus([doc], cdb, fdb)
            self.assertEqual(report.documents_ingested, 1)
            self.assertEqual(report.chunks_stored, 1)
            self.assertEqual(report.fts_indexed, 1)

            fts = ContextualizedFTS5Index(fdb)
            hits, _ = fts.search_with_aliases("Zhongli Wangsheng Funeral Parlor", top_k=5)
            self.assertEqual(len(hits), 1)


if __name__ == "__main__":
    unittest.main()
