# Graphyra-Core

Minimal, standard-library-only foundation for Graphyra's architectural reset.

## Scope (Phases 1–4A)
- **Read-only SQLite corpus access & contextualized FTS5 BM25** (`ReadOnlyCorpus`, `ContextualizedFTS5Index`, `VERIFIED_CORPUS_ALIASES`).
- **Canonical Document, Narrative Filter & Structural Chunker** (`Document`, `NarrativeFilter`, `StructuralChunker`, `CorpusStore`).
- **Knowledge Representation & Deterministic Extraction Baseline** (`Entity`, `Relationship`, `Assertion`, `EvidenceSpan`, `InMemoryKnowledgeStore`, `DeterministicExtractionProvider`).
- **Persistent SQLite KnowledgeStore** (`SQLiteKnowledgeStore`, transactional persistence, schema versioning, foreign-key enforcement, and provenance-linked relationship promotion). See [docs/sqlite_knowledge_store.md](docs/sqlite_knowledge_store.md).

## Reused Behavior & Sources
| Behavior | New Location | Verified Legacy Source |
|---|---|---|
| `[Page \| Section]` header formatting | `graphyra_core.corpus.format_contextualized_text` | `Graphyra/graphyra/semantic/contextualize.py` |
| SQLite FTS5 `porter unicode61` + stopword OR-query | `graphyra_core.lexical_index.ContextualizedFTS5Index` | `Graphyra/graphyra/retrieval/ranking/fts5.py` |
| RRF (`k=60`) original + alias-expanded query fusion | `graphyra_core.lexical_index.ContextualizedFTS5Index.search_with_aliases` | `Graphyra/graphyra/retrieval/ranking/fusion.py` & D1.6.3 `B1A` |

## Non-Goals & Limitations (Phase 1)
- Zero dependencies on legacy `graphyra.*`, `networkx`, `numpy`, or `sentence-transformers`.
- Does **not** include dense embeddings, Hop-2 SPO extraction, graph traversal, or LLM answer generation.
- Alias expansion is limited to the 5 manually verified, non-ambiguous entries in `VERIFIED_CORPUS_ALIASES`.
