# Graphyra

A Python retrieval engine designed for **multi-hop questions across disconnected documents**—the kind of questions where the answer requires connecting clues spread across multiple files, entries, or chapters.

Instead of relying on a single search pass, Graphyra pairs **contextualized keyword search (BM25/FTS5)** with **iterative bridge queries** and **set-level evidence selection**. You get higher multi-hop recall while keeping strong single-hop results pinned at the top.

---

## Why Graphyra?

Most RAG pipelines do one search and hand the top chunks to an LLM. That works great when a single paragraph answers the question, but it runs into a few predictable snags on real corpora:

- **Hidden bridge entities:** The question mentions *A* and *C*, while the link between them (*B*) only appears inside a document about *A*. A single search rarely finds *C* through *B*.
- **Entity starvation & typos:** On multi-entity questions, one heavily documented entity can crowd out a rarer one—and a small typo can drop a proper noun to zero hits.
- **Lost document context:** Chunking strips away page titles and section headers, making passages that refer to their subject implicitly ("he", "it", "the dynasty") hard to match.
- **Noisy expansion:** Throwing follow-up search results straight back into the same ranking pool can push good initial hits down out of the top few slots an LLM or UI actually sees.

Graphyra addresses each of these directly in one clean retrieval pipeline.

---

## How It Works

```text
User Query
  │
  ▼
[1] Query Cleanup & Typo Recovery
    Strip possessives/stopwords and fix out-of-vocabulary typos via Damerau-Levenshtein
  │
  ▼
[2] Hop-1: Header-Weighted FTS5 Search (+ optional Hybrid Dense RRF)
    Cap repeated passages per document (soft_source_cap) and balance
    multi-entity coverage in the top 20 (xQuAD)
  │
  ▼
[3] Iterative Bridging (Hop-2 / Hop-3)
    Read tiered excerpts → spot missing bridge entities → run 3-tier
    conjunctive follow-up queries (Phrase/AND → All-AND → OR)
    → merge with max-pooled weighted RRF
  │
  ▼
[4] Balanced Candidate Pool (Top-50)
    Reserve Hop-1 ranks #1..#30 so noisy follow-up queries cannot evict strong matches
  │
  ▼
[5] Dual-Anchor Set Selection (Top-50 → Top-8)
    Score compact snippets centered on both the query and discovered bridge facts
  │
  ▼
Ranked Evidence + Per-Hop Retrieval Trace
```

### Key Building Blocks

- **Lexical Retrieval & Diversification (`lexical_index.py`)**
  - Clean tokenization drops possessives (`'s`), 1-character tokens, and question boilerplate (`link`, `connect`, `depict`, etc.) with a safe non-empty fallback.
  - Read-only **OOV typo recovery** (`expand_oov_typos`) uses Damerau-Levenshtein distance against an optional `term_vocab` table (gracefully skipped if absent).
  - **Soft per-source capping** (`soft_source_cap`) limits how many passages from the same document dominate the top window—pushing extras to the tail instead of deleting them.
  - **Tail-safe `xQuAD` diversification** balances coverage across multiple query entities inside the top 20 without disturbing the rest of the ranking.
  - **3-tier conjunctive bridge cascade** (`build_bridge_fts_queries`) tries `Phrase/AND`, then `All-AND`, then `OR`, so follow-up queries stay sharp.

- **Iterative Bridging & Set Selection (`iterative_retriever.py`)**
  - A pluggable `BridgePlanner` protocol with built-in HTTP adapters for Gemini (`GeminiBridgePlanner`) and OpenAI-compatible APIs (`OpenAICompatibleBridgePlanner`), including request pacing, `Retry-After` handling, exponential backoff on HTTP 429, and strict JSON parsing.
  - **Max-pooled weighted RRF** (`max_pooled_weighted_rrf`) fuses multi-hop candidates (weights: `{1: 1.00, 2: 0.95, 3: 0.92}`) without letting repeated paraphrases inflate scores.
  - **Tiered planner context** (`build_planner_context`) gives ranks 1–6 full text (up to 1,500 chars) and ranks 7–12 query-centered windows (up to 800 chars).
  - **Balanced pool & dual-anchor selection** (`assemble_selector_pool`, `build_selector_pool`, `apply_set_selection`) protect Hop-1 `#1..#30` in the Top-50 pool and assemble compact 340-char dual-anchor snippets for final Top-8 selection.

