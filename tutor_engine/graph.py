"""Knowledge-graph primitives: DAG validation, review links, topological layers, and frontier status."""

from __future__ import annotations

import heapq
from collections import deque
from functools import cached_property

from .models import Session, Subskill

DEFAULT_PREREQ_ENCOMPASS_WEIGHT = 0.5


def validate_dag(subskills: list[Subskill]) -> None:
    """Verify all prerequisite references exist and the prerequisite graph is acyclic."""
    by_id = {s.id: s for s in subskills}
    for s in subskills:
        for pid in s.prereqs:
            if pid == s.id:
                raise ValueError(f"Subskill '{s.id}' cannot be a prerequisite of itself.")
            if pid not in by_id:
                raise ValueError(
                    f"Subskill '{s.id}' references unknown prerequisite '{pid}'. "
                    f"Available: {sorted(by_id.keys())}"
                )

    # 3-color DFS cycle detection (0=unvisited, 1=visiting, 2=done)
    state: dict[str, int] = {sid: 0 for sid in by_id}
    parent_chain: list[str] = []

    def _dfs(node_id: str) -> None:
        state[node_id] = 1
        parent_chain.append(node_id)
        for pid in by_id[node_id].prereqs:
            if state[pid] == 1:
                cycle_start = parent_chain.index(pid)
                cycle_path = " -> ".join(parent_chain[cycle_start:] + [pid])
                raise ValueError(f"Prerequisite cycle detected: {cycle_path}")
            if state[pid] == 0:
                _dfs(pid)
        parent_chain.pop()
        state[node_id] = 2

    for sid in by_id:
        if state[sid] == 0:
            _dfs(sid)


class SkillGraph:
    """Reuse topology within one calculation. Levels stay live on the subskills.

    Build a fresh index after adding or removing skills or changing links.
    """

    def __init__(self, session: Session) -> None:
        self.by_id = {s.id: s for s in session.subskills}
        self.target_level = session.target_level

    def _require(self, sid: str) -> Subskill:
        if sid not in self.by_id:
            raise KeyError(f"Unknown subskill '{sid}'.")
        return self.by_id[sid]

    @cached_property
    def _children(self) -> dict[str, list[str]]:
        children: dict[str, list[str]] = {sid: [] for sid in self.by_id}
        for sub in self.by_id.values():
            for pid in sub.prereqs:
                if pid in children:
                    children[pid].append(sub.id)
        return children

    def children(self, sid: str) -> list[str]:
        self._require(sid)
        return list(self._children[sid])

    def _distances(self, source: str, *, downstream: bool) -> dict[str, int]:
        self._require(source)
        distances = {source: 0}
        queue = deque([source])
        while queue:
            sid = queue.popleft()
            neighbors = self._children[sid] if downstream else self.by_id[sid].prereqs
            for neighbor in neighbors:
                if neighbor in self.by_id and neighbor not in distances:
                    distances[neighbor] = distances[sid] + 1
                    queue.append(neighbor)
        del distances[source]
        return distances

    def ancestors(self, sid: str) -> dict[str, int]:
        return self._distances(sid, downstream=False)

    def descendants(self, sid: str) -> dict[str, int]:
        return self._distances(sid, downstream=True)

    def unmet_prereqs(self, sub: Subskill, min_level: int = 3) -> list[Subskill]:
        threshold = min(min_level, self.target_level)
        return [
            self.by_id[pid] for pid in sub.prereqs
            if pid in self.by_id and self.by_id[pid].level < threshold
        ]

    def weights_for(self, sid: str) -> dict[str, float]:
        """Direct FIRe links. Explicit zeros suppress default prerequisite credit."""
        sub = self._require(sid)
        weights = {
            pid: DEFAULT_PREREQ_ENCOMPASS_WEIGHT
            for pid in sub.prereqs if pid in self.by_id and pid != sid
        }
        for target, raw in sub.encompasses.items():
            if target not in self.by_id or target == sid:
                continue
            weight = max(0.0, min(1.0, float(raw)))
            if weight:
                weights[target] = weight
            else:
                weights.pop(target, None)
        return weights

    @cached_property
    def _reverse_weights(self) -> dict[str, dict[str, float]]:
        reverse: dict[str, dict[str, float]] = {sid: {} for sid in self.by_id}
        for sid in self.by_id:
            for target, weight in self.weights_for(sid).items():
                reverse[target][sid] = weight
        return reverse

    def flows(self, source: str, min_weight: float = 0.05, *, reverse: bool = False) -> dict[str, float]:
        """Find the strongest path for review credit or, in reverse, penalties.

        Every link weighs at most 1, so a cycle can never improve a path.
        Keep the heap and best weights at the same precision until the search ends.
        """
        self._require(source)
        best = {source: 1.0}
        heap = [(-1.0, source)]
        while heap:
            neg_weight, sid = heapq.heappop(heap)
            weight = -neg_weight
            if weight < best[sid]:
                continue
            edges = self._reverse_weights[sid] if reverse else self.weights_for(sid)
            for target, edge in edges.items():
                candidate = weight * edge
                if candidate >= min_weight and candidate > best.get(target, 0.0):
                    best[target] = candidate
                    heapq.heappush(heap, (-candidate, target))

        del best[source]
        return {sid: round(weight, 4) for sid, weight in best.items()}


def topological_layers(session: Session, scope: str = "active") -> list[list[Subskill]]:
    """Group subskills in scope into topological depth layers (Layer 0 = roots)."""
    items = session.active_subskills() if scope == "active" else list(session.subskills)
    if not items:
        return []

    order_idx = {s.id: idx for idx, s in enumerate(items)}
    by_id = {s.id: s for s in items}

    in_deg: dict[str, int] = {s.id: 0 for s in items}
    dependents: dict[str, list[str]] = {s.id: [] for s in items}
    for s in items:
        for pid in s.prereqs:
            if pid in order_idx:
                in_deg[s.id] += 1
                dependents[pid].append(s.id)

    layers: list[list[Subskill]] = []
    ready = sorted([sid for sid, deg in in_deg.items() if deg == 0], key=lambda sid: order_idx[sid])
    placed: set[str] = set()

    while ready:
        layers.append([by_id[sid] for sid in ready])
        next_ready: list[str] = []
        for sid in ready:
            placed.add(sid)
            for dep in dependents[sid]:
                in_deg[dep] -= 1
                if in_deg[dep] == 0:
                    next_ready.append(dep)
        ready = sorted(next_ready, key=lambda sid: order_idx[sid])

    # Fallback safety if legacy unvalidated data had a cycle
    remaining = [s for s in items if s.id not in placed]
    if remaining:
        layers.append(remaining)
    return layers


def frontier_classification(
    session: Session,
    scope: str = "active",
    min_prereq_level: int = 3,
) -> dict[str, str]:
    """Classify each subskill as 'mastered', 'frontier' (unlocked), or 'locked' (unmet prereqs)."""
    items = session.active_subskills() if scope == "active" else list(session.subskills)
    graph = SkillGraph(session)
    statuses: dict[str, str] = {}

    for sub in items:
        if sub.level >= session.target_level:
            statuses[sub.id] = "mastered"
            continue
        unmet = graph.unmet_prereqs(sub, min_prereq_level)
        statuses[sub.id] = "locked" if unmet else "frontier"
    return statuses
