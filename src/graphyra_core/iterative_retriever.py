"""Iterative Bridge Retrieval with protected Hop-1 slots and pluggable LLM bridge planning."""

from __future__ import annotations

import json
import os
import re
import time
import urllib.error
import urllib.request
from dataclasses import dataclass
from typing import Callable, Dict, List, Optional, Protocol, Sequence, Tuple

from graphyra_core.corpus import ReadOnlyCorpus, format_contextualized_text
from graphyra_core.lexical_index import ContextualizedFTS5Index, LexicalHit, clean_query_tokens


@dataclass(frozen=True)
class PlannerEvidenceChunk:
    """Contextualized evidence chunk passed to a BridgePlanner."""

    chunk_id: str
    rank: int
    score: float
    contextualized_text: str
    source_hop: int


DEFAULT_HOP_WEIGHTS: Dict[int, float] = {1: 1.00, 2: 0.95, 3: 0.92}


@dataclass(frozen=True)
class BridgePlan:
    """Structured planner output guiding the next retrieval hop."""

    sufficient: bool
    bridge_entities: Tuple[str, ...] = ()
    follow_up_queries: Tuple[str, ...] = ()
    reasoning: str = ""
    discovered_facts: Tuple[str, ...] = ()


class BridgePlanner(Protocol):
    """Protocol for deciding whether evidence is sufficient or what next-hop queries to issue."""

    def plan_next_hop(
        self,
        query: str,
        evidence_chunks: Sequence[PlannerEvidenceChunk],
        previous_queries: Sequence[str],
    ) -> BridgePlan:
        ...


@dataclass(frozen=True)
class IterativeHit:
    """Final assembled retrieval hit with hop and query provenance."""

    chunk_id: str
    score: float
    rank: int
    source_hop: int
    source_query: str
    matched_via: Tuple[str, ...] = ("original",)
    baseline_rank: Optional[int] = None
    matched_hops: Tuple[int, ...] = ()


@dataclass(frozen=True)
class FusedCandidate:
    """Result entry produced by per-hop max-pooled weighted RRF."""

    chunk_id: str
    rrf_score: float
    rank: int
    first_hop: int
    matched_hops: Tuple[int, ...]
    baseline_rank: Optional[int]


def max_pooled_weighted_rrf(
    hop_rank_lists: Dict[int, Sequence[Sequence[str]]],
    *,
    rrf_k: int = 60,
    hop_weights: Optional[Dict[int, float]] = None,
    anchor_top_n: int = 2,
    anchor_window: int = 8,
    top_k: Optional[int] = None,
) -> List[FusedCandidate]:
    """
    Per-hop max-pooled weighted RRF:
    - Within each hop, a chunk gets AT MOST 1 vote using its best (lowest) rank across that hop's queries.
    - Weighted sum across hops: sum(weight[h] / (rrf_k + best_rank[c][h])).
    - Minimal anchor seatbelt: guarantees Hop-1's top `anchor_top_n` chunks appear inside the top `anchor_window`.
    """
    weights = hop_weights if hop_weights is not None else DEFAULT_HOP_WEIGHTS
    # chunk_id -> {hop: best_rank_1based}
    best_by_hop: Dict[str, Dict[int, int]] = {}
    hop1_order: List[str] = []

    for hop_num in sorted(hop_rank_lists.keys()):
        query_lists = hop_rank_lists[hop_num]
        if hop_num == 1 and query_lists:
            seen_h1: set[str] = set()
            for qlist in query_lists:
                for cid in qlist:
                    if cid not in seen_h1:
                        seen_h1.add(cid)
                        hop1_order.append(cid)
        for qlist in query_lists:
            for rank_1, cid in enumerate(qlist, start=1):
                hop_map = best_by_hop.setdefault(cid, {})
                prev = hop_map.get(hop_num)
                if prev is None or rank_1 < prev:
                    hop_map[hop_num] = rank_1

    if not best_by_hop:
        return []

    scored: List[Tuple[float, int, str, Tuple[int, ...], Optional[int]]] = []
    for cid, hop_map in best_by_hop.items():
        total = 0.0
        for h, br in hop_map.items():
            w = float(weights.get(h, 0.92))
            total += w / (rrf_k + br)
        matched_hops = tuple(sorted(hop_map.keys()))
        first_hop = matched_hops[0]
        b_rank = hop_map.get(1)
        scored.append((total, first_hop, cid, matched_hops, b_rank))

    scored.sort(key=lambda row: (-row[0], row[1], row[2]))

    # Minimal anchor seatbelt: keep Hop-1 top `anchor_top_n` inside top `anchor_window`
    if anchor_top_n > 0 and anchor_window > 0 and hop1_order:
        anchors = hop1_order[:anchor_top_n]
        effective_window = min(anchor_window, len(scored))
        id_to_row = {row[2]: row for row in scored}
        ordered_ids = [row[2] for row in scored]
        top_slice = ordered_ids[:effective_window]
        missing = [a for a in anchors if a in id_to_row and a not in top_slice]
        if missing:
            for a in missing:
                ordered_ids.remove(a)
            # Replace tail slots of top_slice with missing anchors so top `effective_window` always includes them
            insert_pos = max(0, effective_window - len(missing))
            for offset, a in enumerate(missing):
                ordered_ids.insert(insert_pos + offset, a)
            scored = [id_to_row[cid] for cid in ordered_ids]

    if top_k is not None:
        scored = scored[: max(0, top_k)]

    return [
        FusedCandidate(
            chunk_id=cid,
            rrf_score=total,
            rank=idx,
            first_hop=first_hop,
            matched_hops=matched_hops,
            baseline_rank=b_rank,
        )
        for idx, (total, first_hop, cid, matched_hops, b_rank) in enumerate(scored, start=1)
    ]


