"""Tests for LegacyKnowledgeDocumentAdapter using structural objects and dicts."""

import unittest
from dataclasses import dataclass, field
from typing import Any, Dict, List

from graphyra_core.adapters.legacy import LegacyKnowledgeDocumentAdapter
from graphyra_core.document import BlockKind


@dataclass
class _FakeContentBlock:
    type: str
    content: Any


@dataclass
class _FakeSection:
    id: str
    title: str
    content_blocks: List[_FakeContentBlock] = field(default_factory=list)


@dataclass
class _FakeKnowledgeDoc:
    id: str
    title: str
    source_type: str
    metadata: Dict[str, Any] = field(default_factory=dict)
    sections: List[_FakeSection] = field(default_factory=list)
    references: List[str] = field(default_factory=lambda: ["ignored_ref"])
    ingestion_directives: str = "CREATE"


class TestLegacyAdapter(unittest.TestCase):
    def test_adapts_knowledgedocument_shaped_object(self):
        legacy_obj = _FakeKnowledgeDoc(
            id="genshin:Skirk",
            title="Skirk",
            source_type="wiki",
            metadata={"url": "https://example.invalid"},
            sections=[
                _FakeSection(
                    id="Introduction",
                    title="Introduction",
                    content_blocks=[
                        _FakeContentBlock(type="infobox", content={"title": "Skirk"}),
                        _FakeContentBlock(type="text", content="Skirk was Tartaglia's master."),
                        _FakeContentBlock(type="custom_lore_box", content="Preserved unknown kind."),
                    ],
                )
            ],
        )
        doc = LegacyKnowledgeDocumentAdapter().adapt(legacy_obj)
        self.assertEqual(doc.id, "genshin:Skirk")
        self.assertEqual(len(doc.sections), 1)
        blocks = doc.sections[0].blocks
        self.assertEqual(blocks[0].kind, BlockKind.INFOBOX)
        self.assertEqual(blocks[1].kind, BlockKind.PARAGRAPH)
        self.assertEqual(blocks[2].kind, "custom_lore_box")

    def test_adapts_dictionary_payload(self):
        payload = {
            "id": "doc_dict",
            "title": "Pari",
            "source_type": "markdown",
            "sections": [
                {
                    "id": "Overview",
                    "title": "Overview",
                    "order": 0,
                    "content_blocks": [
                        {"type": "bullet_list", "content": ["Sorush", "Mihir"]},
                        {"type": "blockquote", "content": "Combined Khvarena with Amrita."},
                    ],
                }
            ],
            "references": ["ignored"],
            "ingestion_directives": {"entity_strategy": "CREATE"},
        }
        doc = LegacyKnowledgeDocumentAdapter().adapt(payload)
        self.assertEqual(doc.sections[0].blocks[0].kind, BlockKind.LIST)
        self.assertEqual(doc.sections[0].blocks[1].kind, BlockKind.QUOTE)


if __name__ == "__main__":
    unittest.main()
