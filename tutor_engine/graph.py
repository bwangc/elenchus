"""Knowledge-graph primitives: DAG validation, topological layers, frontier status, adaptive diagnostic, and remediation."""

from __future__ import annotations

from collections import deque
import heapq
from typing import Any, Optional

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


def ancestors(session: Session, subskill_id: str) -> dict[str, int]:
    """Return {ancestor_id: min_hop_distance} traversing upstream prerequisites."""
    by_id = {s.id: s for s in session.subskills}
    if subskill_id not in by_id:
        raise KeyError(f"Unknown subskill '{subskill_id}'.")

    visited: dict[str, int] = {}
    queue: deque[tuple[str, int]] = deque((pid, 1) for pid in by_id[subskill_id].prereqs if pid in by_id)
    while queue:
        nid, dist = queue.popleft()
        if nid == subskill_id or nid in visited:
            continue
        visited[nid] = dist
        for pid in by_id[nid].prereqs:
            if pid in by_id and pid not in visited:
                queue.append((pid, dist + 1))
    return visited


def descendants(session: Session, subskill_id: str) -> dict[str, int]:
    """Return {descendant_id: min_hop_distance} traversing downstream dependents."""
    by_id = {s.id: s for s in session.subskills}
    if subskill_id not in by_id:
        raise KeyError(f"Unknown subskill '{subskill_id}'.")

    children: dict[str, list[str]] = {sid: [] for sid in by_id}
    for s in session.subskills:
        for pid in s.prereqs:
            if pid in children:
                children[pid].append(s.id)

    visited: dict[str, int] = {}
    queue: deque[tuple[str, int]] = deque((cid, 1) for cid in children[subskill_id])
    while queue:
        nid, dist = queue.popleft()
        if nid == subskill_id or nid in visited:
            continue
        visited[nid] = dist
        for cid in children[nid]:
            if cid not in visited:
                queue.append((cid, dist + 1))
    return visited


def encompassing_weights_for(session: Session, subskill_id: str) -> dict[str, float]:
    """Return direct encompassing weights {target_id: weight} for subskill_id.

    Explicit entries in `sub.encompasses` override default prereq weights (allowing 0.0 to
    block implicit credit on conceptual-only prereqs, or non-ancestor encompassings).
    Any direct prerequisite not explicitly listed defaults to DEFAULT_PREREQ_ENCOMPASS_WEIGHT.
    """
    by_id = {s.id: s for s in session.subskills}
    if subskill_id not in by_id:
        raise KeyError(f"Unknown subskill '{subskill_id}'.")
    sub = by_id[subskill_id]
    weights: dict[str, float] = {}
    for pid in sub.prereqs:
        if pid in by_id and pid != sub.id:
            weights[pid] = DEFAULT_PREREQ_ENCOMPASS_WEIGHT
    for tid, raw_w in sub.encompasses.items():
        if tid in by_id and tid != sub.id:
            w = max(0.0, min(1.0, float(raw_w)))
            if w <= 0.0:
                weights.pop(tid, None)
            else:
                weights[tid] = w
    return weights


def encompassing_flows(
    session: Session,
    source_id: str,
    min_weight: float = 0.05,
) -> dict[str, float]:
    """Compute downward FIRe encompassing flow weights {target_id: max_path_weight} from source_id.

    Weights multiply along paths (w1 * w2) so credit flows unhindered along full encompassings
    (weight=1.0) and fades off along partial encompassings.
    """
    by_id = {s.id: s for s in session.subskills}
    if source_id not in by_id:
        raise KeyError(f"Unknown subskill '{source_id}'.")

    best: dict[str, float] = {}
    # Max-heap using negative weights
    heap: list[tuple[float, str]] = [(-1.0, source_id)]
    while heap:
        neg_w, cur = heapq.heappop(heap)
        cur_w = -neg_w
        if cur != source_id and cur_w < best.get(cur, 0.0) - 1e-12:
            continue
        for nxt, edge_w in encompassing_weights_for(session, cur).items():
            if nxt == source_id:
                continue
            cand = cur_w * edge_w
            if cand >= min_weight and cand > best.get(nxt, 0.0) + 1e-12:
                best[nxt] = round(cand, 4)
                heapq.heappush(heap, (-cand, nxt))
    return best


