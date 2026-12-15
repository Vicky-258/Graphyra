# Deterministic Knowledge Extraction Provider (Phase 3B)

## 1. Purpose & Scope
`DeterministicExtractionProvider` (`provider_id = "deterministic_rule_extractor_v1.0"`) is a conservative, standard-library-only baseline implementing `ExtractionProvider`. Its primary criterion is **evidence correctness**, not extraction volume.

## 2. Supported Sentence Patterns
Only unambiguous, direct, positive sentences matching one of six patterns are extracted:
1. `X is part of Y.` → `part_of`
2. `X was developed by Y.` → `developed_by`
3. `X was founded by Y.` → `founded_by`
4. `X is located in Y.` → `located_in`
5. `X created Y.` → `created`
6. `X was created by Y.` → `created_by`

## 3. Unsupported & Abstained Constructions
The provider **abstains** (emits no assertion) whenever:
- A block has structured/non-string content (`dict`, `list`, etc.) — no invented offsets.
- Either endpoint is a pronoun (`he`, `she`, `it`, `they`, `this`, `that`, etc.).
- Negation (`not`, `never`, `no`, `without`, `refused`, etc.) or hedging (`may`, `might`, `implied`, `allegedly`, etc.) is present.
- Conjunctions (`and`, `or`), internal clause punctuation (`,`, `;`, `:`), lowercase-only phrases, or >1 pattern match create boundary ambiguity.

## 4. Entity, Mention & Assertion Semantics
- **Document-local provisional entities:** `ent_doc_<sha256(doc_id|name.lower())[:12]>` (`metadata={"scope": "document_local", "provisional": True}`). Repeated mentions in the same document reuse the provisional ID; same-name entities in different documents remain distinct.
- **Mentions:** `mnt_<sha256(doc_id|sec_id|blk_id|start|end)[:12]>` with exact entity-span `EvidenceSpan`.
- **Assertions:** `asr_<sha256(...)[:12]>` with `origin="direct"`, `polarity="positive"`, `status="proposed"` — never auto-promoted to `Relationship`.

## 5. Evidence Offsets & Determinism Guarantees
- Offsets are 0-based half-open Python codepoint slices `[start_offset:end_offset)` over original `Block.content` (never contextualized chunk headers), verified via `validate_evidence_span(span, source_block_text=text)`.
- Zero random UUIDs or timestamps: identical inputs produce byte-identical entities, mentions, assertions, IDs, and ordering.
- `extract_batch_with_outcomes` isolates per-document `ExtractionError`s without invalidating valid documents.

## 6. Known Limitations
This is a baseline, not a general NLP/IE system: it cannot resolve pronouns across sentences, extract compound/conjunctive clauses, or handle negation/modality.
