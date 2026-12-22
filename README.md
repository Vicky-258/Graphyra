# Graphyra

A **zero-dependency, Python standard-library-only** retrieval engine built for **multi-hop questions across disconnected documents** without degrading single-hop precision.

- **Zero external runtime dependencies** (Python `>=3.11` standard library only)
- **Read-only SQLite corpus access** (`?mode=ro`) with deterministic FTS5 BM25 retrieval
- **Iterative Bridge Retrieval + Protected Slot Reservation** for multi-hop reasoning with zero top-30 rank regressions
- **45 automated unit, invariant, and AST import-boundary tests**

---

## 1. The Problem

Standard RAG (dense vector similarity or lexical BM25) works well when an answer lives inside a single passage that overlaps directly with the question. It breaks down on three common failure modes:

1. **Hidden bridge entities:** Multi-hop questions require chaining facts across separate documents where the intermediate entity is not mentioned in the prompt (`Question → Doc A reveals Entity X → Doc B has the answer`).
2. **Missing document context:** Splitting documents into chunks strips page titles and section headers, making passages that implicitly refer to their subject invisible to keyword and vector search.
3. **Rank regressions during expansion:** Mixing multi-hop candidates back into the same ranking pool as single-hop hits can demote already-correct top results.

---

## 2. The Solution & Why This Design

Graphyra solves these three problems directly with a **three-part architecture**:

1. **Contextualized Lexical Retrieval (`Hop-1`)**
   - SQLite FTS5 BM25 over `[Page: <title> | Section: <section>]\n<content>` chunks, fused via Reciprocal Rank Fusion (`k=60`) with deterministic alias expansion (`search_with_aliases`).
   - *Why:* Entity-heavy corpora reward exact term matching and page/section context. Keeping `Hop-1` purely lexical makes it fast (`~26 ms`), deterministic, and dependency-free.

2. **Iterative Bridge Retrieval (`Hop-2+`)**
   - A pluggable `BridgePlanner` (strict-JSON LLM adapter built on stdlib `urllib.request`) inspects the top 8 contextualized chunks, identifies newly revealed bridge entities missing from the original question, and emits 1–2 concise BM25 follow-up queries (up to 3 hops total).
   - *Why:* Discovering bridge entities **at query time** avoids brittle upfront graph construction and keeps follow-up retrieval grounded in exact lexical search.

3. **Protected Slot Reservation**
   - The top `hop1_protected_k` (default `30` of `50`) `Hop-1` chunks are **locked in their exact original order**. Newly discovered bridge chunks only fill slots `31..50` (backfilling any unused slots with `Hop-1` overflow).
   - *Why:* Multi-hop expansion can **only add recall** without displacing strong single-hop matches. Early stopping (`sufficient=true`) skips extra hops on simple queries, and timeouts, HTTP 429s, or invalid JSON fall back cleanly to `Hop-1` with full error traces.

---

## 3. Architecture

### Runtime Retrieval Pipeline

```mermaid
flowchart TD
    Q["User Query"] --> H1["Hop-1: ContextualizedFTS5Index.search_with_aliases<br/>([Page | Section] BM25 + RRF k=60)"]
    H1 --> LOCK["Lock top hop1_protected_k (e.g. 30)<br/>Immutable Rank Order"]
    H1 --> OVF["Overflow Hop-1 Pool<br/>(ranks hop1_protected_k+1 .. top_k)"]
    H1 --> CTX["Build Planner Context<br/>(top planner_context_k contextualized chunks)"]

    CTX --> PL{"BridgePlanner.plan_next_hop()<br/>(Gemini / OpenAI-Compatible / Mock)"}
    PL -- "sufficient=true / no_new_queries / error" --> ASM
    PL -- "1–2 follow-up queries (hop <= max_bridge_hops+1)" --> H2["Execute Follow-Up BM25 Searches<br/>(per_query_k each)"]
    H2 --> DEDUP["Deduplicate vs locked Hop-1<br/>Rank by (first_hop, -hit_count, -best_score, chunk_id)"]
    DEDUP -->|"prioritize newly discovered chunks"| CTX
    DEDUP --> ASM

    LOCK --> ASM["Protected Slot Assembly (final top_k)"]
    OVF --> ASM
    ASM --> OUT["IterativeRetrievalResult<br/>(ranked IterativeHits + per-hop HopTraces)"]
```

