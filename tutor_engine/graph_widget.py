"""Interactive Antigravity-themed SVG knowledge graph widget generator for any Session DAG."""

from __future__ import annotations

import html
import json
import re
from pathlib import Path
from typing import Any

from .graph import (
    frontier_classification,
    topological_layers,
)
from .models import Session, Subskill
from .rules import _topic_learning_speed

CHART_VARS = [
    "var(--qt-sky)",
    "var(--qt-violet)",
    "var(--qt-teal)",
    "var(--qt-amber)",
    "var(--qt-coral)",
    "var(--qt-royal)",
]


def _card_lines(name: str, line1_max: int = 12, line2_max: int = 15) -> list[str]:
    """Wrap a punchy subskill display name cleanly onto 1-2 lines (never switching to subskill ID)."""
    clean = " ".join(name.strip().split())
    if not clean:
        return [""]
    words = clean.split(" ")
    if len(clean) <= line1_max:
        return [clean]

    line1_words: list[str] = []
    idx = 0
    for i, w in enumerate(words):
        cand = " ".join(line1_words + [w])
        if not line1_words or len(cand) <= line1_max:
            line1_words.append(w)
            idx = i + 1
        else:
            break
    line1 = " ".join(line1_words)
    rem = words[idx:]
    if not rem:
        return [line1]

    line2_words: list[str] = []
    truncated = False
    for w in rem:
        cand = " ".join(line2_words + [w])
        if not line2_words or len(cand) <= line2_max:
            line2_words.append(w)
        else:
            truncated = True
            break
    line2 = " ".join(line2_words)
    if truncated:
        line2 = line2.rstrip(" ,&-") + "…"
    return [line1, line2]


def _short_branch_label(index: int, branch_name: str) -> str:
    """Create a concise branch filter pill label like 'B1 Electrostatics'."""
    head = branch_name.split(",")[0].split("&")[0].strip()
    words = head.split()
    compact = " ".join(words[:2]) if words else branch_name
    if len(compact) > 16:
        compact = words[0][:15]
    return f"B{index + 1} {compact}"


def _pav_place_rows(desired: list[float], max_row: float) -> list[float]:
    """Place rows as close to desired parent barycenters as possible with >= 1.0 spacing in [0, max_row]."""
    n = len(desired)
    if n == 0:
        return []
    # Pool Adjacent Violators on z[i] = desired[i] - i so monotonicity equals y[i] - y[i-1] >= 1.0
    blocks: list[list[float]] = []  # [start, end, sum_z, count]
    for i, d in enumerate(desired):
        z = d - i
        blocks.append([float(i), float(i), z, 1.0])
        while len(blocks) >= 2 and (blocks[-2][2] / blocks[-2][3]) > (blocks[-1][2] / blocks[-1][3]):
            b2 = blocks.pop()
            b1 = blocks[-1]
            b1[1] = b2[1]
            b1[2] += b2[2]
            b1[3] += b2[3]

    y = [0.0] * n
    for start, end, sum_z, count in blocks:
        mean_z = sum_z / count
        for i in range(int(start), int(end) + 1):
            y[i] = mean_z + i

    if y[0] < 0.0:
        for i in range(n):
            low = 0.0 if i == 0 else y[i - 1] + 1.0
            if y[i] < low:
                y[i] = low
    if y[-1] > max_row:
        for i in range(n - 1, -1, -1):
            high = max_row if i == n - 1 else y[i + 1] - 1.0
            if y[i] > high:
                y[i] = high
    return [round(v, 2) for v in y]


