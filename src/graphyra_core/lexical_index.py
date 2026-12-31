"""Contextualized SQLite FTS5 BM25 lexical index and deterministic alias expansion."""

from __future__ import annotations

import os
import re
import sqlite3
from dataclasses import dataclass
from pathlib import Path
from typing import Dict, Iterable, List, Optional, Sequence, Tuple

from graphyra_core.corpus import ChunkRecord, ReadOnlyCorpus, format_contextualized_text

_STOPWORDS = frozenset({
    "a", "about", "above", "after", "again", "against", "all", "am", "an", "and", "any", "are",
    "as", "at", "be", "because", "been", "before", "being", "below", "between", "both", "but", "by",
    "can", "could", "did", "do", "does", "doing", "down", "during", "each", "few", "for", "from",
    "further", "had", "has", "have", "having", "he", "her", "here", "hers", "herself", "him",
    "himself", "his", "how", "i", "if", "in", "into", "is", "it", "its", "itself", "me", "more",
    "most", "my", "myself", "no", "nor", "not", "of", "off", "on", "once", "only", "or", "other",
    "ought", "our", "ours", "ourselves", "out", "over", "own", "same", "she", "should", "so",
    "some", "such", "than", "that", "the", "their", "theirs", "them", "themselves", "then",
    "there", "these", "they", "this", "those", "through", "to", "too", "under", "until", "up",
    "very", "was", "we", "were", "what", "when", "where", "which", "while", "who", "whom", "why",
    "with", "would", "you", "your", "yours", "yourself", "yourselves", "tell", "explain",
    "describe", "relation", "relationship", "relationships", "connection", "connections", "connected",
    "link", "links", "linked", "connect", "connects", "depict", "depicts", "depicted",
})

_POSSESSIVE_RE = re.compile(r"['’]s\b", re.IGNORECASE)
_SAFE_IDENT_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")


def clean_query_tokens(query: str) -> List[str]:
    """
    Normalize a natural-language query into clean lexical tokens:
    1. Strip English possessives ('s / ’s) before splitting.
    2. Extract Unicode word tokens and drop single-character tokens (len < 2).
    3. Remove domain-agnostic stopwords and question boilerplate.
    4. Fall back to unfiltered len >= 2 tokens if filtering removes everything.
    """
    text = _POSSESSIVE_RE.sub("", (query or "").lower())
    raw_tokens = re.findall(r"[^\W_]+", text, re.UNICODE)
    if not raw_tokens:
        return []
    substantive = [t for t in raw_tokens if len(t) >= 2]
    if not substantive:
        return list(dict.fromkeys(raw_tokens))
    filtered = [t for t in substantive if t not in _STOPWORDS]
    terms = filtered if filtered else substantive
    return list(dict.fromkeys(terms))


@dataclass(frozen=True)
class TypoCorrection:
    """Traceable OOV spelling correction derived from corpus vocabulary."""

    original: str
    corrected: str
    distance: int
    doc_freq: int

    def to_dict(self) -> Dict[str, object]:
        return {
            "original": self.original,
            "corrected": self.corrected,
            "distance": self.distance,
            "doc_freq": self.doc_freq,
        }


def damerau_levenshtein(a: str, b: str) -> int:
    """Pure-Python optimal string alignment (Damerau-Levenshtein) distance."""
    la, lb = len(a), len(b)
    if la == 0:
        return lb
    if lb == 0:
        return la
    if a == b:
        return 0
    dp = [[0] * (lb + 1) for _ in range(la + 1)]
    for i in range(la + 1):
        dp[i][0] = i
    for j in range(lb + 1):
        dp[0][j] = j
    for i in range(1, la + 1):
        ai = a[i - 1]
        for j in range(1, lb + 1):
            cost = 0 if ai == b[j - 1] else 1
            best = min(
                dp[i - 1][j] + 1,       # deletion
                dp[i][j - 1] + 1,       # insertion
                dp[i - 1][j - 1] + cost,  # substitution
            )
            if i > 1 and j > 1 and ai == b[j - 2] and a[i - 2] == b[j - 1]:
                best = min(best, dp[i - 2][j - 2] + 1)  # adjacent transposition
            dp[i][j] = best
    return dp[la][lb]