@dataclass(frozen=True)
class HopTrace:
    """Per-hop audit trace for planner decisions and newly discovered chunks."""

    hop: int
    context_chunk_ids: Tuple[str, ...]
    plan: Optional[BridgePlan]
    issued_queries: Tuple[str, ...]
    new_chunk_ids: Tuple[str, ...]
    stop_reason: str
    error: Optional[str] = None
    planner_latency_ms: float = 0.0


@dataclass(frozen=True)
class IterativeRetrievalResult:
    """Complete traceable output of IterativeBridgeRetriever.retrieve()."""

    query: str
    results: Tuple[IterativeHit, ...]
    hop_traces: Tuple[HopTrace, ...]
    total_hops: int
    stop_reason: str


def _strip_json_fences(raw: str) -> str:
    text = raw.strip()
    if text.startswith("```"):
        text = re.sub(r"^```(?:json)?\s*", "", text)
        text = re.sub(r"\s*```$", "", text)
    return text.strip()


def _parse_bridge_plan_json(raw_text: str) -> BridgePlan:
    cleaned = _strip_json_fences(raw_text)
    data = json.loads(cleaned)
    if not isinstance(data, dict):
        raise ValueError("Planner JSON root must be an object.")
    sufficient = bool(data.get("sufficient", False))
    raw_entities = data.get("bridge_entities") or []
    raw_queries = data.get("follow_up_queries") or []
    raw_facts = data.get("discovered_facts") or []
    reasoning = str(data.get("reasoning") or "").strip()

    if not isinstance(raw_entities, list) or not isinstance(raw_queries, list) or not isinstance(raw_facts, list):
        raise ValueError("'bridge_entities', 'follow_up_queries', and 'discovered_facts' must be JSON lists.")

    entities = tuple(str(e).strip() for e in raw_entities if str(e).strip())
    facts = tuple(str(f).strip() for f in raw_facts if str(f).strip())
    queries = tuple(str(q).strip() for q in raw_queries if str(q).strip())[:2]
    if sufficient:
        queries = ()
    return BridgePlan(
        sufficient=sufficient,
        bridge_entities=entities,
        follow_up_queries=queries,
        reasoning=reasoning,
        discovered_facts=facts,
    )