### Layered System Design

1. **Document & Corpus Pipeline** (`document.py`, `validation.py`, `serialization.py`, `adapters/`, `narrative_filter.py`, `chunking.py`, `corpus_builder.py`, `corpus.py`)
   - Immutable `Document` → `Section` → `Block` model with versioned deterministic JSON serialization and structural ingestion adapters.
   - Configurable source-type `NarrativeFilter` (preserves fact-bearing tables rather than blindly stripping them).
   - Deterministic `StructuralChunker` producing `ProvenanceChunk`s with separated `raw_content` and `contextualized_text`, plus exact `[start_offset, end_offset)` Unicode code-point `source_block_ranges`.
   - `ReadOnlyCorpus` enforces SQLite `?mode=ro` URI access and supports exact span-to-chunk reverse lookup (`find_chunks_for_block_span`).

2. **Lexical Index Layer** (`lexical_index.py`)
   - `ContextualizedFTS5Index` built on SQLite FTS5 (`porter unicode61` tokenizer, stopword-filtered OR queries, `-bm25()` scoring with deterministic `chunk_id ASC` tie-breaking).
   - `search_with_aliases()` fuses original and alias-expanded queries via RRF (`k=60`), enforces `top_k`, and merges `matched_via` provenance.

3. **Iterative Bridge Retrieval Layer** (`iterative_retriever.py`)
   - `BridgePlanner` protocol returning immutable `BridgePlan(sufficient, bridge_entities, follow_up_queries, reasoning)`.
   - Built-in stdlib HTTP adapters: `GeminiBridgePlanner` (`GEMINI_API_KEY`, default `GEMINI_MODEL=gemini-4-hydrogen`) and `OpenAICompatibleBridgePlanner`, both with configurable `min_request_interval_sec` pacing (default `2.5s`), `Retry-After` header support, exponential backoff on HTTP 429, and strict JSON parsing/validation.
   - `IterativeBridgeRetriever` returns `IterativeRetrievalResult` with full per-hop `HopTrace` provenance (`source_hop`, `source_query`, `stop_reason`, `planner_latency_ms`, and `error`).

4. **Knowledge & Extraction Foundation** (`knowledge/`, `extraction/`)
   - Canonical `Entity`, `Relationship`, `Assertion`, `EvidenceSpan`, `EntityMention`, `MentionEntityLink`, and `ResolutionDecision` contracts.
   - `DeterministicExtractionProvider` (6 explicit sentence patterns, conservative negation/hedging abstention, exact block offsets).
   - `SQLiteKnowledgeStore` (`schema_version = "2.0"` with `v1.0 → v2.0` transactional migration, `PRAGMA foreign_keys = ON`, `mention_entity_links` table, strict `DuplicateRecordError`, and SQL-enforced `list_retrieval_eligible_relationships`).

---

## 4. Benchmark Results (`inference_v1`)

Evaluated on the frozen `inference_v1` benchmark (`scripts/eval_iterative_bridge.py`, read-only SQLite corpus of `29,508` chunks across `1,888` documents; `24` multi-hop non-controls + `12` single-hop controls grouped into `20` chunk-disjoint components).

**Config:** `top_k=50`, `hop1_protected_k=30`, `planner_context_k=8`, `max_bridge_hops=2`, `per_query_k=15`.

### Multi-Hop Non-Controls (`n = 24`)

| System | R@10 | R@50 | C@50 | MRR |
|---|---:|---:|---:|---:|
| Dense embeddings (MiniLM 384-d) | 0.3403 | 0.6319 | 0.3750 | 0.4224 |
| Standard BM25 | 0.6736 | 0.8889 | 0.7500 | 0.7348 |
| Contextualized BM25 + alias RRF (`Hop-1`) | 0.7222 | 0.9167 | 0.8333 | 0.7139 |
| **Graphyra Iterative Bridge (`gemini-3.5-flash-lite`)** | **0.7222** | **0.9583** | **0.9167** | **0.7139** |

