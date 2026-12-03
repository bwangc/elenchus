"""Interactive Antigravity-themed SVG knowledge graph widget generator for any Session DAG."""

from __future__ import annotations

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

    raw_html = f"""<!DOCTYPE html>
<html lang="en">
<head>
  <meta charset="utf-8" />
  <meta name="viewport" content="width=device-width, initial-scale=1" />
  <title>Knowledge Graph — {session.topic}</title>
  <script src="https://www.gstatic.com/antigravity/web/dev/tailwindcss.min.js"></script>
  <style>
    body {{
      --qt-sky: #0EA5E9;
      --qt-violet: #8B5CF6;
      --qt-teal: #14B8A6;
      --qt-amber: #F59E0B;
      --qt-coral: #F43F5E;
      --qt-royal: #3B82F6;
    }}
    .node-group {{ cursor: pointer; transition: opacity 150ms ease; }}
    .card-bg {{ transition: fill 180ms ease; }}
    .card-border {{ transition: stroke 180ms ease, stroke-width 180ms ease; }}
    .card-glow {{ transition: opacity 180ms ease; }}
    .edge-path {{ transition: opacity 150ms ease, stroke-width 150ms ease; fill: none; stroke-linecap: round; }}
    .pill-btn {{
      transition: background 140ms ease, border-color 140ms ease, color 140ms ease, box-shadow 160ms ease;
    }}
    .pill-btn[data-active="true"] {{
      background: color-mix(in srgb, var(--pill-accent, var(--qt-sky)) 16%, var(--card));
      color: var(--foreground);
      border-color: var(--pill-accent, var(--qt-sky));
      box-shadow: 0 0 10px -1px color-mix(in srgb, var(--pill-accent, var(--qt-sky)) 42%, transparent);
    }}
    html.light .pill-btn[data-active="true"] {{ box-shadow: none; }}
    @keyframes pulseBorder {{
      0%, 100% {{ stroke-opacity: 1; }}
      50% {{ stroke-opacity: 0.35; }}
    }}
    @keyframes pulseGlow {{
      0%, 100% {{ stroke-opacity: 0.35; }}
      50% {{ stroke-opacity: 0.14; }}
    }}
    .focus-ring {{ animation: pulseBorder 2.2s ease-in-out infinite; }}
    .focus-glow {{ animation: pulseGlow 2.2s ease-in-out infinite; }}
    @keyframes lvlRipple {{
      0% {{ transform: scale(1); opacity: 0.92; stroke-width: 2.8; }}
      100% {{ transform: scale(1.18, 1.32); opacity: 0; stroke-width: 0.5; }}
    }}
    @keyframes lvlCardPop {{
      0% {{ transform: scale(1); }}
      34% {{ transform: scale(1.055); }}
      100% {{ transform: scale(1); }}
    }}
    @keyframes lvlPipIgnite {{
      0% {{ opacity: 0.15; transform: scaleY(0.4); }}
      45% {{ opacity: 1; transform: scaleY(2.2); }}
      100% {{ opacity: 1; transform: scaleY(1); }}
    }}
    @keyframes lvlGlowSurge {{
      0% {{ opacity: 0.98; }}
      35% {{ opacity: 0.9; }}
      100% {{ opacity: var(--end-glow, 0.36); }}
    }}
    @keyframes lvlBadgeFloat {{
      0% {{ opacity: 0; transform: translateY(4px) scale(0.86); }}
      14% {{ opacity: 1; transform: translateY(-7px) scale(1.04); }}
      26% {{ opacity: 1; transform: translateY(-9px) scale(1); }}
      78% {{ opacity: 1; transform: translateY(-10px) scale(1); }}
      100% {{ opacity: 0; transform: translateY(-14px) scale(0.96); }}
    }}
    .lvl-ripple {{ transform-box: fill-box; transform-origin: center; animation: lvlRipple 900ms cubic-bezier(0.16, 1, 0.3, 1) forwards; }}
    .lvl-ripple-2 {{ transform-box: fill-box; transform-origin: center; animation: lvlRipple 950ms cubic-bezier(0.16, 1, 0.3, 1) 180ms both; }}
    .lvl-unlock-ripple {{ transform-box: fill-box; transform-origin: center; animation: lvlRipple 900ms cubic-bezier(0.16, 1, 0.3, 1) 360ms both; }}
    .lvl-pop {{ transform-box: fill-box; transform-origin: center; animation: lvlCardPop 520ms cubic-bezier(0.22, 1, 0.36, 1); }}
    .lvl-pip {{ transform-box: fill-box; transform-origin: center; animation: lvlPipIgnite 560ms cubic-bezier(0.22, 1, 0.36, 1) 140ms both; }}
    .lvl-glow {{ animation: lvlGlowSurge 1300ms ease-out forwards; }}
    .lvl-badge {{ transform-box: fill-box; transform-origin: center; animation: lvlBadgeFloat 2400ms cubic-bezier(0.16, 1, 0.3, 1) forwards; }}
    #ctx-menu {{
      position: fixed;
      z-index: 50;
      min-width: 215px;
      box-shadow: 0 10px 28px rgba(0, 0, 0, 0.24);
    }}
  </style>
</head>
<body class="bg-transparent text-[var(--foreground)] antialiased p-0 m-0">
  <div id="graph-shell" class="py-1.5 space-y-2 min-w-0">

    <!-- Top Bar: Course Title + Progress Readout, and Branch Filter Pills (Right-click anywhere for Advanced Display) -->
    <div class="pb-2 border-b border-[var(--card-border)] space-y-2 text-xs">
      <div class="flex items-center justify-between gap-2 min-w-0">
        <span id="course-title" class="text-[13px] font-semibold text-[var(--foreground)] truncate"></span>
        <div class="flex items-center gap-2.5 shrink-0 font-medium tabular-nums text-[var(--muted-foreground)]">
          <span id="adv-indicator" class="hidden px-1.5 py-0.5 rounded border border-[var(--qt-amber)] bg-[var(--card)] text-[var(--qt-amber)] italic font-bold" style="box-shadow:0 0 5px color-mix(in srgb,var(--qt-amber) 50%,transparent)">FIRe</span>
          <span id="overall-readout"></span>
        </div>
      </div>
      <div id="branch-filters" class="hidden items-center gap-1.5 overflow-x-auto whitespace-nowrap min-w-0 py-1.5 px-1 -my-1.5 -mx-1"></div>
    </div>

    <!-- Layered Card-DAG SVG -->
    <div class="w-full overflow-x-auto">
      <svg id="dag" class="w-full h-auto block select-none" role="img" aria-label="Knowledge Graph"></svg>
    </div>

    <!-- Interactive Inspector Bar -->
    <div id="inspector" class="pt-2 border-t border-[var(--card-border)] space-y-1.5 text-xs">
      <div class="flex flex-wrap items-center justify-between gap-x-4 gap-y-1">
        <div class="flex items-center gap-2 min-w-0">
          <span id="insp-title" class="font-semibold text-[var(--foreground)]"></span>
          <span id="insp-badge" class="italic font-semibold text-xs"></span>
        </div>
        <div id="insp-metrics" class="font-medium tabular-nums text-[var(--muted-foreground)]"></div>
      </div>
      <div id="insp-adv" class="hidden flex-wrap items-center justify-between gap-2 text-xs">
        <div id="insp-fire" class="font-medium tabular-nums text-[var(--muted-foreground)]"></div>
        <div id="insp-facets" class="flex flex-wrap items-center gap-1 text-[11px]"></div>
      </div>
    </div>
  </div>

  <!-- Right-Click Context Menu -->
  <div id="ctx-menu" class="hidden rounded-lg border border-[var(--border)] bg-[var(--card)] p-1 text-xs text-[var(--foreground)]">
    <button id="ctx-toggle-adv" class="w-full text-left px-2.5 py-1.5 rounded-md hover:bg-[var(--secondary)] flex items-center justify-between gap-3">
      <span>Advanced display</span>
      <span id="ctx-adv-check" class="font-mono text-[var(--muted-foreground)]">OFF</span>
    </button>
    <button id="ctx-reset-pin" class="w-full text-left px-2.5 py-1.5 rounded-md hover:bg-[var(--secondary)] text-[var(--muted-foreground)]">
      Reset selection
    </button>
  </div>

  <script>
    const GRAPH = {graph_json};
    const STATE = {state_json};
    const LEVEL_UP = Array.isArray(STATE.u) && STATE.u[2] > STATE.u[1]
      ? {{ id: STATE.u[0], from: STATE.u[1], to: STATE.u[2], unlocked: new Set(STATE.u[3] || []) }}
      : null;
    const DATA = {{ ...GRAPH, default_branch: STATE.b, default_pin: STATE.p }};
    const BRANCH_MAP = Object.fromEntries(DATA.branches.map(b => [b.id, b]));
    const NODES = DATA.nodes.map(n => {{
      const st = (STATE.s || {{}})[n.id] || [0, 'locked'];
      const cov = new Set(st[5] || []);
      return {{
        prereqs: [], encompasses: {{}}, ...n,
        level: st[0] || 0, status: st[1] || 'locked', focus: n.id === STATE.f,
        credit: st[2] || 0, penalty: st[3] || 0, speed: st[4] ?? 1,
        facets: (n.facets || []).map(f => [f, cov.has(f)]),
      }};
    }});
    const byId = Object.fromEntries(NODES.map(n => [n.id, n]));
    const childrenOf = Object.fromEntries(NODES.map(n => [n.id, []]));
    NODES.forEach(n => n.prereqs.forEach(p => {{ if (childrenOf[p]) childrenOf[p].push(n.id); }}));

    function getAncestors(id) {{
      const seen = new Set();
      const q = [...(byId[id]?.prereqs || [])];
      while (q.length) {{
        const cur = q.shift();
        if (seen.has(cur) || !byId[cur]) continue;
        seen.add(cur);
        byId[cur].prereqs.forEach(p => q.push(p));
      }}
      return seen;
    }}

    function getDescendants(id) {{
      const seen = new Set();
      const q = [...(childrenOf[id] || [])];
      while (q.length) {{
        const cur = q.shift();
        if (seen.has(cur) || !byId[cur]) continue;
        seen.add(cur);
        (childrenOf[cur] || []).forEach(c => q.push(c));
      }}
      return seen;
    }}

    const NODE_W = 128;
    const NODE_H = 58;
    const COL_GAP = 18;
    const PAD_X = 14;
    const ROW_STEP = 74;
    const TOP_PAD = 20;

    const numCols = Math.max(1, DATA.num_layers);
    const maxRowVal = Math.max(0, ...NODES.map(n => n.row));
    const FULL_SVG_W = Math.max(540, PAD_X * 2 + numCols * NODE_W + (numCols - 1) * COL_GAP);
    const FULL_SVG_H = Math.max(160, Math.round(TOP_PAD + maxRowVal * ROW_STEP + NODE_H + 26));
    const COL_X = Array.from({{ length: numCols }}, (_, i) => PAD_X + i * (NODE_W + COL_GAP));
    const ROW_Y = r => TOP_PAD + r * ROW_STEP;

    const svgNS = 'http://www.w3.org/2000/svg';
    const svg = document.getElementById('dag');
    svg.setAttribute('viewBox', `0 0 ${{FULL_SVG_W}} ${{FULL_SVG_H}}`);
    svg.style.width = '100%';
    svg.style.minWidth = `${{Math.min(FULL_SVG_W, 680)}}px`;

    function el(tag, attrs = {{}}, text = null) {{
      const node = document.createElementNS(svgNS, tag);
      for (const [k, v] of Object.entries(attrs)) node.setAttribute(k, v);
      if (text !== null) node.textContent = text;
      return node;
    }}

    let activeBranch = DATA.default_branch;
    let advancedMode = false;
    let pinnedId = DATA.default_pin;
    let customPinned = false;
    let hoverId = null;

    let edgeElements = [];
    let nodeElements = {{}};
    let extraEdgesGroup = null;
    let activeExtraGroup = null;

    function buildBranchFilters() {{
      document.getElementById('course-title').textContent = DATA.topic;
      const container = document.getElementById('branch-filters');
      container.innerHTML = '';
      if (!DATA.has_branches) {{
        container.classList.add('hidden');
        container.classList.remove('flex');
        return;
      }}
      container.classList.remove('hidden');
      container.classList.add('flex');

      const mkBtn = (id, label, colorDot) => {{
        const btn = document.createElement('button');
        btn.dataset.branch = id;
        btn.dataset.active = String(activeBranch === id);
        btn.className = 'pill-btn px-2 py-0.5 rounded-md border border-[var(--card-border)] bg-[var(--card)] text-[var(--muted-foreground)] font-medium flex items-center gap-1.5';
        if (colorDot) {{
          btn.style.setProperty('--pill-accent', colorDot);
          const dot = document.createElement('span');
          dot.className = 'inline-block w-2 h-2 rounded-full';
          dot.style.background = colorDot;
          btn.appendChild(dot);
        }} else {{
          btn.style.setProperty('--pill-accent', 'var(--qt-sky)');
        }}
        const txt = document.createElement('span');
        txt.textContent = label;
        btn.appendChild(txt);
        btn.addEventListener('click', () => {{
          activeBranch = id;
          document.querySelectorAll('#branch-filters .pill-btn').forEach(b => {{
            b.dataset.active = String(b.dataset.branch === activeBranch);
          }});
          renderVisualState();
        }});
        return btn;
      }};

      container.appendChild(mkBtn('all', `All (${{NODES.length}})`, null));
      DATA.branches.forEach(b => container.appendChild(mkBtn(b.id, b.short, b.color)));
    }}

    function buildGraph() {{
      svg.innerHTML = '';
      edgeElements = [];
      nodeElements = {{}};

      const defs = el('defs');
      const pinBlur = el('filter', {{ id: 'pin-blur', x: '-35%', y: '-45%', width: '170%', height: '190%' }});
      pinBlur.appendChild(el('feGaussianBlur', {{ stdDeviation: '5.5' }}));
      defs.appendChild(pinBlur);
      const pillBlur = el('filter', {{ id: 'pill-blur', x: '-45%', y: '-65%', width: '190%', height: '230%' }});
      pillBlur.appendChild(el('feGaussianBlur', {{ stdDeviation: '2' }}));
      defs.appendChild(pillBlur);
      const focusBlur = el('filter', {{ id: 'focus-blur', x: '-35%', y: '-45%', width: '170%', height: '190%' }});
      focusBlur.appendChild(el('feGaussianBlur', {{ stdDeviation: '4.5' }}));
      defs.appendChild(focusBlur);
      const cardClip = el('clipPath', {{ id: 'card-clip' }});
      cardClip.appendChild(el('rect', {{ x: 0, y: 0, width: NODE_W, height: NODE_H, rx: 8 }}));
      defs.appendChild(cardClip);
      svg.appendChild(defs);

      const edgesGroup = el('g');
      svg.appendChild(edgesGroup);

      NODES.forEach(target => {{
        target.prereqs.forEach(pid => {{
          const src = byId[pid];
          if (!src) return;
          const x1 = COL_X[src.col] + NODE_W;
          const y1 = ROW_Y(src.row) + NODE_H / 2;
          const x2 = COL_X[target.col];
          const y2 = ROW_Y(target.row) + NODE_H / 2;

          let d;
          if (target.col - src.col > 2) {{
            const bottomY = FULL_SVG_H - 6;
            d = `M ${{x1}} ${{y1 + 14}} C ${{x1 + 110}} ${{bottomY}}, ${{x2 - 140}} ${{bottomY}}, ${{x2}} ${{y2 + 10}}`;
          }} else {{
            const spanX = Math.max(12, x2 - x1);
            const arriveY = y2 + (y1 - y2) * 0.42;
            d = `M ${{x1}} ${{y1}} C ${{x1 + spanX * 0.45}} ${{y1}}, ${{x2 - spanX * 0.38}} ${{arriveY}}, ${{x2}} ${{y2}}`;
          }}

          const explicitW = target.encompasses[pid];
          const isNonDefaultFire = explicitW !== undefined && Math.abs(explicitW - 0.5) > 0.001;
          const isHighFire = explicitW !== undefined && explicitW >= 0.7;
          const isZeroFire = explicitW !== undefined && explicitW === 0;
          const path = el('path', {{ d, class: 'edge-path' }});
          edgesGroup.appendChild(path);

          let badge = null;
          if (isNonDefaultFire) {{
            const mx = (x1 + x2) / 2;
            const my = (y1 + y2) / 2 - 8;
            const col = isHighFire ? 'var(--qt-amber)' : 'var(--muted-foreground)';
            const label = isZeroFire ? '0' : (explicitW >= 1 ? '1.0' : explicitW.toFixed(2).replace(/^0/, '').replace(/0$/, ''));
            badge = el('g');
            badge.appendChild(el('rect', {{
              x: mx - 17, y: my - 9, width: 34, height: 15, rx: 4,
              fill: 'var(--card)', stroke: col, 'stroke-width': '1',
            }}));
            badge.appendChild(el('text', {{
              x: mx, y: my + 2.5, 'text-anchor': 'middle', 'font-size': '12',
              fill: col, 'font-weight': '600',
            }}, label));
            edgesGroup.appendChild(badge);
          }}

          edgeElements.push({{ srcId: pid, dstId: target.id, path, badge, isHighFire, isZeroFire, isExtraFire: false }});
        }});
      }});

      extraEdgesGroup = el('g', {{ 'pointer-events': 'none' }});
      svg.appendChild(extraEdgesGroup);

      // Non-direct-prereq FIRe encompassing links (behind nodes, shown in Advanced display)
      NODES.forEach(target => {{
        Object.entries(target.encompasses || {{}}).forEach(([pid, w]) => {{
          if (target.prereqs.includes(pid) || w <= 0) return;
          const src = byId[pid];
          if (!src) return;
          const x1 = COL_X[src.col] + NODE_W / 2;
          const y1 = ROW_Y(src.row);
          const x2 = COL_X[target.col] + NODE_W / 2;
          const y2 = ROW_Y(target.row);
          const midX = (x1 + x2) / 2;
          const arcY = Math.max(8, Math.min(y1, y2) - 42);
          const d = `M ${{x1}} ${{y1}} Q ${{midX}} ${{arcY}}, ${{x2}} ${{y2}}`;

          const path = el('path', {{
            d, class: 'edge-path', stroke: 'var(--qt-amber)', 'stroke-width': '1.5',
            'stroke-dasharray': '4 3',
          }});
          extraEdgesGroup.appendChild(path);

          const bx = midX;
          const by = 0.25 * y1 + 0.5 * arcY + 0.25 * y2;
          const label = w >= 1 ? '1.0' : w.toFixed(2).replace(/^0/, '').replace(/0$/, '');
          const badge = el('g');
          badge.appendChild(el('rect', {{
            x: bx - 17, y: by - 8, width: 34, height: 15, rx: 4,
            fill: 'var(--card)', stroke: 'var(--qt-amber)', 'stroke-width': '1.1',
          }}));
          badge.appendChild(el('text', {{
            x: bx, y: by + 3.5, 'text-anchor': 'middle', 'font-size': '12',
            fill: 'var(--qt-amber)', 'font-weight': '600',
          }}, label));
          extraEdgesGroup.appendChild(badge);

          edgeElements.push({{ srcId: pid, dstId: target.id, path, badge, isHighFire: w >= 0.7, isZeroFire: false, isExtraFire: true }});
        }});
      }});

      const nodesGroup = el('g');
      svg.appendChild(nodesGroup);

      activeExtraGroup = el('g', {{ 'pointer-events': 'none' }});
      svg.appendChild(activeExtraGroup);

      const overlayGroup = el('g', {{ 'pointer-events': 'none' }});
      svg.appendChild(overlayGroup);

      NODES.forEach(n => {{
        const x = COL_X[n.col];
        const y = ROW_Y(n.row);
        const bColor = (BRANCH_MAP[n.branch] || DATA.branches[0]).color;
        const fanout = getDescendants(n.id).size;
        const isLevelUp = Boolean(LEVEL_UP && LEVEL_UP.id === n.id);
        const isUnlockedNow = Boolean(LEVEL_UP && LEVEL_UP.unlocked.has(n.id));
        const g = el('g', {{ class: 'node-group', transform: `translate(${{x}}, ${{y}})` }});
        const body = el('g', {{ class: isLevelUp ? 'card-body lvl-pop' : 'card-body' }});
        g.appendChild(body);

        const glowColor = bColor;

        const glowRect = el('rect', {{
          x: -2, y: -2, width: NODE_W + 4, height: NODE_H + 4, rx: 10,
          fill: glowColor, filter: 'url(#pin-blur)', class: isLevelUp ? 'card-glow lvl-glow' : 'card-glow', opacity: '0', 'pointer-events': 'none',
        }});
        body.appendChild(glowRect);

        if (isLevelUp) {{
          body.appendChild(el('rect', {{
            x: -1, y: -1, width: NODE_W + 2, height: NODE_H + 2, rx: 9,
            fill: 'none', stroke: bColor, class: 'lvl-ripple', 'pointer-events': 'none',
          }}));
          body.appendChild(el('rect', {{
            x: -1, y: -1, width: NODE_W + 2, height: NODE_H + 2, rx: 9,
            fill: 'none', stroke: bColor, class: 'lvl-ripple-2', 'pointer-events': 'none',
          }}));
        }} else if (isUnlockedNow) {{
          body.appendChild(el('rect', {{
            x: -1, y: -1, width: NODE_W + 2, height: NODE_H + 2, rx: 9,
            fill: 'none', stroke: bColor, class: 'lvl-unlock-ripple', 'pointer-events': 'none',
          }}));
        }}

        if (n.focus) {{
          body.appendChild(el('rect', {{
            x: -3, y: -3, width: NODE_W + 6, height: NODE_H + 6, rx: 10,
            fill: 'none', stroke: bColor, 'stroke-width': '3.5', filter: 'url(#focus-blur)',
            class: 'focus-glow', 'pointer-events': 'none',
          }}));
          body.appendChild(el('rect', {{
            x: -3, y: -3, width: NODE_W + 6, height: NODE_H + 6, rx: 10,
            fill: 'none', stroke: bColor, 'stroke-width': '1.6', class: 'focus-ring',
            'pointer-events': 'none',
          }}));
        }}

        const bgRect = el('rect', {{
          x: 0, y: 0, width: NODE_W, height: NODE_H, rx: 8,
          fill: 'var(--card)', class: 'card-bg',
        }});
        body.appendChild(bgRect);

        body.appendChild(el('rect', {{
          x: 0, y: 0, width: 6, height: NODE_H,
          fill: bColor, 'clip-path': 'url(#card-clip)',
        }}));

        const cardRect = el('rect', {{
          x: 0, y: 0, width: NODE_W, height: NODE_H, rx: 8,
          fill: 'none', stroke: 'var(--card-border)', 'stroke-width': '1', class: 'card-border',
        }});
        body.appendChild(cardRect);

        const lines = n.lines || [n.name];
        const startY = lines.length === 1 ? 28 : 20;
        lines.forEach((lineTxt, li) => {{
          body.appendChild(el('text', {{
            x: 10, y: startY + li * 16, 'font-size': '13.5', 'font-weight': '600', fill: 'var(--foreground)',
          }}, lineTxt));
        }});

        const lvlColor = (n.level > 0 || n.focus) ? bColor : 'var(--muted-foreground)';
        body.appendChild(el('text', {{
          x: NODE_W - 7, y: 18, 'text-anchor': 'end', 'font-size': '12.5',
          'font-weight': '600', fill: lvlColor,
        }}, `${{n.level}}/5`));

        let advTag = null;
        if (n.penalty > 0 || n.credit > 0) {{
          const tagTxt = n.penalty > 0 ? `!${{n.penalty.toFixed(1)}}` : `+${{n.credit.toFixed(1)}}`;
          const tagCol = n.penalty > 0 ? 'var(--qt-coral)' : 'var(--qt-amber)';
          advTag = el('text', {{
            x: NODE_W - 7, y: 34, 'text-anchor': 'end', 'font-size': '12',
            'font-weight': '600', fill: tagCol,
          }}, tagTxt);
          body.appendChild(advTag);
        }}

        // 5-pip discrete mastery bar (always unified in branch color)
        const pipStart = 10;
        const pipGap = 3;
        const pipW = (NODE_W - 18 - pipGap * 4) / 5;
        for (let i = 0; i < 5; i++) {{
          const lit = i < n.level;
          const isNewPip = isLevelUp && i >= LEVEL_UP.from && i < LEVEL_UP.to;
          const pipAttrs = {{
            x: pipStart + i * (pipW + pipGap),
            y: NODE_H - 10,
            width: pipW,
            height: 4.5,
            rx: 1.5,
            fill: lit ? bColor : 'var(--card-border)',
          }};
          if (isNewPip) pipAttrs.class = 'lvl-pip';
          body.appendChild(el('rect', pipAttrs));
        }}

        if (isLevelUp) {{
          const pillW = 78;
          const pillX = (NODE_W - pillW) / 2;
          const badgeG = el('g', {{ class: 'lvl-badge', 'pointer-events': 'none' }});
          badgeG.appendChild(el('rect', {{
            x: pillX, y: -16, width: pillW, height: 20, rx: 10,
            fill: bColor, filter: 'url(#pill-blur)', opacity: '0.5',
          }}));
          badgeG.appendChild(el('rect', {{
            x: pillX, y: -16, width: pillW, height: 20, rx: 10,
            fill: bColor,
          }}));
          badgeG.appendChild(el('text', {{
            x: NODE_W / 2, y: -2, 'text-anchor': 'middle', 'font-size': '12',
            'font-weight': '700', 'font-style': 'italic', 'letter-spacing': '0.02em',
            fill: '#ffffff',
          }}, 'Level Up!'));
          overlayGroup.appendChild(el('g', {{ transform: `translate(${{x}}, ${{y}})` }}));
          overlayGroup.lastChild.appendChild(badgeG);
        }}

        g.addEventListener('mouseenter', () => {{ hoverId = n.id; renderVisualState(); }});
        g.addEventListener('click', (ev) => {{
          ev.stopPropagation();
          if (customPinned && pinnedId === n.id) {{
            pinnedId = DATA.default_pin;
            customPinned = false;
          }} else {{
            pinnedId = n.id;
            customPinned = true;
          }}
          renderVisualState();
        }});

        nodesGroup.appendChild(g);
        nodeElements[n.id] = {{ g, bgRect, cardRect, glowRect, bColor, glowColor, advTag, node: n }};
      }});
    }}

    function updateInspector(id) {{
      const n = byId[id];
      if (!n) return;
      const anc = getAncestors(id);
      const desc = getDescendants(id);
      const branch = BRANCH_MAP[n.branch] || DATA.branches[0];

      const titleEl = document.getElementById('insp-title');
      titleEl.innerHTML = '';
      const subSpan = document.createElement('span');
      subSpan.textContent = n.name;
      titleEl.appendChild(subSpan);
      if (DATA.has_branches) {{
        const sep = document.createElement('span');
        sep.className = 'text-[var(--muted-foreground)] font-normal';
        sep.textContent = ' · ';
        titleEl.appendChild(sep);
        const brSpan = document.createElement('span');
        brSpan.textContent = branch.name;
        titleEl.appendChild(brSpan);
      }}

      const badge = document.getElementById('insp-badge');
      badge.style.background = 'transparent';
      badge.style.boxShadow = 'none';
      if (LEVEL_UP && LEVEL_UP.id === id) {{
        badge.textContent = `Level Up! · L${{LEVEL_UP.from}} → L${{LEVEL_UP.to}}`;
        badge.style.color = branch.color;
        badge.style.cursor = 'pointer';
        badge.title = 'Click to replay level-up pulse';
      }} else if (n.focus) {{
        badge.textContent = 'Focus';
        badge.style.color = 'var(--muted-foreground)';
        badge.style.cursor = 'default';
        badge.title = '';
      }} else if (n.level >= 5) {{
        badge.textContent = 'Mastered';
        badge.style.color = branch.color;
        badge.style.cursor = 'default';
        badge.title = '';
      }} else if (n.status === 'mastered') {{
        badge.textContent = 'Strong';
        badge.style.color = branch.color;
        badge.style.cursor = 'default';
        badge.title = '';
      }} else if (n.status === 'frontier') {{
        badge.textContent = '';
        badge.style.color = 'var(--muted-foreground)';
        badge.style.cursor = 'default';
        badge.title = '';
      }} else {{
        badge.textContent = 'Locked';
        badge.style.color = 'var(--muted-foreground)';
        badge.style.cursor = 'default';
        badge.title = '';
      }}

      const metrics = document.getElementById('insp-metrics');
      if (advancedMode) {{
        metrics.innerHTML = `<span class="font-bold">L${{n.level}}/5</span> · prereqs <span class="font-bold">${{anc.size}}</span> · fan-out <span class="font-bold">×${{desc.size}}</span> · speed <span class="font-bold">${{n.speed.toFixed(2)}}x</span>`;
      }} else {{
        metrics.innerHTML = `<span class="font-bold">L${{n.level}}/5</span> · <span class="font-bold">${{anc.size}}</span> prereq${{anc.size === 1 ? '' : 's'}} · unlocks <span class="font-bold">${{desc.size}}</span>`;
      }}

      const advRow = document.getElementById('insp-adv');
      if (advancedMode) {{
        advRow.classList.remove('hidden');
        advRow.classList.add('flex');

        const facetsEl = document.getElementById('insp-facets');
        if (n.facets.length) {{
          facetsEl.innerHTML = n.facets.map(([fname, done]) =>
            `<span class="px-1.5 py-0.5 leading-tight rounded border border-[var(--card-border)] bg-[var(--card)] font-mono ${{done ? 'text-[var(--foreground)]' : 'text-[var(--muted-foreground)]'}}">${{done ? '✓' : '○'}} ${{fname}}</span>`
          ).join('');
        }} else {{
          facetsEl.innerHTML = `<span class="text-[var(--muted-foreground)] font-mono">No facets tagged yet</span>`;
        }}

        const firePairs = Object.entries(n.encompasses).map(([k, w]) => `${{k}} (${{w}})`).join(', ');
        const penTxt = n.penalty > 0 ? `  ·  penalty: ${{n.penalty.toFixed(2)}}` : '';
        document.getElementById('insp-fire').textContent =
          `FIRe credit: ${{n.credit.toFixed(2)}}${{penTxt}}${{firePairs ? `  ·  encompasses: ${{firePairs}}` : (n.prereqs.length ? '  ·  encompasses: default 0.50' : '')}}`;
      }} else {{
        advRow.classList.add('hidden');
        advRow.classList.remove('flex');
      }}
    }}

    function renderVisualState() {{
      const targetId = hoverId || pinnedId;
      const anc = targetId ? getAncestors(targetId) : new Set();
      const desc = targetId ? getDescendants(targetId) : new Set();

      const scoped = activeBranch === 'all' ? NODES : NODES.filter(n => n.branch === activeBranch);
      const pct = scoped.length ? Math.round(scoped.reduce((s, n) => s + n.level, 0) / (scoped.length * 5) * 100) : 0;
      const scopeLbl = activeBranch === 'all' ? 'Course' : (BRANCH_MAP[activeBranch]?.short.split(' ')[0] || 'Branch');
      document.getElementById('overall-readout').innerHTML =
        `<span class="text-[var(--muted-foreground)]">${{scopeLbl}}</span> <span class="font-bold text-[var(--foreground)]">${{pct}}%</span>`;

      const advInd = document.getElementById('adv-indicator');
      if (advancedMode) advInd.classList.remove('hidden');
      else advInd.classList.add('hidden');

      const inspecting = Boolean(hoverId || customPinned);
      const extraPeers = new Set();
      if (advancedMode && inspecting && targetId) {{
        edgeElements.forEach(e => {{
          if (!e.isExtraFire) return;
          if (e.srcId === targetId) extraPeers.add(e.dstId);
          if (e.dstId === targetId) extraPeers.add(e.srcId);
        }});
      }}
      const LEVEL_GLOW = [0, 0.22, 0.36, 0.52, 0.66, 0.80];

      NODES.forEach(n => {{
        const {{ g, bgRect, cardRect, glowRect, bColor, glowColor, advTag }} = nodeElements[n.id];
        if (advTag) advTag.style.display = advancedMode ? 'block' : 'none';

        const isPinned = customPinned && n.id === pinnedId;
        const branchMatch = activeBranch === 'all' || n.branch === activeBranch;
        const onChain = n.id === targetId || anc.has(n.id) || desc.has(n.id) || extraPeers.has(n.id);
        const litCard = inspecting ? onChain : branchMatch;
        const lvlGlow = LEVEL_GLOW[Math.min(5, Math.max(0, n.level))];

        g.classList.toggle('is-pinned', isPinned);

        if (isPinned) {{
          bgRect.style.fill = `color-mix(in srgb, ${{glowColor}} 14%, var(--card))`;
          cardRect.setAttribute('stroke', glowColor);
          cardRect.setAttribute('stroke-width', '2.5');
          const endGlow = String(Math.max(lvlGlow, 0.48));
          glowRect.style.setProperty('--end-glow', endGlow);
          glowRect.setAttribute('opacity', endGlow);
        }} else if (litCard) {{
          bgRect.style.fill = 'var(--card)';
          if (n.focus) {{
            cardRect.setAttribute('stroke', bColor);
            cardRect.setAttribute('stroke-width', '2.2');
            glowRect.style.setProperty('--end-glow', String(lvlGlow));
            glowRect.setAttribute('opacity', String(lvlGlow));
          }} else if (n.level > 0) {{
            cardRect.setAttribute('stroke', bColor);
            cardRect.setAttribute('stroke-width', n.level >= 3 ? '2.1' : '1.6');
            glowRect.style.setProperty('--end-glow', String(lvlGlow));
            glowRect.setAttribute('opacity', String(lvlGlow));
          }} else {{
            cardRect.setAttribute('stroke', 'var(--card-border)');
            cardRect.setAttribute('stroke-width', '1');
            glowRect.style.setProperty('--end-glow', '0');
            glowRect.setAttribute('opacity', '0');
          }}
        }} else {{
          bgRect.style.fill = 'var(--card)';
          cardRect.setAttribute('stroke', 'var(--card-border)');
          cardRect.setAttribute('stroke-width', '1');
          glowRect.style.setProperty('--end-glow', '0');
          glowRect.setAttribute('opacity', '0');
        }}

        if (inspecting) {{
          if (onChain) g.style.opacity = '1';
          else g.style.opacity = branchMatch ? '0.26' : '0.12';
        }} else {{
          g.style.opacity = branchMatch ? '1' : '0.18';
        }}
      }});

      edgeElements.forEach(e => {{
        const srcInBranch = activeBranch === 'all' || byId[e.srcId].branch === activeBranch;
        const dstInBranch = activeBranch === 'all' || byId[e.dstId].branch === activeBranch;
        const branchMatch = srcInBranch && dstInBranch;
        const branchTouch = srcInBranch || dstInBranch;

        if (e.isExtraFire) {{
          e.path.style.display = advancedMode ? 'block' : 'none';
          if (e.badge) e.badge.style.display = advancedMode ? 'block' : 'none';
          if (!advancedMode) return;
          const onPeer = inspecting && (e.srcId === targetId || e.dstId === targetId);
          const parent = onPeer ? activeExtraGroup : extraEdgesGroup;
          if (e.path.parentNode !== parent) {{
            parent.appendChild(e.path);
            if (e.badge) parent.appendChild(e.badge);
          }}
          const op = onPeer ? '0.94' : (inspecting ? '0.14' : (branchTouch ? '0.78' : '0.18'));
          e.path.setAttribute('opacity', op);
          if (e.badge) e.badge.style.opacity = onPeer ? '1' : (inspecting ? '0.18' : (branchTouch ? '0.9' : '0.22'));
          return;
        }}

        const isAncEdge = targetId && (anc.has(e.srcId) && (anc.has(e.dstId) || e.dstId === targetId));
        const isDescEdge = targetId && ((e.srcId === targetId || desc.has(e.srcId)) && desc.has(e.dstId));

        if (e.badge) e.badge.style.display = advancedMode ? 'block' : 'none';

        const srcBranch = byId[e.srcId].branch;
        const srcColor = (BRANCH_MAP[srcBranch] || DATA.branches[0]).color;

        if (!branchTouch && !(inspecting && (isAncEdge || isDescEdge))) {{
          e.path.setAttribute('stroke', 'var(--muted-foreground)');
          e.path.setAttribute('stroke-width', '1.15');
          e.path.setAttribute('opacity', '0.09');
          if (e.badge) e.badge.style.opacity = '0.1';
          return;
        }}

        if (isAncEdge || isDescEdge) {{
          e.path.setAttribute('stroke', srcColor);
          e.path.setAttribute('stroke-width', isAncEdge ? '2.1' : '2.0');
          e.path.setAttribute('opacity', (isAncEdge || branchMatch || inspecting) ? '0.92' : '0.45');
          if (e.badge) e.badge.style.opacity = (isAncEdge || branchMatch || inspecting) ? '1' : '0.45';
        }} else {{
          e.path.setAttribute('stroke', branchMatch ? srcColor : 'var(--muted-foreground)');
          e.path.setAttribute('stroke-width', branchMatch ? '1.45' : '1.15');
          e.path.setAttribute('opacity', inspecting ? '0.12' : (branchMatch ? '0.58' : '0.14'));
          if (e.badge) e.badge.style.opacity = inspecting ? '0.18' : (branchMatch ? '0.85' : '0.18');
        }}
      }});

      updateInspector(targetId);
    }}

    // Right-click context menu for Advanced Display toggle
    const ctxMenu = document.getElementById('ctx-menu');
    const ctxCheck = document.getElementById('ctx-adv-check');

    function closeMenu() {{ ctxMenu.classList.add('hidden'); }}

    document.getElementById('graph-shell').addEventListener('contextmenu', (ev) => {{
      ev.preventDefault();
      ctxCheck.textContent = advancedMode ? 'ON' : 'OFF';
      ctxCheck.style.color = advancedMode ? 'var(--qt-amber)' : 'var(--muted-foreground)';
      ctxMenu.classList.remove('hidden');
      const rect = ctxMenu.getBoundingClientRect();
      const left = Math.min(ev.clientX, Math.max(8, window.innerWidth - rect.width - 8));
      const top = Math.min(ev.clientY, Math.max(8, window.innerHeight - rect.height - 8));
      ctxMenu.style.left = `${{left}}px`;
      ctxMenu.style.top = `${{top}}px`;
    }});

    document.getElementById('ctx-toggle-adv').addEventListener('click', () => {{
      advancedMode = !advancedMode;
      closeMenu();
      renderVisualState();
    }});

    document.getElementById('ctx-reset-pin').addEventListener('click', () => {{
      pinnedId = DATA.default_pin;
      customPinned = false;
      hoverId = null;
      closeMenu();
      renderVisualState();
    }});

    document.addEventListener('click', closeMenu);
    document.addEventListener('keydown', (ev) => {{ if (ev.key === 'Escape') closeMenu(); }});

    svg.addEventListener('mouseleave', () => {{ hoverId = null; renderVisualState(); }});
    svg.addEventListener('click', () => {{ pinnedId = DATA.default_pin; customPinned = false; renderVisualState(); }});
    document.getElementById('insp-badge').addEventListener('click', () => {{
      if (LEVEL_UP) {{ buildGraph(); renderVisualState(); }}
    }});

    buildBranchFilters();
    buildGraph();
    renderVisualState();
  </script>
</body>
</html>
"""
    return _compact_html(raw_html)
