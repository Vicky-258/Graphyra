"""Conservative, rule-based deterministic extraction provider for Graphyra-Core."""

from __future__ import annotations

import hashlib
import re
from dataclasses import dataclass
from typing import Dict, List, Optional, Sequence, Tuple

from graphyra_core.document import Block, Document
from graphyra_core.extraction.base import (
    ExtractionError,
    ExtractionProvider,
    ExtractionRequest,
    ExtractionResult,
)
from graphyra_core.knowledge.assertions import (
    Assertion,
    AssertionOrigin,
    AssertionPolarity,
    AssertionStatus,
    EvidenceSpan,
    OffsetUnit,
)
from graphyra_core.knowledge.entities import Entity, EntityType
from graphyra_core.knowledge.resolution import EntityMention
from graphyra_core.knowledge.validation import validate_assertion, validate_entity, validate_evidence_span
from graphyra_core.validation import DocumentValidationError, validate_document

_PRONOUNS = frozenset({
    "i", "me", "my", "you", "your", "he", "him", "his", "she", "her", "hers",
    "it", "its", "we", "us", "our", "they", "them", "their", "theirs",
    "this", "that", "these", "those", "who", "whom", "whose", "which", "what",
    "someone", "anyone", "everyone", "something", "anything",
})

_NEGATION_RE = re.compile(
    r"\b(not|never|no|neither|nor|without|cannot|can't|didn't|wasn't|isn't|weren't|aren't|refused)\b",
    re.IGNORECASE,
)

_HEDGING_RE = re.compile(
    r"\b(may|might|could|possibly|allegedly|implied|rumored|believed|supposedly|perhaps|likely)\b",
    re.IGNORECASE,
)

# Explicit, unambiguous sentence patterns: (compiled_regex, normalized_predicate, subj_type_hint, obj_type_hint)
_PATTERNS: Tuple[Tuple[re.Pattern[str], str, str, str], ...] = (
    (re.compile(r"^(.+?)\s+is\s+part\s+of\s+(.+?)[.!?]?$"), "part_of", EntityType.CONCEPT, EntityType.ORGANIZATION),
    (re.compile(r"^(.+?)\s+was\s+developed\s+by\s+(.+?)[.!?]?$"), "developed_by", EntityType.ARTIFACT, EntityType.ORGANIZATION),
    (re.compile(r"^(.+?)\s+was\s+founded\s+by\s+(.+?)[.!?]?$"), "founded_by", EntityType.ORGANIZATION, EntityType.PERSON),
    (re.compile(r"^(.+?)\s+is\s+located\s+in\s+(.+?)[.!?]?$"), "located_in", EntityType.LOCATION, EntityType.LOCATION),
    (re.compile(r"^(.+?)\s+was\s+created\s+by\s+(.+?)[.!?]?$"), "created_by", EntityType.CONCEPT, EntityType.PERSON),
    (re.compile(r"^(.+?)(?<!\bwas)\s+created\s+(?!by\b)(.+?)[.!?]?$"), "created", EntityType.PERSON, EntityType.CONCEPT),
)

_SENTENCE_SPLIT_RE = re.compile(r"[^.!?\n]+[.!?]?")


@dataclass(frozen=True)
class BatchExtractionOutcome:
    """Per-document batch outcome isolating failures from successful documents."""

    document_id: str
    result: Optional[ExtractionResult] = None
    error: Optional[str] = None


def _short_hash(payload: str, length: int = 12) -> str:
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()[:length]


def _clean_entity_phrase(raw: str) -> Optional[str]:
    phrase = raw.strip().strip("\"'“”‘’")
    # Strip leading definite/indefinite article if present
    phrase = re.sub(r"^(?:the|an|a)\s+", "", phrase, flags=re.IGNORECASE).strip()
    if not phrase or len(phrase) > 80:
        return None
    # Abstain on multi-entity conjunctions or internal clause punctuation
    if any(sep in phrase.lower() for sep in (" and ", " or ", ",", ";", ":")):
        return None
    words = phrase.split()
    if not words or len(words) > 6:
        return None
    if words[0].lower() in _PRONOUNS or all(w.lower() in _PRONOUNS for w in words):
        return None
    # Require at least one capitalized/non-stop content word to avoid generic lowercase fragments
    if not any(w[0].isupper() for w in words if w):
        return None
    return phrase


