# SQLiteKnowledgeStore (`graphyra_core.knowledge.sqlite_store`)

Persistent, transactional SQLite implementation of `graphyra_core.knowledge.store.KnowledgeStore` using Python's standard-library `sqlite3`.

## 1. Schema Overview (`KNOWLEDGE_SCHEMA_VERSION = "1.0"`)

Foreign keys are enforced on every connection via `PRAGMA foreign_keys = ON`.

| Table | Purpose | Key Columns & Constraints |
|---|---|---|
| `schema_metadata` | Schema versioning | `key TEXT PRIMARY KEY`, `value TEXT NOT NULL` (`schema_version = "1.0"`) |
| `entities` | Canonical / provisional entities | `id TEXT PRIMARY KEY`, `canonical_name`, `entity_type`, `metadata_json` |
| `entity_aliases` | Entity alias rows | `(entity_id, alias)` PK, `ON DELETE CASCADE` to `entities(id)` |
| `mentions` | Surface-level `EntityMention` spans | `id TEXT PRIMARY KEY`, `surface_text`, `entity_type_hint`, `document_id`, `section_id`, `block_id`, `chunk_id`, `start_offset >= 0`, `end_offset > start_offset`, `quoted_text`, `offset_unit`, `metadata_json` |
| `assertions` | Extracted `Assertion` claims | `id TEXT PRIMARY KEY`, `subject_id -> entities(id)`, `predicate`, `object_id -> entities(id)`, `polarity IN ('positive','negative')`, `origin IN ('direct','coreferential','inferred')`, `qualifiers_json`, `confidence` (`0.0..1.0` or `NULL`), `status IN ('proposed','supported','ambiguous','rejected','unresolved')`, `metadata_json` |
| `assertion_evidence` | Ordered `EvidenceSpan` rows | `(assertion_id, span_order)` PK, `ON DELETE CASCADE` to `assertions(id)`, `span_order >= 0`, `start_offset >= 0`, `end_offset > start_offset`, `document_id`, `section_id`, `block_id`, `chunk_id`, `quoted_text`, `offset_unit` |
| `relationships` | Promoted / validated `Relationship` edges | `id TEXT PRIMARY KEY`, `subject_id -> entities(id)`, `predicate`, `object_id -> entities(id)`, `directionality IN ('directed','symmetric')`, `originating_assertion_id -> assertions(id)`, `qualifiers_json`, `metadata_json` |

### Indexes

- `idx_entities_name` on `entities(canonical_name)`
- `idx_aliases_alias` on `entity_aliases(alias)`
- `idx_mentions_doc_blk` on `mentions(document_id, block_id)`
- `idx_assertions_status` on `assertions(status)`
- `idx_assertions_subj` on `assertions(subject_id)`
- `idx_assertions_obj` on `assertions(object_id)`
- `idx_rel_subj` on `relationships(subject_id)`
- `idx_rel_obj` on `relationships(object_id)`
- `idx_rel_pred` on `relationships(predicate)`

## 2. Object-to-Table Mapping

- **`Entity`** -> `entities` + `entity_aliases` (preserving `id`, `canonical_name`, `entity_type`, `aliases`, `metadata`). Distinct `Entity` IDs sharing the same `canonical_name` remain separate rows; entities are never merged by surface name.
- **`EntityMention`** -> `mentions` (preserving `id`, `surface_text`, `entity_type_hint`, and embedded `EvidenceSpan` provenance).
- **`Assertion`** -> `assertions` + `assertion_evidence` (preserving `span_order` for deterministic multi-span round-trips).
- **`Relationship`** -> `relationships` (preserving `directionality`, `originating_assertion_id`, `qualifiers`, `metadata`).

## 3. Transactions, Integrity & Duplicate Rejection

- All writes execute inside explicit `with conn:` transaction boundaries using parameterized SQL exclusively. Multi-step writes (`put_entity`, `put_assertion`, `persist_extraction_result`) roll back atomically on validation, foreign-key, or duplicate-ID failure.
- **Strict duplicate rejection**: Inserting an existing primary ID in `put_entity`, `put_mention`, `put_assertion`, `put_relationship`, or `persist_extraction_result` raises `DuplicateRecordError` instead of silently overwriting (`INSERT OR REPLACE` is never used).
- **Explicit status updates**: `update_assertion_status(assertion_id, new_status)` provides an explicit auditing path to transition an assertion's status (e.g., `proposed` -> `supported`).
- **Schema version check**: Opening an existing database with a missing or mismatched `schema_version` raises `UnsupportedKnowledgeSchemaError`.
- **Integrity helper**: `check_integrity()` runs `PRAGMA integrity_check` and `PRAGMA foreign_key_check`.

## 4. Promotion Semantics & Evidence Provenance

- `promote_assertion(assertion_id, relationship_id)` enforces the same contract as `InMemoryKnowledgeStore`:
  - Assertion must exist.
  - `assertion.status` must be `AssertionStatus.SUPPORTED` (`"supported"`).
  - `assertion.polarity` must be `AssertionPolarity.POSITIVE` (`"positive"`).
- Promoted relationships store `originating_assertion_id` referencing `assertions(id)`.
- `get_evidence_for_relationship(relationship_id)` resolves evidence spans through `originating_assertion_id` -> `assertion_evidence`.

## 5. Query Operations

- Entities: `get_entity`, `list_entities`, `find_entities_by_name`, `find_entities_by_alias`
- Mentions: `get_mention`, `list_mentions`
- Assertions: `get_assertion`, `list_assertions(status=...)`, `list_assertions_for_entity`, `get_evidence_for_assertion`
- Relationships: `list_relationships`, `list_relationships_by_subject`, `list_relationships_by_object`, `list_relationships_by_predicate`, `get_evidence_for_relationship`
- Extraction batching: `persist_extraction_result(result)` persists `result.entities`, `result.mentions`, and `result.assertions` in a single atomic transaction.

## 6. `SQLiteKnowledgeStore` vs `InMemoryKnowledgeStore`

| Aspect | `InMemoryKnowledgeStore` | `SQLiteKnowledgeStore` |
|---|---|---|
| Persistence | Process-local dictionaries | Disk-backed SQLite file |
| Duplicate IDs | Overwrites in dict | Raises `DuplicateRecordError` |
| Transactions | None | Atomic SQLite transactions with rollback |
| Foreign Keys | Reference check on insert | SQLite `PRAGMA foreign_keys = ON` |
| Use case | Fast unit tests / ephemeral runs | Persistent knowledge graph storage across restarts |

## 7. Current Limitations

- No global cross-document entity resolution or entity merging.
- No Hop-1 / Hop-2 retrieval, graph traversal, or ranking.
- No schema migration runner yet (`schema_version = "1.0"` only).
