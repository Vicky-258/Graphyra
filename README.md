# Graphyra

A **zero-dependency, Python standard-library-only** retrieval engine built for **multi-hop questions across disconnected documents** without degrading single-hop precision.

- **Zero external runtime dependencies** in the base install (Python `>=3.11` stdlib only)
- **Opt-in dense-sparse hybrid extra** (`pip install 'graphyra-core[hybrid]'`, `numpy>=1.26` imported lazily only when using `DenseIndex`)
- **Read-only SQLite corpus access** (`?mode=ro`) with header-weighted FTS5 BM25, OOV typo recovery, and tail-safe `xQuAD` diversification
- **Convergent Iterative Bridge Retrieval + Balanced Top-50 Pool + Dual-Anchor Set Selection (`GBR/SetR`)**
- **66 automated unit, invariant, and AST import-boundary tests**

---

## 1. The Problem

Standard single-shot RAG (dense similarity or flat BM25) works well when an answer lives inside a single passage that overlaps directly with the query. It breaks down on four common failure modes:

1. **Hidden bridge entities:** Multi-hop questions require chaining facts across separate documents where the intermediate entity is absent from the prompt (`Question → Doc A reveals Entity X → Doc B has the answer`).
2. **Entity starvation & typos:** On multi-entity queries, flat `OR` BM25 lets one high-volume entity crowd out a rarer companion entity, while minor spelling errors drop rare proper nouns to zero hits.
3. **Missing document context:** Splitting documents into chunks strips titles and section headers, making implicit references invisible to keyword search.
4. **Noisy expansion & visibility gaps:** Mixing multi-hop discoveries into the top ranks can evict strong Hop-1 evidence, and even when gold chunks enter Top-50, UI/LLM answer budgets typically only show Top-8.

---

## 2. Architecture & What's New in v0.2.0

```text
User Query
  │
  ▼
[1] Clean Tokenization + OOV Typo Recovery (Damerau-Levenshtein via term_vocab)
  │
  ▼
[2] Hop-1: Header-Weighted FTS5 BM25
      + soft_source_cap (generic group key, pushes extras to tail — never deletes)
      + Tail-Safe Top-20 xQuAD Aspect Diversification (prevents entity starvation)
      + Optional DenseIndex float16 Hybrid RRF (graphyra-core[hybrid])
  │
  ▼
[3] Convergent Iterative Bridging (Hop-2 / Hop-3)
      - Tiered query-centered context (ranks 1–6 full 1,500 chars; 7–12 ±350/800 chars)
      - 3-Tier Conjunctive Bridge Cascade (Phrase/AND → All-AND → OR)
      - Max-Pooled Weighted RRF (hop weights: {1: 1.00, 2: 0.95, 3: 0.92})
  │
  ▼
[4] Balanced Top-50 Selector Pool (assemble_selector_pool)
      - Reserves Hop-1 #1..#30 + top novel Hop-2/3 discoveries (prevents noisy hop eviction)
  │
  ▼
[5] Dual-Anchor Set Selection (GBR/SetR Top-50 → Top-8)
      - Dual-anchor 340-char evidence snippets centered on query + discovered bridge facts
      - Deterministic apply_set_selection() with fail-open fallback
  │
  ▼
Ranked Top-K Evidence + Auditable Per-Hop Trace
```

### Core Modules (`src/graphyra_core/`)

- **Lexical Hygiene, OOV Recovery & Diversification (`lexical_index.py`)**
  - `clean_query_tokens()` strips English possessives (`'s` / `’s`), drops 1-char tokens, and filters stopwords + meta-question connector verbs (`link`, `connect`, `depict`, etc.) with a safe non-empty fallback.
  - `expand_oov_typos()` performs read-only Damerau-Levenshtein recovery against an optional `term_vocab(term, doc_freq)` table (gracefully degrades if absent).
  - `soft_source_cap()` caps repeated chunks per generic group key inside the primary window and moves extras to the tail instead of discarding them.
  - `xquad_aspect_diversify()` balances multi-entity coverage greedily inside the top window (`lam=0.35`, `gamma=0.35`, joint coverage decay) with zero tail eviction.
  - `build_bridge_fts_queries()` emits a 3-tier conjunctive cascade (`tier1_phrase_and` → `tier2_all_and` → `tier3_or`) for high-precision bridge lookups.