- **Optional Hybrid Dense Search (`dense_index.py`)**
  - `hybrid_rrf_fuse()` combines BM25 and dense ranked lists via weighted RRF.
  - `DenseIndex` loads L2-normalized `float16` `.npy` embeddings and only imports `numpy` when instantiated (`pip install 'graphyra-core[hybrid]'`).

- **Document, Corpus & Knowledge Layer**
  - Immutable `Document` → `Section` → `Block` model with deterministic JSON serialization (`document.py`, `validation.py`, `serialization.py`, `adapters/`).
  - Configurable `NarrativeFilter`, `StructuralChunker` with exact Unicode block spans, `corpus_builder.py`, and read-only SQLite access via `ReadOnlyCorpus` (`?mode=ro`).
  - Canonical `Entity`, `Relationship`, `Assertion`, and `EvidenceSpan` contracts, a rule-based `DeterministicExtractionProvider`, and a transactional `SQLiteKnowledgeStore` (`knowledge/`, `extraction/`).

---

## Benchmarks

### 24-Query Multi-Hop Ablation (`lore_eval_v1` — 27,233 Chunks)

Retrieval-only evaluation across 5 query buckets using separate `header_context` / `content` FTS5 columns and a 25,102-term `term_vocab` table.

| Stage | R@8 | R@25 | R@50 | C@8 | C@25 | C@50 | MRR@8 | VisGap R | VisGap C | Avg LLM | p50 ms |
|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|
| `b1a_raw` (BM25 baseline) | 0.639 | 0.778 | 0.861 | 0.542 | 0.708 | 0.750 | 0.545 | 0.139 | 0.167 | 0.00 | 50 |
| `u1_u2` (OOV + Multi-Hop RRF) | 0.681 | 0.840 | 0.917 | 0.583 | 0.792 | 0.917 | 0.571 | 0.160 | 0.208 | 1.12 | 2,856 |
| `u3_setr` (+ `GBR/SetR`, pre-seed) | **0.847** | **0.910** | **0.931** | **0.792** | **0.875** | **0.917** | 0.740 | 0.062 | **0.083** | 2.17 | 7,886 |
| `u3_setr_c9` (Config 9 + Pool-50) | 0.799 | 0.854 | 0.917 | 0.708 | 0.833 | 0.917 | **0.758** | **0.056** | 0.125 | 2.12 | 6,970 |

**Notes & Trade-Offs:**
- `u3_setr_c9` delivered the best `MRR@8` (`0.758`), smallest `VisGap R` (`0.056`), and faster latency (`6,970 ms` p50) while protecting Hop-1 `#1..#30` inside the Top-50 selector pool. Reviewing the remaining non-pool misses in `u3_setr` showed the selector picked valid alternative passages from the corpus rather than hitting a mechanical bug.
- `DenseIndex` (`[hybrid]`) is kept opt-in because lexical BM25 + iterative bridging already reaches `C@50 = 0.917` on entity-heavy text; dense vectors are most useful for pure allegorical queries with no shared keywords.

### `inference_v1` Benchmark (29,508 Chunks)

| System | R@10 | R@50 | C@50 | MRR |
|---|---:|---:|---:|---:|
| Dense embeddings (MiniLM 384-d) | 0.3403 | 0.6319 | 0.3750 | 0.4224 |
| Standard BM25 | 0.6736 | 0.8889 | 0.7500 | 0.7348 |
| Contextualized BM25 + alias RRF (`Hop-1`) | 0.7222 | 0.9167 | 0.8333 | 0.7139 |
| **Graphyra Iterative Bridge (`gemini-3.5-flash-lite`)** | **0.7222** | **0.9583** | **0.9167** | **0.7139** |