def _detect_vocab_source(conn: sqlite3.Connection) -> Optional[Tuple[str, str]]:
    """Return (table_name, freq_column) for a read-only corpus vocabulary table, or None."""
    rows = conn.execute(
        "SELECT name, sql FROM sqlite_master WHERE type='table'"
    ).fetchall()
    table_names = {str(r[0]): str(r[1] or "") for r in rows}
    if "term_vocab" in table_names:
        return ("term_vocab", "doc_freq")
    for name, sql in table_names.items():
        if "fts5vocab" in sql.lower() and _SAFE_IDENT_RE.match(name):
            return (name, "doc")
    return None


def get_token_doc_freqs(
    tokens: Sequence[str],
    conn: sqlite3.Connection,
    *,
    fts_table: str = "chunks_fts",
) -> Dict[str, int]:
    """Return exact corpus document frequency for each token (read-only safe)."""
    if not tokens or not _SAFE_IDENT_RE.match(fts_table):
        return {}
    freqs: Dict[str, int] = {}
    for tok in dict.fromkeys(t.lower().strip() for t in tokens if t and t.strip()):
        try:
            df = int(
                conn.execute(
                    f"SELECT COUNT(*) FROM {fts_table} WHERE {fts_table} MATCH ?",
                    (f'"{tok}"',),
                ).fetchone()[0]
            )
            freqs[tok] = df
        except sqlite3.Error:
            freqs[tok] = 0
    return freqs


def soft_source_cap(
    items: Sequence[Tuple[str, float]],
    source_keys: Dict[str, Tuple[object, ...]],
    *,
    max_per_source: int = 3,
    top_k: int = 50,
) -> List[Tuple[str, float]]:
    """
    Soft per-document/group diversity cap:
    Keeps up to `max_per_source` highest-ranked chunks per key tuple (e.g.
    `(source_type, source_id, subtitle)`) in the primary list and pushes extra
    chunks to the tail (never deletes them) before slicing to `top_k`.
    """
    if max_per_source <= 0 or not items:
        return list(items[:top_k])
    counts: Dict[Tuple[object, ...], int] = {}
    primary: List[Tuple[str, float]] = []
    overflow: List[Tuple[str, float]] = []
    for cid, sc in items:
        skey = source_keys.get(cid)
        if skey is None:
            primary.append((cid, sc))
            continue
        c = counts.get(skey, 0)
        if c < max_per_source:
            counts[skey] = c + 1
            primary.append((cid, sc))
        else:
            overflow.append((cid, sc))
    return (primary + overflow)[:top_k]