- **Iterative Bridging & Set Selection (`iterative_retriever.py`)**
  - `BridgePlanner` protocol with stdlib `urllib.request` adapters (`GeminiBridgePlanner`, `OpenAICompatibleBridgePlanner`) supporting configurable pacing (`min_request_interval_sec`), `Retry-After` headers, exponential backoff on HTTP 429, and strict JSON validation.
  - `max_pooled_weighted_rrf()` fuses multi-hop results without double-counting repeated paraphrase queries.
  - `build_planner_context()` builds tiered, query-centered excerpts for bridge planning.
  - `assemble_selector_pool()`, `build_selector_pool()`, and `apply_set_selection()` construct the Hop-1-protected Top-50 pool with dual-anchor snippets and merge the selected Top-8 cleanly.
- **Optional Dense-Sparse Hybrid (`dense_index.py`)**
  - `hybrid_rrf_fuse()` is 100% stdlib-only.
  - `DenseIndex` loads L2-normalized `float16` `.npy` embeddings + `_meta.json` and imports `numpy` lazily inside `__init__`, keeping the base package dependency-free.
- **Document, Corpus & Knowledge Foundation**
  - Immutable `Document` → `Section` → `Block` model with versioned deterministic JSON serialization (`document.py`, `validation.py`, `serialization.py`, `adapters/`).
  - Configurable `NarrativeFilter`, `StructuralChunker` with exact `[start_offset, end_offset)` Unicode ranges, `corpus_builder.py`, and read-only `ReadOnlyCorpus` (`?mode=ro`).
  - Canonical `Entity`, `Relationship`, `Assertion`, `EvidenceSpan`, `DeterministicExtractionProvider`, and transactional `SQLiteKnowledgeStore` (`knowledge/`, `extraction/`).

---

## 3. Benchmarks

### A. 24-Query Multi-Hop Ablation (Frozen `lore_eval_v1` — `27,233` Primary-Text Chunks)

Evaluated retrieval-only (`include_synthesis=false`) across 5 buckets on a `27,233`-chunk SQLite corpus with separate `header_context` / `content` FTS5 columns and `term_vocab` (`25,102` terms).

| Stage | R@8 | R@25 | R@50 | C@8 | C@25 | C@50 | MRR@8 | VisGap R | VisGap C | Avg LLM | p50 ms |
|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|
| `b1a_raw` (BM25 baseline) | 0.639 | 0.778 | 0.861 | 0.542 | 0.708 | 0.750 | 0.545 | 0.139 | 0.167 | 0.00 | 50 |
| `u1_u2` (OOV + Multi-Hop RRF) | 0.681 | 0.840 | 0.917 | 0.583 | 0.792 | 0.917 | 0.571 | 0.160 | 0.208 | 1.12 | 2,856 |
| `u3_setr` (+ `GBR/SetR`, pre-seed) | **0.847** | **0.910** | **0.931** | **0.792** | **0.875** | **0.917** | 0.740 | 0.062 | **0.083** | 2.17 | 7,886 |
| `u3_setr_c9` (Config 9 + Pool-50) | 0.799 | 0.854 | 0.917 | 0.708 | 0.833 | 0.917 | **0.758** | **0.056** | 0.125 | 2.12 | 6,970 |

**Honest Engineering Trade-Offs:**
- **Zero Hop-1 eviction vs. recall variance:** `u3_setr_c9` achieved the highest `MRR@8` (`0.758`), lowest `VisGap R` (`0.056`), and faster latency (`6,970 ms` p50) while protecting Hop-1 `#1..#30` inside the Top-50 selector pool; audit of the remaining non-pool misses in `u3_setr` showed the selector chose valid alternative passages from the corpus rather than failing mechanically.
- **Why `DenseIndex` is opt-in:** `graphyra-core[hybrid]` is implemented and tested, but kept opt-in by default because BM25 + iterative bridging already reaches `C@50 = 0.917` on entity-heavy corpora with zero ML runtime overhead; dense embeddings are intended specifically for pure zero-lexical-overlap allegorical queries.