def reverse_encompassing_flows(
    session: Session,
    source_id: str,
    min_weight: float = 0.05,
) -> dict[str, float]:
    """Compute upward FIRe penalty flow weights {dependent_id: max_path_weight} from failed source_id."""
    by_id = {s.id: s for s in session.subskills}
    if source_id not in by_id:
        raise KeyError(f"Unknown subskill '{source_id}'.")

    rev_adj: dict[str, list[tuple[str, float]]] = {sid: [] for sid in by_id}
    for s in session.subskills:
        for target_id, w in encompassing_weights_for(session, s.id).items():
            rev_adj[target_id].append((s.id, w))

    best: dict[str, float] = {}
    heap: list[tuple[float, str]] = [(-1.0, source_id)]
    while heap:
        neg_w, cur = heapq.heappop(heap)
        cur_w = -neg_w
        if cur != source_id and cur_w < best.get(cur, 0.0) - 1e-12:
            continue
        for dep, edge_w in rev_adj.get(cur, []):
            if dep == source_id:
                continue
            cand = cur_w * edge_w
            if cand >= min_weight and cand > best.get(dep, 0.0) + 1e-12:
                best[dep] = round(cand, 4)
                heapq.heappush(heap, (-cand, dep))
    return best


def topological_layers(session: Session, scope: str = "active") -> list[list[Subskill]]:
    """Group subskills in scope into topological depth layers (Layer 0 = roots)."""
    items = session.active_subskills() if scope == "active" else list(session.subskills)
    if not items:
        return []

    order_idx = {s.id: idx for idx, s in enumerate(items)}
    in_scope = set(order_idx.keys())
    by_id = {s.id: s for s in items}

    in_deg: dict[str, int] = {s.id: 0 for s in items}
    dependents: dict[str, list[str]] = {s.id: [] for s in items}
    for s in items:
        for pid in s.prereqs:
            if pid in in_scope:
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
    by_id = {s.id: s for s in session.subskills}
    threshold = min(min_prereq_level, session.target_level)
    statuses: dict[str, str] = {}

    for sub in items:
        if sub.level >= session.target_level:
            statuses[sub.id] = "mastered"
            continue
        unmet = [
            pid for pid in sub.prereqs
            if pid in by_id and by_id[pid].level < threshold
        ]
        statuses[sub.id] = "locked" if unmet else "frontier"
    return statuses