- **Zero protected-slot regressions:** `0` demotions inside slots `1..30` (`1` demotion overall outside protected slots).
- **Single-hop controls (`n = 12`):** exact parity with `Hop-1` (`R@10=1.0000`, `R@50=1.0000`, `C@50=1.0000`, `MRR=0.6896`).
- **Live execution (`gemini-3.5-flash-lite`):** `0` errors across `36/36` queries, `2.17` avg hops, `4159.7 ms/query` avg planner latency.

Full report and auditable per-query traces:
- [eval_outputs/iterative_bridge_report.md](eval_outputs/iterative_bridge_report.md)
- [eval_outputs/iterative_bridge_traces.json](eval_outputs/iterative_bridge_traces.json)

---

## 5. Repository Layout

```text
Graphyra/
├── pyproject.toml                       # Zero runtime dependencies (stdlib-only)
├── docs/
│   ├── knowledge_model.md               # Canonical knowledge contracts
│   ├── deterministic_extraction.md      # Rule-based extraction specification
│   └── sqlite_knowledge_store.md        # SQLite schema v2.0 & invariants
├── src/graphyra_core/
│   ├── document.py                      # Immutable Document / Section / Block
│   ├── validation.py                    # Document validation
│   ├── serialization.py                 # Versioned deterministic JSON serialization
│   ├── adapters/                        # Structural ingestion adapters
│   ├── narrative_filter.py              # Source-type narrative filtering
│   ├── chunking.py                      # StructuralChunker + exact block span ranges
│   ├── corpus_builder.py                # End-to-end Document -> Corpus -> FTS5 pipeline
│   ├── corpus.py                        # ReadOnlyCorpus (?mode=ro) + span reverse lookup
│   ├── lexical_index.py                 # ContextualizedFTS5Index + alias RRF
│   ├── iterative_retriever.py           # BridgePlanner, LLM adapters, IterativeBridgeRetriever
│   ├── knowledge/                       # Entities, assertions, relationships, SQLiteKnowledgeStore
│   └── extraction/                      # ExtractionProvider ABC + DeterministicExtractionProvider
├── scripts/
│   └── eval_iterative_bridge.py         # inference_v1 benchmark runner
├── eval_outputs/
│   ├── iterative_bridge_report.md       # Benchmark summary
│   └── iterative_bridge_traces.json     # Per-query hop traces
└── tests/                               # 45 unit, invariant & AST import-boundary tests
```

---

## 6. Usage & Verification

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
planner = GeminiBridgePlanner(model="gemini-3.5-flash-lite", min_request_interval_sec=2.5)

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

result = retriever.retrieve("Which Fatui Harbinger was trained by a disciple of Surtalogi?")
print(f"hops={result.total_hops}, stop={result.stop_reason}")
for hit in result.results[:5]:
    print(f"#{hit.rank} {hit.chunk_id} (hop={hit.source_hop}, q={hit.source_query!r})")
```

### Run Tests

```bash
PYTHONPATH=src python3 -m unittest discover -s tests -v
```

### Run the Benchmark

```bash
# Hop-1 parity check (no API key required)
python3 scripts/eval_iterative_bridge.py --dry-run

# Live LLM evaluation (reads GEMINI_API_KEY from environment or .env)
python3 scripts/eval_iterative_bridge.py --model gemini-3.5-flash-lite --min-request-interval 2.5
```

---

## 7. Design Constraints & Current Limitations

- **Zero external runtime dependencies:** Python `>=3.11` standard library only (`sqlite3`, `json`, `urllib.request`, `dataclasses`, etc.).
- **Clean architecture boundary:** AST-based test (`tests/test_import_boundary.py`) blocks unintended third-party or heavy ML dependencies (`networkx`, `numpy`, `sentence-transformers`, etc.).
- **Current limitations:**
  - Built-in alias expansion covers the 5 verified entries in `VERIFIED_CORPUS_ALIASES`.
  - Dense embeddings and LLM answer synthesis are intentionally kept outside the core retrieval package.
  - Planner latency and multi-hop recall depend on the selected LLM model and API rate-limit tier.