def _find_subspan(sentence: str, phrase: str, sent_start_in_block: int) -> Optional[Tuple[int, int, str]]:
    idx = sentence.find(phrase)
    if idx < 0:
        return None
    abs_start = sent_start_in_block + idx
    abs_end = abs_start + len(phrase)
    return abs_start, abs_end, sentence[idx : idx + len(phrase)]


class DeterministicExtractionProvider(ExtractionProvider):
    """
    Conservative, stdlib-only rule-based ExtractionProvider.
    Emits only direct, positive, proposed assertions with exact source-block offsets.
    """

    @property
    def provider_id(self) -> str:
        return "deterministic_rule_extractor_v1.0"

    def extract(self, request: ExtractionRequest) -> ExtractionResult:
        if not isinstance(request, ExtractionRequest):
            raise ExtractionError(f"Expected ExtractionRequest, got {type(request).__name__}.")
        doc = request.document
        try:
            validate_document(doc)
        except DocumentValidationError as exc:
            raise ExtractionError(f"Invalid document '{getattr(doc, 'id', '<unknown>')}': {exc}") from exc

        entities_by_id: Dict[str, Entity] = {}
        mentions: List[EntityMention] = []
        assertions: List[Assertion] = []

        for sec in sorted(doc.sections, key=lambda s: s.order):
            for blk in sec.blocks:
                self._extract_block(
                    doc=doc,
                    section_id=sec.id,
                    block=blk,
                    entities_by_id=entities_by_id,
                    mentions=mentions,
                    assertions=assertions,
                )

        ordered_entities = tuple(entities_by_id[k] for k in sorted(entities_by_id.keys()))
        return ExtractionResult(
            document_id=doc.id,
            provider_id=self.provider_id,
            entities=ordered_entities,
            mentions=tuple(mentions),
            assertions=tuple(assertions),
            metadata={"provisional_scope": "document_local"},
        )

    def extract_batch_with_outcomes(
        self, requests: Sequence[ExtractionRequest]
    ) -> Tuple[BatchExtractionOutcome, ...]:
        outcomes: List[BatchExtractionOutcome] = []
        for req in requests:
            doc_id = getattr(getattr(req, "document", None), "id", "<unknown>")
            try:
                res = self.extract(req)
                outcomes.append(BatchExtractionOutcome(document_id=res.document_id, result=res))
            except ExtractionError as exc:
                outcomes.append(BatchExtractionOutcome(document_id=str(doc_id), error=str(exc)))
        return tuple(outcomes)

    def _extract_block(
        self,
        doc: Document,
        section_id: str,
        block: Block,
        entities_by_id: Dict[str, Entity],
        mentions: List[EntityMention],
        assertions: List[Assertion],
    ) -> None:
        # Abstain on structured/non-string blocks rather than inventing offsets
        if not isinstance(block.content, str) or not block.content.strip():
            return

        text = block.content
        for match in _SENTENCE_SPLIT_RE.finditer(text):
            raw_sent = match.group(0)
            leading_ws = len(raw_sent) - len(raw_sent.lstrip())
            trailing_ws = len(raw_sent) - len(raw_sent.rstrip())
            sent_start = match.start() + leading_ws
            sent_end = match.end() - trailing_ws
            sent = text[sent_start:sent_end]
            if not sent:
                continue

            if _NEGATION_RE.search(sent) or _HEDGING_RE.search(sent):
                continue

            # Abstain if sentence has internal sentence-terminating ambiguity or multiple clauses
            if ";" in sent:
                continue

            matched_rules: List[Tuple[str, str, str, str, str]] = []
            for regex, pred, stype, otype in _PATTERNS:
                pm = regex.match(sent)
                if pm:
                    s_phrase = _clean_entity_phrase(pm.group(1))
                    o_phrase = _clean_entity_phrase(pm.group(2))
                    if s_phrase and o_phrase and s_phrase.lower() != o_phrase.lower():
                        matched_rules.append((s_phrase, pred, o_phrase, stype, otype))

            # Abstain if 0 or >1 ambiguous pattern matches
            if len(matched_rules) != 1:
                continue

            s_phrase, pred, o_phrase, stype, otype = matched_rules[0]
            s_loc = _find_subspan(sent, s_phrase, sent_start)
            o_loc = _find_subspan(sent, o_phrase, sent_start)
            if s_loc is None or o_loc is None:
                continue

            sent_span = EvidenceSpan(
                document_id=doc.id,
                section_id=section_id,
                block_id=block.id,
                start_offset=sent_start,
                end_offset=sent_end,
                quoted_text=text[sent_start:sent_end],
                offset_unit=OffsetUnit.CHAR_CODEPOINT,
            )
            validate_evidence_span(sent_span, source_block_text=text)

            s_ent = self._ensure_provisional_entity(doc.id, s_phrase, stype, entities_by_id)
            o_ent = self._ensure_provisional_entity(doc.id, o_phrase, otype, entities_by_id)

            s_span = EvidenceSpan(
                document_id=doc.id,
                section_id=section_id,
                block_id=block.id,
                start_offset=s_loc[0],
                end_offset=s_loc[1],
                quoted_text=s_loc[2],
                offset_unit=OffsetUnit.CHAR_CODEPOINT,
            )
            o_span = EvidenceSpan(
                document_id=doc.id,
                section_id=section_id,
                block_id=block.id,
                start_offset=o_loc[0],
                end_offset=o_loc[1],
                quoted_text=o_loc[2],
                offset_unit=OffsetUnit.CHAR_CODEPOINT,
            )
            validate_evidence_span(s_span, source_block_text=text)
            validate_evidence_span(o_span, source_block_text=text)

            s_mnt_id = f"mnt_{_short_hash(f'{doc.id}|{section_id}|{block.id}|{s_loc[0]}|{s_loc[1]}')}"
            o_mnt_id = f"mnt_{_short_hash(f'{doc.id}|{section_id}|{block.id}|{o_loc[0]}|{o_loc[1]}')}"

            mentions.append(
                EntityMention(
                    id=s_mnt_id,
                    surface_text=s_phrase,
                    evidence=s_span,
                    entity_type_hint=stype,
                    metadata={"provisional_entity_id": s_ent.id},
                )
            )
            mentions.append(
                EntityMention(
                    id=o_mnt_id,
                    surface_text=o_phrase,
                    evidence=o_span,
                    entity_type_hint=otype,
                    metadata={"provisional_entity_id": o_ent.id},
                )
            )

            asr_id = f"asr_{_short_hash(f'{doc.id}|{section_id}|{block.id}|{sent_start}|{sent_end}|{s_ent.id}|{pred}|{o_ent.id}')}"
            asr = Assertion(
                id=asr_id,
                subject_id=s_ent.id,
                predicate=pred,
                object_id=o_ent.id,
                polarity=AssertionPolarity.POSITIVE,
                origin=AssertionOrigin.DIRECT,
                evidence=(sent_span,),
                status=AssertionStatus.PROPOSED,
                metadata={"provider": self.provider_id},
            )
            validate_assertion(asr, known_entity_ids=set(entities_by_id.keys()))
            assertions.append(asr)

    def _ensure_provisional_entity(
        self,
        doc_id: str,
        canonical_name: str,
        entity_type: str,
        entities_by_id: Dict[str, Entity],
    ) -> Entity:
        ent_id = f"ent_doc_{_short_hash(f'{doc_id}|{canonical_name.lower()}')}"
        if ent_id not in entities_by_id:
            ent = Entity(
                id=ent_id,
                canonical_name=canonical_name,
                entity_type=entity_type,
                metadata={"scope": "document_local", "document_id": doc_id, "provisional": True},
            )
            validate_entity(ent)
            entities_by_id[ent_id] = ent
        return entities_by_id[ent_id]
