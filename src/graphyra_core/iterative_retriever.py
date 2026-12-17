"""Iterative Bridge Retrieval with protected Hop-1 slots and pluggable LLM bridge planning."""

from __future__ import annotations

import json
import os
import re
import time
import urllib.error
import urllib.request
from dataclasses import dataclass
from typing import Dict, List, Optional, Protocol, Sequence, Tuple

from graphyra_core.corpus import ReadOnlyCorpus, format_contextualized_text
from graphyra_core.lexical_index import ContextualizedFTS5Index, LexicalHit


@dataclass(frozen=True)
class PlannerEvidenceChunk:
    """Contextualized evidence chunk passed to a BridgePlanner."""

    chunk_id: str
    rank: int
    score: float
    contextualized_text: str
    source_hop: int


@dataclass(frozen=True)
class BridgePlan:
    """Structured planner output guiding the next retrieval hop."""

    sufficient: bool
    bridge_entities: Tuple[str, ...] = ()
    follow_up_queries: Tuple[str, ...] = ()
    reasoning: str = ""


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
    reasoning = str(data.get("reasoning") or "").strip()

    if not isinstance(raw_entities, list) or not isinstance(raw_queries, list):
        raise ValueError("'bridge_entities' and 'follow_up_queries' must be JSON lists.")

    entities = tuple(str(e).strip() for e in raw_entities if str(e).strip())
    queries = tuple(str(q).strip() for q in raw_queries if str(q).strip())[:2]
    if sufficient:
        queries = ()
    return BridgePlan(
        sufficient=sufficient,
        bridge_entities=entities,
        follow_up_queries=queries,
        reasoning=reasoning,
    )