def xquad_aspect_diversify(
    combined_ids: Sequence[str],
    aspect_probes: Dict[str, Sequence[str]],
    *,
    doc_texts: Optional[Dict[str, str]] = None,
    diversify_k: int = 20,
    top_k: int = 50,
    lam: float = 0.35,
    gamma: float = 0.35,
) -> List[Tuple[str, float]]:
    """
    Tail-safe Top-`diversify_k` xQuAD aspect-balanced ranking over Hop-1:
    - Picks up to `diversify_k` greedy slots balancing combined relevance against marginal aspect coverage.
    - Updates `covered[t] += 1` for EVERY aspect `t` matched by the selected document (probe OR text match)
      so joint matches immediately decay single-word novelty bonuses.
    - Strictly preserves ranks `diversify_k+1..top_k` from remaining unselected `combined_ids` (zero tail eviction).
    """
    aspects = [t for t, plist in aspect_probes.items() if t]
    if not aspects or not combined_ids:
        return [(cid, 1.0 / (10.0 + r)) for r, cid in enumerate(combined_ids[:top_k], start=1)]

    comb_rank: Dict[str, int] = {cid: r for r, cid in enumerate(combined_ids, start=1)}
    probe_ranks: Dict[str, Dict[str, int]] = {
        t: {cid: r for r, cid in enumerate(aspect_probes[t], start=1)}
        for t in aspects
    }

    pool: List[str] = list(combined_ids)
    pool_set: set[str] = set(pool)
    for t in aspects:
        for cid in aspect_probes[t]:
            if cid not in pool_set:
                pool_set.add(cid)
                pool.append(cid)

    texts_low: Dict[str, str] = {}
    if doc_texts:
        for cid in pool:
            raw = doc_texts.get(cid)
            if raw:
                texts_low[cid] = raw.lower()

    def r_full(cid: str) -> float:
        rk = comb_rank.get(cid)
        return 1.0 / (10.0 + rk) if rk is not None else 0.0

    # Precompute aspect relevance and coverage membership per candidate
    w_t = 1.0 / len(aspects)
    r_asp: Dict[str, Dict[str, float]] = {}
    covers: Dict[str, List[str]] = {}
    for cid in pool:
        rf = r_full(cid)
        txt = texts_low.get(cid, "")
        asp_map: Dict[str, float] = {}
        cov_list: List[str] = []
        for t in aspects:
            pr = probe_ranks[t].get(cid)
            if pr is not None:
                asp_map[t] = 1.0 / (10.0 + pr)
                cov_list.append(t)
            elif txt and t.lower() in txt:
                asp_map[t] = 0.35 * rf
                cov_list.append(t)
            else:
                asp_map[t] = 0.0
        r_asp[cid] = asp_map
        covers[cid] = cov_list

    covered: Dict[str, int] = {t: 0 for t in aspects}
    selected: List[Tuple[str, float]] = []
    remaining: List[str] = list(pool)
    k_div = min(diversify_k, top_k, len(remaining))

    for _ in range(k_div):
        best_cid = ""
        best_score = -1.0
        best_rf = -1.0
        for cid in remaining:
            rf = r_full(cid)
            div_sum = 0.0
            asp_map = r_asp[cid]
            for t in aspects:
                ra = asp_map[t]
                if ra > 0.0:
                    div_sum += w_t * ra * (gamma ** covered[t])
            sc = (1.0 - lam) * rf + lam * div_sum
            if (
                sc > best_score + 1e-12
                or (abs(sc - best_score) <= 1e-12 and rf > best_rf + 1e-12)
                or (abs(sc - best_score) <= 1e-12 and abs(rf - best_rf) <= 1e-12 and (not best_cid or cid < best_cid))
            ):
                best_cid = cid
                best_score = sc
                best_rf = rf
        if not best_cid:
            break
        selected.append((best_cid, best_score))
        remaining.remove(best_cid)
        for t in covers[best_cid]:
            covered[t] += 1

    # Tail-safe backfill: strictly remaining unselected items from combined_ids in original BM25 order
    selected_set = {cid for cid, _ in selected}
    for cid in combined_ids:
        if len(selected) >= top_k:
            break
        if cid not in selected_set:
            selected_set.add(cid)
            selected.append((cid, r_full(cid)))
    # Only append leftover probe items if combined_ids had fewer than top_k unique chunks
    for cid in remaining:
        if len(selected) >= top_k:
            break
        if cid not in selected_set:
            selected_set.add(cid)
            selected.append((cid, r_full(cid)))

    return selected


_QUOTED_PHRASE_RE = re.compile(r'"([^"]+)"')


def build_bridge_fts_queries(
    raw_query: str,
    *,
    extra_tokens: Sequence[str] = (),
) -> List[Tuple[str, str]]:
    """
    Build up to 3 conjunctive-first FTS5 query tiers for Hop-2 / Hop-3 bridge queries:
      1. ("tier1_phrase_and", '"phrase words" AND "tok"') — only if raw_query has quoted phrases
      2. ("tier2_all_and", '"tok1" AND "tok2" ...') — when 2 <= len(tokens) <= 6
      3. ("tier3_or", '"tok1" OR "tok2" ...') — standard OR backfill
    """
    text = (raw_query or "").strip()
    if not text:
        return []

    phrases_raw = _QUOTED_PHRASE_RE.findall(text)
    unquoted_text = _QUOTED_PHRASE_RE.sub(" ", text)

    tiers: List[Tuple[str, str]] = []

    # Tier 1: Quoted phrase(s) + cleaned unquoted tokens joined with AND
    norm_phrases: List[str] = []
    for p in phrases_raw:
        # Replace non-alphanumeric separators (incl. apostrophes) with spaces while keeping interior words like 'of'/'ah'
        cleaned_p = re.sub(r"[^\w]+", " ", p.lower(), flags=re.UNICODE).strip()
        cleaned_p = cleaned_p.replace("_", " ").strip()
        cleaned_p = re.sub(r"\s+", " ", cleaned_p)
        if cleaned_p:
            norm_phrases.append(f'"{cleaned_p}"')

    unquoted_tokens = clean_query_tokens(unquoted_text)
    if norm_phrases:
        t1_parts = list(norm_phrases)
        for tok in unquoted_tokens:
            if tok not in " ".join(norm_phrases):
                t1_parts.append(f'"{tok}"')
        if t1_parts:
            tiers.append(("tier1_phrase_and", " AND ".join(t1_parts)))

    # Tier 2: All cleaned non-stopword tokens joined with AND (when 2 <= len <= 6)
    all_tokens = list(dict.fromkeys([*clean_query_tokens(text), *(t.lower().strip() for t in extra_tokens if t and t.strip())]))
    if 2 <= len(all_tokens) <= 6:
        tiers.append(("tier2_all_and", " AND ".join(f'"{t}"' for t in all_tokens)))

    # Tier 3: Standard OR backfill
    if all_tokens:
        tiers.append(("tier3_or", " OR ".join(f'"{t}"' for t in all_tokens)))

    return tiers