def build_graph_structure(session: Session) -> dict[str, Any]:
    """Compute static DAG topology & layout (changes only when subskills/prereqs/encompasses change)."""
    layers = topological_layers(session, scope="all")
    by_id = {s.id: s for s in session.subskills}

    # Build branch metadata
    branch_ids = list(session.branches.keys()) if session.branches else []
    for s in session.subskills:
        if s.branch and s.branch not in branch_ids:
            branch_ids.append(s.branch)

    branches_out: list[dict[str, Any]] = []
    if branch_ids:
        for idx, bid in enumerate(branch_ids):
            bname = session.branches.get(bid, bid.replace("-", " ").title())
            bshort = session.branch_short_names.get(bid, "").strip()
            short_pill = f"B{idx + 1} {bshort}" if bshort else _short_branch_label(idx, bname)
            branches_out.append(
                {
                    "id": bid,
                    "short": short_pill,
                    "name": f"B{idx + 1} · {bname}",
                    "color": CHART_VARS[idx % len(CHART_VARS)],
                }
            )
    else:
        branches_out.append(
            {
                "id": "_all",
                "short": session.topic[:18],
                "name": session.topic,
                "color": CHART_VARS[0],
            }
        )

    # Partition into weakly connected components (preserving original subskill order) so each
    # component lays out cleanly in its own vertical band without unrelated branches stretching it.
    global_col_of: dict[str, int] = {}
    for col_idx, layer in enumerate(layers):
        for sub in layer:
            global_col_of[sub.id] = col_idx

    adj: dict[str, list[str]] = {s.id: [] for s in session.subskills}
    for sub in session.subskills:
        for p in sub.prereqs:
            if p in by_id:
                adj[sub.id].append(p)
                adj[p].append(sub.id)

    order_index = {s.id: i for i, s in enumerate(session.subskills)}
    visited: set[str] = set()
    components: list[list[Subskill]] = []
    for sub in session.subskills:
        if sub.id in visited:
            continue
        comp_ids: list[str] = []
        queue = [sub.id]
        visited.add(sub.id)
        while queue:
            cur = queue.pop(0)
            comp_ids.append(cur)
            for nxt in adj[cur]:
                if nxt not in visited:
                    visited.add(nxt)
                    queue.append(nxt)
        comp_ids.sort(key=lambda sid: order_index[sid])
        components.append([by_id[sid] for sid in comp_ids])

    row_of: dict[str, float] = {}
    col_of: dict[str, int] = {}
    row_offset = 0.0

    for comp in components:
        comp_layers: dict[int, list[Subskill]] = {}
        for sub in comp:
            c = global_col_of.get(sub.id, 0)
            comp_layers.setdefault(c, []).append(sub)

        comp_max_layer = max((len(nodes) for nodes in comp_layers.values()), default=1)
        comp_max_row = float(max(0, comp_max_layer - 1))
        local_row: dict[str, float] = {}

        for col_idx in sorted(comp_layers.keys()):
            layer = comp_layers[col_idx]
            has_parents = any(any(p in local_row for p in sub.prereqs) for sub in layer)
            if not has_parents:
                ordered = list(layer)
            else:
                def _bary(sub: Subskill) -> tuple[float, int]:
                    parent_rows = [local_row[p] for p in sub.prereqs if p in local_row]
                    avg = sum(parent_rows) / len(parent_rows) if parent_rows else comp_max_row / 2.0
                    return (avg, layer.index(sub))

                ordered = sorted(layer, key=_bary)

            n = len(ordered)
            if n == 1:
                only = ordered[0]
                parent_rows = [local_row[p] for p in only.prereqs if p in local_row]
                rows = [
                    round(sum(parent_rows) / len(parent_rows), 2)
                    if parent_rows
                    else round(comp_max_row / 2.0, 2)
                ]
            elif n == comp_max_layer:
                rows = [float(i) for i in range(n)]
            elif comp_max_layer / n <= 2.0:
                # Airy, balanced constellation spread across this component's height
                rows = [round((i + 0.5) * comp_max_layer / n - 0.5, 2) for i in range(n)]
            else:
                # Cap sibling spread in unusually tall single components via PAV near parent barycenters
                desired = [
                    (
                        sum(local_row[p] for p in sub.prereqs if p in local_row)
                        / sum(1 for p in sub.prereqs if p in local_row)
                        if any(p in local_row for p in sub.prereqs)
                        else round((i + 0.5) * comp_max_layer / n - 0.5, 2)
                    )
                    for i, sub in enumerate(ordered)
                ]
                rows = _pav_place_rows(desired, comp_max_row)

            for sub, r in zip(ordered, rows):
                local_row[sub.id] = r
                row_of[sub.id] = round(row_offset + r, 2)
                col_of[sub.id] = col_idx

        row_offset += float(comp_max_layer)

    nodes_out: list[dict[str, Any]] = []
    for sub in session.subskills:
        card_lines = _card_lines(sub.short_name or sub.name)
        enc_explicit = {k: round(float(v), 2) for k, v in sub.encompasses.items() if k in by_id}
        prereqs = [p for p in sub.prereqs if p in by_id]
        node: dict[str, Any] = {
            "id": sub.id,
            "name": sub.name,
            "lines": card_lines,
            "branch": sub.branch or "_all",
            "col": col_of.get(sub.id, 0),
            "row": row_of.get(sub.id, 0.0),
        }
        if prereqs:
            node["prereqs"] = prereqs
        if enc_explicit:
            node["encompasses"] = enc_explicit
        if sub.facets:
            node["facets"] = list(sub.facets)
        nodes_out.append(node)

    return {
        "topic": session.topic,
        "num_layers": len(layers),
        "has_branches": len(branch_ids) > 1,
        "branches": branches_out,
        "nodes": nodes_out,
    }