def _build_planner_prompt(
    query: str,
    evidence_chunks: Sequence[PlannerEvidenceChunk],
    previous_queries: Sequence[str],
    max_chunk_chars: int = 1200,
) -> str:
    chunk_blocks: List[str] = []
    for ch in evidence_chunks:
        txt = ch.contextualized_text
        if len(txt) > max_chunk_chars:
            txt = txt[:max_chunk_chars].rstrip() + "..."
        chunk_blocks.append(f"[{ch.chunk_id} | hop={ch.source_hop} | rank={ch.rank}]\n{txt}")

    prev_str = json.dumps(list(previous_queries), ensure_ascii=False)
    evidence_str = "\n\n---\n\n".join(chunk_blocks) if chunk_blocks else "(no chunks retrieved)"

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

    def retrieve(self, query: str) -> IterativeRetrievalResult:
        hop1_hits, _ = self.index.search_with_aliases(query, top_k=self.top_k)
        locked_hop1 = hop1_hits[: self.hop1_protected_k]
        overflow_hop1 = hop1_hits[self.hop1_protected_k :]
        locked_ids = {h.chunk_id for h in locked_hop1}

        # Track bridge hits keyed by chunk_id:
        # [first_hop, hit_count, best_score, first_hit, first_query]
        bridge_stats: Dict[str, Tuple[int, int, float, LexicalHit, str]] = {}
        hop_traces: List[HopTrace] = []
        previous_queries: List[str] = [query]
        prior_new_hits: List[Tuple[LexicalHit, int]] = []
        final_stop_reason = "hop1_only" if self.max_bridge_hops == 0 else "max_hops"

        for hop in range(2, 2 + self.max_bridge_hops):
            # Prioritize highest-ranked newly discovered bridge chunks + top Hop-1 chunks
            context_chunks: List[PlannerEvidenceChunk] = []
            ctx_seen: set[str] = set()
            for bh, bhop in prior_new_hits:
                if len(context_chunks) >= self.planner_context_k:
                    break
                if bh.chunk_id not in ctx_seen:
                    ctx_seen.add(bh.chunk_id)
                    context_chunks.append(self._to_planner_chunk(bh, bhop))
            for h1 in hop1_hits:
                if len(context_chunks) >= self.planner_context_k:
                    break
                if h1.chunk_id not in ctx_seen:
                    ctx_seen.add(h1.chunk_id)
                    context_chunks.append(self._to_planner_chunk(h1, 1))

            ctx_ids = tuple(c.chunk_id for c in context_chunks)
            t0 = time.perf_counter()
            try:
                plan = self.planner.plan_next_hop(query, context_chunks, tuple(previous_queries))
                latency_ms = (time.perf_counter() - t0) * 1000.0
            except Exception as exc:
                latency_ms = (time.perf_counter() - t0) * 1000.0
                final_stop_reason = "planner_error"
                hop_traces.append(
                    HopTrace(
                        hop=hop,
                        context_chunk_ids=ctx_ids,
                        plan=None,
                        issued_queries=(),
                        new_chunk_ids=(),
                        stop_reason="planner_error",
                        error=str(exc),
                        planner_latency_ms=latency_ms,
                    )
                )
                break

            if plan.sufficient:
                final_stop_reason = "sufficient"
                hop_traces.append(
                    HopTrace(
                        hop=hop,
                        context_chunk_ids=ctx_ids,
                        plan=plan,
                        issued_queries=(),
                        new_chunk_ids=(),
                        stop_reason="sufficient",
                        planner_latency_ms=latency_ms,
                    )
                )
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
                hop_traces.append(
                    HopTrace(
                        hop=hop,
                        context_chunk_ids=ctx_ids,
                        plan=plan,
                        issued_queries=(),
                        new_chunk_ids=(),
                        stop_reason="no_new_queries",
                        planner_latency_ms=latency_ms,
                    )
                )
                break

            hop_new_hits: List[Tuple[LexicalHit, int]] = []
            hop_new_ids: List[str] = []
            for fq in next_queries:
                previous_queries.append(fq)
                fq_hits, _ = self.index.search_with_aliases(fq, top_k=self.per_query_k)
                for h in fq_hits:
                    if h.chunk_id in locked_ids:
                        continue
                    if h.chunk_id not in bridge_stats:
                        bridge_stats[h.chunk_id] = (hop, 1, h.score, h, fq)
                        hop_new_hits.append((h, hop))
                        hop_new_ids.append(h.chunk_id)
                    else:
                        first_hop, count, best_score, first_hit, first_q = bridge_stats[h.chunk_id]
                        bridge_stats[h.chunk_id] = (
                            first_hop,
                            count + 1,
                            max(best_score, h.score),
                            first_hit,
                            first_q,
                        )

            prior_new_hits = sorted(hop_new_hits, key=lambda pair: (pair[0].rank, pair[0].chunk_id))
            step_stop = "max_hops" if hop == 1 + self.max_bridge_hops else "continue"
            final_stop_reason = step_stop
            hop_traces.append(
                HopTrace(
                    hop=hop,
                    context_chunk_ids=ctx_ids,
                    plan=plan,
                    issued_queries=tuple(next_queries),
                    new_chunk_ids=tuple(hop_new_ids),
                    stop_reason=step_stop,
                    planner_latency_ms=latency_ms,
                )
            )

        # Protected Slot Assembly
        assembled: List[IterativeHit] = []
        placed_ids: set[str] = set()

        for h in locked_hop1:
            placed_ids.add(h.chunk_id)
            assembled.append(
                IterativeHit(
                    chunk_id=h.chunk_id,
                    score=h.score,
                    rank=len(assembled) + 1,
                    source_hop=1,
                    source_query=query,
                    matched_via=h.matched_via,
                )
            )

        ordered_bridge = sorted(
            bridge_stats.values(),
            key=lambda item: (item[0], -item[1], -item[2], item[3].chunk_id),
        )
        for first_hop, _count, best_score, first_hit, first_q in ordered_bridge:
            if len(assembled) >= self.top_k:
                break
            if first_hit.chunk_id in placed_ids:
                continue
            placed_ids.add(first_hit.chunk_id)
            assembled.append(
                IterativeHit(
                    chunk_id=first_hit.chunk_id,
                    score=best_score,
                    rank=len(assembled) + 1,
                    source_hop=first_hop,
                    source_query=first_q,
                    matched_via=first_hit.matched_via,
                )
            )

        for h in overflow_hop1:
            if len(assembled) >= self.top_k:
                break
            if h.chunk_id in placed_ids:
                continue
            placed_ids.add(h.chunk_id)
            assembled.append(
                IterativeHit(
                    chunk_id=h.chunk_id,
                    score=h.score,
                    rank=len(assembled) + 1,
                    source_hop=1,
                    source_query=query,
                    matched_via=h.matched_via,
                )
            )

        return IterativeRetrievalResult(
            query=query,
            results=tuple(assembled),
            hop_traces=tuple(hop_traces),
            total_hops=1 + len(hop_traces),
            stop_reason=final_stop_reason,
        )