def suggest_diagnostic_node(session: Session) -> Optional[dict[str, Any]]:
    """Pick the highest-information-gain next diagnostic node via Math Academy plus-minus DAG propagation.

    - A diagnostic 'pass' adds +1 evidence to the node and its ancestors (downward credit).
    - A diagnostic 'fail' adds -1 evidence to the node and its descendants (upward deficit).
    - A 'partial' marks the node tested without propagating either way.
    - Nodes receiving BOTH positive and negative signals are flagged as prereq-postreq conflicts
      (Swiss-cheese gaps) and prioritized for direct probing.
    """
    active = session.active_subskills()
    if not active:
        return None

    active_ids = {s.id for s in active}
    by_id = {s.id: s for s in active}
    order_idx = {s.id: i for i, s in enumerate(active)}
    layers = topological_layers(session, scope="active")
    layer_of: dict[str, int] = {}
    for li, layer in enumerate(layers):
        for s in layer:
            layer_of[s.id] = li

    tested: set[str] = set()
    plus_counts: dict[str, int] = {s.id: 0 for s in active}
    minus_counts: dict[str, int] = {s.id: 0 for s in active}

    for entry in session.diagnostic_log:
        sid = entry.get("subskill_id")
        outcome = entry.get("outcome")
        if sid not in active_ids:
            continue
        tested.add(sid)
        if outcome == "pass":
            plus_counts[sid] += 1
            for aid in ancestors(session, sid):
                if aid in active_ids:
                    plus_counts[aid] += 1
        elif outcome == "fail":
            minus_counts[sid] += 1
            for did in descendants(session, sid):
                if did in active_ids:
                    minus_counts[did] += 1

    balances = {sid: plus_counts[sid] - minus_counts[sid] for sid in active_ids}
    conflicts = sorted(
        [sid for sid in active_ids if plus_counts[sid] > 0 and minus_counts[sid] > 0],
        key=lambda x: order_idx[x],
    )
    inferred_known = {sid for sid in active_ids if plus_counts[sid] > 0 and minus_counts[sid] == 0}
    inferred_unknown = {sid for sid in active_ids if minus_counts[sid] > 0 and plus_counts[sid] == 0}

    untested_conflicts = [sid for sid in conflicts if sid not in tested]
    uncertain = [
        s.id for s in active
        if s.id not in tested and plus_counts[s.id] == 0 and minus_counts[s.id] == 0
    ]

    if untested_conflicts:
        pool = untested_conflicts
    elif uncertain:
        pool = uncertain
    else:
        pool = [s.id for s in active if s.id not in tested]

    if not pool:
        return None

    uncertain_set = set(pool) if untested_conflicts else (set(uncertain) if uncertain else set(pool))

    def _score(sid: str) -> tuple[int, int, int, int]:
        anc = {aid for aid in ancestors(session, sid) if aid in uncertain_set}
        desc = {did for did in descendants(session, sid) if did in uncertain_set}
        gain_pass = 1 + len(anc)
        gain_fail = 1 + len(desc)
        mid_layer = (len(layers) - 1) / 2.0 if layers else 0.0
        dist_from_mid = int(abs(layer_of.get(sid, 0) - mid_layer) * 10)
        return (min(gain_pass, gain_fail), gain_pass + gain_fail, -dist_from_mid, -order_idx[sid])

    best_id = max(pool, key=_score)
    best_sub = by_id[best_id]
    num_layers = max(1, len(layers))
    li = layer_of.get(best_id, 0)
    if num_layers == 1:
        band = "medium"
    elif li == 0:
        band = "easy"
    elif li >= num_layers - 1:
        band = "hard"
    else:
        band = "medium"

    if best_id in untested_conflicts:
        reason = (
            f"prereq-postreq conflict detected (+{plus_counts[best_id]}/-{minus_counts[best_id]}) — "
            "probe directly to resolve Swiss-cheese gap"
        )
    elif not tested:
        reason = "topological midpoint of active DAG (maximum initial frontier split)"
    elif best_id in uncertain:
        anc_u = [aid for aid in ancestors(session, best_id) if aid in uncertain_set]
        desc_u = [did for did in descendants(session, best_id) if did in uncertain_set]
        reason = (
            f"highest graph info-gain among {len(uncertain)} uncertain node(s) "
            f"(pass covers {1 + len(anc_u)}, fail narrows {1 + len(desc_u)})"
        )
    else:
        reason = "all nodes soft-inferred; verify boundary directly to catch Swiss-cheese gaps"

    return {
        "subskill_id": best_id,
        "name": best_sub.name,
        "suggested_band": band,
        "layer": li,
        "balances": balances,
        "conflicts": conflicts,
        "uncertain_ids": uncertain,
        "inferred_known_ids": sorted(inferred_known, key=lambda x: order_idx[x]),
        "inferred_unknown_ids": sorted(inferred_unknown, key=lambda x: order_idx[x]),
        "reason": reason,
    }


def weakest_ancestor_for_remediation(session: Session, subskill_id: str) -> Optional[dict[str, Any]]:
    """Identify the weakest/stalest upstream prerequisite for a targeted pinpoint check after repeated misses."""
    anc_map = ancestors(session, subskill_id)
    if not anc_map:
        return None

    by_id = {s.id: s for s in session.subskills}
    candidates = [by_id[aid] for aid in anc_map if aid in by_id]
    if not candidates:
        return None

    def _priority(s: Subskill) -> tuple[int, int, int, int, int]:
        # Prefer below-target prereqs first, then lowest level, direct hop, most lapses, stalest turn
        at_target = 1 if s.level >= session.target_level else 0
        last_t = s.last_checked_turn if s.last_checked_turn is not None else -1
        staleness = max(0, session.turn - last_t)
        return (at_target, s.level, anc_map[s.id], -s.lapses, -staleness)

    weakest = min(candidates, key=_priority)
    last_t = weakest.last_checked_turn if weakest.last_checked_turn is not None else 0
    turns_since = max(0, session.turn - last_t)
    return {
        "subskill_id": weakest.id,
        "name": weakest.name,
        "level": weakest.level,
        "hop_distance": anc_map[weakest.id],
        "lapses": weakest.lapses,
        "turns_since_checked": turns_since,
    }
