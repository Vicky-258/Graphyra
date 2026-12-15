"""Configurable, source-type-aware narrative filtering for Graphyra-Core Documents."""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Dict, FrozenSet, List, Mapping, Optional, Tuple

from graphyra_core.document import Block, BlockKind, Document, Section


@dataclass(frozen=True)
class SourceFilterRule:
    """Explicit filtering policy for a single source_type."""

    excluded_sections: FrozenSet[str] = frozenset()
    included_sections: Optional[FrozenSet[str]] = None
    excluded_block_kinds: FrozenSet[str] = frozenset()
    keep_tables_in_included_sections: bool = True

    def is_section_allowed(self, section: Section) -> Tuple[bool, str]:
        sec_title = (section.title or "").strip().lower()
        sec_id = (section.id or "").strip().lower()
        norm_title = re.sub(r"[\s_]+", "_", sec_title)
        norm_id = re.sub(r"[\s_]+", "_", sec_id)

        if self.included_sections is not None:
            inc = {re.sub(r"[\s_]+", "_", s.lower()) for s in self.included_sections}
            if norm_title not in inc and norm_id not in inc:
                return False, "section_not_in_allowlist"

        exc = {re.sub(r"[\s_]+", "_", s.lower()) for s in self.excluded_sections}
        if norm_title in exc or norm_id in exc:
            return False, "section_excluded_by_policy"
        return True, "included"

    def is_block_allowed(self, block: Block) -> Tuple[bool, str]:
        kind = (block.kind or "").strip().lower()
        if kind == BlockKind.TABLE and self.keep_tables_in_included_sections:
            return True, "table_retained_by_policy"
        if kind in {k.lower() for k in self.excluded_block_kinds}:
            return False, f"block_kind_excluded:{kind}"
        return True, "included"


DEFAULT_WIKI_RULE = SourceFilterRule(
    excluded_sections=frozenset({
        "talents", "ascensions_and_stats", "stats", "other_languages",
        "change_history", "character_event_wishes", "chronicled_wishes",
        "constellation", "constellations", "soundtracks", "craft_usage",
        "gameplay_notes", "atk_scaling_talents", "phase_2",
    }),
    excluded_block_kinds=frozenset({BlockKind.INFOBOX}),
    keep_tables_in_included_sections=True,
)


@dataclass(frozen=True)
class FilterDecision:
    section_id: str
    block_id: Optional[str]
    kept: bool
    reason: str


@dataclass(frozen=True)
class FilteredDocument:
    document: Document
    decisions: Tuple[FilterDecision, ...]


class NarrativeFilter:
    """Applies explicit, source-type-configured filtering without mutating source Documents."""

    def __init__(
        self,
        rules_by_source_type: Optional[Mapping[str, SourceFilterRule]] = None,
        default_rule: Optional[SourceFilterRule] = None,
    ) -> None:
        self.rules_by_source_type: Dict[str, SourceFilterRule] = dict(
            rules_by_source_type if rules_by_source_type is not None else {"wiki": DEFAULT_WIKI_RULE}
        )
        self.default_rule: SourceFilterRule = default_rule or SourceFilterRule()

    def get_rule(self, source_type: str) -> SourceFilterRule:
        key = (source_type or "").strip().lower()
        return self.rules_by_source_type.get(key, self.default_rule)

    def apply(self, doc: Document) -> FilteredDocument:
        rule = self.get_rule(doc.source_type)
        kept_sections: List[Section] = []
        decisions: List[FilterDecision] = []

        for sec in sorted(doc.sections, key=lambda s: s.order):
            sec_ok, sec_reason = rule.is_section_allowed(sec)
            if not sec_ok:
                decisions.append(FilterDecision(sec.id, None, False, sec_reason))
                continue

            kept_blocks: List[Block] = []
            for blk in sec.blocks:
                blk_ok, blk_reason = rule.is_block_allowed(blk)
                decisions.append(FilterDecision(sec.id, blk.id, blk_ok, blk_reason))
                if blk_ok:
                    kept_blocks.append(blk)

            if kept_blocks:
                kept_sections.append(
                    Section(
                        id=sec.id,
                        title=sec.title,
                        blocks=tuple(kept_blocks),
                        order=sec.order,
                        metadata=sec.metadata,
                    )
                )

        filtered_doc = Document(
            id=doc.id,
            title=doc.title,
            source_type=doc.source_type,
            sections=tuple(kept_sections),
            metadata=doc.metadata,
        )
        return FilteredDocument(document=filtered_doc, decisions=tuple(decisions))
