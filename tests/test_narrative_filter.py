"""Tests for source-type-configurable NarrativeFilter."""

import unittest

from graphyra_core.document import Block, BlockKind, Document, Section
from graphyra_core.narrative_filter import NarrativeFilter, SourceFilterRule


class TestNarrativeFilter(unittest.TestCase):
    def _sample_doc(self, source_type: str) -> Document:
        return Document(
            id=f"doc_{source_type}",
            title="Test Doc",
            source_type=source_type,
            sections=(
                Section(
                    id="Introduction",
                    title="Introduction",
                    order=0,
                    blocks=(
                        Block(id="b_info", kind=BlockKind.INFOBOX, content={"title": "Test"}),
                        Block(id="b_para", kind=BlockKind.PARAGRAPH, content="Core narrative fact."),
                        Block(id="b_tbl", kind=BlockKind.TABLE, content="| Role | Name |\n| Founder | Rene |"),
                    ),
                ),
                Section(
                    id="Stats",
                    title="Stats",
                    order=1,
                    blocks=(Block(id="b_stat", kind=BlockKind.TABLE, content="| Level | HP |"),),
                ),
            ),
        )

    def test_wiki_excludes_stats_and_infobox_but_keeps_narrative_table(self):
        nf = NarrativeFilter()
        raw = self._sample_doc("wiki")
        res = nf.apply(raw)

        # Original document untouched
        self.assertEqual(len(raw.sections), 2)
        # Filtered document drops Stats & infobox, keeps Introduction + paragraph + factual table
        self.assertEqual([s.id for s in res.document.sections], ["Introduction"])
        kept_ids = [b.id for b in res.document.sections[0].blocks]
        self.assertEqual(kept_ids, ["b_para", "b_tbl"])

    def test_source_type_config_keeps_stats_for_financial_report(self):
        nf = NarrativeFilter(
            rules_by_source_type={
                "wiki": NarrativeFilter().get_rule("wiki"),
                "financial_report": SourceFilterRule(excluded_sections=frozenset({"appendix"})),
            }
        )
        res = nf.apply(self._sample_doc("financial_report"))
        self.assertEqual([s.id for s in res.document.sections], ["Introduction", "Stats"])


if __name__ == "__main__":
    unittest.main()