def build_graph_state(
    session: Session,
    preview_level_up: str | None = None,
) -> dict[str, Any]:
    """Compute ultra-compact dynamic progress payload (only what changes on level/focus/facet/FIRe updates)."""
    statuses = frontier_classification(session, scope="all")
    branch_ids = list(session.branches.keys()) if session.branches else []
    for s in session.subskills:
        if s.branch and s.branch not in branch_ids:
            branch_ids.append(s.branch)

    default_branch = session.active_branch if (session.active_branch and len(branch_ids) > 1) else "all"
    default_pin = session.current_focus or (session.subskills[0].id if session.subskills else "")
    focus_id = session.current_focus if (session.current_focus and session.phase == "teaching") else ""

    level_up_payload: list[Any] | None = None
    if preview_level_up:
        sub = session.get_subskill(preview_level_up)
        to_lvl = max(1, sub.level)
        from_lvl = max(0, to_lvl - 1)
        level_up_payload = [sub.id, from_lvl, to_lvl]
        default_pin = sub.id
    elif session.last_promotion and session.last_promotion.get("turn") == session.turn:
        lp = session.last_promotion
        if lp.get("to", 0) > lp.get("from", 0):
            level_up_payload = [lp["id"], lp["from"], lp["to"]]
            if lp.get("unlocked"):
                level_up_payload.append(list(lp["unlocked"]))
            default_pin = lp["id"]

    states: dict[str, list[Any]] = {}
    for sub in session.subskills:
        st = statuses.get(sub.id, "locked")
        lvl = sub.level
        if preview_level_up and sub.id == preview_level_up and lvl == 0:
            lvl = 1
        credit = round(sub.implicit_review_credit, 2)
        penalty = round(sub.upward_penalty, 2)
        speed = _topic_learning_speed(sub)
        covered = [fid for fid in sub.facets if fid in sub.covered_facets]
        if lvl == 0 and st == "locked" and credit == 0 and penalty == 0 and speed == 1.0 and not covered:
            continue
        entry: list[Any] = [lvl, st]
        if covered:
            entry.extend([credit, penalty, speed, covered])
        elif speed != 1.0:
            entry.extend([credit, penalty, speed])
        elif penalty > 0:
            entry.extend([credit, penalty])
        elif credit > 0:
            entry.append(credit)
        states[sub.id] = entry

    out: dict[str, Any] = {
        "b": default_branch,
        "p": default_pin,
        "f": focus_id,
        "s": states,
    }
    if level_up_payload:
        out["u"] = level_up_payload
    return out