def _extract_query_centered_excerpt(
    text: str,
    terms: Sequence[str],
    *,
    window_radius: int = 350,
    max_window_chars: int = 800,
) -> str:
    """
    Extract merged query-centered windows around case-insensitive term matches.
    Falls back to head+tail when no direct term matches exist so late scene reveals remain visible.
    """
    cleaned = text.strip()
    if len(cleaned) <= max_window_chars:
        return cleaned

    spans: List[Tuple[int, int]] = []
    low = cleaned.lower()
    for term in terms:
        t = (term or "").lower().strip()
        if len(t) < 2:
            continue
        start = 0
        while True:
            idx = low.find(t, start)
            if idx == -1:
                break
            spans.append((max(0, idx - window_radius), min(len(cleaned), idx + len(t) + window_radius)))
            start = idx + max(1, len(t))

    if not spans:
        half = max(1, (max_window_chars - 5) // 2)
        return f"{cleaned[:half].rstrip()} ... {cleaned[-half:].lstrip()}"

    spans.sort()
    merged: List[Tuple[int, int]] = [spans[0]]
    for s, e in spans[1:]:
        prev_s, prev_e = merged[-1]
        if s <= prev_e:
            merged[-1] = (prev_s, max(prev_e, e))
        else:
            merged.append((s, e))

    parts: List[str] = []
    total = 0
    for s, e in merged:
        seg = cleaned[s:e].strip()
        if not seg:
            continue
        sep_len = 5 if parts else 0
        if total + sep_len + len(seg) > max_window_chars:
            remaining = max_window_chars - total - sep_len
            if remaining > 40:
                parts.append(seg[:remaining].rstrip())
            break
        parts.append(seg)
        total += sep_len + len(seg)

    excerpt = " ... ".join(parts)
    if merged[0][0] > 0:
        excerpt = "... " + excerpt
    if merged[-1][1] < len(cleaned):
        excerpt = excerpt + " ..."
    return excerpt


def build_planner_context(
    query: str,
    evidence_chunks: Sequence[PlannerEvidenceChunk],
    *,
    extra_terms: Sequence[str] = (),
    full_text_top_n: int = 6,
    max_items: int = 12,
    full_chunk_chars: int = 1500,
    window_radius: int = 350,
    max_window_chars: int = 800,
    total_char_budget: int = 12000,
) -> str:
    """
    Build tiered, budget-bounded context for BridgePlanner:
    - Top `full_text_top_n` items: full text up to `full_chunk_chars`.
    - Remaining items up to `max_items`: query-centered windows (or head+tail fallback).
    """
    if not evidence_chunks:
        return "(no chunks retrieved)"

    terms = list(dict.fromkeys([
        *clean_query_tokens(query),
        *(t.lower().strip() for t in extra_terms if t and len(t.strip()) >= 2),
    ]))

    blocks: List[str] = []
    used_chars = 0
    sep = "\n\n---\n\n"

    for pos, ch in enumerate(evidence_chunks[:max_items], start=1):
        raw = ch.contextualized_text.strip()
        if pos <= full_text_top_n:
            body = raw if len(raw) <= full_chunk_chars else raw[:full_chunk_chars].rstrip() + "..."
        else:
            body = _extract_query_centered_excerpt(
                raw,
                terms,
                window_radius=window_radius,
                max_window_chars=max_window_chars,
            )
        header = f"[{ch.chunk_id} | hop={ch.source_hop} | rank={ch.rank}]\n"
        block = header + body
        overhead = len(sep) if blocks else 0
        if used_chars + overhead + len(block) > total_char_budget:
            remaining = total_char_budget - used_chars - overhead
            if remaining < len(header) + 100:
                break
            block = block[:remaining].rstrip() + "..."
            blocks.append(block)
            break
        blocks.append(block)
        used_chars += overhead + len(block)

    return sep.join(blocks) if blocks else "(no chunks retrieved)"


def _build_planner_prompt(
    query: str,
    evidence_chunks: Sequence[PlannerEvidenceChunk],
    previous_queries: Sequence[str],
    max_chunk_chars: int = 1500,
) -> str:
    prev_str = json.dumps(list(previous_queries), ensure_ascii=False)
    evidence_str = build_planner_context(
        query,
        evidence_chunks,
        full_chunk_chars=max_chunk_chars,
    )

    return (
        "You are a multi-hop retrieval bridge planner for a lexical BM25 search engine.\n"
        "Given the original multi-hop question and the top retrieved contextualized chunks ([Page | Section] + text):\n"
        "1. Identify any intermediate entity, alias, clan/organization, or relationship revealed in the chunks that is NOT in the original question.\n"
        "2. Decide whether the current chunks already contain enough evidence to answer the complete multi-hop question.\n"
        "3. If sufficient, set \"sufficient\": true and \"follow_up_queries\": [].\n"
        "4. Otherwise, emit 1 to 2 concise lexical BM25 search queries (3 to 8 keywords each, including exact discovered entity names/titles) targeting the missing hop.\n"
        "5. Do NOT repeat any query in previous_queries. Output STRICT JSON ONLY with no extra prose.\n\n"
        "Required JSON schema:\n"
        "{\n"
        '  "sufficient": boolean,\n'
        '  "bridge_entities": ["entity1", ...],\n'
        '  "follow_up_queries": ["short keyword query 1", ...],\n'
        '  "reasoning": "brief 1-sentence explanation"\n'
        "}\n\n"
        f"Original Question: {query}\n"
        f"previous_queries: {prev_str}\n\n"
        f"Retrieved Evidence Chunks:\n{evidence_str}\n"
    )


class GeminiBridgePlanner:
    """Stdlib urllib.request-based Gemini REST adapter for BridgePlanner."""

    def __init__(
        self,
        api_key: Optional[str] = None,
        model: Optional[str] = None,
        base_url: Optional[str] = None,
        timeout_s: float = 25.0,
        max_retries: int = 3,
        min_request_interval_sec: float = 2.5,
    ) -> None:
        self.api_key = api_key or os.environ.get("GEMINI_API_KEY", "")
        self.model = model or os.environ.get("GEMINI_MODEL", "gemini-4-hydrogen")
        self.base_url = (
            base_url
            or os.environ.get("GEMINI_BASE_URL", "https://generativelanguage.googleapis.com/v1beta")
        ).rstrip("/")
        self.timeout_s = timeout_s
        self.max_retries = max_retries
        self.min_request_interval_sec = max(0.0, float(min_request_interval_sec))
        self._last_request_ts: Optional[float] = None

    def _pace_request(self) -> None:
        if self.min_request_interval_sec <= 0.0:
            return
        if self._last_request_ts is not None:
            elapsed = time.monotonic() - self._last_request_ts
            remaining = self.min_request_interval_sec - elapsed
            if remaining > 0.0:
                time.sleep(remaining)
        self._last_request_ts = time.monotonic()

    def plan_next_hop(
        self,
        query: str,
        evidence_chunks: Sequence[PlannerEvidenceChunk],
        previous_queries: Sequence[str],
    ) -> BridgePlan:
        if not self.api_key:
            raise RuntimeError("GEMINI_API_KEY is not set.")

        prompt = _build_planner_prompt(query, evidence_chunks, previous_queries)
        url = f"{self.base_url}/models/{self.model}:generateContent?key={self.api_key}"
        payload = json.dumps(
            {
                "contents": [{"parts": [{"text": prompt}]}],
                "generationConfig": {
                    "temperature": 0.0,
                    "responseMimeType": "application/json",
                },
            }
        ).encode("utf-8")

        last_err: Optional[Exception] = None
        for attempt in range(self.max_retries + 1):
            self._pace_request()
            req = urllib.request.Request(
                url,
                data=payload,
                headers={"Content-Type": "application/json"},
                method="POST",
            )
            try:
                with urllib.request.urlopen(req, timeout=self.timeout_s) as resp:
                    body = json.loads(resp.read().decode("utf-8"))
                candidates = body.get("candidates") or []
                if not candidates:
                    raise ValueError(f"Gemini response missing candidates: {body}")
                parts = candidates[0].get("content", {}).get("parts", [])
                text = "".join(str(p.get("text", "")) for p in parts)
                return _parse_bridge_plan_json(text)
            except (urllib.error.URLError, urllib.error.HTTPError, TimeoutError, json.JSONDecodeError, ValueError) as exc:
                last_err = exc
                if attempt < self.max_retries:
                    if isinstance(exc, urllib.error.HTTPError) and exc.code == 429:
                        retry_after = exc.headers.get("Retry-After") if exc.headers else None
                        try:
                            delay = min(15.0, float(retry_after)) if retry_after is not None else 2.5 * (2 ** attempt)
                        except ValueError:
                            delay = 2.5 * (2 ** attempt)
                    else:
                        delay = 0.5 * (2 ** attempt)
                    time.sleep(max(0.0, delay))
        raise RuntimeError(f"GeminiBridgePlanner failed after {self.max_retries + 1} attempts: {last_err}") from last_err


class OpenAICompatibleBridgePlanner:
    """Stdlib urllib.request-based OpenAI-compatible chat-completions adapter for BridgePlanner."""

    def __init__(
        self,
        api_key: Optional[str] = None,
        model: Optional[str] = None,
        base_url: Optional[str] = None,
        timeout_s: float = 25.0,
        max_retries: int = 2,
    ) -> None:
        self.api_key = api_key or os.environ.get("OPENAI_API_KEY", "")
        self.model = model or os.environ.get("OPENAI_MODEL", "gpt-4o-mini")
        self.base_url = (base_url or os.environ.get("OPENAI_BASE_URL", "https://api.openai.com/v1")).rstrip("/")
        self.timeout_s = timeout_s
        self.max_retries = max_retries

    def plan_next_hop(
        self,
        query: str,
        evidence_chunks: Sequence[PlannerEvidenceChunk],
        previous_queries: Sequence[str],
    ) -> BridgePlan:
        if not self.api_key:
            raise RuntimeError("OPENAI_API_KEY is not set.")

        prompt = _build_planner_prompt(query, evidence_chunks, previous_queries)
        url = f"{self.base_url}/chat/completions"
        payload = json.dumps(
            {
                "model": self.model,
                "temperature": 0.0,
                "response_format": {"type": "json_object"},
                "messages": [
                    {"role": "system", "content": "Return strict JSON only."},
                    {"role": "user", "content": prompt},
                ],
            }
        ).encode("utf-8")

        last_err: Optional[Exception] = None
        for attempt in range(self.max_retries + 1):
            req = urllib.request.Request(
                url,
                data=payload,
                headers={
                    "Content-Type": "application/json",
                    "Authorization": f"Bearer {self.api_key}",
                },
                method="POST",
            )
            try:
                with urllib.request.urlopen(req, timeout=self.timeout_s) as resp:
                    body = json.loads(resp.read().decode("utf-8"))
                choices = body.get("choices") or []
                if not choices:
                    raise ValueError(f"OpenAI response missing choices: {body}")
                text = str(choices[0].get("message", {}).get("content", ""))
                return _parse_bridge_plan_json(text)
            except (urllib.error.URLError, urllib.error.HTTPError, TimeoutError, json.JSONDecodeError, ValueError) as exc:
                last_err = exc
                if attempt < self.max_retries:
                    delay = 2.5 * (attempt + 1) if isinstance(exc, urllib.error.HTTPError) and exc.code == 429 else 0.5 * (attempt + 1)
                    time.sleep(delay)
        raise RuntimeError(f"OpenAICompatibleBridgePlanner failed: {last_err}") from last_err


class IterativeBridgeRetriever:
    """
    Iterative multi-hop lexical retriever with Protected Slot Reservation.
    Locks top `hop1_protected_k` Hop-1 results so later hops can never demote or displace them.
    """

    def __init__(
        self,
        index: ContextualizedFTS5Index,
        corpus: ReadOnlyCorpus,
        planner: BridgePlanner,
        *,
        top_k: int = 50,
        hop1_protected_k: int = 30,
        planner_context_k: int = 8,
        max_bridge_hops: int = 2,
        per_query_k: int = 15,
    ) -> None:
        if top_k <= 0:
            raise ValueError("top_k must be positive.")
        if not (0 <= hop1_protected_k <= top_k):
            raise ValueError("hop1_protected_k must be between 0 and top_k.")
        if planner_context_k <= 0:
            raise ValueError("planner_context_k must be positive.")
        if max_bridge_hops < 0:
            raise ValueError("max_bridge_hops must be non-negative.")
        if per_query_k <= 0:
            raise ValueError("per_query_k must be positive.")

        self.index = index
        self.corpus = corpus
        self.planner = planner
        self.top_k = top_k
        self.hop1_protected_k = hop1_protected_k
        self.planner_context_k = planner_context_k
        self.max_bridge_hops = max_bridge_hops
        self.per_query_k = per_query_k
        self._title_map: Optional[Dict[str, str]] = None

    def _get_title_map(self) -> Dict[str, str]:
        if self._title_map is None:
            self._title_map = self.corpus.get_artifact_title_map()
        return self._title_map

    def _to_planner_chunk(self, hit: LexicalHit, source_hop: int) -> PlannerEvidenceChunk:
        chunk = self.corpus.get_chunk(hit.chunk_id)
        if chunk is None:
            ctx_text = ""
        else:
            title = self._get_title_map().get(chunk.artifact_id)
            ctx_text = format_contextualized_text(chunk, title)
        return PlannerEvidenceChunk(
            chunk_id=hit.chunk_id,
            rank=hit.rank,
            score=hit.score,
            contextualized_text=ctx_text,
            source_hop=source_hop,
        )

    def retrieve(
        self,
        query: str,
        *,
        hop1_protected_k: Optional[int] = None,
        on_hop_complete: Optional[Callable[[HopTrace], None]] = None,
    ) -> IterativeRetrievalResult:
        eff_protected_k = self.hop1_protected_k if hop1_protected_k is None else hop1_protected_k
        if not (0 <= eff_protected_k <= self.top_k):
            raise ValueError("hop1_protected_k must be between 0 and top_k.")

        hop1_hits, _ = self.index.search_with_aliases(query, top_k=self.top_k)
        locked_hop1 = hop1_hits[:eff_protected_k]
        overflow_hop1 = hop1_hits[eff_protected_k:]
        locked_ids = {h.chunk_id for h in locked_hop1}

        # Track hop rank lists for per-hop max-pooled weighted RRF
        hop_rank_lists: Dict[int, List[List[str]]] = {
            1: [[h.chunk_id for h in hop1_hits]]
        }
        chunk_meta: Dict[str, Tuple[int, str, Tuple[str, ...]]] = {
            h.chunk_id: (1, query, h.matched_via) for h in hop1_hits
        }
        discovered_facts: List[str] = []
        hop_traces: List[HopTrace] = []
        previous_queries: List[str] = [query]
        prior_new_hits: List[Tuple[LexicalHit, int]] = []
        final_stop_reason = "hop1_only" if self.max_bridge_hops == 0 else "max_hops"

        for hop in range(2, 2 + self.max_bridge_hops):
            # Hop 2 inspects Hop-1 top candidates; Hop 3+ inspects delta-only newly discovered chunks.
            context_chunks: List[PlannerEvidenceChunk] = []
            ctx_seen: set[str] = set()
            if hop == 2:
                for h1 in hop1_hits:
                    if len(context_chunks) >= self.planner_context_k:
                        break
                    if h1.chunk_id not in ctx_seen:
                        ctx_seen.add(h1.chunk_id)
                        context_chunks.append(self._to_planner_chunk(h1, 1))
            else:
                if not prior_new_hits:
                    final_stop_reason = "no_new_evidence"
                    break
                for bh, bhop in prior_new_hits:
                    if len(context_chunks) >= self.planner_context_k:
                        break
                    if bh.chunk_id not in ctx_seen:
                        ctx_seen.add(bh.chunk_id)
                        context_chunks.append(self._to_planner_chunk(bh, bhop))

            ctx_ids = tuple(c.chunk_id for c in context_chunks)
            t0 = time.perf_counter()
            try:
                plan = self.planner.plan_next_hop(query, context_chunks, tuple(previous_queries))
                latency_ms = (time.perf_counter() - t0) * 1000.0
            except Exception as exc:
                latency_ms = (time.perf_counter() - t0) * 1000.0
                final_stop_reason = "planner_error"
                trace = HopTrace(
                    hop=hop,
                    context_chunk_ids=ctx_ids,
                    plan=None,
                    issued_queries=(),
                    new_chunk_ids=(),
                    stop_reason="planner_error",
                    error=str(exc),
                    planner_latency_ms=latency_ms,
                )
                hop_traces.append(trace)
                if on_hop_complete is not None:
                    on_hop_complete(trace)
                break

            for fact in plan.discovered_facts:
                if fact and fact not in discovered_facts:
                    discovered_facts.append(fact)

            if plan.sufficient:
                final_stop_reason = "sufficient"
                trace = HopTrace(
                    hop=hop,
                    context_chunk_ids=ctx_ids,
                    plan=plan,
                    issued_queries=(),
                    new_chunk_ids=(),
                    stop_reason="sufficient",
                    planner_latency_ms=latency_ms,
                )
                hop_traces.append(trace)
                if on_hop_complete is not None:
                    on_hop_complete(trace)
                break

            prev_lower = {pq.strip().lower() for pq in previous_queries}
            next_queries: List[str] = []
            for fq in plan.follow_up_queries:
                cleaned = fq.strip()
                if cleaned and cleaned.lower() not in prev_lower and cleaned.lower() not in {q.lower() for q in next_queries}:
                    next_queries.append(cleaned)
                if len(next_queries) >= 2:
                    break

            if not next_queries:
                final_stop_reason = "no_new_queries"
                trace = HopTrace(
                    hop=hop,
                    context_chunk_ids=ctx_ids,
                    plan=plan,
                    issued_queries=(),
                    new_chunk_ids=(),
                    stop_reason="no_new_queries",
                    planner_latency_ms=latency_ms,
                )
                hop_traces.append(trace)
                if on_hop_complete is not None:
                    on_hop_complete(trace)
                break

            hop_new_hits: List[Tuple[LexicalHit, int]] = []
            hop_new_ids: List[str] = []
            hop_rank_lists.setdefault(hop, [])
            for fq in next_queries:
                previous_queries.append(fq)
                fq_hits, _ = self.index.search_with_aliases(fq, top_k=self.per_query_k)
                hop_rank_lists[hop].append([h.chunk_id for h in fq_hits])
                for h in fq_hits:
                    if h.chunk_id not in ctx_seen:
                        hop_new_hits.append((h, hop))
                        hop_new_ids.append(h.chunk_id)
                    if h.chunk_id not in chunk_meta:
                        chunk_meta[h.chunk_id] = (hop, fq, h.matched_via)

            prior_new_hits = sorted(hop_new_hits, key=lambda pair: (pair[0].rank, pair[0].chunk_id))
            step_stop = "max_hops" if hop == 1 + self.max_bridge_hops else "continue"
            final_stop_reason = step_stop
            trace = HopTrace(
                hop=hop,
                context_chunk_ids=ctx_ids,
                plan=plan,
                issued_queries=tuple(next_queries),
                new_chunk_ids=tuple(hop_new_ids),
                stop_reason=step_stop,
                planner_latency_ms=latency_ms,
            )
            hop_traces.append(trace)
            if on_hop_complete is not None:
                on_hop_complete(trace)

        # Per-Hop Max-Pooled Weighted RRF with minimal anchor seatbelt
        anchor_n = min(eff_protected_k, 2) if eff_protected_k > 0 else 0
        fused = max_pooled_weighted_rrf(
            hop_rank_lists,
            rrf_k=60,
            hop_weights=DEFAULT_HOP_WEIGHTS,
            anchor_top_n=anchor_n,
            anchor_window=min(8, self.top_k),
            top_k=self.top_k,
        )
        assembled: List[IterativeHit] = []
        for fc in fused:
            first_hop, src_q, m_via = chunk_meta.get(fc.chunk_id, (fc.first_hop, query, ("original",)))
            assembled.append(
                IterativeHit(
                    chunk_id=fc.chunk_id,
                    score=fc.rrf_score,
                    rank=fc.rank,
                    source_hop=first_hop,
                    source_query=src_q,
                    matched_via=m_via,
                    baseline_rank=fc.baseline_rank,
                    matched_hops=fc.matched_hops,
                )
            )

        return IterativeRetrievalResult(
            query=query,
            results=tuple(assembled),
            hop_traces=tuple(hop_traces),
            total_hops=1 + len(hop_traces),
            stop_reason=final_stop_reason,
        )


# ---------------------------------------------------------------------------
# Upgrade 3: Grounded-Bridge Reranking / SetR (Top-50 -> Top-K Set Selection)
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class SelectorCandidate:
    """Compact candidate entry passed to a SetR / BridgeSetSelector callback."""

    chunk_id: str
    header_context: str
    hop_origin: str
    rrf_rank: int
    snippet: str


@dataclass(frozen=True)
class SelectedChunk:
    """Single chunk selected by a SetR / BridgeSetSelector callback."""

    chunk_id: str
    covers_requirement: str = ""
    slot_reason: str = ""


@dataclass(frozen=True)
class SetSelectionResult:
    """Validated output from a SetR / BridgeSetSelector callback."""

    requirements: Tuple[str, ...] = ()
    bridge_entities: Tuple[str, ...] = ()
    selected: Tuple[SelectedChunk, ...] = ()
    degraded: bool = False


def assemble_selector_pool(
    fused_ids_rrf_order: Sequence[str],
    baseline_rank_map: Dict[str, Optional[int]],
    *,
    hop1_pool_reserve: int = 30,
    pool_size: int = 50,
) -> List[str]:
    """
    Assemble a balanced Top-`pool_size` selector pool from an RRF-ordered list:
    1. Reserve up to `hop1_pool_reserve` slots for chunks whose `baseline_rank` is in `1..hop1_pool_reserve`.
    2. Fill the remaining `pool_size - len(reserved)` slots with the highest-RRF remaining chunks
       (novel Hop-2/Hop-3 bridge discoveries + Hop-1 `#31+`).
    3. Return the combined deduplicated IDs preserving their descending RRF order.
    """
    if not fused_ids_rrf_order or pool_size <= 0:
        return []
    unique_rrf = list(dict.fromkeys(fused_ids_rrf_order))
    if len(unique_rrf) <= pool_size:
        return unique_rrf

    reserved: List[str] = []
    reserved_set: set[str] = set()
    for cid in unique_rrf:
        if len(reserved) >= min(hop1_pool_reserve, pool_size):
            break
        b_rk = baseline_rank_map.get(cid)
        if b_rk is not None and 1 <= b_rk <= hop1_pool_reserve:
            reserved.append(cid)
            reserved_set.add(cid)

    remaining_slots = max(0, pool_size - len(reserved))
    fill: List[str] = []
    for cid in unique_rrf:
        if len(fill) >= remaining_slots:
            break
        if cid not in reserved_set:
            fill.append(cid)

    selected_set = reserved_set | set(fill)
    return [cid for cid in unique_rrf if cid in selected_set]


def _extract_dual_anchor_excerpt(
    text: str,
    query_terms: Sequence[str],
    fact_terms: Sequence[str],
    *,
    max_window_chars: int = 340,
) -> str:
    """
    Dual-anchor snippet extraction for SetR selector candidates:
    - Window 1 (~half budget): centered on strongest match of query terms (incl. OOV corrections).
    - Window 2 (~half budget): centered on strongest match of bridge/discovered_facts terms
      not already covered by Window 1.
    - Merges overlapping windows; falls back to single full window or head+tail if unmatched.
    """
    cleaned = (text or "").strip()
    if len(cleaned) <= max_window_chars:
        return cleaned

    low = cleaned.lower()

    def _first_match(terms: Sequence[str], exclude_span: Optional[Tuple[int, int]] = None) -> Optional[Tuple[int, int]]:
        best: Optional[Tuple[int, int]] = None
        for t in terms:
            tl = (t or "").lower().strip()
            if len(tl) < 2:
                continue
            start = 0
            while True:
                idx = low.find(tl, start)
                if idx == -1:
                    break
                end = idx + len(tl)
                if exclude_span is None or end <= exclude_span[0] or idx >= exclude_span[1]:
                    if best is None or idx < best[0]:
                        best = (idx, end)
                    break
                start = end
        return best

    half = max(60, (max_window_chars - 5) // 2)
    q_match = _first_match(query_terms)
    f_terms_distinct = [t for t in fact_terms if t.lower() not in {q.lower() for q in query_terms}]

    spans: List[Tuple[int, int]] = []
    if q_match is not None:
        w1_mid = (q_match[0] + q_match[1]) // 2
        w1 = (max(0, w1_mid - half // 2), min(len(cleaned), w1_mid + half // 2))
        f_match = _first_match(f_terms_distinct, exclude_span=w1)
        if f_match is not None:
            w2_mid = (f_match[0] + f_match[1]) // 2
            w2 = (max(0, w2_mid - half // 2), min(len(cleaned), w2_mid + half // 2))
            spans = sorted([w1, w2])
        else:
            full_s = max(0, w1_mid - max_window_chars // 2)
            full_e = min(len(cleaned), full_s + max_window_chars)
            spans = [(full_s, full_e)]
    else:
        f_match = _first_match(f_terms_distinct)
        if f_match is not None:
            w_mid = (f_match[0] + f_match[1]) // 2
            full_s = max(0, w_mid - max_window_chars // 2)
            full_e = min(len(cleaned), full_s + max_window_chars)
            spans = [(full_s, full_e)]
        else:
            return f"{cleaned[:half].rstrip()} ... {cleaned[-half:].lstrip()}"

    # Merge overlapping spans
    merged: List[Tuple[int, int]] = [spans[0]]
    for s, e in spans[1:]:
        ps, pe = merged[-1]
        if s <= pe:
            merged[-1] = (ps, max(pe, e))
        else:
            merged.append((s, e))

    parts = [cleaned[s:e].strip() for s, e in merged if cleaned[s:e].strip()]
    out = " ... ".join(parts)
    if merged[0][0] > 0:
        out = "... " + out
    if merged[-1][1] < len(cleaned):
        out = out + " ..."
    return out


def build_selector_pool(
    query: str,
    candidates: Sequence[Tuple[str, str, str, int, str]],
    *,
    discovered_facts: Sequence[str] = (),
    extra_terms: Sequence[str] = (),
    pool_size: int = 50,
    snippet_chars: int = 340,
    total_char_budget: int = 19000,
) -> List[SelectorCandidate]:
    """
    Build a compact, dual-anchor Top-`pool_size` candidate pool for SetR selection.

    Each input tuple is `(chunk_id, header_context, hop_origin, rrf_rank, content)`.
    Enforces `total_char_budget` cleanly across all candidates.
    """
    if not candidates or pool_size <= 0:
        return []

    query_terms = list(dict.fromkeys([
        *clean_query_tokens(query),
        *(t.lower().strip() for t in extra_terms if t and len(t.strip()) >= 2),
    ]))
    fact_terms: List[str] = []
    for fact in discovered_facts:
        for tok in clean_query_tokens(fact):
            if tok not in query_terms and tok not in fact_terms:
                fact_terms.append(tok)
    fact_terms = fact_terms[:20]

    pool: List[SelectorCandidate] = []
    used = 0
    for chunk_id, header, hop_origin, rrf_rank, content in candidates[:pool_size]:
        remaining = total_char_budget - used
        if remaining < 80:
            break
        cap = min(snippet_chars, remaining)
        snip = _extract_dual_anchor_excerpt(
            content or "",
            query_terms,
            fact_terms,
            max_window_chars=cap,
        )
        # Overhead covers formatted id/header/origin metadata line
        used += len(chunk_id) + len(header) + len(snip) + 32
        pool.append(
            SelectorCandidate(
                chunk_id=chunk_id,
                header_context=header,
                hop_origin=hop_origin,
                rrf_rank=rrf_rank,
                snippet=snip,
            )
        )
    return pool


def apply_set_selection(
    pool_ids: Sequence[str],
    selection: Optional[SetSelectionResult],
    *,
    target_k: int = 8,
) -> Tuple[List[str], Dict[str, str], List[str]]:
    """
    Deterministically validate a SetSelectionResult against the exact `pool_ids` provided:
    - Drops hallucinated/unknown chunk IDs.
    - Deduplicates while preserving selector order.
    - Backfills up to `target_k` from `pool_ids` (RRF order) if selection is partial/None/degraded.
    - Appends all remaining unselected pool IDs in RRF order so R@25 / R@50 are preserved.

    Returns `(reordered_ids, slot_reason_by_id, valid_selected_ids)`.
    """
    allowed = set(pool_ids)
    valid_selected: List[str] = []
    slot_reasons: Dict[str, str] = {}
    seen: set[str] = set()

    if selection is not None and not selection.degraded:
        for sc in selection.selected:
            cid = (sc.chunk_id or "").strip()
            if not cid or cid not in allowed or cid in seen:
                continue
            seen.add(cid)
            valid_selected.append(cid)
            if sc.slot_reason:
                slot_reasons[cid] = sc.slot_reason.strip()
            if len(valid_selected) >= target_k:
                break

    # Build top-target_k: valid selector picks first, then deterministic RRF backfill
    top_ids = list(valid_selected)
    top_set = set(top_ids)
    for cid in pool_ids:
        if len(top_ids) >= target_k:
            break
        if cid not in top_set:
            top_set.add(cid)
            top_ids.append(cid)

    # Append remaining unselected candidates in exact RRF order
    tail_ids = [cid for cid in pool_ids if cid not in top_set]
    return top_ids + tail_ids, slot_reasons, valid_selected
