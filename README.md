# Graphyra-Core

Minimal, standard-library-only foundation for Graphyra's architectural reset.

## Scope (Phase 1)
- **Read-only SQLite corpus access** (`graphyra_core.corpus.ReadOnlyCorpus` using `file:...?mode=ro` URI mode).
- **Contextualized FTS5 BM25 indexing & retrieval** (`graphyra_core.lexical_index.ContextualizedFTS5Index`) using `[Page: {artifact_title} | Section: {section}]\n{content}` (reproducing verified behavior from legacy `graphyra/semantic/contextualize.py` and `graphyra/retrieval/ranking/fts5.py`).
- **Deterministic, traceable alias expansion** (`VERIFIED_CORPUS_ALIASES`, grounded in `CHK_001`, `CHK_003`, `CHK_5096`, `CHK_12670` from D1.6.3).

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
