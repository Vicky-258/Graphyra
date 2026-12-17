#!/usr/bin/env python3
"""Head-to-head evaluation of IterativeBridgeRetriever vs frozen inference_v1 baselines."""

from __future__ import annotations

import argparse
import json
import os
import sys
import time
from pathlib import Path
from typing import Any, Dict, List, Sequence, Tuple

REPO_ROOT = Path(__file__).resolve().parents[1]
SRC_DIR = REPO_ROOT / "src"
if str(SRC_DIR) not in sys.path:
    sys.path.insert(0, str(SRC_DIR))

from graphyra_core.corpus import ReadOnlyCorpus
from graphyra_core.iterative_retriever import (
    BridgePlan,
    GeminiBridgePlanner,
    IterativeBridgeRetriever,
    PlannerEvidenceChunk,
)
from graphyra_core.lexical_index import ContextualizedFTS5Index

DEFAULT_CORPUS_DB = REPO_ROOT.parent / "Graphyra-Wrappers" / "graphyra.db"
DEFAULT_MANIFEST = (
    REPO_ROOT.parent
    / "Graphyra-Evaluation"
    / "evaluation"
    / "retrieval"
    / "benchmarks"
    / "inference_v1"
    / "benchmark_manifest.json"
)
DEFAULT_FTS_DB = Path("/tmp/graphyra_core_eval_fts.db")
DEFAULT_OUT_DIR = REPO_ROOT / "eval_outputs"

TARGET_GAPS = {
    "C01": "CHK_8733",
    "C22": "CHK_12670",
    "C23": "CHK_17839",
    "C29": "CHK_9864",
}

HISTORICAL_BASELINES = [
    ("A_Dense (D1.5 non-ctx)", 0.3403, 0.6319, 0.3750, 0.4224),
    ("B_BM25 (D1.5 non-ctx)", 0.6736, 0.8889, 0.7500, 0.7348),
    ("B1A_BM25_Ctx_AliasRRF (D1.6.3)", 0.7222, 0.9167, 0.8333, 0.7139),
]


class _DryRunPlanner:
    def plan_next_hop(
        self,
        query: str,
        evidence_chunks: Sequence[PlannerEvidenceChunk],
        previous_queries: Sequence[str],
    ) -> BridgePlan:
        return BridgePlan(sufficient=True, reasoning="dry-run")


def _load_dotenv(env_path: Path) -> None:
    if not env_path.exists():
        return
    for raw_line in env_path.read_text(encoding="utf-8").splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        k, v = line.split("=", 1)
        key = k.strip()
        val = v.strip().strip("\"'")
        if key and key not in os.environ:
            os.environ[key] = val


def _score_query(ranked_ids: Sequence[str], gold_ids: Sequence[str]) -> Dict[str, Any]:
    gold_set = set(gold_ids)
    rank_map = {cid: idx for idx, cid in enumerate(ranked_ids, 1)}
    r10 = sum(1 for g in gold_set if rank_map.get(g, 9999) <= 10) / len(gold_set)
    r50 = sum(1 for g in gold_set if rank_map.get(g, 9999) <= 50) / len(gold_set)
    c50 = 1.0 if all(rank_map.get(g, 9999) <= 50 for g in gold_set) else 0.0
    first_ranks = [rank_map[g] for g in gold_set if g in rank_map]
    mrr = (1.0 / min(first_ranks)) if first_ranks else 0.0
    return {
        "r10": r10,
        "r50": r50,
        "c50": c50,
        "mrr": mrr,
        "gold_ranks": {g: rank_map.get(g) for g in gold_ids},
    }


def _aggregate(rows: List[Dict[str, Any]]) -> Dict[str, float]:
    n = len(rows)
    if n == 0:
        return {"r10": 0.0, "r50": 0.0, "c50": 0.0, "mrr": 0.0}
    return {
        "r10": sum(r["r10"] for r in rows) / n,
        "r50": sum(r["r50"] for r in rows) / n,
        "c50": sum(r["c50"] for r in rows) / n,
        "mrr": sum(r["mrr"] for r in rows) / n,
    }


