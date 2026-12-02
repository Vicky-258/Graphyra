import numpy as np
from typing import List, Optional
from graphyra.models.traversal_models import CandidateEvidence
from graphyra.semantic.providers.base import EmbeddingProvider
from graphyra.semantic.index import VectorIndex


class SemanticScorer:
    """
    Evaluates conceptual similarity between query and candidate text.
    Reuses existing EmbeddingProvider and VectorIndex database.
    """
    def __init__(self, provider: EmbeddingProvider, index: VectorIndex):
        self.provider = provider
        self.index = index
        self._id_map = None
        self._id_map_len = -1

    def _get_id_map(self):
        ids = getattr(self.index, "ids", None)
        if ids is None:
            return {}
        if self._id_map is None or self._id_map_len != len(ids):
            id_map = {}
            for idx, cid in enumerate(ids):
                if cid not in id_map:
                    id_map[cid] = idx
            self._id_map = id_map
            self._id_map_len = len(ids)
        return self._id_map

    def score(self, query: str, candidates: List[CandidateEvidence]) -> List[CandidateEvidence]:
        if not candidates:
            return candidates

        # 1. Generate normalized query embedding
        query_vector = np.array(self.provider.embed_text(query), dtype=np.float32)
        q_norm = np.linalg.norm(query_vector)
        if q_norm > 0:
            query_vector = query_vector / q_norm

        # 2. Fetch candidate embeddings (O(1) lookup from VectorIndex, falling back to provider)
        id_map = self._get_id_map()
        for candidate in candidates:
            vector = None
            if id_map and getattr(self.index, "vectors", None) is not None:
                idx = id_map.get(candidate.id)
                if idx is not None:
                    vector = self.index.vectors[idx]

            if vector is None:
                # Fallback to direct embedding if not present in vector index
                raw_vector = self.provider.embed_text(candidate.content)
                vector = np.array(raw_vector, dtype=np.float32)
                c_norm = np.linalg.norm(vector)
                if c_norm > 0:
                    vector = vector / c_norm

            # Normalized cosine similarity is the dot product
            similarity = np.dot(query_vector, vector)
            candidate.semantic_score = float(similarity)

        return candidates