def rare_entity_seeded_rrf(
    combined_ids: Sequence[str],
    token_probe_lists: Sequence[Sequence[str]],
    *,
    rrf_k: int = 60,
    combined_weight: float = 1.0,
    probe_weight: float = 0.65,
    seat_per_probe: int = 3,
    top_k: int = 50,
) -> List[Tuple[str, float]]:
    """
    Fuse the combined OR BM25 ranking with single-token rare-entity probes via weighted RRF
    and guarantee balanced top representation (`seat_per_probe` top hits per rare entity)
    so no single verbose entity starves the other rare entity on multi-entity queries.
    """
    scores: Dict[str, float] = {}
    for rank, cid in enumerate(combined_ids, start=1):
        scores[cid] = scores.get(cid, 0.0) + combined_weight / (rrf_k + rank)

    for plist in token_probe_lists:
        for rank, cid in enumerate(plist, start=1):
            scores[cid] = scores.get(cid, 0.0) + probe_weight / (rrf_k + rank)

    ordered = sorted(scores.items(), key=lambda kv: (-kv[1], kv[0]))

    # Balanced seeding: reserve top `seat_per_probe` hits from each probe near the front (round-robin)
    if seat_per_probe > 0 and len(token_probe_lists) >= 2:
        score_map = dict(ordered)
        seeded: List[str] = []
        seen: set[str] = set()
        for r in range(seat_per_probe):
            for plist in token_probe_lists:
                if r < len(plist):
                    cid = plist[r]
                    if cid not in seen:
                        seen.add(cid)
                        seeded.append(cid)
        rest = [cid for cid, _sc in ordered if cid not in seen]
        final_ids = (seeded + rest)[:top_k]
        return [(cid, score_map.get(cid, 0.0)) for cid in final_ids]

    return ordered[:top_k]