def main() -> int:
    parser = argparse.ArgumentParser(description="Evaluate IterativeBridgeRetriever on inference_v1.")
    parser.add_argument("--corpus-db", type=Path, default=DEFAULT_CORPUS_DB)
    parser.add_argument("--manifest", type=Path, default=DEFAULT_MANIFEST)
    parser.add_argument("--fts-db", type=Path, default=DEFAULT_FTS_DB)
    parser.add_argument("--out-dir", type=Path, default=DEFAULT_OUT_DIR)
    parser.add_argument("--top-k", type=int, default=50)
    parser.add_argument("--hop1-protected-k", type=int, default=30)
    parser.add_argument("--planner-context-k", type=int, default=8)
    parser.add_argument("--max-bridge-hops", type=int, default=2)
    parser.add_argument("--per-query-k", type=int, default=15)
    parser.add_argument("--model", type=str, default="gemini-4-neon", help="Gemini model ID.")
    parser.add_argument("--min-request-interval", type=float, default=2.5, help="Minimum seconds between LLM calls.")
    parser.add_argument("--dry-run", action="store_true", help="Skip live Gemini API calls (Hop-1 parity check).")
    args = parser.parse_args()

    _load_dotenv(REPO_ROOT / ".env")

    if not args.dry_run and not os.environ.get("GEMINI_API_KEY"):
        print("ERROR: GEMINI_API_KEY is not set. Pass --dry-run or export GEMINI_API_KEY.", file=sys.stderr)
        return 2

    manifest = json.loads(args.manifest.read_text(encoding="utf-8"))
    candidates = manifest["candidates"]

    corpus = ReadOnlyCorpus(args.corpus_db)
    fts = ContextualizedFTS5Index(args.fts_db)
    if not args.fts_db.exists() or args.fts_db.stat().st_size == 0:
        print(f"Building isolated contextualized FTS5 index at {args.fts_db}...")
        count = fts.build_from_corpus(corpus, contextualize=True)
        print(f"Indexed {count} chunks.")
    else:
        # Ensure non-empty chunks_fts
        with fts._connect() if hasattr(fts, "_connect") else __import__("sqlite3").connect(args.fts_db) as conn:
            n_rows = conn.execute("SELECT COUNT(*) FROM chunks_fts").fetchone()[0]
        if n_rows == 0:
            count = fts.build_from_corpus(corpus, contextualize=True)
            print(f"Indexed {count} chunks.")

    planner = _DryRunPlanner() if args.dry_run else GeminiBridgePlanner(
        model=args.model,
        min_request_interval_sec=args.min_request_interval,
    )
    retriever = IterativeBridgeRetriever(
        fts,
        corpus,
        planner,
        top_k=args.top_k,
        hop1_protected_k=args.hop1_protected_k,
        planner_context_k=args.planner_context_k,
        max_bridge_hops=args.max_bridge_hops,
        per_query_k=args.per_query_k,
    )

    b1a_non_ctrl, b1a_ctrl = [], []
    iter_non_ctrl, iter_ctrl = [], []
    traces_out: List[Dict[str, Any]] = []
    demoted_overall = 0
    demoted_protected = 0
    total_hops = 0
    total_planner_ms = 0.0

    for idx_q, cand in enumerate(candidates, 1):
        cid = cand["id"]
        query = cand["question"]
        gold = cand["min_evidence"]
        is_ctrl = bool(cand.get("is_control", False))

        b1a_hits, _ = fts.search_with_aliases(query, top_k=args.top_k)
        b1a_ids = [h.chunk_id for h in b1a_hits]
        b1a_scores = _score_query(b1a_ids, gold)

        t0 = time.perf_counter()
        it_res = retriever.retrieve(query)
        elapsed_ms = (time.perf_counter() - t0) * 1000.0
        print(f"[{idx_q}/{len(candidates)}] {cid} hops={it_res.total_hops} stop={it_res.stop_reason} ({elapsed_ms:.0f}ms)", flush=True)
        it_ids = [h.chunk_id for h in it_res.results]
        it_scores = _score_query(it_ids, gold)

        for g in gold:
            r_old = b1a_scores["gold_ranks"].get(g)
            r_new = it_scores["gold_ranks"].get(g)
            if r_old is not None and (r_new is None or r_new > r_old):
                demoted_overall += 1
                if r_old <= args.hop1_protected_k:
                    demoted_protected += 1

        total_hops += it_res.total_hops
        total_planner_ms += sum(ht.planner_latency_ms for ht in it_res.hop_traces)

        if is_ctrl:
            b1a_ctrl.append(b1a_scores)
            iter_ctrl.append(it_scores)
        else:
            b1a_non_ctrl.append(b1a_scores)
            iter_non_ctrl.append(it_scores)

        traces_out.append({
            "id": cid,
            "is_control": is_ctrl,
            "question": query,
            "gold": gold,
            "b1a_ranks": b1a_scores["gold_ranks"],
            "iterative_ranks": it_scores["gold_ranks"],
            "total_hops": it_res.total_hops,
            "stop_reason": it_res.stop_reason,
            "elapsed_ms": round(elapsed_ms, 2),
            "hop_traces": [
                {
                    "hop": ht.hop,
                    "issued_queries": list(ht.issued_queries),
                    "new_chunk_count": len(ht.new_chunk_ids),
                    "stop_reason": ht.stop_reason,
                    "error": ht.error,
                    "planner_latency_ms": round(ht.planner_latency_ms, 2),
                    "bridge_entities": list(ht.plan.bridge_entities) if ht.plan else [],
                    "reasoning": ht.plan.reasoning if ht.plan else "",
                }
                for ht in it_res.hop_traces
            ],
        })

    agg_b1a_nc = _aggregate(b1a_non_ctrl)
    agg_iter_nc = _aggregate(iter_non_ctrl)
    agg_b1a_c = _aggregate(b1a_ctrl)
    agg_iter_c = _aggregate(iter_ctrl)

    args.out_dir.mkdir(parents=True, exist_ok=True)
    trace_file = args.out_dir / "iterative_bridge_traces.json"
    trace_file.write_text(json.dumps(traces_out, indent=2, ensure_ascii=False), encoding="utf-8")

    gap_lines = []
    trace_by_id = {t["id"]: t for t in traces_out}
    for qid, chk in TARGET_GAPS.items():
        t = trace_by_id.get(qid, {})
        r_b1a = t.get("b1a_ranks", {}).get(chk)
        r_it = t.get("iterative_ranks", {}).get(chk)
        gap_lines.append(f"| `{qid}` | `{chk}` | `{r_b1a}` | `{r_it}` | {t.get('stop_reason', '')} |")

    n_q = len(candidates)
    md = "\n".join([
        "# Iterative Bridge Retrieval Benchmark Report (`inference_v1`)",
        "",
        f"- **Mode:** {'DRY-RUN (Hop-1 parity)' if args.dry_run else f'Live LLM (`GeminiBridgePlanner`, model=`{args.model}`)'}",
        f"- **Config:** `top_k={args.top_k}`, `hop1_protected_k={args.hop1_protected_k}`, `planner_context_k={args.planner_context_k}`, `max_bridge_hops={args.max_bridge_hops}`, `per_query_k={args.per_query_k}`",
        f"- **Avg Hops:** `{total_hops / n_q:.2f}` | **Avg Planner Latency:** `{total_planner_ms / n_q:.1f} ms/query`",
        f"- **Demoted Relevant Ranks vs B1A:** `{demoted_overall}` overall (`{demoted_protected}` inside protected slots `1..{args.hop1_protected_k}`)",
        "",
        "## Multi-Hop Non-Controls (`n = 24`)",
        "",
        "| System | R@10 | R@50 | C@50 | MRR |",
        "|---|---:|---:|---:|---:|",
        *[f"| `{name}` | {r10:.4f} | {r50:.4f} | {c50:.4f} | {mrr:.4f} |" for name, r10, r50, c50, mrr in HISTORICAL_BASELINES],
        f"| `B1A_Local_Repro` | {agg_b1a_nc['r10']:.4f} | {agg_b1a_nc['r50']:.4f} | {agg_b1a_nc['c50']:.4f} | {agg_b1a_nc['mrr']:.4f} |",
        f"| `Graphyra_IterativeBridge` | {agg_iter_nc['r10']:.4f} | {agg_iter_nc['r50']:.4f} | {agg_iter_nc['c50']:.4f} | {agg_iter_nc['mrr']:.4f} |",
        "",
        "## Single-Hop Controls (`n = 12`)",
        "",
        f"- `B1A_Local_Repro`: R@10={agg_b1a_c['r10']:.4f}, R@50={agg_b1a_c['r50']:.4f}, C@50={agg_b1a_c['c50']:.4f}, MRR={agg_b1a_c['mrr']:.4f}",
        f"- `Graphyra_IterativeBridge`: R@10={agg_iter_c['r10']:.4f}, R@50={agg_iter_c['r50']:.4f}, C@50={agg_iter_c['c50']:.4f}, MRR={agg_iter_c['mrr']:.4f}",
        "",
        "## Remaining `B1A` Multi-Hop Gaps (`C01`, `C22`, `C23`, `C29`)",
        "",
        "| Candidate | Missing Chunk | B1A Rank | IterativeBridge Rank | Stop Reason |",
        "|---|---|---|---|---|",
        *gap_lines,
        "",
    ])
    report_file = args.out_dir / "iterative_bridge_report.md"
    report_file.write_text(md, encoding="utf-8")
    print(md)
    print(f"Saved traces to {trace_file} and report to {report_file}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
