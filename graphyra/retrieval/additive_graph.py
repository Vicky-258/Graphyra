import re
from collections import deque
from typing import Dict, List, Optional, Set, Tuple
from graphyra.models.traversal_models import CandidateEvidence, TraversalPath


class AdditiveGraphRetriever:
    """
    Independent, deterministic graph candidate-generation channel.
    Uses entity linking, aliases, mentions, and graph relations without
    ECB, MRV, momentum, BestFirstSearchPolicy, or GraphCentricStrategy.
    """

    def __init__(self, storage, graph_repo=None, entity_repo=None, mention_repo=None, chunk_repo=None, artifact_repo=None, alias_manager=None):
        from graphyra.storage.graph_repository import SQLiteGraphRepository
        from graphyra.storage.entity_repository import EntityRepository
        from graphyra.storage.mention_repository import MentionRepository
        from graphyra.storage.chunk_repository import ChunkRepository
        from graphyra.storage.artifact_repository import ArtifactRepository
        from graphyra.storage.alias_manager import AliasManager

        self.storage = storage
        self.graph_repo = graph_repo or SQLiteGraphRepository(storage, use_cache=True)
        self.entity_repo = entity_repo or EntityRepository(storage)
        self.mention_repo = mention_repo or MentionRepository(storage, use_cache=True)
        self.chunk_repo = chunk_repo or ChunkRepository(storage)
        self.artifact_repo = artifact_repo or ArtifactRepository(storage)
        self.alias_manager = alias_manager or AliasManager(storage)
        self._entities_cache = None
        self._alias_maps_cache = None

    def _detect_seeds(self, query: str) -> Tuple[List[object], List[dict]]:
        if self._entities_cache is None:
            self._entities_cache = self.entity_repo.list_all()
        if self._alias_maps_cache is None:
            self._alias_maps_cache = self.alias_manager.get_lookup_maps()

        _, entity_to_aliases = self._alias_maps_cache
        normalized_q = re.sub(r"[^\w\s]", " ", (query or "")).lower()
        words = set(normalized_q.split())

        detected = []
        match_details = []
        for e in self._entities_cache:
            cand_names = [(e.canonical_name, "canonical")]
            for a in entity_to_aliases.get(e.id, []):
                cand_names.append((a, "alias"))

            for raw_name, kind in cand_names:
                nl = raw_name.strip().lower()
                if not nl:
                    continue
                if len(nl.split()) > 1:
                    matched = nl in normalized_q
                else:
                    matched = nl in words
                if matched:
                    if e not in detected:
                        detected.append(e)
                        match_details.append({"entity_id": e.id, "name": e.canonical_name, "matched_via": raw_name, "kind": kind})
                    break
        return detected, match_details

    def retrieve(self, query: str, top_k: int = 50, max_depth: int = 2) -> Tuple[List[CandidateEvidence], dict]:
        if top_k <= 0:
            return [], {"seeds": [], "visited_entities": 0, "visited_relations": 0, "raw_chunks": 0}

        seeds, match_details = self._detect_seeds(query)
        if not seeds:
            return [], {"seeds": [], "visited_entities": 0, "visited_relations": 0, "raw_chunks": 0}

        seed_ids = [e.id for e in seeds]
        seed_set = set(seed_ids)

        # Resolve primary artifact IDs for seed entities (if any) for structural tie-breaking
        seed_artifact_ids: Set[str] = set()
        for e in seeds:
            art = self.artifact_repo.find_by_entity_id(e.id)
            if not art:
                art = self.artifact_repo.find_by_title(e.canonical_name)
            if art:
                seed_artifact_ids.add(art.id)

        # Deterministic BFS over entity-relation graph up to max_depth
        visited_depth: Dict[str, int] = {}
        parent_map: Dict[str, Tuple[Optional[str], Optional[str]]] = {}
        queue = deque()
        for sid in seed_ids:
            visited_depth[sid] = 0
            parent_map[sid] = (None, None)
            queue.append((sid, 0))

        visited_relations = 0
        max_entities_expand = 60
        expanded_entities: List[str] = []

        while queue and len(expanded_entities) < max_entities_expand:
            curr_id, depth = queue.popleft()
            expanded_entities.append(curr_id)
            if depth >= max_depth:
                continue

            rels = self.graph_repo.get_neighbors(curr_id)
            # Deterministic neighbor ordering
            sorted_rels = sorted(
                rels,
                key=lambda r: (r.target if r.source == curr_id else r.source, r.relation_type),
            )
            for rel in sorted_rels:
                visited_relations += 1
                nbr = rel.target if rel.source == curr_id else rel.source
                if not nbr.startswith("ENT_"):
                    continue
                if nbr not in visited_depth:
                    visited_depth[nbr] = depth + 1
                    parent_map[nbr] = (curr_id, rel.relation_type)
                    queue.append((nbr, depth + 1))

        # Collect chunks mentioning visited entities
        chunk_meta: Dict[str, dict] = {}
        for ent_id in expanded_entities:
            d = visited_depth[ent_id]
            cids = self.mention_repo.get_chunks_for_entity(ent_id)
            for cid in cids:
                info = chunk_meta.get(cid)
                if info is None:
                    chunk_meta[cid] = {
                        "min_depth": d,
                        "entities": {ent_id},
                        "seed_hits": 1 if ent_id in seed_set else 0,
                    }
                else:
                    if d < info["min_depth"]:
                        info["min_depth"] = d
                    if ent_id not in info["entities"]:
                        info["entities"].add(ent_id)
                        if ent_id in seed_set:
                            info["seed_hits"] += 1

        # Deterministic structural ranking:
        # 1. Shorter path depth (min_depth ASC)
        # 2. More seed entities connected (seed_hits DESC)
        # 3. More total visited entities connected (len(entities) DESC)
        # 4. Chunk ID ASC for deterministic tie-breaking
        # Note: check seed_artifact_ids for top candidates after fetching Chunk objects
        sorted_cids = sorted(
            chunk_meta.keys(),
            key=lambda cid: (
                chunk_meta[cid]["min_depth"],
                -chunk_meta[cid]["seed_hits"],
                -len(chunk_meta[cid]["entities"]),
                cid,
            ),
        )

        # Fetch a bounded pool to also prioritize seed_artifact_ids deterministically
        fetch_limit = min(len(sorted_cids), max(top_k * 4, 200))
        fetched = []
        for cid in sorted_cids[:fetch_limit]:
            chunk_obj = self.chunk_repo.get(cid)
            if not chunk_obj:
                continue
            info = chunk_meta[cid]
            is_seed_art = 1 if chunk_obj.artifact_id in seed_artifact_ids else 0
            fetched.append((
                (info["min_depth"], -is_seed_art, -info["seed_hits"], -len(info["entities"]), cid),
                chunk_obj,
                info,
            ))

        fetched.sort(key=lambda x: x[0])

        candidates: List[CandidateEvidence] = []
        for _, chunk_obj, info in fetched[:top_k]:
            d = info["min_depth"]
            ent_list = sorted(info["entities"])
            ce = CandidateEvidence(
                chunk=chunk_obj,
                best_traversal_score=1.0 / (1.0 + d),
                min_depth=d,
                discovered_by=["GraphAdditive"],
                paths=[],
            )
            candidates.append(ce)

        stats = {
            "seeds": match_details,
            "visited_entities": len(expanded_entities),
            "visited_relations": visited_relations,
            "raw_chunks": len(chunk_meta),
            "returned_chunks": len(candidates),
        }
        return candidates, stats