### B. `inference_v1` Historical Benchmark (`29,508` Chunks)

| System | R@10 | R@50 | C@50 | MRR |
|---|---:|---:|---:|---:|
| Dense embeddings (MiniLM 384-d) | 0.3403 | 0.6319 | 0.3750 | 0.4224 |
| Standard BM25 | 0.6736 | 0.8889 | 0.7500 | 0.7348 |
| Contextualized BM25 + alias RRF (`Hop-1`) | 0.7222 | 0.9167 | 0.8333 | 0.7139 |
| **Graphyra Iterative Bridge (`gemini-3.5-flash-lite`)** | **0.7222** | **0.9583** | **0.9167** | **0.7139** |

- `0` demotions inside protected slots `1..30`; single-hop controls (`n = 12`) preserved exact parity (`R@10=1.0`, `R@50=1.0`, `C@50=1.0`).
- Full trace artifacts: [eval_outputs/iterative_bridge_report.md](eval_outputs/iterative_bridge_report.md) · [eval_outputs/iterative_bridge_traces.json](eval_outputs/iterative_bridge_traces.json).

---

## 4. Installation & Quickstart

### Install

```bash
# Base install: 100% Python standard library (zero external dependencies)
pip install -e .

# Optional dense-sparse hybrid extra (adds lazy-imported numpy>=1.26)
pip install -e ".[hybrid]"
```

### Quickstart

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

### Optional Hybrid RRF

```python
from graphyra_core import hybrid_rrf_fuse
from graphyra_core.dense_index import DenseIndex  # lazy numpy import

dense = DenseIndex("path/to/vectors_f16.npy")
dense_ids = [cid for cid, _score in dense.search(query_vector, top_k=50)]
fused = hybrid_rrf_fuse(bm25_ids, dense_ids, rrf_k=60, top_k=50)
```

---

## 5. Verification

```bash
# Run all 66 unit, invariant & AST import-boundary tests
PYTHONPATH=src python3 -m unittest discover -s tests -v

# Run the inference_v1 parity check (no API key required)
python3 scripts/eval_iterative_bridge.py --dry-run

# Run live evaluation (reads GEMINI_API_KEY from environment or .env)
python3 scripts/eval_iterative_bridge.py --model gemini-3.5-flash-lite --min-request-interval 2.5
```

---

## 6. Repository Layout

```text
Graphyra/
├── pyproject.toml                       # v0.2.0 — zero base deps, optional [hybrid]
├── docs/                                # Architecture & knowledge schema specs
├── src/graphyra_core/
│   ├── __init__.py                      # Clean stdlib-only public API exports
│   ├── document.py                      # Immutable Document / Section / Block
│   ├── validation.py                    # Document validation
│   ├── serialization.py                 # Versioned deterministic JSON serialization
│   ├── adapters/                        # Structural ingestion adapters
│   ├── narrative_filter.py              # Source-type narrative filtering
│   ├── chunking.py                      # StructuralChunker + exact block span ranges
│   ├── corpus_builder.py                # Document -> Corpus -> FTS5 pipeline
│   ├── corpus.py                        # ReadOnlyCorpus (?mode=ro) + span lookup
│   ├── lexical_index.py                 # FTS5, OOV typo fix, soft_source_cap, xQuAD
│   ├── iterative_retriever.py           # BridgePlanner, RRF, Pool-50, dual-anchor SetR
│   ├── dense_index.py                   # Optional float16 DenseIndex + hybrid_rrf_fuse
│   ├── knowledge/                       # Entities, assertions, relationships, SQLiteStore
│   └── extraction/                      # ExtractionProvider ABC + deterministic extractor
├── scripts/eval_iterative_bridge.py     # Benchmark runner
├── eval_outputs/                        # Saved benchmark report & JSON traces
└── tests/                               # 66 unit, invariant & import-boundary tests
```
