import re
from typing import Dict, List, Optional, Set, Tuple
from graphyra.models.traversal_models import CandidateEvidence, TraversalPath


class BipartiteGraphRetriever:
    """
    Isolated experimental prototype for genuine bipartite graph traversal:
        Entity -> Chunk -> Entity -> Chunk
    Uses existing entity_mentions (no direct ENT->ENT edges required, no ECB/MRV).
    """

    def __init__(self, storage, entity_repo=None, mention_repo=None, chunk_repo=None, alias_manager=None):
        from graphyra.storage.entity_repository import EntityRepository
        from graphyra.storage.mention_repository import MentionRepository
        from graphyra.storage.chunk_repository import ChunkRepository
        from graphyra.storage.alias_manager import AliasManager

        self.storage = storage
        self.entity_repo = entity_repo or EntityRepository(storage)
        self.mention_repo = mention_repo or MentionRepository(storage, use_cache=True)
        self.chunk_repo = chunk_repo or ChunkRepository(storage)
        self.alias_manager = alias_manager or AliasManager(storage)
        self._entities_cache = None
        self._alias_maps_cache = None
        self._warmed_up = False

    def _ensure_warm(self):
        if not self._warmed_up and hasattr(self.mention_repo, "warm_up"):
            self.mention_repo.warm_up()
            self._warmed_up = True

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
                matched = (nl in normalized_q) if len(nl.split()) > 1 else (nl in words)
                if matched:
                    if e not in detected:
                        detected.append(e)
                        match_details.append({"entity_id": e.id, "name": e.canonical_name, "matched_via": raw_name, "kind": kind})
                    break
        return detected, match_details

    def retrieve(self, query: str, top_k: int = 50) -> Tuple[List[CandidateEvidence], dict]:
        if top_k <= 0:
            return [], {"seeds": [], "depth0_chunks": 0, "intermediate_entities": 0, "depth1_new_chunks": 0, "total_discovered": 0, "returned_chunks": 0}

        self._ensure_warm()
        seeds, match_details = self._detect_seeds(query)
        if not seeds:
            return [], {"seeds": [], "depth0_chunks": 0, "intermediate_entities": 0, "depth1_new_chunks": 0, "total_discovered": 0, "returned_chunks": 0}

        seed_ids = [e.id for e in seeds]
        seed_set = set(seed_ids)

        # Track per-chunk structural metadata across ALL discovered chunks (no premature truncation)
        # info: min_depth, seed_hits (set), paths (set of tuples), entities (set), sample_path (TraversalPath)
        chunk_info: Dict[str, dict] = {}
        d0_chunk_to_seeds: Dict[str, List[str]] = {}

        # Stage 1 (Depth 0): Seed Entity -> Chunk
        for sid in seed_ids:
            for cid in self.mention_repo.get_chunks_for_entity(sid):
                d0_chunk_to_seeds.setdefault(cid, []).append(sid)
                info = chunk_info.get(cid)
                if info is None:
                    chunk_info[cid] = {
                        "min_depth": 0,
                        "seed_hits": {sid},
                        "path_keys": {(sid, cid)},
                        "entities": {sid},
                        "sample_hops": [sid, cid],
                        "sample_rels": ["mentions"],
                    }
                else:
                    info["seed_hits"].add(sid)
                    info["path_keys"].add((sid, cid))
                    info["entities"].add(sid)

        depth0_count = len(chunk_info)

        # Stage 2 (Chunk -> Entity): Discover intermediate entities from Depth 0 chunks
        # Track first/deterministic bridge (seed_id, inter_cid) for each intermediate entity (cycle-safe)
        inter_entity_bridges: Dict[str, List[Tuple[str, str]]] = {}
        for inter_cid in sorted(d0_chunk_to_seeds.keys()):
            bridge_seeds = d0_chunk_to_seeds[inter_cid]
            for ent_id in self.mention_repo.get_entities_for_chunk(inter_cid):
                if ent_id in seed_set:
                    continue
                bridges = inter_entity_bridges.setdefault(ent_id, [])
                for sid in bridge_seeds:
                    bridges.append((sid, inter_cid))

        # Stage 3 (Depth 1): Intermediate Entity -> Chunk
        depth1_new = 0
        for inter_ent_id, bridges in inter_entity_bridges.items():
            # Use unique (seed_id, inter_cid) count / first deterministic bridge
            first_sid, first_inter_cid = bridges[0]
            for cid in self.mention_repo.get_chunks_for_entity(inter_ent_id):
                info = chunk_info.get(cid)
                if info is None:
                    depth1_new += 1
                    chunk_info[cid] = {
                        "min_depth": 1,
                        "seed_hits": set(),
                        "path_keys": {(first_sid, inter_ent_id, cid)},
                        "entities": {inter_ent_id},
                        "sample_hops": [first_sid, first_inter_cid, inter_ent_id, cid],
                        "sample_rels": ["mentions", "mentioned_in", "mentions"],
                    }
                else:
                    info["path_keys"].add((first_sid, inter_ent_id, cid))
                    info["entities"].add(inter_ent_id)

        # Transparent structural ordering over ALL discovered chunks (no premature fetch_limit):
        # 1. min_depth ASC (0 = direct seed hit, 1 = 1-hop bipartite hit)
        # 2. seed_hits DESC (more distinct seed entities matched)
        # 3. independent paths DESC
        # 4. connected entities DESC
        # 5. chunk_id ASC (deterministic tie-breaker only)
        ranked_cids = sorted(
            chunk_info.keys(),
            key=lambda cid: (
                chunk_info[cid]["min_depth"],
                -len(chunk_info[cid]["seed_hits"]),
                -len(chunk_info[cid]["path_keys"]),
                -len(chunk_info[cid]["entities"]),
                cid,
            ),
        )

        candidates: List[CandidateEvidence] = []
        for cid in ranked_cids[:top_k]:
            chunk_obj = self.chunk_repo.get(cid)
            if not chunk_obj:
                continue
            info = chunk_info[cid]
            d = info["min_depth"]
            tpath = TraversalPath(
                seed_entity=info["sample_hops"][0],
                target_entity=info["entities"] and sorted(info["entities"])[0] or info["sample_hops"][0],
                hops=info["sample_hops"],
                relations=info["sample_rels"],
                depth=d,
                traversal_score=1.0 / (1.0 + d),
            )
            ce = CandidateEvidence(
                chunk=chunk_obj,
                best_traversal_score=1.0 / (1.0 + d),
                min_depth=d,
                discovered_by=["BipartiteGraph"],
                paths=[tpath],
            )
            candidates.append(ce)

        stats = {
            "seeds": match_details,
            "depth0_chunks": depth0_count,
            "intermediate_entities": len(inter_entity_bridges),
            "depth1_new_chunks": depth1_new,
            "total_discovered": len(chunk_info),
            "returned_chunks": len(candidates),
            "all_ranked_cids": ranked_cids,
        }
        return candidates, stats
