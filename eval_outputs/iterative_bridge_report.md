# Iterative Bridge Retrieval Benchmark Report (`inference_v1`)

- **Mode:** Live LLM (`GeminiBridgePlanner`, model=`gemini-3.5-flash-lite`)
- **Config:** `top_k=50`, `hop1_protected_k=30`, `planner_context_k=8`, `max_bridge_hops=2`, `per_query_k=15`
- **Avg Hops:** `2.17` | **Avg Planner Latency:** `4159.7 ms/query`
- **Demoted Relevant Ranks vs B1A:** `1` overall (`0` inside protected slots `1..30`)

## Multi-Hop Non-Controls (`n = 24`)

| System | R@10 | R@50 | C@50 | MRR |
|---|---:|---:|---:|---:|
| `A_Dense (D1.5 non-ctx)` | 0.3403 | 0.6319 | 0.3750 | 0.4224 |
| `B_BM25 (D1.5 non-ctx)` | 0.6736 | 0.8889 | 0.7500 | 0.7348 |
| `B1A_BM25_Ctx_AliasRRF (D1.6.3)` | 0.7222 | 0.9167 | 0.8333 | 0.7139 |
| `B1A_Local_Repro` | 0.7222 | 0.9167 | 0.8333 | 0.7139 |
| `Graphyra_IterativeBridge` | 0.7222 | 0.9583 | 0.9167 | 0.7139 |

## Single-Hop Controls (`n = 12`)

- `B1A_Local_Repro`: R@10=1.0000, R@50=1.0000, C@50=1.0000, MRR=0.6896
- `Graphyra_IterativeBridge`: R@10=1.0000, R@50=1.0000, C@50=1.0000, MRR=0.6896

## Remaining `B1A` Multi-Hop Gaps (`C01`, `C22`, `C23`, `C29`)

| Candidate | Missing Chunk | B1A Rank | IterativeBridge Rank | Stop Reason |
|---|---|---|---|---|
| `C01` | `CHK_8733` | `None` | `None` | sufficient |
| `C22` | `CHK_12670` | `None` | `39` | max_hops |
| `C23` | `CHK_17839` | `None` | `33` | sufficient |
| `C29` | `CHK_9864` | `None` | `None` | max_hops |