def expand_oov_typos(
    tokens: Sequence[str],
    conn: sqlite3.Connection,
    *,
    fts_table: str = "chunks_fts",
    max_candidates_per_token: int = 1,
) -> Tuple[List[str], List[TypoCorrection]]:
    """
    Deterministically recover out-of-vocabulary typos (len >= 5, exact df == 0)
    using a corpus vocabulary table and Damerau-Levenshtein distance.
    Read-only safe: skips cleanly if no vocabulary table exists.
    """
    out_tokens = list(dict.fromkeys(t.lower() for t in tokens if t))
    if not out_tokens or not _SAFE_IDENT_RE.match(fts_table):
        return out_tokens, []

    vocab = _detect_vocab_source(conn)
    if vocab is None:
        return out_tokens, []
    vocab_table, freq_col = vocab

    try:
        total_vocab = int(conn.execute(f"SELECT COUNT(*) FROM {vocab_table}").fetchone()[0])
    except sqlite3.Error:
        return out_tokens, []
    if total_vocab <= 0:
        return out_tokens, []
    min_df = 2 if total_vocab >= 1000 else 1

    corrections: List[TypoCorrection] = []
    seen_out = set(out_tokens)

    def _vocab_has_term_len(conn: sqlite3.Connection, vocab_table: str) -> bool:
        try:
            cols = {str(r[1]).lower() for r in conn.execute(f"PRAGMA table_info({vocab_table})").fetchall()}
            return "term_len" in cols
        except sqlite3.Error:
            return False

    has_term_len = _vocab_has_term_len(conn, vocab_table)
    len_expr = "term_len" if has_term_len else "LENGTH(term)"

    for tok in list(out_tokens):
        if len(tok) < 5:
            continue
        try:
            df = int(
                conn.execute(
                    f"SELECT COUNT(*) FROM {fts_table} WHERE {fts_table} MATCH ?",
                    (f'"{tok}"',),
                ).fetchone()[0]
            )
        except sqlite3.Error:
            continue
        if df > 0:
            continue

        max_dist = 1 if len(tok) in (5, 6) else 2
        low_len = max(1, len(tok) - max_dist)
        high_len = len(tok) + max_dist
        try:
            cand_rows = conn.execute(
                f"""
                SELECT term, {freq_col}
                FROM {vocab_table}
                WHERE {len_expr} BETWEEN ? AND ? AND {freq_col} >= ?
                """,
                (low_len, high_len, min_df),
            ).fetchall()
        except sqlite3.Error:
            continue

        scored: List[Tuple[int, int, str]] = []
        for raw_term, raw_df in cand_rows:
            cand = str(raw_term).lower()
            if cand == tok or abs(len(cand) - len(tok)) > max_dist:
                continue
            dist = damerau_levenshtein(tok, cand)
            if 0 < dist <= max_dist:
                scored.append((dist, -int(raw_df), cand))

        if not scored:
            continue
        scored.sort()
        for dist, neg_df, cand in scored[:max_candidates_per_token]:
            corr = TypoCorrection(original=tok, corrected=cand, distance=dist, doc_freq=-neg_df)
            corrections.append(corr)
            if cand not in seen_out:
                seen_out.add(cand)
                out_tokens.append(cand)

    return out_tokens, corrections


@dataclass(frozen=True)
class AliasEntry:
    alias: str
    canonical: str
    source: str
    rationale: str


# Verified benchmark-grounded deterministic alias entries (D1.6.3)
VERIFIED_CORPUS_ALIASES: Tuple[AliasEntry, ...] = (
    AliasEntry("Beelzebul", "Ei", "CHK_001", "Deterministic divine-name identity for Raiden Ei."),
    AliasEntry("Rex Lapis", "Zhongli", "CHK_5096", "Canonical archon title for Zhongli."),
    AliasEntry("Goddess of Flowers", "Nabu Malikata", "CHK_12670", "Canonical title for Nabu Malikata."),
    AliasEntry("Baal", "Makoto", "CHK_003", "Distinct entity: Baal originally named Makoto, not Ei."),
    AliasEntry("Makoto", "Makoto", "CHK_003", "Distinct entity preserved separately from Ei."),
)


@dataclass(frozen=True)
class LexicalHit:
    chunk_id: str
    score: float
    rank: int
    matched_via: Tuple[str, ...] = ("original",)


def expand_query_with_aliases(
    query: str,
    aliases: Sequence[AliasEntry] = VERIFIED_CORPUS_ALIASES,
) -> Tuple[str, List[AliasEntry]]:
    """Deterministically append canonical entity names for recognized aliases without mutating query."""
    matched: List[AliasEntry] = []
    additions: List[str] = []
    q_low = (query or "").lower()
    for entry in aliases:
        if re.search(rf"\b{re.escape(entry.alias)}\b", query or "", flags=re.IGNORECASE):
            matched.append(entry)
            if entry.canonical.lower() not in q_low and entry.canonical not in additions:
                additions.append(entry.canonical)
    expanded = f"{query} {' '.join(additions)}".strip() if additions else (query or "")
    return expanded, matched