def build_graph_payload(session: Session, preview_level_up: str | None = None) -> dict[str, Any]:
    """Return combined static structure + dynamic progress payload."""
    return {
        "graph": build_graph_structure(session),
        "state": build_graph_state(session, preview_level_up=preview_level_up),
    }


def render_graph_structure_json(session: Session) -> str:
    """Render compact static GRAPH JSON."""
    return json.dumps(
        build_graph_structure(session),
        ensure_ascii=False,
        separators=(",", ":"),
    )


def render_graph_state_json(session: Session, preview_level_up: str | None = None) -> str:
    """Render ultra-compact STATE JSON (~80-150 tokens) for 1-line `edit_file` artifact updates."""
    return json.dumps(
        build_graph_state(session, preview_level_up=preview_level_up),
        ensure_ascii=False,
        separators=(",", ":"),
    )


def sync_graph_artifact(
    session: Session,
    path: str | Path | None = None,
    preview_level_up: str | None = None,
    create_if_missing: bool = False,
) -> Path | None:
    """Update a linked interactive HTML artifact on disk with live STATE (or full HTML if topology changed)."""
    raw_target = path if path is not None else session.graph_artifact
    if not raw_target:
        return None
    target = Path(raw_target)
    if not target.exists():
        if not create_if_missing:
            return None
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(
            render_interactive_graph_html(session, preview_level_up=preview_level_up),
            encoding="utf-8",
        )
        return target

    existing = target.read_text(encoding="utf-8")
    graph_json = render_graph_structure_json(session)
    state_json = render_graph_state_json(session, preview_level_up=preview_level_up)
    graph_re = re.compile(r"^(\s*const GRAPH = )(.+?)(;\s*)$", re.M)
    state_re = re.compile(r"^(\s*const STATE = )(.+?)(;\s*)$", re.M)
    gm = graph_re.search(existing)
    sm = state_re.search(existing)
    if gm and sm and gm.group(2) == graph_json:
        updated = state_re.sub(lambda m: f"{m.group(1)}{state_json}{m.group(3)}", existing, count=1)
    else:
        updated = render_interactive_graph_html(session, preview_level_up=preview_level_up)

    if updated != existing:
        target.write_text(updated, encoding="utf-8")
    return target


def render_graph_data_json(session: Session, preview_level_up: str | None = None) -> str:
    """Render compact full JSON payload (graph structure + live state)."""
    return json.dumps(
        build_graph_payload(session, preview_level_up=preview_level_up),
        ensure_ascii=False,
        separators=(",", ":"),
    )


def _compact_html(doc: str) -> str:
    """Strip comments, blank lines, and CSS whitespace while keeping GRAPH/STATE on clean single lines."""
    doc = re.sub(r"<!--.*?-->", "", doc, flags=re.S)

    def _min_css(m: re.Match[str]) -> str:
        css = re.sub(r"\s+", " ", m.group(1)).strip()
        css = re.sub(r"\s*([{}:;,])\s*", r"\1", css)
        return f"<style>{css}</style>"

    doc = re.sub(r"<style>(.*?)</style>", _min_css, doc, flags=re.S)
    out: list[str] = []
    for raw in doc.splitlines():
        line = raw.strip()
        if not line or line.startswith("//"):
            continue
        out.append(line)
    return "\n".join(out) + "\n"


def render_interactive_graph_html(session: Session, preview_level_up: str | None = None) -> str:
    """Render a compact, self-contained, theme-adaptive interactive HTML knowledge graph for any Session."""
    graph_json = json.dumps(build_graph_structure(session), ensure_ascii=False, separators=(",", ":"))
    state_json = render_graph_state_json(session, preview_level_up=preview_level_up)

    template = (Path(__file__).resolve().parent / "graph_template.html").read_text(encoding="utf-8")
    raw_html = (
        template
        .replace("__TOPIC__", html.escape(session.topic))
        .replace("__GRAPH_JSON__", graph_json)
        .replace("__STATE_JSON__", state_json)
    )
    return _compact_html(raw_html)
