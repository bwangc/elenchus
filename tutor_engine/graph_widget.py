"""Interactive Antigravity-themed SVG knowledge graph widget generator for any Session DAG."""

from __future__ import annotations

import html
import json
import re
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from .graph import (
    frontier_classification,
    topological_layers,
)
from .models import Session, Subskill
from .rules import _parse_iso, _topic_learning_speed

LEVEL_UP_TTL_SECONDS = 120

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

    # Auto-layout rows across topological layers using barycenter ordering to reduce crossings
    max_layer_size = max((len(layer) for layer in layers), default=1)
    row_of: dict[str, float] = {}
    col_of: dict[str, int] = {}

    for col_idx, layer in enumerate(layers):
        if col_idx == 0:
            ordered = list(layer)
        else:
            def _bary(sub: Subskill) -> tuple[float, int]:
                parent_rows = [row_of[p] for p in sub.prereqs if p in row_of]
                avg = sum(parent_rows) / len(parent_rows) if parent_rows else (max_layer_size - 1) / 2.0
                return (avg, layer.index(sub))

            ordered = sorted(layer, key=_bary)

        n = len(ordered)
        if n == 1:
            only = ordered[0]
            parent_rows = [row_of[p] for p in only.prereqs if p in row_of]
            row_of[only.id] = (
                sum(parent_rows) / len(parent_rows)
                if parent_rows
                else (max_layer_size - 1) / 2.0
            )
            col_of[only.id] = col_idx
        else:
            span = max(max_layer_size - 1, n - 1)
            for i, sub in enumerate(ordered):
                if n == max_layer_size:
                    row_of[sub.id] = float(i)
                else:
                    row_of[sub.id] = round((i + 0.5) * (span + 1) / n - 0.5, 2)
                col_of[sub.id] = col_idx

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
        fresh = True
        if lp.get("at"):
            lp_dt = _parse_iso(lp["at"])
            if lp_dt is not None:
                age = (datetime.now(timezone.utc) - lp_dt).total_seconds()
                fresh = age <= LEVEL_UP_TTL_SECONDS
        if fresh and lp.get("to", 0) > lp.get("from", 0):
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