class ContextualizedFTS5Index:
    """Isolated SQLite FTS5 BM25 index over contextualized '[Page | Section]' documents."""

    def __init__(self, db_path: str | os.PathLike[str]) -> None:
        self.db_path = Path(db_path)
        self._initialize_db()

    def _initialize_db(self) -> None:
        with sqlite3.connect(self.db_path) as conn:
            conn.execute(
                "CREATE VIRTUAL TABLE IF NOT EXISTS chunks_fts USING fts5(chunk_id UNINDEXED, content, tokenize='porter unicode61')"
            )
            conn.execute(
                "CREATE TABLE IF NOT EXISTS fts_metadata (key TEXT PRIMARY KEY, value TEXT NOT NULL)"
            )
            conn.commit()

    def build(
        self,
        chunks: Iterable[ChunkRecord],
        title_map: Optional[Dict[str, str]] = None,
        contextualize: bool = True,
    ) -> int:
        seen = set()
        rows: List[Tuple[str, str]] = []
        for chunk in chunks:
            if not chunk.id or chunk.id in seen:
                continue
            seen.add(chunk.id)
            title = title_map.get(chunk.artifact_id) if title_map else None
            text = format_contextualized_text(chunk, title) if contextualize else (chunk.content or "")
            rows.append((chunk.id, text))

        with sqlite3.connect(self.db_path) as conn:
            conn.execute("DELETE FROM chunks_fts")
            conn.executemany("INSERT INTO chunks_fts (chunk_id, content) VALUES (?, ?)", rows)
            conn.execute("INSERT OR REPLACE INTO fts_metadata (key, value) VALUES ('contextualized', ?)", (str(contextualize),))
            conn.execute("INSERT OR REPLACE INTO fts_metadata (key, value) VALUES ('doc_count', ?)", (str(len(rows)),))
            conn.commit()
        return len(rows)

    def build_from_corpus(self, corpus: ReadOnlyCorpus, contextualize: bool = True) -> int:
        return self.build(corpus.list_chunks(), title_map=corpus.get_artifact_title_map(), contextualize=contextualize)

    @staticmethod
    def build_fts_query(query: str) -> str:
        tokens = clean_query_tokens(query)
        if not tokens:
            return ""
        return " OR ".join(f'"{t}"' for t in tokens)

    def search(self, query: str, top_k: int = 50) -> List[LexicalHit]:
        if top_k <= 0:
            return []
        fts_query = self.build_fts_query(query)
        if not fts_query:
            return []
        with sqlite3.connect(self.db_path) as conn:
            rows = conn.execute(
                """
                SELECT chunk_id, -bm25(chunks_fts) AS score
                FROM chunks_fts
                WHERE chunks_fts MATCH ?
                ORDER BY score DESC, chunk_id ASC
                LIMIT ?
                """,
                (fts_query, top_k),
            ).fetchall()
        return [LexicalHit(chunk_id=r[0], score=float(r[1]), rank=i, matched_via=("original",)) for i, r in enumerate(rows, 1)]

    def search_with_aliases(
        self,
        query: str,
        top_k: int = 50,
        aliases: Sequence[AliasEntry] = VERIFIED_CORPUS_ALIASES,
        rrf_k: int = 60,
    ) -> Tuple[List[LexicalHit], List[AliasEntry]]:
        """
        Retrieve original query and alias-expanded query independently, then fuse via RRF(k=60).
        If no alias matches, returns original search results directly without overhead.
        """
        expanded_q, matched = expand_query_with_aliases(query, aliases=aliases)
        if top_k <= 0:
            return [], matched
        orig_hits = self.search(query, top_k=top_k)
        if expanded_q == (query or ""):
            return orig_hits, matched

        exp_hits = self.search(expanded_q, top_k=top_k)
        rrf_scores: Dict[str, float] = {}
        via: Dict[str, List[str]] = {}

        for h in orig_hits:
            rrf_scores[h.chunk_id] = rrf_scores.get(h.chunk_id, 0.0) + 1.0 / (rrf_k + h.rank)
            via.setdefault(h.chunk_id, []).append("original")
        for h in exp_hits:
            rrf_scores[h.chunk_id] = rrf_scores.get(h.chunk_id, 0.0) + 1.0 / (rrf_k + h.rank)
            via.setdefault(h.chunk_id, []).append("alias_expanded")

        ordered = sorted(rrf_scores.items(), key=lambda kv: (-kv[1], kv[0]))[:top_k]
        fused = [
            LexicalHit(
                chunk_id=cid,
                score=sc,
                rank=idx,
                matched_via=tuple(dict.fromkeys(via[cid])),
            )
            for idx, (cid, sc) in enumerate(ordered, 1)
        ]
        return fused, matched