- `0` demotions inside protected slots `1..30`; single-hop controls (`n = 12`) kept exact parity (`R@10 = 1.0`, `R@50 = 1.0`, `C@50 = 1.0`).
- Saved report & traces: [eval_outputs/iterative_bridge_report.md](eval_outputs/iterative_bridge_report.md) · [eval_outputs/iterative_bridge_traces.json](eval_outputs/iterative_bridge_traces.json).

---

## Installation

Requires Python `>=3.11`.

```bash
# Core package
pip install -e .

# With optional dense-sparse hybrid support (adds numpy>=1.26)
pip install -e ".[hybrid]"
```

You can also install directly from GitHub with `uv` in a downstream project:

```toml
[project]
dependencies = ["graphyra-core"]

[tool.uv.sources]
graphyra-core = { git = "https://github.com/Vicky-258/Graphyra.git", branch = "main" }
```

---

## Quickstart

```python
from graphyra_core import (
    ContextualizedFTS5Index,
    GeminiBridgePlanner,
    IterativeBridgeRetriever,
    ReadOnlyCorpus,
)

corpus = ReadOnlyCorpus("path/to/corpus.db")
index = ContextualizedFTS5Index("path/to/fts.db")
planner = GeminiBridgePlanner(
    model="gemini-3.5-flash-lite",
    min_request_interval_sec=2.5,
)

retriever = IterativeBridgeRetriever(
    index=index,
    corpus=corpus,
    planner=planner,
    top_k=50,
    hop1_protected_k=30,
    planner_context_k=8,
    max_bridge_hops=2,
    per_query_k=15,
)

result = retriever.retrieve("What connects Document A's entity to Document B?")
print(f"hops={result.total_hops}, stop={result.stop_reason}")
for hit in result.results[:5]:
    print(f"#{hit.rank} {hit.chunk_id} (hop={hit.source_hop}, q={hit.source_query!r})")
```

### Optional Hybrid Fusion

```python
from graphyra_core import hybrid_rrf_fuse
from graphyra_core.dense_index import DenseIndex

dense = DenseIndex("path/to/vectors_f16.npy")
dense_ids = [cid for cid, _score in dense.search(query_vector, top_k=50)]
fused = hybrid_rrf_fuse(bm25_ids, dense_ids, rrf_k=60, top_k=50)
```

---

## Tests

```bash
PYTHONPATH=src python3 -m unittest discover -s tests -v
```

All `66` unit, invariant, and import-boundary tests run with no API key required.

---

## Repository Layout

```text
Graphyra/
├── pyproject.toml                       # v0.2.0 package metadata & optional [hybrid] extra
├── docs/                                # Knowledge model, extraction & store specs
├── src/graphyra_core/
│   ├── __init__.py                      # Public API exports
│   ├── document.py                      # Immutable Document / Section / Block
│   ├── validation.py                    # Document validation
│   ├── serialization.py                 # Deterministic JSON serialization
│   ├── adapters/                        # Structural ingestion adapters
│   ├── narrative_filter.py              # Source-type narrative filtering
│   ├── chunking.py                      # StructuralChunker + block span provenance
│   ├── corpus_builder.py                # Document -> Corpus -> FTS5 pipeline
│   ├── corpus.py                        # ReadOnlyCorpus (?mode=ro) + span lookup
│   ├── lexical_index.py                 # FTS5, OOV typo recovery, soft_source_cap, xQuAD
│   ├── iterative_retriever.py           # BridgePlanner, RRF, Pool-50, dual-anchor SetR
│   ├── dense_index.py                   # Optional float16 DenseIndex + hybrid_rrf_fuse
│   ├── knowledge/                       # Entities, assertions, relationships, SQLite store
│   └── extraction/                      # ExtractionProvider ABC + deterministic extractor
├── scripts/eval_iterative_bridge.py     # Benchmark runner
├── eval_outputs/                        # Saved benchmark report & JSON traces
└── tests/                               # 66 unit, invariant & import-boundary tests
```
