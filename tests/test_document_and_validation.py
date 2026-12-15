"""Tests for canonical Document, Section, Block immutability and validation."""

import unittest
from dataclasses import FrozenInstanceError

from graphyra_core.document import Block, BlockKind, Document, Section
from graphyra_core.validation import DocumentValidationError, validate_document


class TestCanonicalDocument(unittest.TestCase):
    def test_valid_construction_and_immutability(self):
        b1 = Block(id="blk_1", kind=BlockKind.PARAGRAPH, content="Skirk trained Tartaglia.", metadata={"lang": "en"})
        b2 = Block(id="blk_2", kind="custom_callout", content="Unknown block kind preserved.")
        sec = Section(id="sec_intro", title="Introduction", blocks=(b1, b2), order=0, metadata={"weight": 1})
        doc = Document(id="doc_skirk", title="Skirk", source_type="wiki", sections=(sec,), metadata={"region": "Abyss"})

        validate_document(doc)
        self.assertEqual(doc.sections[0].blocks[1].kind, "custom_callout")
        with self.assertRaises(FrozenInstanceError):
            doc.title = "Mutated"  # type: ignore[misc]
        with self.assertRaises(TypeError):
            doc.metadata["region"] = "Mutated"  # type: ignore[index]

    def test_validation_rejects_invalid_fields(self):
        bad_id = Document(id=" ", title="T", source_type="wiki")
        with self.assertRaises(DocumentValidationError):
            validate_document(bad_id)

        dup_sec = Document(
            id="d1", title="T", source_type="wiki",
            sections=(Section(id="s1", title="A", order=0), Section(id="s1", title="B", order=1)),
        )
        with self.assertRaises(DocumentValidationError) as ctx:
            validate_document(dup_sec)
        self.assertIn("duplicate section id", str(ctx.exception))

        dup_order = Document(
            id="d1", title="T", source_type="wiki",
            sections=(Section(id="s1", title="A", order=0), Section(id="s2", title="B", order=0)),
        )
        with self.assertRaises(DocumentValidationError):
            validate_document(dup_order)

        none_content = Document(
            id="d1", title="T", source_type="wiki",
            sections=(Section(id="s1", title="A", order=0, blocks=(Block(id="b1", kind="paragraph", content=None),)),),
        )
        with self.assertRaises(DocumentValidationError):
            validate_document(none_content)


if __name__ == "__main__":
    unittest.main()
