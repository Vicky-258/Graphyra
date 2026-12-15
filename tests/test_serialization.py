"""Tests for deterministic, versioned Document serialization."""

import unittest

from graphyra_core.document import Block, BlockKind, Document, Section
from graphyra_core.serialization import (
    SCHEMA_VERSION,
    UnsupportedSchemaVersionError,
    document_from_dict,
    document_from_json,
    document_to_json,
)


class TestSerialization(unittest.TestCase):
    def test_round_trip_and_determinism(self):
        b1 = Block(id="b1", kind=BlockKind.PARAGRAPH, content="Hello", metadata={"b": 2, "a": 1})
        b2 = Block(id="b2", kind="dialogue_box", content={"speaker": "Paimon", "line": "Hi"})
        s1 = Section(id="s1", title="Intro", blocks=(b1,), order=1)
        s0 = Section(id="s0", title="Header", blocks=(b2,), order=0)
        doc = Document(id="doc1", title="Test", source_type="wiki", sections=(s1, s0), metadata={"z": 9, "a": 0})

        j1 = document_to_json(doc)
        j2 = document_to_json(doc)
        self.assertEqual(j1, j2)

        restored = document_from_json(j1)
        # Sorted by section.order during serialization
        self.assertEqual([s.id for s in restored.sections], ["s0", "s1"])
        self.assertEqual(restored.sections[0].blocks[0].kind, "dialogue_box")
        self.assertEqual(restored.sections[0].blocks[0].content, {"line": "Hi", "speaker": "Paimon"})
        self.assertEqual(dict(restored.metadata), {"a": 0, "z": 9})

    def test_rejects_unsupported_schema_version(self):
        payload = {"schema_version": "99.0", "id": "d1", "title": "T", "source_type": "wiki", "sections": []}
        with self.assertRaises(UnsupportedSchemaVersionError):
            document_from_dict(payload)
        self.assertEqual(SCHEMA_VERSION, "1.0")


if __name__ == "__main__":
    unittest.main()
