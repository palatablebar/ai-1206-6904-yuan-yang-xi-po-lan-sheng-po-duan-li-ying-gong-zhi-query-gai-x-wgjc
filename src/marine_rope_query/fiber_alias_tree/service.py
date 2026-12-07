"""Tarjan SCC cycle condensation and length-normalized constrained beam search."""

from __future__ import annotations

import math
from typing import Dict, Iterable, List, Set, Tuple

from marine_rope_query.breakload_unit_norm.contracts import FiberFamily, NormalizedHawserSpec
from marine_rope_query.fiber_alias_tree.contracts import (
    AliasEdge,
    BlockedBranch,
    CondensationGraph,
    RewriteBranch,
    RewriteTreeResult,
)


class FiberAliasTreeService:
    """Resolve maritime fiber synonyms without cycles or unsafe mechanical downgrades."""

    def __init__(
        self,
        edges: Iterable[AliasEdge],
        config_hash: str,
        mbl_tolerance_ratio: float = 0.02,
        beam_width: int = 6,
        max_hops: int = 4,
        length_penalty: float = 0.65,
    ) -> None:
        self._raw_edges: Tuple[AliasEdge, ...] = tuple(edges)
        self._config_hash = config_hash
        self._mbl_tolerance_ratio = mbl_tolerance_ratio
        self._beam_width = max(1, beam_width)
        self._max_hops = max(1, max_hops)
        self._length_penalty = length_penalty
        self._condensation = self.compute_scc_condensation(self._raw_edges)
        self._tree_cache: Dict[Tuple[str, str], RewriteTreeResult] = {}

    @property
    def config_hash(self) -> str:
        return self._config_hash

    @property
    def condensation(self) -> CondensationGraph:
        return self._condensation

    def reload_lexicon(self, edges: Iterable[AliasEdge], new_config_hash: str) -> int:
        """Replace alias edges upon lexicon edition update and purge stale cache."""
        self._raw_edges = tuple(edges)
        self._condensation = self.compute_scc_condensation(self._raw_edges)
        return self.invalidate_cache(new_config_hash)

    def invalidate_cache(self, new_config_hash: str) -> int:
        """Invalidate all memoized rewrite trees tied to prior config hashes."""
        evicted = len(self._tree_cache)
        self._tree_cache.clear()
        self._config_hash = new_config_hash
        return evicted

    @staticmethod
    def compute_scc_condensation(edges: Tuple[AliasEdge, ...]) -> CondensationGraph:
        """Run iterative/bounded Tarjan SCC condensation to eliminate alias graph cycles."""
        adj: Dict[str, List[AliasEdge]] = {}
        nodes: Set[str] = set()
        for edge in edges:
            s = edge.src.upper()
            d = edge.dst.upper()
            nodes.add(s)
            nodes.add(d)
            adj.setdefault(s, []).append(
                AliasEdge(
                    src=s,
                    dst=d,
                    weight=edge.weight,
                    fiber=edge.fiber,
                    mbl_factor=edge.mbl_factor,
                    elongation_pct=edge.elongation_pct,
                    sheath_code=edge.sheath_code,
                )
            )

        index_counter = 0
        indices: Dict[str, int] = {}
        lowlink: Dict[str, int] = {}
        stack: List[str] = []
        on_stack: Set[str] = set()
        sccs: List[Tuple[str, ...]] = []

        def strongconnect(start: str) -> None:
            nonlocal index_counter
            call_stack: List[Tuple[str, int]] = [(start, 0)]
            indices[start] = lowlink[start] = index_counter
            index_counter += 1
            stack.append(start)
            on_stack.add(start)

            while call_stack:
                v, edge_idx = call_stack[-1]
                neighbors = adj.get(v, [])
                if edge_idx < len(neighbors):
                    call_stack[-1] = (v, edge_idx + 1)
                    w = neighbors[edge_idx].dst
                    if w not in indices:
                        indices[w] = lowlink[w] = index_counter
                        index_counter += 1
                        stack.append(w)
                        on_stack.add(w)
                        call_stack.append((w, 0))
                    elif w in on_stack:
                        lowlink[v] = min(lowlink[v], indices[w])
                else:
                    call_stack.pop()
                    if call_stack:
                        parent = call_stack[-1][0]
                        lowlink[parent] = min(lowlink[parent], lowlink[v])
                    if lowlink[v] == indices[v]:
                        comp: List[str] = []
                        while True:
                            w = stack.pop()
                            on_stack.remove(w)
                            comp.append(w)
                            if w == v:
                                break
                        sccs.append(tuple(sorted(comp)))

        for node in sorted(nodes):
            if node not in indices:
                strongconnect(node)

        detected_cycles: List[Tuple[str, ...]] = []
        node_to_rep: Dict[str, str] = {}
        for comp in sccs:
            ascii_candidates = [c for c in comp if c.isascii()]
            rep = min(ascii_candidates) if ascii_candidates else min(comp)
            for member in comp:
                node_to_rep[member] = rep
            if len(comp) > 1:
                detected_cycles.append(comp)
            else:
                only = comp[0]
                if any(e.dst == only for e in adj.get(only, [])):
                    detected_cycles.append((only, only))

        dag_edges_map: Dict[str, Dict[str, AliasEdge]] = {}
        for edge_list in adj.values():
            for edge in edge_list:
                r_src = node_to_rep[edge.src]
                r_dst = node_to_rep[edge.dst]
                if r_src == r_dst:
                    continue
                bucket = dag_edges_map.setdefault(r_src, {})
                prev = bucket.get(r_dst)
                if prev is None or edge.weight > prev.weight:
                    bucket[r_dst] = AliasEdge(
                        src=r_src,
                        dst=r_dst,
                        weight=edge.weight,
                        fiber=edge.fiber,
                        mbl_factor=edge.mbl_factor,
                        elongation_pct=edge.elongation_pct,
                        sheath_code=edge.sheath_code,
                    )

        frozen_dag: Dict[str, Tuple[AliasEdge, ...]] = {
            src: tuple(sorted(dst_map.values(), key=lambda e: (-e.weight, e.dst)))
            for src, dst_map in dag_edges_map.items()
        }
        return CondensationGraph(
            node_to_rep=node_to_rep,
            scc_groups=tuple(sorted(sccs)),
            detected_cycles=tuple(sorted(detected_cycles)),
            dag_edges=frozen_dag,
        )

    def _length_norm_divisor(self, path_len: int) -> float:
        return ((5.0 + max(1, path_len)) / 6.0) ** self._length_penalty

    def _check_safety_edge(
        self,
        spec: NormalizedHawserSpec,
        source_term: str,
        edge: AliasEdge,
        cumulative_mbl_factor: float,
    ) -> BlockedBranch | None:
        projected_factor = cumulative_mbl_factor * edge.mbl_factor
        if projected_factor < (1.0 - self._mbl_tolerance_ratio):
            return BlockedBranch(
                source_term=source_term,
                candidate_term=edge.dst,
                candidate_fiber=edge.fiber,
                reason_code="MBL_DOWNGRADE_FORBIDDEN",
                detail=f"Projected MBL factor {projected_factor:.3f} below floor {1.0 - self._mbl_tolerance_ratio:.3f}",
            )
        if spec.requires_surge_elongation and edge.elongation_pct < spec.min_elongation_pct:
            return BlockedBranch(
                source_term=source_term,
                candidate_term=edge.dst,
                candidate_fiber=edge.fiber,
                reason_code="ELONGATION_DOWNGRADE_FORBIDDEN",
                detail=f"Elongation {edge.elongation_pct:.1f}% < surge minimum {spec.min_elongation_pct:.1f}%",
            )
        return None

    def build_rewrite_tree(
        self,
        spec: NormalizedHawserSpec,
        strict_acyclic: bool = False,
    ) -> RewriteTreeResult:
        """Expand safe length-normalized rewrite branches over the condensed DAG."""
        if spec.raw_fiber_aliases:
            root_raw = spec.raw_fiber_aliases[0].upper()
        elif spec.fiber_family != FiberFamily.UNKNOWN:
            root_raw = spec.fiber_family.value
        else:
            root_raw = "UNKNOWN"

        cache_key = (
            f"{root_raw}|{spec.mbl_kn}|{spec.requires_surge_elongation}|{spec.min_elongation_pct}|{strict_acyclic}",
            self._config_hash,
        )
        cached = self._tree_cache.get(cache_key)
        if cached is not None:
            return RewriteTreeResult(
                root_term=cached.root_term,
                canonical_rep=cached.canonical_rep,
                config_hash=cached.config_hash,
                detected_cycles=cached.detected_cycles,
                branches=cached.branches,
                blocked_branches=cached.blocked_branches,
                cache_hit=True,
                diagnostics=cached.diagnostics,
            )

        diagnostics: List[str] = []
        if self._condensation.detected_cycles:
            diagnostics.append(f"SCC_CONDENSED_CYCLES:{len(self._condensation.detected_cycles)}")
            if strict_acyclic:
                diagnostics.append("CYCLE_REJECTED_STRICT_MODE")
                res = RewriteTreeResult(
                    root_term=root_raw,
                    canonical_rep=self._condensation.node_to_rep.get(root_raw, root_raw),
                    config_hash=self._config_hash,
                    detected_cycles=self._condensation.detected_cycles,
                    branches=(),
                    blocked_branches=(),
                    cache_hit=False,
                    diagnostics=tuple(diagnostics),
                )
                self._tree_cache[cache_key] = res
                return res

        rep = self._condensation.node_to_rep.get(root_raw, root_raw)
        if rep not in self._condensation.dag_edges and spec.fiber_family != FiberFamily.UNKNOWN:
            rep = self._condensation.node_to_rep.get(spec.fiber_family.value, rep)

        # Beam state: (norm_score, raw_log, path_tuple, visited_set, bigrams_set, cum_mbl, last_edge)
        base_sheath = spec.sheath_hint or "SH_UHMWPE_CRYO"
        base_mbl = float(spec.mbl_kn) if spec.mbl_kn is not None else None
        beam: List[Tuple[float, float, Tuple[str, ...], Set[str], Set[Tuple[str, str]], float, AliasEdge | None]] = [
            (0.0, 0.0, (rep,), {rep}, set(), 1.0, None)
        ]
        completed: List[RewriteBranch] = []
        blocked: List[BlockedBranch] = []
        seen_targets: Set[Tuple[str, ...]] = set()

        for _hop in range(self._max_hops):
            next_beam = []
            for _nscore, raw_log, path, visited, bigrams, cum_mbl, _last_edge in beam:
                curr = path[-1]
                out_edges = self._condensation.dag_edges.get(curr, ())
                for edge in out_edges:
                    if edge.dst in visited or (curr, edge.dst) in bigrams:
                        continue
                    block = self._check_safety_edge(spec, curr, edge, cum_mbl)
                    if block is not None:
                        blocked.append(block)
                        continue
                    step_log = math.log(max(edge.weight, 1e-9))
                    new_raw_log = raw_log + step_log
                    new_path = path + (edge.dst,)
                    norm_score = new_raw_log / self._length_norm_divisor(len(new_path))
                    new_mbl_factor = cum_mbl * edge.mbl_factor
                    if new_path not in seen_targets:
                        seen_targets.add(new_path)
                        est_mbl = round(base_mbl * new_mbl_factor, 3) if base_mbl is not None else None
                        completed.append(
                            RewriteBranch(
                                path=new_path,
                                target_term=edge.dst,
                                target_fiber=edge.fiber,
                                sheath_code=edge.sheath_code,
                                estimated_mbl_kn=est_mbl,
                                elongation_pct=edge.elongation_pct,
                                raw_log_score=round(new_raw_log, 6),
                                length_normalized_score=round(norm_score, 6),
                            )
                        )
                    next_beam.append(
                        (
                            norm_score,
                            new_raw_log,
                            new_path,
                            visited | {edge.dst},
                            bigrams | {(curr, edge.dst)},
                            new_mbl_factor,
                            edge,
                        )
                    )
            if not next_beam:
                break
            next_beam.sort(key=lambda item: (-item[0], item[2]))
            beam = next_beam[: self._beam_width]

        if not completed and rep != "UNKNOWN":
            completed.append(
                RewriteBranch(
                    path=(rep,),
                    target_term=rep,
                    target_fiber=spec.fiber_family.value,
                    sheath_code=base_sheath,
                    estimated_mbl_kn=base_mbl,
                    elongation_pct=spec.min_elongation_pct,
                    raw_log_score=0.0,
                    length_normalized_score=0.0,
                )
            )

        completed.sort(key=lambda b: (-b.length_normalized_score, -len(b.path), b.target_term))
        result = RewriteTreeResult(
            root_term=root_raw,
            canonical_rep=rep,
            config_hash=self._config_hash,
            detected_cycles=self._condensation.detected_cycles,
            branches=tuple(completed[: self._beam_width]),
            blocked_branches=tuple(blocked),
            cache_hit=False,
            diagnostics=tuple(diagnostics),
        )
        self._tree_cache[cache_key] = result
        return result
