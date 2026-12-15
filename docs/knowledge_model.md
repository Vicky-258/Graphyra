# Graphyra-Core Knowledge Representation & Extraction Contracts (Phase 3A)

## 1. Entity Identity Model
- Every `Entity` has a canonical `id` strictly independent of its `canonical_name` and `aliases`.
- Two distinct entities can share the same surface name (e.g., `ent_durin_simulanka` vs `ent_durin_abyssal`, both named `"Durin"`) without being merged.
- `entity_type` is an extensible string (`EntityType` provides common defaults).

## 2. Relationship Semantics
- A `Relationship(id, subject_id, predicate, object_id, directionality, qualifiers, metadata)` represents a **validated, typed, directional** semantic fact connecting two resolved `Entity` IDs.
- Untyped co-occurrence edges are rejected by design; `directionality` must be `"directed"` or `"symmetric"`.

## 3. Assertion Lifecycle (Extracted Claim vs. Validated Relationship)
An `Assertion` is an extracted claim—never automatically trusted as a `Relationship`:
1. `proposed` (initial output from an `ExtractionProvider`, with `origin`: `direct | coreferential | inferred` and `polarity`: `positive | negative`).
2. Audited into `supported`, `ambiguous`, `unresolved`, or `rejected`.
3. Only `status == "supported"` **and** `polarity == "positive"` assertions can be promoted via `KnowledgeStore.promote_assertion(...)` into a `Relationship`.

**Example:**
- **Extracted Assertion:** `Assertion(id="asr_1", subject_id="ent_alain", predicate="joined", object_id="ent_ordo", polarity="negative", origin="direct", status="supported", evidence=(span,))` — captures Alain's refusal to join. Because `polarity="negative"`, `promote_assertion` refuses to turn it into an affirmative `Relationship`.
- **Validated Relationship:** `Assertion(id="asr_2", ..., polarity="positive", status="supported")` → promoted to `Relationship(id="rel_1", subject_id="ent_nabu", predicate="created", object_id="ent_khvarena", directionality="directed")`.

## 4. Evidence Provenance & Offset Conventions
- `EvidenceSpan(document_id, section_id, block_id, start_offset, end_offset, quoted_text, chunk_id=None, offset_unit="char_codepoint")`.
- Coordinate system: Python 0-based half-open Unicode codepoint slice `[start_offset:end_offset)` over the original `Block` text (`source_block_text[start_offset:end_offset] == quoted_text`).

## 5. Entity Resolution Outcomes
- `AliasMatcher` and `CandidateGenerator` surface candidate IDs without merging identities.
- `EntityDisambiguator` / `EntityResolver` emit a `ResolutionDecision` with `outcome` in `{"resolved", "ambiguous", "unresolved", "abstained"}`.

## 6. Extraction-Provider & Knowledge-Store Contracts
- `ExtractionProvider` accepts `ExtractionRequest(document, options)` (single or `extract_batch`) and returns `ExtractionResult(document_id, provider_id, entities, mentions, assertions)` with zero framework/LLM coupling.
- `KnowledgeStore` (`InMemoryKnowledgeStore` reference) separates `entities`, `assertions`, `relationships`, and `evidence_spans`, enforcing validation on every write.
