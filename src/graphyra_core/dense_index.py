"""Optional Dense-Sparse Hybrid Retrieval index (`graphyra[hybrid]` extra, lazy numpy import)."""

from __future__ import annotations

import json
import os
from dataclasses import dataclass
from pathlib import Path
from typing import Dict, List, Optional, Sequence, Tuple


@dataclass(frozen=True)
class DenseIndexMeta:
    model_name: str
    dimensions: int
    chunk_count: int
    corpus_version: str


def hybrid_rrf_fuse(
    bm25_ids: Sequence[str],
    dense_ids: Sequence[str],
    *,
    rrf_k: int = 60,
    bm25_weight: float = 1.0,
    dense_weight: float = 1.0,
    top_k: int = 50,
) -> List[Tuple[str, float]]:
    """Stdlib-only weighted RRF combining BM25 and dense ranked ID lists."""
    scores: Dict[str, float] = {}
    for rank, cid in enumerate(bm25_ids, start=1):
        scores[cid] = scores.get(cid, 0.0) + bm25_weight / (rrf_k + rank)
    for rank, cid in enumerate(dense_ids, start=1):
        scores[cid] = scores.get(cid, 0.0) + dense_weight / (rrf_k + rank)
    return sorted(scores.items(), key=lambda kv: (-kv[1], kv[0]))[:top_k]


class DenseIndex:
    """
    Lightweight float16 cosine-similarity index backed by `.npy` + `_meta.json`.
    `numpy` is imported lazily so base `graphyra_core` remains strictly stdlib-only.
    """

    def __init__(self, vectors_path: str | os.PathLike[str], meta_path: Optional[str | os.PathLike[str]] = None) -> None:
        try:
            import numpy as np
        except ImportError as exc:
            raise RuntimeError(
                "DenseIndex requires numpy. Install with `pip install 'graphyra-core[hybrid]'`."
            ) from exc

        self._np = np
        self.vectors_path = Path(vectors_path).resolve()
        if meta_path is None:
            stem = self.vectors_path.with_suffix("")
            self.meta_path = Path(f"{stem}_meta.json")
        else:
            self.meta_path = Path(meta_path).resolve()

        if not self.vectors_path.exists():
            raise FileNotFoundError(f"Dense vectors file not found: {self.vectors_path}")
        if not self.meta_path.exists():
            raise FileNotFoundError(f"Dense metadata file not found: {self.meta_path}")

        raw_meta = json.loads(self.meta_path.read_text(encoding="utf-8"))
        chunk_ids = raw_meta.get("chunk_ids")
        if not isinstance(chunk_ids, list) or not chunk_ids:
            raise ValueError("Dense metadata missing non-empty 'chunk_ids' list.")

        dims = int(raw_meta["dimensions"])
        count = int(raw_meta["chunk_count"])
        if count != len(chunk_ids):
            raise ValueError(f"Metadata chunk_count ({count}) != len(chunk_ids) ({len(chunk_ids)}).")

        matrix = np.load(self.vectors_path, mmap_mode=None)
        if matrix.ndim != 2:
            raise ValueError(f"Expected 2D embedding matrix, got shape {matrix.shape}.")
        if matrix.shape != (count, dims):
            raise ValueError(
                f"Embedding matrix shape {matrix.shape} does not match metadata ({count}, {dims})."
            )
        if matrix.dtype != np.float16:
            matrix = matrix.astype(np.float16, copy=False)
        if not np.isfinite(matrix).all():
            raise ValueError("Embedding matrix contains NaN or Inf values.")

        self.matrix = np.ascontiguousarray(matrix)
        self.chunk_ids: Tuple[str, ...] = tuple(str(cid) for cid in chunk_ids)
        self.meta = DenseIndexMeta(
            model_name=str(raw_meta.get("model_name", "unknown")),
            dimensions=dims,
            chunk_count=count,
            corpus_version=str(raw_meta.get("corpus_version", "unknown")),
        )

    def search(self, query_vector: Sequence[float], top_k: int = 50) -> List[Tuple[str, float]]:
        """Cosine similarity search using float32 dot product + argpartition."""
        np = self._np
        if top_k <= 0 or self.meta.chunk_count == 0:
            return []
        q = np.asarray(query_vector, dtype=np.float32).reshape(-1)
        if q.shape[0] != self.meta.dimensions:
            raise ValueError(
                f"Query vector dim {q.shape[0]} does not match index dim {self.meta.dimensions}."
            )
        norm = float(np.linalg.norm(q))
        if norm <= 0.0 or not np.isfinite(norm):
            return []
        q = q / norm

        # Batched float32 matmul avoids float16 overflow while keeping peak temp RAM tiny
        n = self.meta.chunk_count
        scores = np.empty(n, dtype=np.float32)
        step = 4096
        for start in range(0, n, step):
            end = min(start + step, n)
            scores[start:end] = self.matrix[start:end].astype(np.float32) @ q

        k = min(top_k, n)
        if k < n:
            top_idx = np.argpartition(scores, -k)[-k:]
            top_idx = top_idx[np.argsort(-scores[top_idx])]
        else:
            top_idx = np.argsort(-scores)

        return [(self.chunk_ids[int(i)], float(scores[int(i)])) for i in top_idx]
